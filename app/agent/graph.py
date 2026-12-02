"""LangGraph chat agent.

 input_guard --refuse--> finalize
      |allow
    agent <--> tools      (up to max_tool_rounds; a default clause search runs if the model picked nothing)
      |
   generate -> verify --retry (<= max_verify_attempts)--> generate
      |ok / out of retries (unsupported sentences dropped)
   finalize (citations + output guardrail)
"""
from __future__ import annotations

from typing import Any, Callable, TypedDict

from langgraph.graph import END, StateGraph

from app.config import Settings
from app.guardrails import injection, pipeline
from app.guardrails.topic import REFUSALS
from app.llm import ToolCall
from app.schemas import CardInfo, Evidence, GroundedAnswer
from . import verifier


class ChatState(TypedDict, total=False):
    card_key: str
    question: str
    history: list[dict]
    card: CardInfo
    decision: Any
    evidence: list[Evidence]
    pending: list[ToolCall]
    rounds: int
    answer: GroundedAnswer
    attempts: int
    feedback: str | None
    bad: dict
    events: list[Any]
    final: dict


def _add_evidence(have: list[Evidence], new: list[Evidence]) -> list[Evidence]:
    seen = {(e.kind, e.text) for e in have}
    out = list(have)
    for e in new:
        if (e.kind, e.text) in seen:
            continue
        seen.add((e.kind, e.text))
        clean, removed = injection.sanitize_evidence(e.text)
        out.append(e.model_copy(update={"id": f"E{len(out) + 1}", "text": clean}))
    return out


def build_graph(settings: Settings, llms, get_card: Callable[[str], CardInfo | None],
                toolbox_factory: Callable[[CardInfo], Any]):

    def input_guard(st: ChatState):
        card = get_card(st["card_key"])
        if card is None:
            return {"final": {"status": "error", "text": "Unknown card.", "citations": [], "sentences": []}, "events": []}
        d = pipeline.check_input(st["question"], st.get("history", []), llms, settings.max_question_chars)
        return {"card": card, "decision": d, "events": list(d.events), "evidence": [], "rounds": 0, "attempts": 0}

    def route_after_guard(st: ChatState):
        if st.get("final"):
            return "finalize"
        return "agent" if st["decision"].allowed else "finalize"

    def agent(st: ChatState):
        d = st["decision"]
        calls = llms.plan(d.clean_question, d.clean_history, st["card"].card_name,
                          [f"{e.id}:{e.field_name or e.kind}" for e in st["evidence"]], st["rounds"])
        if not calls and not st["evidence"]:
            calls = [ToolCall("clause_search", {"query": d.clean_question})]        # always retrieve at least once
        return {"pending": calls[:3], "rounds": st["rounds"] + 1}

    def route_after_agent(st: ChatState):
        return "tools" if st["pending"] and st["rounds"] <= settings.max_tool_rounds else "generate"

    def tools(st: ChatState):
        box = toolbox_factory(st["card"])
        ev = st["evidence"]
        for c in st["pending"]:
            ev = _add_evidence(ev, box.run(c.name, c.args))
        return {"evidence": ev, "pending": []}

    def generate(st: ChatState):
        d = st["decision"]
        ans = llms.generate(d.clean_question, d.clean_history, st["evidence"], bool(d.pii_kinds), st.get("feedback"))
        return {"answer": ans, "attempts": st["attempts"] + 1}

    def verify(st: ChatState):
        bad, info = verifier.verify(st["answer"], st["evidence"], llms)
        ev = list(st["events"])
        if bad:
            ev.append(pipeline.GuardEvent("verifier", "block", "unsupported_sentence", info))
        fb = "; ".join(f"sentence {i + 1}: {r}" for i, r in bad.items()) or None
        return {"bad": bad, "feedback": fb, "events": ev}

    def route_after_verify(st: ChatState):
        return "generate" if st["bad"] and st["attempts"] <= settings.max_verify_attempts else "finalize"

    def finalize(st: ChatState):
        if st.get("final"):
            return {}
        d = st["decision"]
        events = list(st["events"])
        if not d.allowed:
            return {"final": {"status": "refused", "text": REFUSALS[d.refusal_key], "citations": [], "sentences": [],
                              "refusal_key": d.refusal_key}, "events": events}
        by_id = {e.id: e for e in st["evidence"]}
        kept = [(i, s) for i, s in enumerate(st["answer"].sentences) if i not in st.get("bad", {})]
        if not any(s.type in ("claim", "not_stated") for _, s in kept):
            return {"final": {"status": "unverified", "text": REFUSALS["unverified"], "citations": [], "sentences": []},
                    "events": events}
        markers: dict[str, int] = {}
        sents = []
        for _, s in kept:
            ids = [x for x in s.evidence_ids if x in by_id] if s.type == "claim" else []
            for x in ids:
                markers.setdefault(x, len(markers) + 1)
            sents.append({"text": s.text, "type": s.type, "markers": [markers[x] for x in ids]})
        text = " ".join(s["text"] + "".join(f" [{m}]" for m in s["markers"]) for s in sents)
        text, out_ev = pipeline.check_output(text, " ".join(e.text for e in st["evidence"]))
        events += out_ev
        cites = []
        for eid, m in markers.items():
            e = by_id[eid]
            cites.append({"marker": m, "evidence_id": eid, "kind": e.kind, "field_name": e.field_name, "card_name": e.card_name,
                          "quote": e.quote, "page": e.page, "source_pdf": e.source_pdf,
                          "detail": e.text if e.kind in ("table", "glossary", "calc", "sql") else None})
        status = "answered" if not st.get("bad") else "unverified"
        return {"final": {"status": status, "text": text, "citations": cites, "sentences": sents,
                          "dropped": len(st.get("bad", {}))}, "events": events}

    g = StateGraph(ChatState)
    for name, fn in [("input_guard", input_guard), ("agent", agent), ("tools", tools), ("generate", generate),
                     ("verify", verify), ("finalize", finalize)]:
        g.add_node(name, fn)
    g.set_entry_point("input_guard")
    g.add_conditional_edges("input_guard", route_after_guard, {"agent": "agent", "finalize": "finalize"})
    g.add_conditional_edges("agent", route_after_agent, {"tools": "tools", "generate": "generate"})
    g.add_edge("tools", "agent")
    g.add_edge("generate", "verify")
    g.add_conditional_edges("verify", route_after_verify, {"generate": "generate", "finalize": "finalize"})
    g.add_edge("finalize", END)
    return g.compile()
