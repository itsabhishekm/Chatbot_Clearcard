"""Embedding back ends. OpenAI in production; a deterministic hashing embedder for tests and offline dev."""
from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol


class Embedder(Protocol):
    dim: int
    model: str

    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...
    def embed_query(self, text: str) -> list[float]: ...


class OpenAIEmbedder:
    def __init__(self, model: str = "text-embedding-3-small", dim: int = 1536, api_key: str | None = None):
        from langchain_openai import OpenAIEmbeddings
        self.model, self.dim = model, dim
        kwargs = {"model": model, "api_key": api_key}
        if model.startswith("text-embedding-3") and dim:
            kwargs["dimensions"] = dim
        self._emb = OpenAIEmbeddings(**{k: v for k, v in kwargs.items() if v is not None})

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return self._emb.embed_documents(texts)

    def embed_query(self, text: str) -> list[float]:
        return self._emb.embed_query(text)


class HashEmbedder:
    """Bag-of-words hashing embedder. Not semantic, but deterministic, so index and search paths are testable
    without network access. Shared words give a higher cosine score."""
    model = "hash-embedder"

    def __init__(self, dim: int = 512):
        self.dim = dim

    def _vec(self, text: str) -> list[float]:
        v = [0.0] * self.dim
        for tok in re.findall(r"[a-z0-9%$.]+", text.lower()):
            h = int.from_bytes(hashlib.blake2b(tok.encode(), digest_size=4).digest(), "big")
            v[h % self.dim] += 1.0
        n = math.sqrt(sum(x * x for x in v)) or 1.0
        return [x / n for x in v]

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._vec(t) for t in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._vec(text)
