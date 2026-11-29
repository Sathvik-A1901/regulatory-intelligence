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
