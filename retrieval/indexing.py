"""What gets indexed for each chunk, and the cross-references that link chunks.

Both first-stage retrievers (BM25 and dense) index the same string: the breadcrumb, the
citation, any name aliases, then the text. The stored chunk is never changed; this is
only the searchable representation.

Name aliases fix a vocabulary gap. 1026.19(f)(1)(ii)(A) is the Closing Disclosure timing
rule, but it says "the disclosures required under paragraph (f)(1)(i)", and (f)(1)(i) says
"the disclosures required under § 1026.38". Only the heading of 1026.38 names the form:
"... (Closing Disclosure)". A user asking about "the Closing Disclosure" therefore never
matched the rule. A section whose heading carries a parenthetical name lends that name to
every paragraph in any top-level subtree (e.g. 1026.19(f)) whose text cites the section.
"""

from __future__ import annotations

import re
from collections import defaultdict

from ingest.metadata import Chunk

NAMED_HEADING = re.compile(r"§\s*(\d+\.\d+)\b.*\(([A-Z][A-Za-z ]+)\)\.?\s*$")
SECTION_REF = re.compile(r"§§?\s*(\d{4}\.\d+[a-z]?)((?:\([0-9a-zA-Z]+\))*)")
PARAGRAPH_REF = re.compile(r"paragraphs?\s+((?:\([0-9a-zA-Z]+\))+)\s+of this section")
COMMENT_CITE = re.compile(r"^Comment (\d+[a-z]?)((?:\([0-9a-zA-Z]+\))*)-")
TOP_PARAGRAPH = re.compile(r"^(\d+\.\d+[a-z]?\([a-z]+\))")


def section_names(chunks: list[Chunk]) -> dict[str, str]:
    """'1026.38' -> 'Closing Disclosure', from headings like '§ 1026.38 Content of ... (Closing Disclosure).'"""
    out = {}
    for c in chunks:
        m = NAMED_HEADING.search(c.section_heading)
        if m and m.group(1) == c.section:
            out[c.section] = m.group(2).strip()
    return out


def references(c: Chunk) -> list[str]:
    """Citations this chunk points at: explicit § refs, 'paragraph (x) of this section', and for a
    Supplement I comment, the regulation clause it interprets."""
    refs = [sec + par for sec, par in SECTION_REF.findall(c.text)]
    refs += [c.section + par for par in PARAGRAPH_REF.findall(c.text)]
    if m := COMMENT_CITE.match(c.citation):
        refs.append(f"{c.part}.{m.group(1)}{m.group(2)}")
    return list(dict.fromkeys(refs))


def _top(citation: str) -> str | None:
    m = TOP_PARAGRAPH.match(citation)
    return m.group(1) if m else None


def alias_map(chunks: list[Chunk]) -> dict[str, list[str]]:
    """chunk_id -> names its subtree takes from the named sections it cites."""
    names = section_names(chunks)
    if not names:
        return {}
    subtree_names: dict[str, set[str]] = defaultdict(set)
    for c in chunks:
        top = _top(c.citation)
        # A named section keeps its own name only: 1026.38 (Closing Disclosure) cites § 1026.37
        # throughout to compare against the Loan Estimate, and is not itself the Loan Estimate.
        if not top or c.section in names:
            continue
        for ref in references(c):
            sec = ref.split("(")[0]
            if sec in names and sec != c.section:
                subtree_names[top].add(names[sec])
    out = {}
    for c in chunks:
        top = _top(c.citation)
        if top and subtree_names.get(top):
            out[c.chunk_id] = sorted(subtree_names[top])
    return out


def index_text(c: Chunk, aliases: dict[str, list[str]] | None = None) -> str:
    names = (aliases or {}).get(c.chunk_id)
    also = f"\nAlso called: {', '.join(names)}." if names else ""
    return f"{c.context}\n{c.citation}{also} {c.text}"
