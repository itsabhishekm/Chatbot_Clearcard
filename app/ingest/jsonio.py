"""Read the extract-v2 card JSON files (one per card)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator


def iter_card_files(root: str | Path) -> Iterator[Path]:
    """Yield every <bank>/<bank>__<card>.json under root; skips folders starting with '_'."""
    root = Path(root)
    for p in sorted(root.rglob("*.json")):
        if any(part.startswith("_") for part in p.relative_to(root).parts):
            continue
        yield p


def card_key_from_path(path: Path) -> str:
    """'american_express_national_bank__blue_cash_everyday_card.json' -> the card key (file stem)."""
    return path.stem


def load_card(path: str | Path) -> dict:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    data["_card_key"] = card_key_from_path(Path(path))
    return data


def latest_version(card: dict) -> dict:
    """The version flagged is_latest, else the first (files list newest first)."""
    versions = card.get("versions") or []
    return next((v for v in versions if v.get("is_latest")), versions[0] if versions else {})
