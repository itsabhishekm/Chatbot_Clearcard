"""Chat persistence: Postgres (chat schema) or an in-memory stand-in for local runs and tests.
Only PII-redacted text is ever stored."""
from __future__ import annotations

import json
import uuid
from typing import Protocol


class ChatStore(Protocol):
    def save_exchange(self, session_id: str | None, card_key: str, question: str, final: dict, events: list,
                      trace_id: str, latency_ms: int, models: dict) -> tuple[str, str]: ...
    def add_feedback(self, message_id: str, rating: int, comment: str | None) -> bool: ...


class MemoryStore:
    def __init__(self):
        self.messages: dict[str, dict] = {}
        self.feedback: list[dict] = []

    def save_exchange(self, session_id, card_key, question, final, events, trace_id, latency_ms, models):
        sid, mid = session_id or str(uuid.uuid4()), str(uuid.uuid4())
        self.messages[mid] = {"session_id": sid, "card_key": card_key, "question": question, "final": final,
                              "events": [(e.stage, e.action, e.rule) for e in events], "trace_id": trace_id}
        return sid, mid

    def add_feedback(self, message_id, rating, comment):
        if message_id not in self.messages:
            return False
        self.feedback.append({"message_id": message_id, "rating": rating, "comment": comment})
        return True


class PgStore:
    def __init__(self, dsn: str):
        import psycopg
        self._conn = psycopg.connect(dsn, autocommit=True)

    def save_exchange(self, session_id, card_key, question, final, events, trace_id, latency_ms, models):
        with self._conn.transaction(), self._conn.cursor() as cur:
            cur.execute("""SELECT c.card_id, v.version_id FROM cc.cards c JOIN cc.issuers i USING (issuer_id)
                           JOIN cc.card_versions v ON v.card_id = c.card_id AND v.is_latest
                           WHERE i.bank_slug || '__' || c.card_slug = %s""", (card_key,))
            row = cur.fetchone() or (None, None)
            sid = None
            if session_id:
                cur.execute("SELECT session_id FROM chat.sessions WHERE session_id = %s", (session_id,))
                sid = (cur.fetchone() or [None])[0]
            if sid is None:
                cur.execute("INSERT INTO chat.sessions (card_id) VALUES (%s) RETURNING session_id", (row[0],))
                sid = cur.fetchone()[0]
            cur.execute("INSERT INTO chat.messages (session_id, role, content) VALUES (%s, 'user', %s)", (sid, question))
            status = {"answered": "answered", "refused": "refused", "unverified": "unverified"}.get(final["status"], "error")
            cur.execute("""INSERT INTO chat.messages (session_id, role, content, status, version_id, trace_id, models, latency_ms)
                           VALUES (%s, 'assistant', %s, %s, %s, %s, %s, %s) RETURNING message_id""",
                        (sid, final["text"], status, row[1], trace_id, json.dumps(models), latency_ms))
            mid = cur.fetchone()[0]
            for c in final.get("citations", []):
                cur.execute("INSERT INTO chat.message_citations (message_id, marker, page_no, quote) VALUES (%s,%s,%s,%s)",
                            (mid, c["marker"], c.get("page"), c.get("quote")))
            for e in events:
                cur.execute("INSERT INTO chat.guardrail_events (message_id, stage, action, rule, details) VALUES (%s,%s,%s,%s,%s)",
                            (mid, e.stage, e.action, e.rule, json.dumps(e.details)))
        return str(sid), str(mid)

    def add_feedback(self, message_id, rating, comment):
        with self._conn.cursor() as cur:
            cur.execute("INSERT INTO chat.feedback (message_id, rating, comment) SELECT message_id, %s, %s FROM chat.messages "
                        "WHERE message_id = %s", (rating, comment, message_id))
            return cur.rowcount > 0
