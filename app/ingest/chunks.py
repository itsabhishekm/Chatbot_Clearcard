"""Turn one card JSON into Qdrant chunks.

Three kinds of chunk come straight from the JSON (no PDF needed):
  field       one per extracted field: value + the exact quote and page. Fields that are
              "not stated" also get a chunk, so the assistant can say so instead of guessing.
  regulation  one per regulation mention (Reg Z, MLA, state notices, ...).
  summary     one overview chunk per card, so broad questions ("tell me about this card") have a target.
Page chunks (full clause text) are built separately from the PDFs, see pages.py.
"""
from __future__ import annotations

import hashlib
import uuid

from app.schemas import Chunk
from .jsonio import latest_version

NAMESPACE = uuid.UUID("6f1c2f0e-3b8e-4d57-9d0b-5d6a1d6b9a10")

FIELD_LABELS = {
    "card_name": "Card name", "issuer_name_in_pdf": "Issuer", "charter_hint": "Issuer charter",
    "effective_date": "Effective date", "submission_id": "Submission ID", "card_type": "Card type",
    "market_scope": "Market scope", "secured": "Secured card", "issuer_contact": "Issuer contact details",
    "purchase_apr": "Purchase APR (interest rate on purchases)",
    "balance_transfer_apr": "Balance transfer APR", "balance_transfer_fee": "Balance transfer fee",
    "cash_advance_apr": "Cash advance APR", "cash_advance_fee": "Cash advance fee",
    "late_fee": "Late payment fee", "returned_payment_fee": "Returned payment fee",
    "other_penalty_fees": "Other penalty fees (e.g. over-limit)", "penalty_apr": "Penalty APR",
    "payment_due_days": "Payment due date timing", "late_fee_grace_days": "Grace period before a late fee",
    "interest_free_grace_period": "How to avoid paying interest on purchases (interest grace period)",
    "annual_fee": "Annual fee", "foreign_transaction_fee": "Foreign transaction fee",
    "minimum_interest_charge": "Minimum interest charge",
    "arbitration_clause": "Arbitration clause (disputes resolved by arbitration instead of court)",
    "class_action_waiver": "Class action waiver (joining a group lawsuit)",
    "jury_trial_waiver": "Jury trial waiver", "arbitration_opt_out": "Right to reject (opt out of) arbitration",
    "military_exception": "Military Lending Act exception to arbitration",
    "small_claims_carveout": "Small claims court exception", "governing_law_state": "Governing law (state)",
}
# identification fields are retrieved through the summary chunk / card facts, not as separate chunks
SKIP_FIELD_CHUNKS = {"submission_id", "card_type", "market_scope", "secured", "charter_hint", "effective_date"}

REG_NAMES = {
    "TILA_REGZ": "Truth in Lending Act / Regulation Z", "FCBA": "Fair Credit Billing Act (billing rights)",
    "CARD_ACT": "CARD Act", "MLA": "Military Lending Act", "SCRA": "Servicemembers Civil Relief Act",
    "FAA": "Federal Arbitration Act", "ECOA_REGB": "Equal Credit Opportunity Act / Regulation B",
    "FCRA": "Fair Credit Reporting Act", "ESIGN": "E-SIGN Act", "TCPA": "Telephone Consumer Protection Act",
    "GLBA": "Gramm-Leach-Bliley Act", "STATE_LAW": "State law notice",
}


def chunk_id(card_key: str, version_date: str | None, kind: str, key: str) -> str:
    return str(uuid.uuid5(NAMESPACE, f"{card_key}|{version_date}|{kind}|{key}"))


def text_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _base_payload(card: dict, ver: dict, kind: str) -> dict:
    return {
        "card_key": card["_card_key"], "card_name": card["card_name"], "bank_name": card["bank_name"],
        "issuer": card["bank_folder"], "chunk_type": kind, "version_date": ver.get("version_date"),
        "terms_as_of": card.get("terms_as_of"), "is_latest": bool(ver.get("is_latest")),
    }


