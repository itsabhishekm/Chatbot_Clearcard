"""Load extract-v2 card JSON into the pipeline's cc schema (one transaction per card; safe to re-run).

    python -m app.ingest.load_postgres data/json --dsn postgresql://cc:cc@localhost:5432/cc

Mapping notes
- cc.field_values requires quote, source_sha256 and page_no for found/stated_none. Rule-derived fields
  (approach RULE: card_type, market_scope, submission_id, card_name from the file title) have no quote in the
  PDF, so the loader records the first source PDF, page 1 and the value itself as the quote.
- location_type 'header'/'footer' are stored as 'text' (the enum has text/table/image/footnote).
- Re-loading a card replaces the version with the same (card, quarter, version_date) and recomputes is_latest.
"""
from __future__ import annotations

import argparse
import json
import re

import psycopg

from app.config import get_settings
from .jsonio import iter_card_files, load_card

QUARTER = "2026Q1"
DOC_TYPE = {"agreement": "cardholder_agreement", "pricing": "pricing_disclosure", "combined": "combined",
            "application": "application_disclosure", "rewards": "rewards_terms", "other": "other"}
VER_ROLE = {"agreement": "agreement", "pricing": "pricing", "combined": "combined", "application": "application",
            "rewards": "rewards", "other": "other"}
LOC = {"text": "text", "table": "table", "image": "image", "footnote": "footnote", "header": "text", "footer": "text"}


def card_slug(card_key: str, bank_slug: str) -> str:
    return card_key[len(bank_slug) + 2:] if card_key.startswith(bank_slug + "__") else card_key


def _val(f: dict) -> str | None:
    return f.get("raw_value") if f.get("raw_value") not in (None, "") else None


