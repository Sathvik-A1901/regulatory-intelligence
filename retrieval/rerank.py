"""Second-stage reranking with a cross-encoder.

A first-stage retriever (BM25, dense or hybrid) returns `depth` candidates under the
RetrievalFilter. An optional CandidateExpander adds the chunks those candidates point at
(the clause a comment interprets, a cited definition, sibling sub-paragraphs). A
cross-encoder then reads each (query, passage) pair together and scores it, which is
slower than a bi-encoder but far better at telling the clause that answers the question
from one that merely shares its vocabulary.

The reranker only reorders candidates that were admitted. It re-checks each one against
the filter anyway (defence in depth): if a component ever returned an inadmissible
chunk, it is dropped here rather than shown.
"""

from __future__ import annotations

from typing import Protocol

from retrieval.bm25 import Hit
from retrieval.device import cpu_threads, fastembed_session_providers, load_on_device
from retrieval.entitlements import RetrievalFilter
from retrieval.indexing import index_text

DEFAULT_RERANK_MODEL = "Xenova/ms-marco-MiniLM-L-6-v2"


class CrossEncoder(Protocol):
    name: str

    def score(self, query: str, passages: list[str]) -> list[float]: ...


class FastEmbedCrossEncoder:
    def __init__(self, model: str = DEFAULT_RERANK_MODEL, batch_size: int = 32, device: str | None = None):
        """`device`: "auto" (GPU if usable, else CPU), "cpu" or "cuda"; see retrieval.device."""
        from fastembed.rerank.cross_encoder import TextCrossEncoder  # optional dependency

        self.name = model
        self.batch_size = batch_size
        self._model, self.device = load_on_device(
            lambda providers: TextCrossEncoder(model_name=model, providers=providers, threads=cpu_threads()),
            fastembed_session_providers, device)

    def score(self, query: str, passages: list[str]) -> list[float]:
        return [float(s) for s in self._model.rerank(query, passages, batch_size=self.batch_size)]


class RerankRetriever:
    def __init__(self, base, encoder: CrossEncoder, depth: int = 30, expander=None,
                 aliases: dict[str, list[str]] | None = None):
        self.base = base
        self.encoder = encoder
        self.depth = depth
        self.expander = expander
        self.aliases = aliases
        stage = "+expand" if expander else ""
        self.name = f"{base.name}{stage}+rerank[{encoder.name.split('/')[-1]}]"

    def search(self, query: str, flt: RetrievalFilter, k: int = 10) -> list[Hit]:
        if not isinstance(flt, RetrievalFilter):
            raise TypeError("search() requires a RetrievalFilter from retrieval.entitlements")
        candidates = self.base.search(query, flt, k=max(k, self.depth))
        if self.expander:
            candidates = candidates + self.expander.expand(candidates, flt)
        candidates = [h for h in candidates if flt.admits(h.chunk)]
        if not candidates:
            return []
        scores = self.encoder.score(query, [index_text(h.chunk, self.aliases) for h in candidates])
        order = sorted(range(len(candidates)), key=lambda i: (-scores[i], i))  # stable on ties
        return [Hit(candidates[i].chunk, scores[i]) for i in order[:k]]
