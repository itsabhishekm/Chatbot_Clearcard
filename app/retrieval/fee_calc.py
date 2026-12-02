"""Deterministic fee and interest arithmetic. The LLM never does the maths: it calls this tool, and the
result goes back into the evidence so the answer (and the verifier) can cite it."""
from __future__ import annotations

from app.schemas import FactRow


def late_fee(fact: FactRow, repeat: bool = False, minimum_payment_due: float | None = None) -> tuple[float, str]:
    nv = fact.normalized_value if isinstance(fact.normalized_value, dict) else {}
    first, rep, mx = nv.get("first_usd"), nv.get("repeat_usd"), nv.get("max_usd")
    fee = (rep if repeat and rep is not None else first if first is not None else mx)
    if fee is None:
        raise ValueError("late fee amount is not available for this card")
    note = f"{'repeat' if repeat else 'first'} late payment fee of ${fee:g}"
    capped_by_min = "minimum payment" in (fact.display or "").lower() or "minimum payment" in (fact.quote or "").lower()
    if minimum_payment_due is not None and capped_by_min and minimum_payment_due < fee:
        fee = minimum_payment_due
        note += f", capped at the minimum payment due (${minimum_payment_due:g}) as the agreement says"
    return float(fee), note


def resolve_apr(fact: FactRow, prime_rate: float | None = None, apr_override: float | None = None) -> list[tuple[str, float]]:
    """Return labelled APR scenarios: one if the user supplied a rate, a low/high pair for a range."""
    if apr_override is not None:
        return [("rate you gave", float(apr_override))]
    nv = fact.normalized_value if isinstance(fact.normalized_value, dict) else {}
    if nv.get("variable") and prime_rate is not None and nv.get("margin_min") is not None:
        lo, hi = prime_rate + nv["margin_min"], prime_rate + (nv.get("margin_max") or nv["margin_min"])
        return [("low end", lo)] if lo == hi else [("low end", lo), ("high end", hi)]
    lo, hi = nv.get("min"), nv.get("max")
    if lo is None:
        raise ValueError("APR is not available for this card")
    return [("low end", float(lo))] if lo == hi or hi is None else [("low end", float(lo)), ("high end", float(hi))]


def interest_estimate(balance: float, apr_pct: float, months: int) -> float:
    """Interest on a balance carried with no payments or new purchases, compounded monthly (an estimate:
    issuers compute daily periodic interest on the average daily balance)."""
    if balance < 0 or months < 0:
        raise ValueError("balance and months must be non-negative")
    return round(balance * ((1 + apr_pct / 100 / 12) ** months - 1), 2)
