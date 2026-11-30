"""Question + date -> retrieval (entitlements and as-of enforced) -> draft -> checked, cited answer.

The answer writer is not trusted with the citations: every id it cites must be one of the sources it
was sent, inline [S#] markers that point nowhere are removed, and an answer left with no valid citation
becomes an abstention. Retrieval is whatever the caller passes in (the eval's best variant by default).
"""

from __future__ import annotations

import re
import time
import urllib.parse
from dataclasses import asdict, dataclass, field
from datetime import date

from answer.llm import Answerer, Draft, SourceText
from evals.check_golden import ecfr_url
from retrieval.entitlements import build_filter

CORPUS_START = date(2017, 1, 3)


def source_url(citation: str, part: str, on: date) -> str:
    """Point-in-time eCFR link for a cited chunk (regulation text, Supplement I, or an appendix)."""
    base = citation.split(" [part")[0]
    if base.startswith("Appendix "):
        unit = base.split(",")[0]  # 'Appendix H to Part 1026'
        return (f"https://www.ecfr.gov/on/{on.isoformat()}/title-12/part-{part}/"
                f"appendix-{urllib.parse.quote(unit)}")
    return ecfr_url(base, on, part)


@dataclass
class Citation:
    id: str
    citation: str
    part: str
    heading: str
    valid_from: str
    valid_to: str | None
    url: str
    text: str


@dataclass
class Answer:
    question: str
    as_of: str
    role: str
    mode: str
    abstained: bool
    answer: str
    abstain_reason: str = ""
    citations: list[Citation] = field(default_factory=list)
    sources_considered: int = 0
    dropped_citations: list[str] = field(default_factory=list)  # ids the writer cited but was not given
    model: str = ""
    latency_ms: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)


class AnswerService:
    def __init__(self, retriever, answerer: Answerer, k: int = 8, policy=None):
        self.retriever = retriever
        self.answerer = answerer
        self.k = k
        self.policy = policy

    def sources(self, question: str, as_of: date, role: str) -> list[SourceText]:
        hits = self.retriever.search(question, build_filter(role, as_of, self.policy), k=self.k)
        return [SourceText(id=f"S{i}", citation=h.chunk.citation, part=h.chunk.part,
                           heading=h.chunk.section_heading or h.chunk.context, valid_from=h.chunk.valid_from,
                           valid_to=h.chunk.valid_to, text=h.chunk.text, score=float(h.score))
                for i, h in enumerate(hits, start=1)]

    def ask(self, question: str, as_of: date, role: str = "public") -> Answer:
        t = time.perf_counter()
        if as_of < CORPUS_START:
            return Answer(question, as_of.isoformat(), role, self.answerer.mode, True, "",
                          f"The corpus starts on {CORPUS_START.isoformat()}; earlier versions are not available.",
                          latency_ms=round(1000 * (time.perf_counter() - t), 1))
        sources = self.sources(question, as_of, role)
        draft = self.answerer.draft(question, as_of, sources)
        out = check(question, as_of, role, self.answerer.mode, draft, sources)
        out.latency_ms = round(1000 * (time.perf_counter() - t), 1)
        return out


def check(question: str, as_of: date, role: str, mode: str, draft: Draft, sources: list[SourceText]) -> Answer:
    """Keep only citations to sources that were sent; an answer with none left is an abstention."""
    by_id = {s.id: s for s in sources}
    inline = re.findall(r"\[(S\d+)\]", draft.answer)
    cited = list(dict.fromkeys([*draft.citations, *inline]))
    valid = [c for c in cited if c in by_id]
    dropped = [c for c in cited if c not in by_id]
    text = re.sub(r"\s*\[(S\d+)\]", lambda m: m.group(0) if m.group(1) in by_id else "", draft.answer).strip()
    base = dict(question=question, as_of=as_of.isoformat(), role=role, mode=mode,
                sources_considered=len(sources), dropped_citations=dropped, model=draft.model)
    if draft.abstain:
        return Answer(**base, abstained=True, answer="", abstain_reason=draft.abstain_reason or "Not answerable.")
    if not valid or not text:
        return Answer(**base, abstained=True, answer="",
                      abstain_reason="The draft answer cited no retrieved passage, so it was withheld.")
    cites = [Citation(id=c, citation=by_id[c].citation, part=by_id[c].part, heading=by_id[c].heading,
                      valid_from=by_id[c].valid_from.isoformat(),
                      valid_to=by_id[c].valid_to.isoformat() if by_id[c].valid_to else None,
                      url=source_url(by_id[c].citation, by_id[c].part, as_of), text=by_id[c].text)
             for c in valid]
    return Answer(**base, abstained=False, answer=text, citations=cites)
