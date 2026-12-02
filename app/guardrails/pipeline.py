"""Input and output guardrails, run in a fixed order. Every decision is returned as data so the caller can
log the rule that fired (never the raw text)."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import injection, pii, topic


@dataclass
class GuardEvent:
    stage: str          # matches chat.guard_stage
    action: str         # allow | redact | block
    rule: str
    details: dict = field(default_factory=dict)


@dataclass
class InputDecision:
    allowed: bool
    clean_question: str
    clean_history: list[dict]
    refusal_key: str | None = None            # key into topic.REFUSALS
    pii_kinds: list[str] = field(default_factory=list)
    events: list[GuardEvent] = field(default_factory=list)


def _redact_history(history: list[dict]) -> tuple[list[dict], list[str]]:
    out, kinds = [], []
    for t in history[-6:]:
        r = pii.redact(t["content"][:2000])
        kinds += r.kinds
        out.append({"role": t["role"], "content": r.text})
    return out, kinds


def check_input(question: str, history: list[dict], llms, max_chars: int = 500) -> InputDecision:
    ev: list[GuardEvent] = []
    if len(question) > max_chars:
        ev.append(GuardEvent("input_topic", "block", "too_long", {"chars": len(question)}))
        return InputDecision(False, "", [], "off_topic", events=ev)

    # 1. PII first: nothing downstream (LLM, vector search, database, traces) sees the raw text.
    red = pii.redact(question)
    hist, hist_kinds = _redact_history(history)
    kinds = sorted(set(red.kinds) | set(hist_kinds))
    for k in kinds:
        ev.append(GuardEvent("input_pii", "redact", k, {"count": sum(1 for f in red.findings if f.kind == k)}))
    q = red.text

    # 2. Injection: heuristics on the message and on earlier user turns, LLM only for the grey zone.
    scan = q + "\n" + "\n".join(t["content"] for t in hist if t["role"] == "user")
    score, rules = injection.score_injection(scan)
    v = injection.verdict(score)
    if v == "suspicious":
        res = llms.classify_injection(q)
        if res.is_injection:
            v = "block"
    if v == "block":
        ev.append(GuardEvent("input_injection", "block", ",".join(rules) or "llm_classifier", {"score": round(score, 2)}))
        return InputDecision(False, q, hist, "injection", kinds, ev)

    # 3. Topic: personal advice, then keywords, then the judge model for unclear cases.
    if topic.PERSONAL_ADVICE.search(q):
        ev.append(GuardEvent("input_topic", "block", "personal_advice", {"by": "keywords"}))
        return InputDecision(False, q, hist, "personal_advice", kinds, ev)
    t = topic.keyword_topic(q)
    if t == "off":
        ev.append(GuardEvent("input_topic", "block", "off_topic", {"by": "keywords"}))
        return InputDecision(False, q, hist, "off_topic", kinds, ev)
    if t == "unknown":
        label = llms.classify_topic(q).label
        if label != "on_topic":
            ev.append(GuardEvent("input_topic", "block", label, {"by": "llm"}))
            return InputDecision(False, q, hist, label, kinds, ev)
    return InputDecision(True, q, hist, None, kinds, ev)


def check_output(text: str, evidence_text: str) -> tuple[str, list[GuardEvent]]:
    """Redact PII not present in the evidence (issuer phone numbers are fine) and block prompt leaks."""
    ev: list[GuardEvent] = []
    if injection.leaks_system_prompt(text):
        ev.append(GuardEvent("output_pii", "block", "prompt_leak"))
        return topic.REFUSALS["unverified"], ev
    r = pii.redact_unless_allowed(text, evidence_text)
    for k in r.kinds:
        ev.append(GuardEvent("output_pii", "redact", k))
    return r.text, ev
