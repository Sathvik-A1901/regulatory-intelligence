"""Rule completion (AnswerService.rules): when commentary fills the passages, the regulation paragraphs it points
at are added, chosen by the retriever's own cross-encoder, through the request's own filter.

Production cases (2026-12-06): "how many transactions make a covered financial institution" got seven
Comment 114(b)-4 examples and not 1002.105(b), which they cite; "when must the consumer receive the Closing
Disclosure" got comments and 1026.19(f)(2)(i), not the general three-day rule 1026.19(f)(1)(ii)(A).
"""

from datetime import date

from answer.llm import ExtractiveAnswerer
from answer.pipeline import AnswerService
from ingest.metadata import AccessClass, Chunk, DocKind
from retrieval.bm25 import Hit
from retrieval.entitlements import build_filter

D0 = date(2017, 1, 3)
ON = date(2024, 6, 1)


def _c(cite, text, part="1026", cls=AccessClass.PUBLIC, start=D0, end=None):
    comment = cite.startswith("Comment")
    section = f"Supplement I to Part {part}" if comment else cite.split("(")[0]
    return Chunk(chunk_id=f"{cite}|{start}", title=12, part=part, section=section,
                 section_heading=f"§ {section} Heading.", citation=cite,
                 kind=DocKind.INTERPRETATION if comment else DocKind.REGULATION, text=text,
                 access_class=cls, valid_from=start, valid_to=end, document_version="v", parent_id="p")


CORPUS = [
    _c("Comment 114(b)-4.v", "Institution E originated 120 covered credit transactions; see § 1002.105(b).",
       part="1002"),
    _c("Comment 114(b)-4.vi", "Institution F originated 90 transactions; it is not covered under § 1002.105(b).",
       part="1002"),
    _c("1002.105(b)", "Covered financial institution means a financial institution that originated at least "
                      "100 covered credit transactions.", part="1002"),
    _c("1002.105(b)(9)", "Internal threshold memo: originated at least 100.", part="1002",
       cls=AccessClass.RESTRICTED),
    _c("1002.105(b)(8)", "Old wording: originated at least 100, replaced in 2021.", part="1002",
       end=date(2021, 3, 1)),
    _c("Comment 19(f)(2)(i)-1", "If corrected disclosures under § 1026.19(f)(1)(i) are needed, see "
                                "§ 1026.19(f)(1)(i) again."),
    _c("1026.19(f)(1)(i)", "the creditor shall provide the consumer with the disclosures required under § 1026.38"),
    _c("1026.19(f)(1)(ii)(A)", "the creditor shall ensure that the consumer receives the disclosures no later "
                               "than three business days before consummation."),
    _c("1026.19(f)(1)(ii)(B)", "for timeshare transactions, the consumer receives the disclosures no later than "
                               "consummation."),
]
BY = {c.citation: c for c in CORPUS}


class _Keyword:
    """Scores a passage by whether it contains a phrase, as a cross-encoder would."""

    def __init__(self, phrase):
        self.phrase = phrase

    def score(self, query, passages):
        return [1.0 if self.phrase in p else 0.0 for p in passages]


class _Comments:
    """A retriever whose search returns only the given comments (as when commentary crowds the rule out)."""

    def __init__(self, cites, phrase=None):
        self.cites = cites
        if phrase:
            self.encoder = _Keyword(phrase)

    def search(self, query, flt, k=10):
        return [Hit(BY[c], 1.0) for c in self.cites if flt.admits(BY[c])][:k]


def _service(retriever):
    return AnswerService(retriever, ExtractiveAnswerer(), chunks=CORPUS)


def _cites(items):
    return [getattr(x, "chunk", x).citation for x in items]  # hits or chunks


def test_the_rule_the_comments_cite_is_added():
    svc = _service(_Comments(["Comment 114(b)-4.v", "Comment 114(b)-4.vi"], phrase="originated at least 100"))
    got = _cites(svc.passages("how many transactions", build_filter("public", ON)))
    assert got[:2] == ["Comment 114(b)-4.v", "Comment 114(b)-4.vi"]  # retrieval order kept, rules after
    assert "1002.105(b)" in got


def test_rule_completion_stays_inside_the_filter():
    svc = _service(_Comments(["Comment 114(b)-4.v", "Comment 114(b)-4.vi"], phrase="originated at least 100"))
    public = _cites(svc.rules("q", svc.retriever.search("q", build_filter("public", ON)), build_filter("public", ON)))
    assert "1002.105(b)(9)" not in public  # restricted, though the encoder would like it
    assert "1002.105(b)(8)" not in public  # ended 2021-03-01
    flt = build_filter("supervisor", ON)
    assert "1002.105(b)(9)" in _cites(svc.rules("q", svc.retriever.search("q", flt), flt))
    unknown = build_filter("intern", ON)
    assert svc.passages("q", unknown) == []  # unknown role: nothing retrieved, nothing added


def test_an_exception_brings_its_general_rule():
    # The encoder prefers the timeshare exception (B); sibling completion then adds the general rule (A), which
    # sits under a heading-only level, (f)(1)(ii), that has no text of its own.
    svc = _service(_Comments(["Comment 19(f)(2)(i)-1"], phrase="timeshare"))
    got = _cites(svc.passages("when must the consumer receive the Closing Disclosure", build_filter("public", ON)))
    assert {"1026.19(f)(1)(ii)(A)", "1026.19(f)(1)(ii)(B)"} <= set(got)


def test_nothing_added_without_a_cross_encoder_or_when_turned_off(monkeypatch):
    flt = build_filter("public", ON)
    plain = _service(_Comments(["Comment 114(b)-4.v"]))
    assert _cites(plain.passages("q", flt)) == ["Comment 114(b)-4.v"]
    monkeypatch.setattr("answer.pipeline.RULES_ADDED", 0)
    off = _service(_Comments(["Comment 114(b)-4.v"], phrase="originated at least 100"))
    assert _cites(off.passages("q", flt)) == ["Comment 114(b)-4.v"]
