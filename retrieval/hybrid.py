"""Hybrid retrieval: reciprocal rank fusion (RRF) of several filtered retrievers.

Every component retriever is called with the *same* RetrievalFilter, so each one has
already dropped what the asker may not see or what was not in force on the date. Fusion
only reorders admitted chunks; it cannot reintroduce anything.

RRF scores a chunk by sum(1 / (k_rrf + rank)) over the lists it appears in. It needs no
score calibration between BM25 (unbounded) and cosine similarity ([-1, 1]), which is why
it is the default way to combine lexical and dense rankings.
"""

from __future__ import annotations

from collections import defaultdict

from retrieval.bm25 import Hit
from retrieval.entitlements import RetrievalFilter


def rrf(rankings: list[list[Hit]], k_rrf: int = 60) -> list[Hit]:
    scores: dict[str, float] = defaultdict(float)
    by_id: dict[str, Hit] = {}
    for hits in rankings:
        for rank, h in enumerate(hits, start=1):
            cid = h.chunk.chunk_id
            scores[cid] += 1.0 / (k_rrf + rank)
            by_id.setdefault(cid, h)
    order = sorted(scores, key=lambda cid: (-scores[cid], cid))  # chunk_id breaks ties: deterministic
    return [Hit(by_id[cid].chunk, scores[cid]) for cid in order]


class HybridRetriever:
    def __init__(self, retrievers: list, depth: int = 50, k_rrf: int = 60):
        """`depth`: how many results to take from each component before fusing."""
        self.retrievers = retrievers
        self.depth = depth
        self.k_rrf = k_rrf
        self.name = "hybrid[" + "+".join(r.name for r in retrievers) + "]"

    def search(self, query: str, flt: RetrievalFilter, k: int = 10) -> list[Hit]:
        if not isinstance(flt, RetrievalFilter):
            raise TypeError("search() requires a RetrievalFilter from retrieval.entitlements")
        rankings = [r.search(query, flt, k=max(k, self.depth)) for r in self.retrievers]
        return rrf(rankings, self.k_rrf)[:k]
