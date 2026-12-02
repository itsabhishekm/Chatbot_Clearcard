"""Optional page chunks: the full agreement text, so the assistant can answer from clauses
that the 31 extracted fields do not capture (for example exactly how the opt-out notice must be sent).

Reads the source PDFs (PyMuPDF). Pass --pdf-root to index_qdrant to enable it."""
from __future__ import annotations

import re
from pathlib import Path

from app.schemas import Chunk
from .chunks import _base_payload, chunk_id
from .jsonio import latest_version

WINDOW = 1100      # characters per chunk
OVERLAP = 150


def split_text(text: str, window: int = WINDOW, overlap: int = OVERLAP) -> list[str]:
    """Paragraph-aware windows with a small overlap."""
    text = re.sub(r"[ \t]+", " ", text).strip()
    paras = [p.strip() for p in re.split(r"\n\s*\n|\n(?=[A-Z0-9•])", text) if p.strip()]
    out, cur = [], ""
    for p in paras:
        if cur and len(cur) + len(p) + 1 > window:
            out.append(cur)
            cur = cur[-overlap:] + " " + p if overlap else p
        else:
            cur = f"{cur} {p}".strip()
        while len(cur) > window * 1.5:                     # one huge paragraph
            out.append(cur[:window])
            cur = cur[window - overlap:]
    if cur.strip():
        out.append(cur)
    return out


def page_texts(pdf_path: Path) -> list[str]:
    import fitz  # PyMuPDF, imported lazily so tests that skip PDFs do not need it
    with fitz.open(pdf_path) as doc:
        return [page.get_text("text") for page in doc]


def build_page_chunks(card: dict, pdf_root: str | Path) -> list[Chunk]:
    ver = latest_version(card)
    out: list[Chunk] = []
    for src in ver.get("source_pdfs", []):
        path = Path(pdf_root) / card["bank_folder"] / src["file_name"]
        if not path.exists():
            continue
        for page_no, text in enumerate(page_texts(path), 1):
            for i, piece in enumerate(split_text(text)):
                body = f"Card: {card['card_name']} ({card['bank_folder']}). Agreement text, page {page_no}:\n{piece}"
                p = _base_payload(card, ver, "page")
                p.update({"field_name": None, "page": page_no, "source_pdf": src["file_name"],
                          "source_sha256": src["sha256"], "quote": piece[:400], "text": body})
                out.append(Chunk(id=chunk_id(card["_card_key"], ver.get("version_date"), "page",
                                             f"{src['sha256'][:12]}|{page_no}|{i}"), text=body, payload=p))
    return out
