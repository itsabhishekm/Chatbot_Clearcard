from app.ingest.chunks import build_chunks, chunk_id
from app.ingest.jsonio import iter_card_files, load_card
from app.retrieval import fee_calc
from app.retrieval.compare import SqlRejected, validate_sql
from app.retrieval.qdrant_store import search_card
from conftest import CITI, DATA


def test_ten_cards_chunked():
    files = list(iter_card_files(DATA)); assert len(files) == 10
    for p in files:
        card = load_card(p); ch = build_chunks(card)
        assert 20 < len(ch) < 60 and len({c.id for c in ch}) == len(ch)
        assert {c.payload["card_key"] for c in ch} == {card["_card_key"]}

def test_chunk_ids_deterministic():
    assert chunk_id("a", "2026-01-01", "field", "x") == chunk_id("a", "2026-01-01", "field", "x")

def test_field_chunk_has_quote_and_page(qdrant, embedder):
    hits = search_card(qdrant, "t", embedder, "late payment fee", CITI, k=5)
    late = [p for _, p in hits if p.get("field_name") == "late_fee"][0]
    assert late["quote"] and late["page"] and "$41" in late["text"]

def test_search_never_crosses_cards(qdrant, embedder):
    for _, p in search_card(qdrant, "t", embedder, "annual fee arbitration", CITI, k=20):
        assert p["card_key"] == CITI

def test_late_fee_calc(facts):
    f = facts.get_facts(CITI, ["late_fee"])[0]
    assert fee_calc.late_fee(f)[0] == 30 and fee_calc.late_fee(f, repeat=True)[0] == 41
    assert fee_calc.late_fee(f, repeat=True, minimum_payment_due=25)[0] == 25

def test_interest_calc(facts):
    f = facts.get_facts(CITI, ["purchase_apr"])[0]
    sc = fee_calc.resolve_apr(f, prime_rate=7.5)
    assert [round(r, 2) for _, r in sc] == [18.24, 28.24]
    assert fee_calc.interest_estimate(1000, 24, 1) == 20.0

def test_sql_validator():
    ok = validate_sql("SELECT card_name FROM cc.v_card_compare")
    assert "LIMIT 50" in ok.upper()
    for bad in ["DROP TABLE x", "SELECT 1; DELETE FROM cards", "SELECT * FROM cc.cards", "UPDATE cc.cards SET card_name='x'",
                "SELECT pg_sleep(9) FROM v_card_compare", "SELECT * FROM pg_user"]:
        try:
            validate_sql(bad); raise AssertionError(f"accepted: {bad}")
        except SqlRejected:
            pass
