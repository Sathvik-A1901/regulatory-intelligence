"""Lead-in passages carry their list items, and a citation the writer names stands for the passage sent.

Gemini eval, 2026-12-07 (two of five answerable questions wrongly declined):
- "At what APR does a mortgage become high-cost?": the writer cited 1026.32(a)(1)(i), which ends "... by more than:";
  the 6.5 / 8.5 point thresholds are its items (A)-(C), stored as separate chunks, so the checker rejected a
  correct answer ("the cited passages ... do not specify the exact thresholds").
- "For how long must escrow accounts be maintained on an HPML?": the writer listed 1026.35(b)(3)(i)(A) and (B) by
  citation instead of by S# id, so both were dropped and the answer withheld.
"""

from datetime import date

from answer.llm import Draft, ExtractiveAnswerer, SourceText
from answer.pipeline import AnswerService, check
from ingest.metadata import AccessClass, Chunk, DocKind
from retrieval.bm25 import Hit
from retrieval.entitlements import build_filter

D0 = date(2017, 1, 3)
ON = date(2024, 6, 1)


def _c(cite, text, cls=AccessClass.PUBLIC, start=D0, end=None):
    comment = cite.startswith("Comment")
    section = "Supplement I to Part 1026" if comment else cite.split("(")[0]
    return Chunk(chunk_id=f"{cite}|{start}", title=12, part="1026", section=section,
                 section_heading=f"§ {section} Heading.", citation=cite,
                 kind=DocKind.INTERPRETATION if comment else DocKind.REGULATION, text=text,
                 access_class=cls, valid_from=start, valid_to=end, document_version="v", parent_id="p")


CORPUS = [
    _c("1026.32(a)(1)(i)", "The annual percentage rate will exceed the average prime offer rate by more than:"),
    _c("1026.32(a)(1)(i)(B)", "8.5 percentage points for a first-lien transaction on personal property; or"),
    _c("1026.32(a)(1)(i)(A)", "6.5 percentage points for a first-lien transaction;"),
    _c("1026.32(a)(1)(i)(C)", "8.5 percentage points for a subordinate-lien transaction; or"),
    _c("1026.32(a)(1)(i)(D)", "an internal note on thresholds", cls=AccessClass.RESTRICTED),
    _c("1026.32(a)(1)(i)(E)", "7 percentage points, removed in 2020", end=date(2020, 1, 1)),
    _c("1026.32(a)(1)(ii)", "The points and fees exceed the amount in paragraph (a)(1)(ii)(A)."),
    _c("Comment 3(b)-3", "Threshold. The threshold amount in effect during a particular period is the amount stated "
                         "below for that period."),
    _c("Comment 3(b)-3.ii", "From January 1, 2024, through December 31, 2024, the threshold amount is $69,500."),
    _c("Comment 3(b)-3.i", "Prior to July 21, 2011, the threshold amount is $25,000."),
    _c("Comment 3(b)-3.x", "From January 1, 2025, through December 31, 2025, the threshold amount is $71,900.",
       start=date(2025, 1, 1)),
]
BY = {c.citation: c for c in CORPUS}


class _Fixed:
    def __init__(self, cites):
        self.cites = cites

    def search(self, query, flt, k=10):
        return [Hit(BY[c], 1.0) for c in self.cites if flt.admits(BY[c])][:k]


def _svc(cites):
    return AnswerService(_Fixed(cites), ExtractiveAnswerer(), chunks=CORPUS)


def test_a_lead_in_carries_its_items_in_order():
    svc = _svc([])
    text, covers = svc.complete(BY["1026.32(a)(1)(i)"], build_filter("public", ON))
    assert covers == ["1026.32(a)(1)(i)(A)", "1026.32(a)(1)(i)(B)", "1026.32(a)(1)(i)(C)"]
    assert text.index("(A) 6.5") < text.index("(B) 8.5") < text.index("(C) 8.5")


def test_items_go_through_the_request_filter():
    svc = _svc([])
    public, _ = svc.complete(BY["1026.32(a)(1)(i)"], build_filter("public", ON))
    assert "internal note" not in public and "removed in 2020" not in public
    reviewer, covers = svc.complete(BY["1026.32(a)(1)(i)"], build_filter("compliance_reviewer", ON))
    assert "internal note" in reviewer and "1026.32(a)(1)(i)(D)" in covers
    old, _ = svc.complete(BY["1026.32(a)(1)(i)"], build_filter("public", date(2019, 6, 1)))
    assert "removed in 2020" in old


def test_a_paragraph_that_is_not_a_lead_in_is_unchanged():
    svc = _svc([])
    text, covers = svc.complete(BY["1026.32(a)(1)(ii)"], build_filter("public", ON))
    assert text == BY["1026.32(a)(1)(ii)"].text and covers == []


