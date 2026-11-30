from datetime import date
from pathlib import Path

from evals.harness import GoldenItem, citation_matches, evaluate
from ingest.chunk import assign_intervals, chunk_versions
from ingest.metadata import SectionVersion
from ingest.parse import parse_unit
from retrieval.bm25 import BM25Retriever
from retrieval.entitlements import build_filter

FIX = Path(__file__).parent / "fixtures"
D2017, D2021 = date(2017, 1, 3), date(2021, 3, 1)


def _version(name: str, start: date, end: date | None) -> SectionVersion:
    heading, kind, blocks = parse_unit((FIX / name).read_text(encoding="utf-8"), "1026.43", "section")
    return SectionVersion(title=12, part="1026", identifier="1026.43", heading=heading, kind=kind,
                          valid_from=start, valid_to=end, blocks=blocks,
                          amending_documents=["85 FR 86308"] if start == D2021 else [])


def _qm_chunks():
    return chunk_versions([
        _version("section_1026_43_v2019.xml", D2017, D2021),
        _version("section_1026_43_v2021.xml", D2021, None),
    ])


def test_intervals():
    assert assign_intervals([date(2020, 1, 1), date(2017, 1, 3)]) == [
        (date(2017, 1, 3), date(2020, 1, 1)),
        (date(2020, 1, 1), None),
    ]


def test_unchanged_paragraphs_are_compacted():
    chunks = _qm_chunks()
    e1 = [c for c in chunks if c.citation == "1026.43(e)(1)"]
    assert len(e1) == 1
    assert e1[0].valid_from == D2017 and e1[0].valid_to is None


def test_changed_paragraph_is_superseded():
    chunks = _qm_chunks()
    vi = sorted((c for c in chunks if c.citation == "1026.43(e)(2)(vi)"), key=lambda c: c.valid_from)
    old, new = vi
    assert "43 percent" in old.text and old.valid_to == D2021
    assert old.superseded_by == new.chunk_id
    assert "average prime offer rate" in new.text and new.valid_to is None
    assert new.amending_documents == ["85 FR 86308"]


def test_context_breadcrumb_carries_ancestor_headings():
    chunks = _qm_chunks()
    vi = next(c for c in chunks if c.citation == "1026.43(e)(2)(vi)")
    assert "Qualified mortgages" in vi.context
    assert "Qualified mortgage defined" in vi.context


def test_removed_section_closes_every_chunk():
    v1 = _version("section_1026_43_v2019.xml", D2017, D2021)
    gone = SectionVersion(title=12, part="1026", identifier="1026.43", heading="[Reserved]",
                          kind=v1.kind, valid_from=D2021, removed=True)
    chunks = chunk_versions([v1, gone])
    assert chunks and all(c.valid_to == D2021 for c in chunks)


def test_as_of_filter_returns_the_rule_in_force():
    r = BM25Retriever(_qm_chunks())
    q = "qualified mortgage debt to income ratio limit percent"
    before = r.search(q, build_filter("public", date(2019, 6, 1)), k=3)
    after = r.search(q, build_filter("public", date(2023, 6, 1)), k=3)
    vi_before = next(h.chunk for h in before if h.chunk.citation == "1026.43(e)(2)(vi)")
    assert "43 percent" in vi_before.text
    assert all("43 percent" not in h.chunk.text for h in after)


def test_citation_matching():
    assert citation_matches("1026.19(e)(1)", "1026.19(e)(1)(iii)")
    assert citation_matches("1026.19(e)(1)(iii)", "1026.19(e)(1)(iii) [part 2]")
    assert not citation_matches("1026.19(e)(1)(iii)", "1026.19(e)(1)")
    assert not citation_matches("1026.1", "1026.19(a)")
    assert citation_matches("Comment 19(e)(1)(iii)-5", "Comment 19(e)(1)(iii)-5.i")
    assert not citation_matches("Comment 19(e)(1)(iii)-5", "Comment 19(e)(1)(iii)-50")


def test_harness_reports_stale_rate_ablation():
    r = BM25Retriever(_qm_chunks())
    item = GoldenItem(id="qm", question="debt to income ratio 43 percent qualified mortgage",
                      as_of=date(2023, 6, 1), expected_citations=["1026.43(e)(2)(vi)"])
    report = evaluate(r, [item], k=5)
    assert report["recall@5"] == 1.0
    assert report["stale_rate@5"] == 0.0
    assert report["stale_rate@5_without_asof_filter"] > 0.0


