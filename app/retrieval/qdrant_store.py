"""Qdrant collection setup, upsert and card-scoped search.

Collection `card_chunks`: one dense vector per chunk (cosine) plus a payload with the evidence
(card_key, field_name, page, source_pdf, quote, ...). Every search is filtered by card_key, so the
assistant can never retrieve another card's text, whatever the user types."""
from __future__ import annotations

from typing import Iterable

from qdrant_client import QdrantClient, models

from app.schemas import Chunk, Evidence
from .embeddings import Embedder

KEYWORD_INDEXES = ["card_key", "chunk_type", "field_name", "bank_name", "reg_code", "status"]


def make_client(url: str | None, api_key: str | None = None) -> QdrantClient:
    """url=':memory:' gives an in-process client (tests, notebooks)."""
    if url in (None, ":memory:"):
        return QdrantClient(":memory:")
    return QdrantClient(url=url, api_key=api_key)


def ensure_collection(client: QdrantClient, name: str, dim: int, recreate: bool = False) -> None:
    exists = client.collection_exists(name)
    if exists and recreate:
        client.delete_collection(name)
        exists = False
    if not exists:
        client.create_collection(name, vectors_config=models.VectorParams(size=dim, distance=models.Distance.COSINE))
    for field in KEYWORD_INDEXES:
        client.create_payload_index(name, field_name=field, field_schema=models.PayloadSchemaType.KEYWORD)
    client.create_payload_index(name, field_name="is_latest", field_schema=models.PayloadSchemaType.BOOL)


def upsert_chunks(client: QdrantClient, name: str, embedder: Embedder, chunks: Iterable[Chunk], batch: int = 64) -> int:
    chunks = list(chunks)
    for i in range(0, len(chunks), batch):
        part = chunks[i:i + batch]
        vectors = embedder.embed_documents([c.text for c in part])
        client.upsert(name, points=[models.PointStruct(id=c.id, vector=v, payload=c.payload) for c, v in zip(part, vectors)])
    return len(chunks)


def delete_card(client: QdrantClient, name: str, card_key: str) -> None:
    client.delete(name, points_selector=models.FilterSelector(filter=models.Filter(
        must=[models.FieldCondition(key="card_key", match=models.MatchValue(value=card_key))])))


def search_card(client: QdrantClient, name: str, embedder: Embedder, query: str, card_key: str | None, k: int = 6,
                chunk_types: list[str] | None = None, min_score: float | None = None) -> list[tuple[float, dict]]:
    """Top-k chunks for one card (latest version only). Returns (score, payload) pairs."""
    must = [models.FieldCondition(key="is_latest", match=models.MatchValue(value=True))]
    if card_key:                                      # None = search across all cards (general mode)
        must.append(models.FieldCondition(key="card_key", match=models.MatchValue(value=card_key)))
    if chunk_types:
        must.append(models.FieldCondition(key="chunk_type", match=models.MatchAny(any=chunk_types)))
    res = client.query_points(name, query=embedder.embed_query(query), query_filter=models.Filter(must=must),
                              limit=k, with_payload=True)
    return [(p.score, p.payload) for p in res.points if min_score is None or p.score >= min_score]


def payload_to_evidence(eid: str, score: float, payload: dict) -> Evidence:
    kind = payload.get("chunk_type", "page")
    return Evidence(id=eid, kind=kind, text=payload["text"], card_key=payload.get("card_key"),
                    card_name=payload.get("card_name"), field_name=payload.get("field_name"),
                    quote=payload.get("quote"), page=payload.get("page"), source_pdf=payload.get("source_pdf"), score=score)