def test_comment_items_stated_below_are_appended_for_the_date():
    svc = _svc([])
    text, covers = svc.complete(BY["Comment 3(b)-3"], build_filter("public", ON))
    assert covers == ["Comment 3(b)-3.i", "Comment 3(b)-3.ii"]  # the 2025 item is not in force yet
    assert "ii. From January 1, 2024" in text and "$71,900" not in text


def test_the_writer_and_checker_see_the_items():
    a = _svc(["1026.32(a)(1)(i)"]).ask("At what APR is a mortgage high-cost?", ON)
    assert not a.abstained
    assert "6.5 percentage points" in a.answer  # the extractive writer quotes the passage it was sent


def _src(sid, cite, covers=()):
    return SourceText(id=sid, citation=cite, part="1026", heading="h", valid_from=D0, valid_to=None, text="t",
                      score=1.0, covers=list(covers))


def test_a_citation_named_by_the_writer_counts_as_its_passage():
    sources = [_src("S1", "1026.35(b)(3)(i)(A)"), _src("S2", "1026.32(a)(1)(i)", ["1026.32(a)(1)(i)(A)"])]
    draft = Draft(answer="The escrow account may be cancelled only on termination of the debt.",
                  citations=["1026.35(b)(3)(i)(A)", "§ 1026.32(a)(1)(i)(A)", "1026.99(z)"])
    a = check("q", ON, "public", "gemini", draft, sources)
    assert not a.abstained
    assert [c.citation for c in a.citations] == ["1026.35(b)(3)(i)(A)", "1026.32(a)(1)(i)"]
    assert a.dropped_citations == ["1026.99(z)"]  # a citation that names nothing sent is still dropped


def test_a_list_item_sent_alone_brings_its_lead_in():
    svc = _svc(["1026.32(a)(1)(i)(A)", "1026.32(a)(1)(i)(B)"])
    hits = svc.passages("high-cost APR", build_filter("public", ON))
    cites = [h.chunk.citation for h in hits]
    assert cites.count("1026.32(a)(1)(i)") == 1 and cites[:2] == ["1026.32(a)(1)(i)(A)", "1026.32(a)(1)(i)(B)"]


def test_a_parent_that_is_not_a_lead_in_is_not_added():
    corpus = CORPUS + [_c("1026.32(a)(1)(ii)(A)", "the total points and fees exceed 5 percent")]
    svc = AnswerService(_Fixed([]), ExtractiveAnswerer(), chunks=corpus)
    BY["1026.32(a)(1)(ii)(A)"] = corpus[-1]
    try:
        svc.retriever = _Fixed(["1026.32(a)(1)(ii)(A)"])
        assert [h.chunk.citation for h in svc.passages("q", build_filter("public", ON))] == ["1026.32(a)(1)(ii)(A)"]
    finally:
        del BY["1026.32(a)(1)(ii)(A)"]


def test_an_item_sent_alone_says_what_it_is_an_item_of():
    # Comment 35(c)(2)(ii)-3.xi: "the threshold amount is $32,400" is the HPML appraisal threshold, not TILA's.
    svc = _svc([])
    text, covers = svc.complete(BY["Comment 3(b)-3.ii"], build_filter("public", ON))
    assert text.startswith("Threshold. The threshold amount in effect") and "\nii. From January 1, 2024" in text
    assert covers == []
    text, _ = svc.complete(BY["1026.32(a)(1)(i)(A)"], build_filter("public", ON))
    assert text == ("The annual percentage rate will exceed the average prime offer rate by more than:\n"
                    "(A) 6.5 percentage points for a first-lien transaction;")


def test_a_provision_named_above_the_paragraphs_sent_stands_for_them():
    # Live: the writer cited "1026.23(a)(3)" and "1026.23(f)"; it was sent 1026.23(a)(3)(i) and (ii), (f)(2).
    sources = [_src("S1", "1026.23(a)(3)(i)"), _src("S2", "1026.23(a)(3)(ii)"), _src("S3", "1026.23(f)(2)")]
    draft = Draft(answer="Three business days.", citations=["1026.23(a)(3)", "1026.23(f)", "1026.2"])
    a = check("q", ON, "public", "gemini", draft, sources)
    assert [c.citation for c in a.citations] == ["1026.23(a)(3)(i)", "1026.23(a)(3)(ii)", "1026.23(f)(2)"]
    assert a.dropped_citations == ["1026.2"]  # § 1026.2 is not a parent of 1026.23 paragraphs


def test_a_provision_over_many_sent_paragraphs_is_too_vague_to_count():
    sources = [_src(f"S{i}", f"1026.43(c)(2)({n})") for i, n in enumerate(["i", "ii", "iii", "iv", "v"], 1)]
    a = check("q", ON, "public", "gemini", Draft(answer="It depends.", citations=["1026.43(c)"]), sources)
    assert a.abstained and a.dropped_citations == ["1026.43(c)"]
