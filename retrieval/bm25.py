"""Baseline retriever: BM25 over the chunks a RetrievalFilter admits.

This is the floor every later component (dense, hybrid, rerank) has to beat, and the
first row of the ablation table. It exists in week one so the eval harness produces a
real number from the first commit.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from rank_bm25 import BM25Okapi

from ingest.metadata import Chunk
from retrieval.entitlements import RetrievalFilter
from retrieval.indexing import index_text

TOKEN_RE = re.compile(r"[a-z0-9]+(?:\.[0-9]+)?")
STOP = set("the a an of to and or in for on by with is are be as that this any its it at from".split())


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOP]


@dataclass
class Hit:
    chunk: Chunk
    score: float


class BM25Retriever:
    name = "bm25"

    def __init__(self, chunks: list[Chunk], aliases: dict[str, list[str]] | None = None):
        self.chunks = chunks
        self.tokens = [tokenize(index_text(c, aliases)) for c in chunks]
        # One index per scope (the set of classes a role may read), built on first use. Term statistics (IDF,
        # average length) then come only from text the asker may read: a word that is rare everywhere except in a
        # restricted memo ranks the same for the public role as if the memo did not exist.
        self._indexes: dict[frozenset[str], tuple[list[int], BM25Okapi | None]] = {}

    def _index(self, flt: RetrievalFilter) -> tuple[list[int], BM25Okapi | None]:
        if flt.scope not in self._indexes:
            ids = [i for i, c in enumerate(self.chunks) if flt.entitled(c)]
            self._indexes[flt.scope] = (ids, BM25Okapi([self.tokens[i] for i in ids]) if ids else None)
        return self._indexes[flt.scope]

    def search(self, query: str, flt: RetrievalFilter, k: int = 10) -> list[Hit]:
        if not isinstance(flt, RetrievalFilter):
            raise TypeError("search() requires a RetrievalFilter from retrieval.entitlements")
        ids, bm25 = self._index(flt)
        if bm25 is None:
            return []
        # Filter first, then rank only what is left: an inadmissible chunk never competes.
        scores = bm25.get_scores(tokenize(query))
        admitted = [j for j, i in enumerate(ids) if flt.admits(self.chunks[i])]
        ranked = sorted(admitted, key=lambda j: scores[j], reverse=True)[:k]
        return [Hit(self.chunks[ids[j]], float(scores[j])) for j in ranked]
