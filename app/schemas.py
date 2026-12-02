"""Pydantic data models shared by ingestion, retrieval, the agent and the API."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

FieldStatus = Literal["found", "stated_none", "not_applicable", "not_present", "unreadable", "ambiguous"]


# --------------------------------------------------------------------------- facts (one extracted field)
class FactRow(BaseModel):
    """One extracted value with its evidence. Mirrors cc.field_values and the extract-v2 JSON."""
    field_name: str
    status: FieldStatus
    raw_value: str | None = None
    normalized_value: Any = None
    quote: str = ""
    page: int | None = None
    source_pdf: str | None = None
    confidence: str | None = None
    display: str | None = None
    note: str = ""


class CardInfo(BaseModel):
    card_key: str                      # "<bank_slug>__<card_slug>"; the only card identifier the chat accepts
    card_name: str
    bank_name: str                     # slug, e.g. american_express_national_bank
    issuer: str                        # folder / display name
    terms_as_of: str | None = None
    version_id: int | None = None


# --------------------------------------------------------------------------- vector chunks
ChunkType = Literal["field", "regulation", "summary", "page"]


class Chunk(BaseModel):
    """One Qdrant point. `text` is what gets embedded and what the LLM may later read."""
    id: str                            # deterministic uuid5, so re-indexing overwrites instead of duplicating
    text: str
    payload: dict[str, Any]


# --------------------------------------------------------------------------- evidence handed to the LLM
class Evidence(BaseModel):
    id: str                            # E1, E2, ... assigned per request
    kind: Literal["field", "regulation", "summary", "page", "calc", "sql", "glossary", "table"]
    text: str
    card_key: str | None = None
    card_name: str | None = None
    field_name: str | None = None
    quote: str | None = None
    page: int | None = None
    source_pdf: str | None = None
    score: float | None = None


# --------------------------------------------------------------------------- structured LLM outputs
class GroundedSentence(BaseModel):
    text: str = Field(description="One plain-language sentence for the cardholder.")
    type: Literal["claim", "not_stated", "meta"] = Field(
        default="claim",
        description="claim = states something about the agreement (needs evidence_ids); "
                    "not_stated = says the agreement does not say; meta = greeting, clarifying question or limits.")
    evidence_ids: list[str] = Field(default_factory=list, description="Evidence ids (E1, E2...) that support this sentence.")


class GroundedAnswer(BaseModel):
    sentences: list[GroundedSentence]


class SentenceVerdict(BaseModel):
    index: int
    supported: bool
    reason: str = ""


class VerifierReport(BaseModel):
    verdicts: list[SentenceVerdict]


class TopicVerdict(BaseModel):
    label: Literal["on_topic", "off_topic", "personal_advice", "harmful"]
    reason: str = ""


class InjectionVerdict(BaseModel):
    is_injection: bool
    reason: str = ""


class SqlDraft(BaseModel):
    sql: str


# --------------------------------------------------------------------------- API
class ChatTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str = Field(max_length=2000)


class ChatRequest(BaseModel):
    card_key: str | None = Field(default=None, max_length=200)   # None = general mode (all cards)
    question: str = Field(min_length=1, max_length=2000)   # hard cap; the guardrail applies the stricter setting
    session_id: str | None = None
    history: list[ChatTurn] = Field(default_factory=list, max_length=6)


class FeedbackRequest(BaseModel):
    message_id: str
    rating: Literal[-1, 1]
    comment: str | None = Field(default=None, max_length=500)


# General mode: no card selected. The graph treats it as a pseudo-card whose retrieval spans every card.
ALL_CARDS_KEY = "*"
ALL_CARDS = CardInfo(card_key=ALL_CARDS_KEY, card_name="all cards in the dataset (no specific card selected)",
                     bank_name="*", issuer="*")