def _one_block_version(text: str, start: date, end: date | None) -> SectionVersion:
    from ingest.metadata import Block, DocKind
    return SectionVersion(title=12, part="1026", identifier="Supplement I to Part 1026", heading="Supplement I",
                          kind=DocKind.INTERPRETATION, valid_from=start, valid_to=end,
                          blocks=[Block(path=["1"], citation="Comment 4(b)-1", text=text)])


def test_retypeset_dash_is_not_a_supersession():
    # Live Supplement I: on 2023-03-20 eCFR replaced ' - ' with '—' throughout without amending
    # anything; ~290 commentary chunks were being closed as superseded.
    d1, d2 = date(2022, 1, 1), date(2023, 3, 20)
    chunks = chunk_versions([
        _one_block_version("Charges - examples. Fees for ______ are finance charges.", d1, d2),
        _one_block_version("Charges—examples. Fees for ___ are finance charges.", d2, None),
    ])
    assert len(chunks) == 1
    assert chunks[0].valid_from == d1 and chunks[0].valid_to is None and chunks[0].superseded_by is None
    assert chunks[0].text == "Charges - examples. Fees for ______ are finance charges."  # stored as published


def test_real_wording_change_still_supersedes():
    d1, d2 = date(2021, 1, 1), date(2022, 4, 1)
    chunks = chunk_versions([
        _one_block_version("The LIBOR index applies.", d1, d2),
        _one_block_version("The SOFR index applies.", d2, None),
    ])
    old, new = sorted(chunks, key=lambda c: c.valid_from)
    assert old.valid_to == d2 and old.superseded_by == new.chunk_id


def test_blank_cell_dash_runs_compare_equal_but_hyphenated_words_do_not():
    from ingest.chunk import _norm
    # Live Appendix H 2022-04-01: blank model-form cells went from '- -' to '——'.
    assert _norm("| Term | - - . |") == _norm("| Term | ——. |")
    assert _norm("a non-recourse loan") != _norm("a non recourse loan")
    assert _norm("rate of -5 percent") != _norm("rate of 5 percent")


def test_text_printed_twice_under_one_citation_is_stored_once():
    # Live Reg B Supplement I (2026-06-30) repeats all of comment 107(a)(5); Reg E repeats 32(b)(1)-2.
    from ingest.metadata import Block, DocKind
    v = SectionVersion(title=12, part="1002", identifier="Supplement I to Part 1002", heading="Supplement I",
                       kind=DocKind.INTERPRETATION, valid_from=date(2026, 6, 30), blocks=[
                           Block(path=["1"], citation="Comment 107(a)(5)-1", text="Reporting credit type."),
                           Block(path=["1"], citation="Comment 107(a)(5)-1", text="Reporting credit type."),
                           Block(path=["2"], citation="Comment 17(b)(2)-2", text="First comment two."),
                           Block(path=["2"], citation="Comment 17(b)(2)-2", text="A different comment two."),
                       ])
    by = {c.citation: c.text for c in chunk_versions([v])}
    assert by["Comment 107(a)(5)-1"] == "Reporting credit type."
    assert by["Comment 17(b)(2)-2"] == "First comment two.\nA different comment two."  # different text is kept


def test_commentary_citations_match_only_in_their_part():
    import pytest

    from evals.harness import chunk_matches, expected_part
    from ingest.metadata import Chunk, DocKind

    def comment(part):
        return Chunk(chunk_id=part, title=12, part=part, section=f"Supplement I to Part {part}",
                     section_heading="Supplement I", citation="Comment 8(a)-1.i", kind=DocKind.INTERPRETATION,
                     text="t", valid_from=date(2017, 1, 3), document_version="v", parent_id="p")

    assert chunk_matches("Comment 8(a)-1", "1005", comment("1005"))
    assert not chunk_matches("Comment 8(a)-1", "1005", comment("1026"))  # same number, other regulation
    assert expected_part("1026.19(e)", None) == "1026"
    assert expected_part("Appendix H to Part 1026, H-1", "1005") == "1026"  # the citation's own part wins
    with pytest.raises(ValueError):
        expected_part("Comment 8(a)-1", None)
    with pytest.raises(ValueError):  # a golden item citing commentary must say which part
        GoldenItem(id="x", question="q", as_of=date(2024, 6, 1), expected_citations=["Comment 8(a)-1"])
    assert GoldenItem(id="x", question="q", as_of=date(2024, 6, 1), part="1005",
                      expected_citations=["Comment 8(a)-1"]).split == "dev"
