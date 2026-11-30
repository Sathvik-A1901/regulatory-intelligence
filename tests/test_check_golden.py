"""The golden-set checker: it screens items, it never verifies them."""

from datetime import date

import pytest

from evals.check_golden import check_items, ecfr_url, point_coverage, worksheet_markdown
from evals.harness import GoldenItem
from ingest.metadata import Chunk, DocKind


def _c(cite, text, start=date(2017, 1, 3), end=None):
    return Chunk(chunk_id=f"{cite}|{start}", title=12, part=cite.split(".")[0], section=cite.split("(")[0],
                 section_heading="§ Test", citation=cite, kind=DocKind.REGULATION, text=text,
                 valid_from=start, valid_to=end, document_version="v", parent_id="p")


CHUNKS = [
    _c("1026.43(e)(2)(vi)", "the ratio of total monthly debt to total monthly income does not exceed 43 percent",
       end=date(2021, 3, 1)),
    _c("1026.43(e)(2)(vi)", "the annual percentage rate does not exceed the average prime offer rate",
       start=date(2021, 3, 1)),
    _c("1002.105(b)", "Covered financial institution means one that originated 100 transactions",
       start=date(2023, 8, 29)),
]


def _item(id_, q, on, cites, points=(), abstain=False):
    return GoldenItem(id=id_, question=q, as_of=on, expected_citations=list(cites),
                      answer_points=list(points), should_abstain=abstain)


def _verdicts(items):
    return {r.item.id: r.verdict for r in check_items(items, CHUNKS, {"1026", "1002", "1005"})}


def test_citation_not_in_force_on_the_date_is_a_fix():
    v = _verdicts([_item("x", "q", date(2019, 6, 1), ["1002.105(b)"])])
    assert v["x"] == "FIX"  # 1002.105 did not exist in 2019


def test_answer_point_screen():
    assert point_coverage("does not exceed 43 percent", "ratio does not exceed 43 percent of income") == 1.0
    assert point_coverage("10 business days", "the institution shall investigate promptly") == 0.0
    v = _verdicts([_item("y", "q", date(2019, 6, 1), ["1026.43(e)(2)(vi)"], ["45 calendar days"])])
    assert v["y"] == "REVIEW"  # a weak match is sent to a person, not failed


def test_as_of_pair_must_straddle_a_change():
    same_q = "general QM limit?"
    good = [_item("a", same_q, date(2019, 6, 1), ["1026.43(e)(2)(vi)"]),
            _item("b", same_q, date(2023, 6, 1), ["1026.43(e)(2)(vi)"])]
    assert set(_verdicts(good).values()) == {"OK"}
    bad = [_item("a", same_q, date(2022, 6, 1), ["1026.43(e)(2)(vi)"]),
           _item("b", same_q, date(2023, 6, 1), ["1026.43(e)(2)(vi)"])]
    assert set(_verdicts(bad).values()) == {"FIX"}  # same text on both dates: not an as-of pair


def test_abstention_before_a_rule_existed():
    q = "who must report small business data?"
    items = [_item("before", q, date(2022, 6, 1), [], abstain=True),
             _item("after", q, date(2024, 6, 1), ["1002.105(b)"])]
    assert _verdicts(items)["before"] == "OK"
    items[0] = _item("before", q, date(2024, 1, 1), [], abstain=True)  # rule already in force
    assert _verdicts(items)["before"] == "FIX"


def test_out_of_corpus_abstention():
    named = _item("oos", "deposit insurance?", date(2024, 6, 1), [],
                  ["FDIC rules (12 CFR Part 330) are not in the corpus"], abstain=True)
    vague = _item("oos2", "broker-dealer duties?", date(2024, 6, 1), [], ["SEC rules are not in the corpus"],
                  abstain=True)
    v = _verdicts([named, vague])
    assert v == {"oos": "OK", "oos2": "REVIEW"}


def test_abstention_names_a_title_qualified_section():
    def one(point):
        it = _item("x", "q?", date(2024, 6, 1), [], [point], abstain=True)
        return check_items([it], CHUNKS, {"1026", "1002", "1005"})[0]

    sec = one("SEC Regulation Best Interest (17 CFR 240.15l-1) is not in the corpus")
    assert sec.verdict == "OK" and "names 17 CFR 240" in sec.checks[0].detail
    assert one("17 CFR 1026 is not in the corpus").verdict == "OK"  # same part number, other title
    assert one("12 CFR 1026.19 is in the corpus").verdict == "REVIEW"  # an in-corpus part never confirms


def test_answerable_item_without_citations_is_a_fix():
    assert _verdicts([_item("z", "q", date(2024, 6, 1), [])])["z"] == "FIX"


def test_ecfr_links():
    assert ecfr_url("1026.19(f)(1)(ii)", date(2024, 6, 1)) == \
        "https://www.ecfr.gov/on/2024-06-01/title-12/section-1026.19#p-1026.19(f)(1)(ii)"
    assert ecfr_url("Comment 19(f)(1)(ii)-1", date(2024, 6, 1), part="1026").endswith(
        "/on/2024-06-01/title-12/part-1026/appendix-Supplement%20I%20to%20Part%201026")
    with pytest.raises(ValueError):
        ecfr_url("Comment 19(f)(1)(ii)-1", date(2024, 6, 1))


def test_worksheet_never_marks_anything_verified():
    reps = check_items([_item("a", "q", date(2019, 6, 1), ["1026.43(e)(2)(vi)"])], CHUNKS, {"1026"})
    md = worksheet_markdown(reps, None, {"a": {"flag": "check me"}}, CHUNKS)
    assert "> **Flag:** check me" in md and "- [ ] " in md
    assert "status: verified" in md  # only as the instruction to paste after a person has checked
    assert reps[0].item.status == "draft"


def test_proposal_is_checked_and_shown_but_never_applied():
    from evals.check_golden import check_proposal

    it = _item("a", "q", date(2024, 6, 1), ["1026.43(e)(2)"])
    prop = {"citations": ["1026.43(e)(2)(vi)", "1026.99(z)"], "answer_points": ["average prime offer rate"],
            "flag": "narrow it"}
    checks, cited = check_proposal(it, prop, CHUNKS)
    assert [c.ok for c in checks] == [True, False, True]  # a proposed citation not in force is a FAIL
    assert [c.citation for c in cited] == ["1026.43(e)(2)(vi)"]
    md = worksheet_markdown(check_items([it], CHUNKS, {"1026"}), None, {"a": prop}, CHUNKS)
    assert "### Proposed (not applied)" in md and "> **Flag:** narrow it" in md
    assert 'expected_citations: ["1026.43(e)(2)(vi)", "1026.99(z)"]' in md  # the snippet uses the proposal
    assert "section-1026.43#p-1026.43(e)(2)(vi)" in md  # direct paragraph link
    assert it.expected_citations == ["1026.43(e)(2)"] and it.status == "draft"  # the item is untouched


def test_verified_items_get_no_checklist():
    it = GoldenItem(id="v", question="q", as_of=date(2019, 6, 1), expected_citations=["1026.43(e)(2)(vi)"],
                    status="verified", verified_by="me", verified_on=date(2026, 11, 29), verified_source="u")
    md = worksheet_markdown(check_items([it], CHUNKS, {"1026"}), None, {}, CHUNKS)
    assert "Verified by me on 2026-11-29" in md and "Checklist:" not in md
