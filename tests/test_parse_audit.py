"""The parse audit's own checks, and the offline mode that makes it reproducible."""

from datetime import date
from pathlib import Path

import pytest

from evals.parse_audit import (
    Known,
    audit_unit_version,
    doubled_text,
    sibling_gaps,
    unit_versions,
    version_findings,
)
from ingest.metadata import Block
from ingest.sources.ecfr import UnitVersion
from ingest.sources.http import CacheMiss, PoliteClient

FIX = Path(__file__).parent / "fixtures"


def _b(cite: str, path: list[str]) -> Block:
    return Block(path=path, citation=cite, text="x")


def test_sibling_gap_found():
    blocks = [_b("1.1(a)", ["a"]), _b("1.1(c)", ["c"])]
    assert sibling_gaps(blocks) == [("1.1(c)", "a", "c")]


def test_heading_only_parent_and_reserved_range_are_not_gaps():
    # '(b) Rules—' has no block of its own; '(k)-(l) [Reserved]' supplies both ends.
    blocks = [_b("1.1(a)", ["a"]), _b("1.1(b)(1)", ["b", "1"]), _b("1.1(b)(2)", ["b", "2"]),
              *[_b(f"1.1({t})", [t]) for t in "cdefghij"], _b("1.1(k)-(l)", ["l"]), _b("1.1(m)", ["m"])]
    assert sibling_gaps(blocks) == []


def test_ambiguous_i_after_h_is_not_a_gap():
    assert sibling_gaps([_b("1.1(h)", ["h"]), _b("1.1(i)", ["i"])]) == []


def test_doubled_text_flags_a_repeated_passage_not_a_repeated_line():
    twice = {"chunk_id": "a", "is_table": False, "text": "First para here.\nSecond one.\nFirst para here.\nSecond one."}
    form = {"chunk_id": "b", "is_table": False, "text": "[Heading]\n[Heading]\nBody of the form, different."}
    assert doubled_text([twice, form]) == ["a"]


def _chunk(cite, start, end, text, superseded_by=None):
    return {"section": "S", "citation": cite, "valid_from": start, "valid_to": end,
            "superseded_by": superseded_by, "text": text}


def test_flip_back_detected():
    t = "A paragraph long enough to count as a real paragraph."
    chunks = [_chunk("(a)", "2017", "2018", t), _chunk("(b)", "2018", "2019", t), _chunk("(a)", "2019", None, t)]
    v = version_findings(chunks)
    assert v["flip_backs"] == [("S", "(a)", "(b)")]
    assert len(v["same_text_new_citation"]) == 2


def test_renumbering_is_not_a_flip_back():
    t = "A paragraph long enough to count as a real paragraph."
    v = version_findings([_chunk("(a)", "2017", "2018", t), _chunk("(b)", "2018", None, t)])
    assert v["flip_backs"] == [] and v["same_text_new_citation"] == [("S", "2018", "(a)", "(b)")]


def test_known_entries_match_wildcards_only_within_their_unit():
    k = Known([{"part": "1002", "check": "supplement_duplicates_latest", "unit": "Supplement I to Part 1002",
                "citation": "Comment 107(a)(5)-*", "reason": "printed twice"}])
    assert k.reason("1002", "supplement_duplicates_latest", "Supplement I to Part 1002",
                    "Comment 107(a)(5)-7.iii") == "printed twice"
    assert k.reason("1002", "supplement_duplicates_latest", "Supplement I to Part 1002", "Comment 107(b)-1") is None
    assert k.reason("1005", "supplement_duplicates_latest", "Supplement I to Part 1002",
                    "Comment 107(a)(5)-1") is None


def _uv(d: date, removed=False) -> UnitVersion:
    return UnitVersion(identifier="1026.1", name="n", type="section", part="1026", subpart=None, date=d,
                       amendment_date=None, issue_date=None, substantive=True, removed=removed)


def test_unit_versions_match_the_flow():
    since = date(2017, 1, 3)
    rows = [_uv(date(2011, 12, 30)), _uv(date(2016, 1, 1)), _uv(date(2019, 4, 1)), _uv(date(2020, 1, 1), True)]
    plan = unit_versions(rows, since)
    # Pre-window dates collapse onto the window start; removed versions are not parsed.
    assert [d for d, _ in plan["1026.1"]] == [since, date(2019, 4, 1)]


def test_fixture_section_per_version_checks():
    xml = (FIX / "section_1026_43_v2021.xml").read_text(encoding="utf-8")
    rec = audit_unit_version(xml, "1026.43", "section")
    assert rec["duplicates"] == [] and rec["empty_blocks"] == 0
    assert rec["marked_p"] == rec["marked_blocks"] > 0
    # The fixture is abridged: (e)(2)(ii)-(v) were cut, and the gap check sees exactly that.
    assert rec["gaps"] == [("1026.43(e)(2)(vi)", "i", "vi")]