def _value_text(f: dict) -> str:
    st = f["status"]
    if st == "found":
        return f.get("display") or f.get("raw_value") or "found"
    if st == "stated_none":
        return "None (the agreement states there is none)"
    if st == "not_applicable":
        return "Not applicable to this card"
    return "Not stated in the submitted agreement"


def field_chunk(card: dict, ver: dict, name: str, f: dict) -> Chunk:
    label = FIELD_LABELS.get(name, name)
    lines = [f"Card: {card['card_name']} ({card['bank_folder']}).", f"{label}: {_value_text(f)}."]
    if f.get("normalized_value") not in (None, {}, []):
        lines.append(f"Normalized value: {f['normalized_value']}.")
    if f.get("quote"):
        lines.append(f"Agreement wording (page {f.get('page')}): \"{f['quote']}\"")
    if f.get("note"):
        lines.append(f"Note: {f['note']}")
    text = "\n".join(lines)
    p = _base_payload(card, ver, "field")
    p.update({"field_name": name, "status": f["status"], "page": f.get("page"), "source_pdf": f.get("source_pdf"),
              "quote": f.get("quote") or None, "normalized_value": f.get("normalized_value"),
              "confidence": f.get("confidence"), "text": text,
              "source_sha256": (f.get("lineage") or {}).get("source_sha256")})
    return Chunk(id=chunk_id(card["_card_key"], ver.get("version_date"), "field", name), text=text, payload=p)


def regulation_chunk(card: dict, ver: dict, r: dict) -> Chunk:
    name = REG_NAMES.get(r["reg_code"], r["reg_code"])
    state = f" ({r['state']})" if r.get("state") else ""
    text = (f"Card: {card['card_name']} ({card['bank_folder']}).\n"
            f"Law or regulation mentioned: {name}{state}; how it appears: {r['mention_type'].replace('_', ' ')}.\n"
            f"Agreement wording (page {r['page_no']}): \"{r['quote']}\"")
    p = _base_payload(card, ver, "regulation")
    p.update({"field_name": None, "reg_code": r["reg_code"], "mention_type": r["mention_type"], "state": r.get("state"),
              "page": r["page_no"], "source_pdf": r["source_pdf"], "quote": r["quote"], "text": text})
    key = f"{r['reg_code']}|{r['mention_type']}|{r.get('state')}"
    return Chunk(id=chunk_id(card["_card_key"], ver.get("version_date"), "regulation", key), text=text, payload=p)


def summary_chunk(card: dict, ver: dict) -> Chunk:
    f = ver["fields"]

    def disp(n: str) -> str:
        return _value_text(f[n]) if n in f else "not stated"

    text = "\n".join([
        f"Card overview: {card['card_name']} issued by {card['bank_folder']}. {card.get('terms_as_of') or ''}",
        f"Purchase APR: {disp('purchase_apr')}. Annual fee: {disp('annual_fee')}. Late fee: {disp('late_fee')}.",
        f"Balance transfer fee: {disp('balance_transfer_fee')}. Cash advance fee: {disp('cash_advance_fee')}. "
        f"Foreign transaction fee: {disp('foreign_transaction_fee')}.",
        f"Arbitration clause: {disp('arbitration_clause')}. Class action waiver: {disp('class_action_waiver')}. "
        f"Opt out of arbitration: {disp('arbitration_opt_out')}. Governing law: {disp('governing_law_state')}.",
    ])
    p = _base_payload(card, ver, "summary")
    p.update({"field_name": None, "page": None, "source_pdf": None, "quote": None, "text": text})
    return Chunk(id=chunk_id(card["_card_key"], ver.get("version_date"), "summary", "overview"), text=text, payload=p)


def build_chunks(card: dict) -> list[Chunk]:
    """All JSON-derived chunks for the card's latest version."""
    ver = latest_version(card)
    out = [summary_chunk(card, ver)]
    for name, f in ver["fields"].items():
        if name in SKIP_FIELD_CHUNKS:
            continue
        out.append(field_chunk(card, ver, name, f))
    out += [regulation_chunk(card, ver, r) for r in ver.get("regulations_mentioned", [])]
    return out
