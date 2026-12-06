"""Dense retriever: cosine similarity over sentence embeddings, filtered before ranking.

Same contract as BM25Retriever: `search(query, RetrievalFilter, k)`. The filter decides
which chunks may compete; only those rows of the embedding matrix are scored, so an
inadmissible chunk can never take a rank.

Storage is an in-process numpy matrix with exact (brute-force) search. At ~13k chunks
x 384 dimensions that is a 20 MB matrix and a sub-millisecond matrix-vector product,
so an approximate index would only add error. The roadmap's pgvector store replaces
this class behind the same interface once there is a database to run it in.

Embeddings are cached on disk per model and per indexed text (sha256), so a change to
a few chunks' index text re-embeds only those chunks.
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Protocol

import numpy as np

from ingest.metadata import Chunk
from retrieval.bm25 import Hit
from retrieval.device import cpu_threads, fastembed_session_providers, load_on_device
from retrieval.entitlements import RetrievalFilter
from retrieval.indexing import index_text

DEFAULT_EMBED_MODEL = "BAAI/bge-small-en-v1.5"


class Embedder(Protocol):
    name: str

    def embed_documents(self, texts: list[str]) -> np.ndarray: ...

    def embed_query(self, text: str) -> np.ndarray: ...


class FastEmbedEmbedder:
    """Local ONNX embeddings through fastembed: no API key; GPU when available, CPU otherwise."""

    def __init__(self, model: str = DEFAULT_EMBED_MODEL, batch_size: int = 64, device: str | None = None):
        """`device`: "auto" (GPU if usable, else CPU), "cpu" or "cuda"; see retrieval.device."""
        from fastembed import TextEmbedding  # optional dependency: pip install -e ".[retrieval]"

        self.name = model
        self.batch_size = batch_size
        self._model, self.device = load_on_device(
            lambda providers: TextEmbedding(model_name=model, providers=providers, threads=cpu_threads()),
            fastembed_session_providers, device)

    def embed_documents(self, texts: list[str]) -> np.ndarray:
        return np.asarray(list(self._model.passage_embed(texts, batch_size=self.batch_size)), dtype=np.float32)

    def embed_query(self, text: str) -> np.ndarray:
        # BGE models expect an instruction prefix on queries; query_embed adds it.
        return np.asarray(next(iter(self._model.query_embed(text))), dtype=np.float32)


def _normalize(m: np.ndarray) -> np.ndarray:
    norms = np.linalg.norm(m, axis=-1, keepdims=True)
    return m / np.where(norms == 0, 1.0, norms)


def _text_key(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:32]


class EmbeddingCache:
    """One .npz per model: `keys` (sha256 of the indexed text) and `vecs` (normalized rows)."""

    def __init__(self, cache_dir: Path, model: str):
        self.path = cache_dir / f"emb_{re.sub(r'[^A-Za-z0-9._-]+', '_', model)}.npz"
        self.vecs: dict[str, np.ndarray] = {}
        if self.path.exists():
            data = np.load(self.path)
            self.vecs = dict(zip(data["keys"].tolist(), data["vecs"], strict=True))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        keys = sorted(self.vecs)
        np.savez(self.path, keys=np.array(keys), vecs=np.stack([self.vecs[k] for k in keys]))


class DenseRetriever:
    def __init__(self, chunks: list[Chunk], embedder: Embedder, cache_dir: Path | None = None,
                 aliases: dict[str, list[str]] | None = None):
        self.chunks = chunks
        self.embedder = embedder
        self.name = f"dense[{embedder.name.split('/')[-1]}]"
        self.embedded_now = 0  # rows embedded by this build (0 = all served from the cache)
        self.matrix = self._embed_all([index_text(c, aliases) for c in chunks], cache_dir)

    def _embed_all(self, texts: list[str], cache_dir: Path | None) -> np.ndarray:
        if not texts:
            return np.zeros((0, 1), np.float32)
        keys = [_text_key(t) for t in texts]
        cache = EmbeddingCache(cache_dir, self.embedder.name) if cache_dir else None
        known = cache.vecs if cache else {}
        missing = sorted({k: t for k, t in zip(keys, texts, strict=True) if k not in known}.items())
        if missing:
            fresh = _normalize(self.embedder.embed_documents([t for _, t in missing]))
            known.update(zip([k for k, _ in missing], fresh, strict=True))
            self.embedded_now = len(missing)
            if cache:
                cache.save()
        return np.stack([known[k] for k in keys]).astype(np.float32)

    def search(self, query: str, flt: RetrievalFilter, k: int = 10) -> list[Hit]:
        if not isinstance(flt, RetrievalFilter):
            raise TypeError("search() requires a RetrievalFilter from retrieval.entitlements")
        admitted = np.fromiter((i for i, c in enumerate(self.chunks) if flt.admits(c)), dtype=np.int64)
        if admitted.size == 0:
            return []
        q = _normalize(self.embedder.embed_query(query))
        scores = self.matrix[admitted] @ q
        top = np.argsort(-scores, kind="stable")[:k]
        return [Hit(self.chunks[admitted[j]], float(scores[j])) for j in top]
