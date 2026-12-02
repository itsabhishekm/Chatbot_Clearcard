"""Integration tests against a real Postgres that already has the cc + chat schemas and the 10 cards loaded.
Skipped unless TEST_DATABASE_URL is set (see README)."""
import os
import pytest

DSN = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not DSN, reason="TEST_DATABASE_URL not set")


def test_facts_repo_matches_json(facts):
    from app.retrieval.facts import PgFactsRepo
    pg = PgFactsRepo(DSN)
    assert {c.card_key for c in pg.list_cards()} == {c.card_key for c in facts.list_cards()}
    for key in [c.card_key for c in facts.list_cards()]:
        a = {f.field_name: (f.status, f.normalized_value) for f in facts.get_facts(key)}
        b = {f.field_name: (f.status, f.normalized_value) for f in pg.get_facts(key)}
        assert a == b, key


def test_chat_store_roundtrip():
    import psycopg
    from app.api.store import PgStore
    from app.guardrails.pipeline import GuardEvent
    from conftest import CITI
    st = PgStore(DSN)
    final = {"status": "answered", "text": "The late fee is up to $41. [1]", "citations": [{"marker": 1, "page": 5, "quote": "q"}]}
    sid, mid = st.save_exchange(None, CITI, "What is the late fee?", final, [GuardEvent("input_pii", "redact", "ssn", {"count": 1})],
                                "11111111-1111-1111-1111-111111111111", 123, {"judge": "x"})
    assert st.add_feedback(mid, -1, "wrong")
    with psycopg.connect(DSN) as c, c.cursor() as cur:
        cur.execute("select count(*) from chat.messages where session_id=%s", (sid,)); assert cur.fetchone()[0] == 2
        cur.execute("select count(*) from chat.guardrail_events where message_id=%s", (mid,)); assert cur.fetchone()[0] == 1
        cur.execute("select count(*) from chat.feedback where message_id=%s", (mid,)); assert cur.fetchone()[0] == 1


def test_read_only_role_cannot_write_or_read_base_tables():
    import psycopg
    from app.retrieval.compare import PgReadOnlyExecutor
    ro = os.environ.get("TEST_DATABASE_RO_URL")
    if not ro:
        pytest.skip("TEST_DATABASE_RO_URL not set")
    ex = PgReadOnlyExecutor(ro)
    assert ex.run("SELECT count(*) FROM cc.v_card_compare")[1][0][0] == 10
    for sql in ["DELETE FROM cc.cards", "SELECT * FROM cc.field_values LIMIT 1", "SELECT * FROM chat.messages LIMIT 1"]:
        with pytest.raises(psycopg.Error):
            ex.run(sql)
