"""FastAPI service. POST /chat streams Server-Sent Events:
   status {node}, token {text}, citations [...], refusal {key}, done {message_id, session_id, trace_id, status}, error {message}"""
from __future__ import annotations

import json
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from fastapi.staticfiles import StaticFiles
from pathlib import Path
from starlette.concurrency import iterate_in_threadpool

from app.agent.graph import build_graph
from app.agent.tools import ToolBox
from app.config import Settings, get_settings
from app.ingest.chunks import FIELD_LABELS
from app.schemas import ALL_CARDS, ALL_CARDS_KEY, ChatRequest, FeedbackRequest
from .store import ChatStore, MemoryStore, PgStore


@dataclass
class Deps:
    settings: Settings
    facts: Any
    qdrant: Any
    embedder: Any
    llms: Any
    store: ChatStore
    sql_executor: Any = None


def default_deps(s: Settings) -> Deps:
    from app.llm import OpenAILLMs
    from app.retrieval.compare import PgReadOnlyExecutor, SqliteExecutor
    from app.retrieval.embeddings import OpenAIEmbedder
    from app.retrieval.facts import JsonFactsRepo, PgFactsRepo
    from app.retrieval.qdrant_store import make_client
    facts = PgFactsRepo(s.database_url) if s.database_url else JsonFactsRepo(s.json_dir)
    if s.database_ro_url:
        ex = PgReadOnlyExecutor(s.database_ro_url)
    else:
        ex = SqliteExecutor(JsonFactsRepo(s.json_dir).flat_rows())
    return Deps(s, facts, make_client(s.qdrant_url, s.qdrant_api_key), OpenAIEmbedder(s.embedding_model, s.embedding_dim, s.openai_api_key),
                OpenAILLMs(s), PgStore(s.database_url) if s.database_url else MemoryStore(), ex)


class RateLimiter:
    def __init__(self, per_min: int):
        self.per_min, self.hits = per_min, defaultdict(deque)

    def ok(self, key: str) -> bool:
        now, q = time.monotonic(), self.hits[key]
        while q and now - q[0] > 60:
            q.popleft()
        if len(q) >= self.per_min:
            return False
        q.append(now)
        return True


