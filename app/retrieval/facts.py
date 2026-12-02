"""Verified card facts. Postgres (cc schema) in production; the JSON files as an offline fallback."""
from __future__ import annotations

from typing import Protocol

from app.schemas import CardInfo, FactRow
from app.ingest.jsonio import iter_card_files, latest_version, load_card


class FactsRepo(Protocol):
    def list_cards(self) -> list[CardInfo]: ...
    def get_card(self, card_key: str) -> CardInfo | None: ...
    def get_facts(self, card_key: str, field_names: list[str] | None = None) -> list[FactRow]: ...


def _row(name: str, f: dict) -> FactRow:
    return FactRow(field_name=name, status=f["status"], raw_value=f.get("raw_value"), normalized_value=f.get("normalized_value"),
                   quote=f.get("quote") or "", page=f.get("page"), source_pdf=f.get("source_pdf"),
                   confidence=f.get("confidence"), display=f.get("display"), note=f.get("note") or "")


class JsonFactsRepo:
    def __init__(self, root: str):
        self._cards = {}
        for p in iter_card_files(root):
            c = load_card(p)
            self._cards[c["_card_key"]] = c

    def list_cards(self) -> list[CardInfo]:
        return [self._info(k, c) for k, c in sorted(self._cards.items())]

    @staticmethod
    def _info(k, c) -> CardInfo:
        return CardInfo(card_key=k, card_name=c["card_name"], bank_name=c["bank_name"], issuer=c["bank_folder"],
                        terms_as_of=c.get("terms_as_of"))

    def get_card(self, card_key: str) -> CardInfo | None:
        c = self._cards.get(card_key)
        return self._info(card_key, c) if c else None

    def get_facts(self, card_key: str, field_names: list[str] | None = None) -> list[FactRow]:
        c = self._cards.get(card_key)
        if not c:
            return []
        fields = latest_version(c)["fields"]
        names = field_names or list(fields)
        return [_row(n, fields[n]) for n in names if n in fields]

    def flat_rows(self) -> list[dict]:
        """One flat row per card, same columns as cc.v_card_compare (used by the offline comparison executor)."""
        rows = []
        for k, c in self._cards.items():
            ver = latest_version(c)
            f = ver["fields"]

            def nv(name, key=None):
                x = f.get(name, {})
                if x.get("status") not in ("found", "stated_none"):
                    return None
                v = x.get("normalized_value")
                return v.get(key) if key and isinstance(v, dict) else (None if key else v)

            rows.append({
                "card_key": k, "issuer": c["bank_folder"], "card_name": c["card_name"], "terms_as_of": c.get("terms_as_of"),
                "purchase_apr_min": nv("purchase_apr", "min"), "purchase_apr_max": nv("purchase_apr", "max"),
                "purchase_margin_min": nv("purchase_apr", "margin_min"), "purchase_margin_max": nv("purchase_apr", "margin_max"),
                "annual_fee_usd": nv("annual_fee", "max_usd"), "late_fee_max_usd": nv("late_fee", "max_usd"),
                "balance_transfer_fee_pct": nv("balance_transfer_fee", "pct"), "cash_advance_fee_pct": nv("cash_advance_fee", "pct"),
                "foreign_tx_fee_pct": nv("foreign_transaction_fee"),
                "has_arbitration": nv("arbitration_clause"), "has_class_action_waiver": nv("class_action_waiver"),
                "arbitration_opt_out_days": nv("arbitration_opt_out", "days"), "governing_law_state": nv("governing_law_state"),
            })
        return rows


_PG_FACTS = """
SELECT fv.field_name, fv.status::text, fv.raw_value, fv.normalized_value, COALESCE(fv.quote,''), fv.page_no,
       (SELECT df.file_name FROM cc.document_files df WHERE df.sha256 = fv.source_sha256 LIMIT 1),
       fv.confidence::text, fv.display, COALESCE(fv.note,'')
FROM cc.field_values fv
JOIN cc.card_versions v ON v.version_id = fv.version_id AND v.is_latest
JOIN cc.cards c ON c.card_id = v.card_id
JOIN cc.issuers i ON i.issuer_id = c.issuer_id
WHERE i.bank_slug || '__' || c.card_slug = %s AND fv.validation IN ('passed','human_approved')
  AND (%s::text[] IS NULL OR fv.field_name = ANY(%s))
ORDER BY fv.field_name
"""
_PG_CARDS = """
SELECT i.bank_slug || '__' || c.card_slug, c.card_name, i.bank_slug, i.folder_name, v.terms_as_of, v.version_id
FROM cc.cards c JOIN cc.issuers i USING (issuer_id)
JOIN cc.card_versions v ON v.card_id = c.card_id AND v.is_latest
WHERE v.audit_level = 'full' ORDER BY 1
"""


class PgFactsRepo:
    def __init__(self, dsn: str):
        import psycopg
        from psycopg.rows import tuple_row
        self._conn = psycopg.connect(dsn, autocommit=True, row_factory=tuple_row)

    def list_cards(self) -> list[CardInfo]:
        with self._conn.cursor() as cur:
            cur.execute(_PG_CARDS)
            return [CardInfo(card_key=r[0], card_name=r[1], bank_name=r[2], issuer=r[3], terms_as_of=r[4], version_id=r[5])
                    for r in cur.fetchall()]

    def get_card(self, card_key: str) -> CardInfo | None:
        return next((c for c in self.list_cards() if c.card_key == card_key), None)

    def get_facts(self, card_key: str, field_names: list[str] | None = None) -> list[FactRow]:
        with self._conn.cursor() as cur:
            cur.execute(_PG_FACTS, (card_key, field_names, field_names))
            return [FactRow(field_name=r[0], status=r[1], raw_value=r[2], normalized_value=r[3], quote=r[4], page=r[5],
                            source_pdf=r[6], confidence=r[7], display=r[8], note=r[9]) for r in cur.fetchall()]
