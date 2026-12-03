"""Synthetic internal documents (internal_docs/*.yaml) as Chunks, so retrieval enforces access on them.

They are not part of data/processed/chunks.jsonl (the eCFR corpus and its audits stay untouched). The
answer service adds them to the regulation chunks at start-up. Each version becomes one chunk with its own
validity interval and the document's access class; consecutive versions are linked with superseded_by.
"""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

from ingest.metadata import AccessClass, Chunk, DocKind, make_chunk_id

INTERNAL_DIR = Path(__file__).resolve().parent.parent / "internal_docs"
PART = "EB"  # pseudo-part for the fictional Example Bank's documents
ORG = "Example Bank (synthetic)"


def citation_for(doc_id: str) -> str:
    return f"Example Bank {doc_id}"


def load_internal_docs(directory: Path = INTERNAL_DIR) -> list[Chunk]:
    chunks: list[Chunk] = []
    for path in sorted(directory.glob("*.yaml")):
        for doc in yaml.safe_load(path.read_text(encoding="utf-8"))["documents"]:
            cite = citation_for(doc["id"])
            versions = sorted(doc["versions"], key=lambda v: v["valid_from"])
            made: list[Chunk] = []
            for v in versions:
                start = v["valid_from"] if isinstance(v["valid_from"], date) else date.fromisoformat(v["valid_from"])
                end = v.get("valid_to")
                end = end if end is None or isinstance(end, date) else date.fromisoformat(end)
                made.append(Chunk(
                    chunk_id=make_chunk_id(0, PART, cite, start), title=0, part=PART, section=doc["id"],
                    section_heading=doc["title"], citation=cite, kind=DocKind.SOP, text=" ".join(v["text"].split()),
                    context=f"{ORG} > {doc['title']}", jurisdiction="internal", regulator=ORG,
                    access_class=AccessClass(doc["access_class"]), valid_from=start, valid_to=end,
                    document_version=f"{doc['id']}@{start.isoformat()}", parent_id=doc["id"]))
            for old, new in zip(made, made[1:], strict=False):
                if old.valid_to == new.valid_from:
                    old.superseded_by = new.chunk_id
            chunks += made
    return chunks