def load_card_json(cur, card: dict, run_id: int) -> dict:
    key, bank_slug = card["_card_key"], card["bank_name"]
    ver = next((v for v in card["versions"] if v.get("is_latest")), card["versions"][0])
    f_id = ver["fields"].get("issuer_name_in_pdf", {})
    contact = (ver["fields"].get("issuer_contact") or {}).get("normalized_value") or {}

    cur.execute("""INSERT INTO cc.issuers (folder_name, bank_slug, issuer_name_in_pdf, charter_hint, contact_phone, contact_website, contact_address)
                   VALUES (%s,%s,%s,%s,%s,%s,%s)
                   ON CONFLICT (folder_name) DO UPDATE SET issuer_name_in_pdf = EXCLUDED.issuer_name_in_pdf,
                        charter_hint = EXCLUDED.charter_hint, contact_phone = EXCLUDED.contact_phone,
                        contact_website = EXCLUDED.contact_website, contact_address = EXCLUDED.contact_address
                   RETURNING issuer_id""",
                (card["bank_folder"], bank_slug, _val(f_id), (ver["fields"].get("charter_hint") or {}).get("raw_value"),
                 contact.get("phone"), contact.get("website"), contact.get("address")))
    issuer_id = cur.fetchone()[0]

    for s in ver["source_pdfs"]:
        cur.execute("INSERT INTO cc.documents (sha256, document_type) VALUES (%s,%s) ON CONFLICT (sha256) DO NOTHING",
                    (s["sha256"], DOC_TYPE.get(s["role"], "other")))
        cur.execute("""INSERT INTO cc.document_files (sha256, issuer_id, quarter, file_name) VALUES (%s,%s,%s,%s)
                       ON CONFLICT (issuer_id, quarter, file_name) DO NOTHING""", (s["sha256"], issuer_id, QUARTER, s["file_name"]))
    first_sha = ver["source_pdfs"][0]["sha256"]
    name_to_sha = {s["file_name"]: s["sha256"] for s in ver["source_pdfs"]}

    cur.execute("""INSERT INTO cc.cards (issuer_id, card_name, card_slug, card_name_source) VALUES (%s,%s,%s,%s)
                   ON CONFLICT (issuer_id, card_slug) DO UPDATE SET card_name = EXCLUDED.card_name, card_name_source = EXCLUDED.card_name_source
                   RETURNING card_id""", (issuer_id, card["card_name"], card_slug(key, bank_slug), card.get("card_name_source", "pdf")))
    card_id = cur.fetchone()[0]

    # replace the same version; drop the latest flag from others, then set it on the newest
    cur.execute("DELETE FROM cc.card_versions WHERE card_id=%s AND quarter=%s AND version_date IS NOT DISTINCT FROM %s",
                (card_id, QUARTER, ver.get("version_date")))
    cur.execute("UPDATE cc.card_versions SET is_latest = FALSE WHERE card_id = %s", (card_id,))
    cur.execute("""INSERT INTO cc.card_versions (card_id, quarter, version_date, version_date_source, effective_date, is_latest, audit_level,
                       card_type, market_scope, secured, comparison_eligible, eligibility_reasons, terms_as_of, needs_manual_review, review_reasons)
                   VALUES (%s,%s,%s,%s,%s,TRUE,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING version_id""",
                (card_id, QUARTER, ver.get("version_date"), ver.get("version_date_source"), ver.get("effective_date"),
                 ver.get("audit_level", "full"), card.get("card_type"), card.get("market_scope"), card.get("secured"),
                 card.get("comparison_eligible"), card.get("eligibility_reasons", []), card.get("terms_as_of"),
                 ver.get("needs_manual_review", False), ver.get("review_reasons", [])))
    version_id = cur.fetchone()[0]
    # a newer version may already exist: keep exactly one latest (newest version_date)
    cur.execute("""UPDATE cc.card_versions SET is_latest = (version_id = (SELECT version_id FROM cc.card_versions WHERE card_id=%s
                   ORDER BY version_date DESC NULLS LAST, version_id DESC LIMIT 1)) WHERE card_id=%s""", (card_id, card_id))

    for s in ver["source_pdfs"]:
        cur.execute("INSERT INTO cc.version_documents (version_id, sha256, role) VALUES (%s,%s,%s) ON CONFLICT DO NOTHING",
                    (version_id, s["sha256"], VER_ROLE.get(s["role"], "other")))

    n_fields = 0
    for name, f in ver["fields"].items():
        quote, page = f.get("quote") or None, f.get("page")
        sha = name_to_sha.get(f.get("source_pdf")) or (f.get("lineage") or {}).get("source_sha256") or None
        if f["status"] in ("found", "stated_none"):
            sha = sha or first_sha
            page = page or 1
            quote = quote or (f.get("display") or f.get("raw_value") or str(f.get("normalized_value")))
        cur.execute("""INSERT INTO cc.field_values (version_id, field_name, status, raw_value, normalized_value, quote, source_sha256, page_no,
                           location_type, display, confidence, approach, note, validation, validation_errors, attempts, run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                    (version_id, name, f["status"], _val(f), json.dumps(f.get("normalized_value")), quote, sha, page,
                     LOC.get(f.get("location_type")), f.get("display") or "", f.get("confidence"), f.get("approach_tag"),
                     f.get("note") or None, f.get("validation", "pending"), f.get("validation_errors") or [],
                     (f.get("lineage") or {}).get("attempts") or 1, run_id))
        n_fields += 1

    for r in ver.get("regulations_mentioned", []):
        cur.execute("""INSERT INTO cc.regulation_mentions (version_id, reg_code, mention_type, state, quote, source_sha256, page_no, confidence, validation, run_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (version_id, reg_code, mention_type, state) DO NOTHING""",
                    (version_id, r["reg_code"], r["mention_type"], r.get("state"), r["quote"],
                     name_to_sha.get(r.get("source_pdf"), first_sha), r["page_no"], r.get("confidence"), r.get("validation", "pending"), run_id))
    for c in card.get("conflicts", []):
        cur.execute("""INSERT INTO cc.conflicts (version_id, field_name, value_a, page_a, value_b, page_b)
                       VALUES (%s,%s,%s,%s,%s,%s)""", (version_id, c.get("field_name"), str(c.get("value_a")), c.get("page_a"),
                                                       str(c.get("value_b")), c.get("page_b")))
    return {"card_key": key, "version_id": version_id, "fields": n_fields, "regulations": len(ver.get("regulations_mentioned", []))}


def load_directory(root: str, dsn: str) -> list[dict]:
    out = []
    with psycopg.connect(dsn) as conn:
        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM cc.field_definitions")
            if cur.fetchone()[0] == 0:
                raise SystemExit("cc.field_definitions is empty: run seed_field_definitions.sql and seed_regulations.sql first")
            cur.execute("""INSERT INTO cc.pipeline_runs (quarter, ocr_model, extraction_model, prompt_version, notes)
                           VALUES (%s, NULL, %s, %s, %s) RETURNING run_id""",
                        (QUARTER, "claude-sonnet-5-5", "extract-v2", "loaded by app.ingest.load_postgres"))
            run_id = cur.fetchone()[0]
        for p in iter_card_files(root):
            with conn.transaction(), conn.cursor() as cur:         # one transaction per card
                out.append(load_card_json(cur, load_card(p), run_id))
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("json_dir")
    ap.add_argument("--dsn", default=get_settings().database_url)
    a = ap.parse_args()
    if not a.dsn:
        raise SystemExit("set DATABASE_URL or pass --dsn")
    res = load_directory(a.json_dir, a.dsn)
    print(f"loaded {len(res)} cards, {sum(r['fields'] for r in res)} field values, {sum(r['regulations'] for r in res)} regulation mentions")


if __name__ == "__main__":
    main()