def test_offline_client_reads_cache_and_never_fetches(tmp_path, monkeypatch):
    c = PoliteClient(tmp_path, offline=True)
    monkeypatch.setattr(c._client, "get", lambda *a, **k: pytest.fail("offline client touched the network"))
    hit = c._cache_path("https://x.test/a", {"p": 1}, ".json")
    hit.parent.mkdir(parents=True)
    hit.write_text("{}", encoding="utf-8")
    assert c.get_text("https://x.test/a", {"p": 1}, ".json", use_cache=False) == "{}"  # cache wins offline
    with pytest.raises(CacheMiss):
        c.get_text("https://x.test/b", None, ".json")
    c.close()


# ---------------------------------------------------------------- chunk invariants

def _c(cid, cite, vf, vt=None, sup=None, section="1026.1", kind="regulation", access="public"):
    return {"chunk_id": cid, "section": section, "citation": cite, "valid_from": vf, "valid_to": vt,
            "superseded_by": sup, "kind": kind, "access_class": access}


def _inv(chunks, dates=("2017-01-03", "2020-01-01", "2022-01-01")):
    from collections import Counter

    from evals.parse_audit import Entitlements, chunk_invariants

    ent = Entitlements(frozenset({"public", "internal"}), {"regulation": "public", "interpretation": "public"})
    return chunk_invariants(chunks, Counter(c["chunk_id"] for c in chunks), {"1026.1": set(dates)}, ent)


def test_clean_history_has_no_invariant_findings():
    chunks = [_c("a1", "1026.1(a)", "2017-01-03", "2020-01-01", sup="a2"), _c("a2", "1026.1(a)", "2020-01-01"),
              _c("b1", "1026.1(b)", "2017-01-03", "2022-01-01")]  # (b) removed: closed, no successor
    assert all(not v for v in _inv(chunks).values())


def test_overlap_and_backwards_interval_are_interval_errors():
    f = _inv([_c("a1", "1026.1(a)", "2017-01-03"), _c("a2", "1026.1(a)", "2020-01-01"),
              _c("b1", "1026.1(b)", "2020-01-01", "2017-01-03")])["interval_errors"]
    assert [x["citation"] for x in f] == ["1026.1(a)", "1026.1(b)"]


def test_supersession_must_name_the_same_citation_starting_on_valid_to():
    f = _inv([_c("a1", "1026.1(a)", "2017-01-03", "2020-01-01", sup="zz"),            # names no chunk
              _c("b1", "1026.1(b)", "2017-01-03", "2020-01-01", sup="c2"),            # wrong citation
              _c("c2", "1026.1(c)", "2020-01-01"),
              _c("d1", "1026.1(d)", "2017-01-03", "2020-01-01"), _c("d2", "1026.1(d)", "2020-01-01")])
    assert [x["citation"] for x in f["supersession_errors"]] == ["1026.1(a)", "1026.1(b)", "1026.1(d)"]
    assert "not linked" in f["supersession_errors"][2]["detail"]


def test_dates_off_the_version_index_and_bad_access_classes():
    f = _inv([_c("a1", "1026.1(a)", "2018-05-05"),
              _c("b1", "1026.1(b)", "2017-01-03", access="secret"),
              _c("c1", "1026.1(c)", "2017-01-03", access="internal")])
    assert [x["citation"] for x in f["version_date_errors"]] == ["1026.1(a)"]
    assert [x["detail"] for x in f["access_class_errors"]] == ["unknown class secret",
                                                               "internal is not the default for regulation"]


def test_duplicate_chunk_ids_are_flagged():
    f = _inv([_c("x", "1026.1(a)", "2017-01-03"), _c("x", "1026.1(b)", "2017-01-03")])
    assert len(f["duplicate_chunk_ids"]) == 2


def test_same_comment_in_two_parts_gets_two_chunk_ids():
    """Regression: chunk_id once omitted the part, and 365 Supplement I chunks shared 171 ids."""
    from ingest.chunk import chunk_versions
    from ingest.metadata import DocKind, SectionVersion

    def supp(part):
        return SectionVersion(
            title=12, part=part, identifier=f"Supplement I to Part {part}", heading="Supplement I",
            kind=DocKind.INTERPRETATION, valid_from=date(2017, 1, 3),
            blocks=[Block(path=["8(a)", "1"], citation="Comment 8(a)-1", text=f"text of part {part}")])

    ids = [c.chunk_id for p in ("1026", "1005") for c in chunk_versions([supp(p)])]
    assert len(set(ids)) == 2
