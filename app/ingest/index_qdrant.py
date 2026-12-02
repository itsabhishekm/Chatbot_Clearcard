"""Index card JSON files into Qdrant.

    python -m app.ingest.index_qdrant data/json --recreate
    python -m app.ingest.index_qdrant data/json --pdf-root "C:/Users/ADMIN/Downloads/2026_Q1"   # adds page chunks
"""
from __future__ import annotations

import argparse
import logging

from app.config import get_settings
from app.retrieval.embeddings import HashEmbedder, OpenAIEmbedder
from app.retrieval.qdrant_store import delete_card, ensure_collection, make_client, upsert_chunks
from .chunks import build_chunks, text_hash
from .jsonio import iter_card_files, load_card
from .pages import build_page_chunks

log = logging.getLogger("index")


REGISTER_SQL = """
INSERT INTO chat.vector_chunks (chunk_id, card_id, version_id, kind, field_name, source_sha256, page_no, text_sha256, embedding_model)
SELECT %s, c.card_id, v.version_id, %s::chat.chunk_kind, %s, d.sha256, %s, %s, %s
FROM cc.cards c JOIN cc.issuers i USING (issuer_id) JOIN cc.card_versions v ON v.card_id = c.card_id AND v.is_latest
LEFT JOIN cc.documents d ON d.sha256 = %s
WHERE i.bank_slug || '__' || c.card_slug = %s
ON CONFLICT (chunk_id) DO UPDATE SET text_sha256 = EXCLUDED.text_sha256, embedding_model = EXCLUDED.embedding_model, embedded_at = now()
"""


def register_in_postgres(conn, chunks, embedding_model: str) -> int:
    """Record every Qdrant point in chat.vector_chunks (needs the cards loaded by load_postgres first)."""
    n = 0
    with conn.cursor() as cur:
        cur.execute("DELETE FROM chat.vector_chunks WHERE card_id IN (SELECT c.card_id FROM cc.cards c JOIN cc.issuers i USING (issuer_id) "
                    "WHERE i.bank_slug || '__' || c.card_slug = ANY(%s))", ({c.payload['card_key'] for c in chunks} and list({c.payload['card_key'] for c in chunks}),))
        for c in chunks:
            p = c.payload
            cur.execute(REGISTER_SQL, (c.id, p["chunk_type"], p.get("field_name"), p.get("page"), text_hash(c.text), embedding_model,
                                       p.get("source_sha256"), p["card_key"]))
            n += cur.rowcount
    conn.commit()
    return n


def index_directory(root, client, collection, embedder, pdf_root=None, recreate=False, pg_conn=None) -> dict:
    ensure_collection(client, collection, embedder.dim, recreate=recreate)
    summary = {}
    for path in iter_card_files(root):
        card = load_card(path)
        chunks = build_chunks(card)
        if pdf_root:
            chunks += build_page_chunks(card, pdf_root)
        if not recreate:
            delete_card(client, collection, card["_card_key"])      # remove stale points of this card
        summary[card["_card_key"]] = upsert_chunks(client, collection, embedder, chunks)
        if pg_conn is not None:
            register_in_postgres(pg_conn, chunks, embedder.model)
        log.info("indexed %-90s %3d chunks", card["_card_key"], summary[card["_card_key"]])
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("json_dir")
    ap.add_argument("--pdf-root", help="folder with the source PDFs; adds full-text page chunks")
    ap.add_argument("--recreate", action="store_true", help="drop and rebuild the collection")
    ap.add_argument("--register", action="store_true", help="also record points in chat.vector_chunks (needs DATABASE_URL)")
    ap.add_argument("--fake-embeddings", action="store_true", help="offline hashing embedder (not semantic)")
    args = ap.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    s = get_settings()
    embedder = HashEmbedder() if args.fake_embeddings else OpenAIEmbedder(s.embedding_model, s.embedding_dim, s.openai_api_key)
    client = make_client(s.qdrant_url, s.qdrant_api_key)
    conn = None
    if args.register:
        import psycopg
        conn = psycopg.connect(s.database_url)
    out = index_directory(args.json_dir, client, s.qdrant_collection, embedder, args.pdf_root, args.recreate, conn)
    print(f"{len(out)} cards, {sum(out.values())} chunks indexed into '{s.qdrant_collection}'")


if __name__ == "__main__":
    main()