def sse(event: str, data: Any) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def create_app(deps: Deps | None = None) -> FastAPI:
    d = deps or default_deps(get_settings())
    s = d.settings
    cards = {c.card_key: c for c in d.facts.list_cards()}
    get_card = lambda k: ALL_CARDS if k == ALL_CARDS_KEY else cards.get(k)   # noqa: E731
    graph = build_graph(s, d.llms, get_card, lambda card: ToolBox(card, s, d.qdrant, d.embedder, d.facts, d.llms, d.sql_executor))
    limiter = RateLimiter(s.rate_limit_per_min)
    app = FastAPI(title="Card assistant")
    app.add_middleware(CORSMiddleware, allow_origins=[o.strip() for o in s.cors_origins.split(",")],
                       allow_methods=["GET", "POST"], allow_headers=["content-type"])

    @app.get("/health")
    def health():
        return {"ok": True, "cards": len(cards)}

    @app.get("/cards")
    def list_cards():
        return [c.model_dump() for c in cards.values()]

    SUMMARY_FIELDS = ["purchase_apr", "annual_fee", "late_fee", "balance_transfer_fee", "cash_advance_fee", "foreign_transaction_fee",
                      "arbitration_clause", "class_action_waiver", "arbitration_opt_out", "governing_law_state"]

    @app.get("/overview")
    def overview():
        """One compact row per card for the general-mode panel."""
        def money(v):
            return None if v is None else f"${v:g}"
        rows = []
        for c in cards.values():
            f = {x.field_name: x for x in d.facts.get_facts(c.card_key, ["purchase_apr", "annual_fee", "late_fee"])}
            nv = lambda n: (f[n].normalized_value if n in f and f[n].status in ("found", "stated_none") and isinstance(f[n].normalized_value, dict) else {})  # noqa: E731
            a = nv("purchase_apr")
            if a.get("min") is not None:
                apr = f"{a['min']:g}-{a['max']:g}%"
            elif a.get("margin_min") is not None:
                apr = f"Prime + {a['margin_min']:g}-{a['margin_max']:g}%" if a.get("margin_max") != a["margin_min"] else f"Prime + {a['margin_min']:g}%"
            elif a.get("max") is not None:
                apr = f"{a['max']:g}%"
            else:
                apr = None
            rows.append({"card_key": c.card_key, "card_name": c.card_name, "issuer": c.issuer, "apr": apr,
                         "annual_fee": money(nv("annual_fee").get("max_usd")), "late_fee": money(nv("late_fee").get("max_usd"))})
        return rows

    @app.get("/cards/{card_key}/summary")
    def card_summary(card_key: str):
        """Key terms for the side panel, each with its quote and page so the UI can show the source."""
        card = cards.get(card_key)
        if card is None:
            raise HTTPException(404, "unknown card")
        terms = []
        for f in d.facts.get_facts(card_key, SUMMARY_FIELDS):
            terms.append({"field": f.field_name, "label": FIELD_LABELS.get(f.field_name, f.field_name), "status": f.status,
                          "display": f.display if f.status in ("found", "stated_none") else None,
                          "page": f.page, "quote": f.quote or None, "source_pdf": f.source_pdf})
        return {**card.model_dump(), "terms": terms}

    @app.post("/chat")
    async def chat(req: ChatRequest, request: Request):
        card_key = req.card_key or ALL_CARDS_KEY                 # no card selected = general mode
        if card_key != ALL_CARDS_KEY and card_key not in cards:
            raise HTTPException(404, "unknown card")
        client = request.client.host if request.client else "unknown"
        if not limiter.ok(client):
            raise HTTPException(429, "too many requests; please wait a moment")
        trace_id = str(uuid.uuid4())
        state = {"card_key": card_key, "question": req.question, "history": [t.model_dump() for t in req.history]}
        cfg = {"run_id": trace_id, "tags": ["card-assistant"], "metadata": {"card_key": card_key}}   # run_id = LangSmith trace id

        def events():
            t0, final, ev = time.monotonic(), None, []
            try:
                for upd in graph.stream(state, cfg, stream_mode="updates"):
                    for node, out in upd.items():
                        yield ("status", {"node": node})
                        if out and "final" in out:
                            final, ev = out["final"], out.get("events", ev)
            except Exception:                                                     # never leak internals to the client
                yield ("error", {"message": "Something went wrong. Please try again."})
                return
            final = final or {"status": "error", "text": "Something went wrong.", "citations": []}
            yield ("final", (final, ev, int((time.monotonic() - t0) * 1000)))

        async def stream():
            async for kind, data in iterate_in_threadpool(events()):
                if kind != "final":
                    yield sse(kind, data)
                    continue
                final, ev, ms = data
                # store the redacted question only (the graph already redacted it for every downstream use)
                from app.guardrails import pii
                sid, mid = d.store.save_exchange(req.session_id, card_key, pii.redact(req.question).text, final, ev, trace_id, ms,
                                                 {"agent": s.agent_model, "generation": s.generation_model, "judge": s.judge_model})
                if final["status"] == "refused":
                    yield sse("refusal", {"key": final.get("refusal_key")})
                words = final["text"].split(" ")
                for i in range(0, len(words), 3):
                    yield sse("token", {"text": " ".join(words[i:i + 3]) + (" " if i + 3 < len(words) else "")})
                if final.get("citations"):
                    yield sse("citations", final["citations"])
                yield sse("done", {"message_id": mid, "session_id": sid, "trace_id": trace_id, "status": final["status"]})

        return StreamingResponse(stream(), media_type="text/event-stream", headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @app.post("/feedback")
    def feedback(fb: FeedbackRequest):
        if not d.store.add_feedback(fb.message_id, fb.rating, fb.comment):
            raise HTTPException(404, "unknown message")
        try:                                                                      # also attach to the LangSmith trace when configured
            from langsmith import Client
            if s.openai_api_key and __import__("os").environ.get("LANGSMITH_API_KEY"):
                msg = getattr(d.store, "messages", {}).get(fb.message_id)
                if msg:
                    Client().create_feedback(run_id=msg["trace_id"], key="user_rating", score=fb.rating, comment=fb.comment)
        except Exception:
            pass
        return {"ok": True}

    web = Path(__file__).resolve().parents[2] / "web"
    if web.is_dir():                                     # the chat page is served by the API itself: one address, no CORS
        app.mount("/", StaticFiles(directory=web, html=True), name="web")
    return app


def get_app() -> FastAPI:          # uvicorn app.api.main:get_app --factory
    return create_app()
