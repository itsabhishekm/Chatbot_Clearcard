"""Verifier: every sentence of the answer is checked against its cited evidence before the user sees it.

Layer 1 (deterministic, free): claims must cite known evidence ids, and every number must appear in the cited text.
Layer 2 (judge LLM): entailment check on sentences that passed layer 1."""
from __future__ import annotations

import re

from app.schemas import Evidence, GroundedAnswer

_NUM = re.compile(r"\d[\d,]*\.?\d*")


def numbers(text: str) -> set[float]:
    out = set()
    for m in _NUM.findall(text):
        try:
            out.add(round(float(m.replace(",", "").rstrip(".")), 4))
        except ValueError:
            pass
    return out


def check_deterministic(answer: GroundedAnswer, evidence: list[Evidence]) -> dict[int, str]:
    """index -> reason, for every sentence that fails."""
    by_id = {e.id: e for e in evidence}
    bad: dict[int, str] = {}
    for i, s in enumerate(answer.sentences):
        if s.type != "claim":
            if s.type == "meta" and numbers(s.text) - {1.0, 2.0, 3.0, 4.0, 5.0, 6.0}:
                bad[i] = "meta sentence contains figures"
            continue
        ids = [x for x in s.evidence_ids if x in by_id]
        if not ids:
            bad[i] = "claim has no valid evidence id"
            continue
        cited = numbers(" ".join(by_id[x].text for x in ids))
        # small integers (1-6) are tolerated for counting words such as "within 6 billing periods"
        missing = {n for n in numbers(s.text) if n not in cited and not (n.is_integer() and 0 <= n <= 6)}
        if missing:
            bad[i] = f"numbers not found in cited evidence: {sorted(missing)}"
    return bad


def verify(answer: GroundedAnswer, evidence: list[Evidence], llms) -> tuple[dict[int, str], dict]:
    bad = check_deterministic(answer, evidence)
    claims = [i for i, s in enumerate(answer.sentences) if s.type == "claim" and i not in bad]
    if claims:
        report = llms.verify(answer, evidence)
        for v in report.verdicts:
            if v.index in claims and not v.supported:
                bad[v.index] = v.reason or "not supported by the cited evidence"
    return bad, {"checked": len(answer.sentences), "failed": len(bad)}
