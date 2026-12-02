"""LLM access in one place. `LLMs` is a small interface so the graph can be tested with fakes."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Protocol

from app.config import Settings
from app.schemas import (Evidence, GroundedAnswer, InjectionVerdict, SqlDraft, TopicVerdict, VerifierReport)
from app.agent import prompts as P


@dataclass
class ToolCall:
    name: str
    args: dict[str, Any] = field(default_factory=dict)


class LLMs(Protocol):
    def classify_topic(self, text: str) -> TopicVerdict: ...
    def classify_injection(self, text: str) -> InjectionVerdict: ...
    def plan(self, question: str, history: list[dict], card_name: str, have: list[str], round_no: int) -> list[ToolCall]: ...
    def generate(self, question: str, history: list[dict], evidence: list[Evidence], pii_notice: bool, feedback: str | None) -> GroundedAnswer: ...
    def verify(self, answer: GroundedAnswer, evidence: list[Evidence]) -> VerifierReport: ...
    def write_sql(self, question: str) -> str: ...


def evidence_block(evidence: list[Evidence]) -> str:
    from app.guardrails.injection import wrap_evidence
    return "\n".join(wrap_evidence(e.id, e.text) for e in evidence) or "(no evidence found)"


TOOL_SPECS = [
    {"type": "function", "function": {"name": "clause_search", "description": "Search this card's agreement text and extracted terms.",
        "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"]}}},
    {"type": "function", "function": {"name": "card_facts", "description": "Verified values with quote and page for named fields.",
        "parameters": {"type": "object", "properties": {"fields": {"type": "array", "items": {"type": "string"}}}, "required": ["fields"]}}},
    {"type": "function", "function": {"name": "fee_calculator", "description": "Late fee or interest arithmetic for this card.",
        "parameters": {"type": "object", "properties": {
            "kind": {"type": "string", "enum": ["late_fee", "interest"]}, "balance": {"type": "number"}, "months": {"type": "integer"},
            "repeat_late": {"type": "boolean"}, "minimum_payment_due": {"type": "number"}, "apr": {"type": "number"},
            "prime_rate": {"type": "number"}}, "required": ["kind"]}}},
    {"type": "function", "function": {"name": "glossary", "description": "Plain-language explanation of a credit-card term (APR, grace period, arbitration...).",
        "parameters": {"type": "object", "properties": {"term": {"type": "string"}}, "required": ["term"]}}},
    {"type": "function", "function": {"name": "compare_cards", "description": "Market comparison questions across cards (read-only SQL).",
        "parameters": {"type": "object", "properties": {"question": {"type": "string"}}, "required": ["question"]}}},
]


class OpenAILLMs:
    def __init__(self, s: Settings):
        from langchain_openai import ChatOpenAI
        mk = lambda model, **kw: ChatOpenAI(model=model, api_key=s.openai_api_key, **kw)   # noqa: E731
        self._agent = mk(s.agent_model, temperature=0).bind_tools(TOOL_SPECS)
        self._gen = mk(s.generation_model, temperature=0.1).with_structured_output(GroundedAnswer)
        self._judge = mk(s.judge_model, temperature=0)
        self._topic = self._judge.with_structured_output(TopicVerdict)
        self._inj = self._judge.with_structured_output(InjectionVerdict)
        self._ver = self._judge.with_structured_output(VerifierReport)
        self._sql = self._judge.with_structured_output(SqlDraft)

    def classify_topic(self, text):
        return self._topic.invoke([("system", P.TOPIC_SYSTEM), ("user", f"<message>{text}</message>")])

    def classify_injection(self, text):
        return self._inj.invoke([("system", P.INJECTION_SYSTEM), ("user", f"<message>{text}</message>")])

    def plan(self, question, history, card_name, have, round_no):
        msgs = [("system", P.AGENT_SYSTEM.format(card_name=card_name))]
        msgs += [(t["role"], t["content"]) for t in history]
        msgs.append(("user", f"{question}\n\n[Evidence already gathered: {', '.join(have) or 'none'}. Round {round_no + 1}. "
                             f"Call more tools only if something needed is missing.]"))
        res = self._agent.invoke(msgs)
        return [ToolCall(c["name"], c["args"]) for c in (res.tool_calls or [])]

    def generate(self, question, history, evidence, pii_notice, feedback):
        notice = ("\n8. The user's message contained personal data that was removed. Add one meta sentence asking them not to share "
                  "personal or account details.") if pii_notice else ""
        msgs = [("system", P.GENERATION_SYSTEM.format(pii_notice=notice))]
        msgs += [(t["role"], t["content"]) for t in history]
        body = f"{evidence_block(evidence)}\n\nQuestion: {question}"
        if feedback:
            body += f"\n\nYour previous answer had problems: {feedback}\nRewrite using only supported statements."
        msgs.append(("user", body))
        return self._gen.invoke(msgs)

    def verify(self, answer, evidence):
        numbered = "\n".join(f"{i}. [{', '.join(s.evidence_ids)}] {s.text}" for i, s in enumerate(answer.sentences))
        return self._ver.invoke([("system", P.VERIFIER_SYSTEM), ("user", f"{evidence_block(evidence)}\n\nSentences:\n{numbered}")])

    def write_sql(self, question):
        return self._sql.invoke([("system", P.SQL_SYSTEM), ("user", question)]).sql
