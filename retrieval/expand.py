"""Candidate expansion between the first stage and the reranker.

The first stage often lands next to the answer rather than on it:
  * a Supplement I comment ('Comment 23(a)(3)-1') outranks the clause it interprets;
  * a chunk that uses a defined term cites the definition ('covered financial
    institution, as defined in § 1002.105(b)') without being it;
  * a paragraph ('1026.23(a)(1)') beats its sibling that holds the answer ('(a)(3)').

Expansion adds the chunks those candidates point at (references, see retrieval.indexing)
and the sub-paragraphs that share their parent, then lets the cross-encoder decide. It
never ranks anything itself.

Every added chunk is checked with RetrievalFilter.admits: expansion can only reach
chunks the asker may see that were in force on the as-of date.
"""

from __future__ import annotations

import re
from collections import defaultdict

from ingest.metadata import Chunk
from retrieval.bm25 import Hit
from retrieval.entitlements import RetrievalFilter
from retrieval.indexing import references

_LAST_LEVEL = re.compile(r"\([0-9a-zA-Z]+\)$")


def parent_citation(citation: str) -> str | None:
    base = citation.split(" [")[0]
    parent = _LAST_LEVEL.sub("", base)
    return parent if parent != base and "(" in parent else None


class CandidateExpander:
    def __init__(self, chunks: list[Chunk], per_ref: int = 4, siblings_of: int = 5, max_added: int = 40):
        """`per_ref`: chunks taken per reference; `siblings_of`: how many top hits get their
        siblings added; `max_added`: hard cap, so reranking cost stays bounded."""
        self.per_ref = per_ref
        self.siblings_of = siblings_of
        self.max_added = max_added
        self.by_prefix: dict[str, list[Chunk]] = defaultdict(list)  # citation and every ancestor
        for c in chunks:
            cite = c.citation.split(" [")[0]
            self.by_prefix[cite].append(c)
            p = parent_citation(cite)
            while p:
                self.by_prefix[p].append(c)
                p = parent_citation(p)

    def _admitted(self, citation: str, flt: RetrievalFilter) -> list[Chunk]:
        # Shallowest first: the referenced paragraph itself, then its children.
        found = [c for c in self.by_prefix.get(citation, []) if flt.admits(c)]
        return sorted(found, key=lambda c: (c.citation.count("("), c.citation))

    def expand(self, hits: list[Hit], flt: RetrievalFilter) -> list[Hit]:
        if not isinstance(flt, RetrievalFilter):
            raise TypeError("expand() requires a RetrievalFilter from retrieval.entitlements")
        seen = {h.chunk.chunk_id for h in hits}
        added: list[Hit] = []

        def take(chunks: list[Chunk], limit: int) -> None:
            for c in chunks[:limit]:
                if len(added) >= self.max_added:
                    return
                if c.chunk_id not in seen:
                    seen.add(c.chunk_id)
                    added.append(Hit(c, 0.0))

        for h in hits:
            for ref in references(h.chunk):
                take(self._admitted(ref, flt), self.per_ref)
        for h in hits[: self.siblings_of]:
            if parent := parent_citation(h.chunk.citation):
                take(self._admitted(parent, flt), self.per_ref * 3)
        return added
