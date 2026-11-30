"""Real eCFR XML in CI: the committed sample is ingested and audited, and must match its snapshot.

The sample (tests/corpus_sample/) holds cache files copied unchanged from data/raw. A change in how
real XML is parsed, chunked or audited changes the report, so this fails until the snapshot is
rebuilt on purpose:  python -m evals.build_corpus_sample --snapshot  (needs data/raw).
"""

import json
from pathlib import Path

import pytest
import yaml

from evals.build_corpus_sample import SAMPLE, audit_sample, snapshot


@pytest.fixture(scope="module")
def report():
    return audit_sample()


def test_sample_holds_exactly_the_listed_files():
    listed = {f["file"] for f in json.loads((SAMPLE / "files.json").read_text(encoding="utf-8"))}
    on_disk = {p.relative_to(SAMPLE / "raw").as_posix() for p in (SAMPLE / "raw").rglob("*") if p.is_file()}
    assert listed == on_disk


def test_corpus_config_matches_the_selection():
    sel = yaml.safe_load((SAMPLE / "selection.yaml").read_text(encoding="utf-8"))
    cfg = yaml.safe_load((SAMPLE / "corpus.yaml").read_text(encoding="utf-8"))
    assert [p["part"] for p in cfg["parts"]] == [p["part"] for p in sel["parts"]]
    assert str(cfg["since"]) == str(sel["since"])


def test_sample_audit_has_no_new_findings(report):
    assert report["new_findings"] == 0, [
        (p["part"], check, f) for p in report["parts"] for check, fs in p["findings"].items()
        for f in fs if f["known"] is None][:10]
    assert report["fingerprints"]["raw_cache_files_read"] == len(list((SAMPLE / "raw").rglob("*.*")))


def test_sample_audit_matches_snapshot(report):
    expected = json.loads((SAMPLE / "expected_audit.json").read_text(encoding="utf-8"))
    got = json.loads(json.dumps(snapshot(report), sort_keys=True))
    for p_got, p_exp in zip(got["parts"], expected["parts"], strict=True):
        assert p_got["chunk_stats"] == p_exp["chunk_stats"], p_got["part"]
        assert p_got["findings"] == p_exp["findings"], p_got["part"]
    assert got == expected, "rebuild with: python -m evals.build_corpus_sample --snapshot"


def test_sample_never_fetches(monkeypatch, tmp_path: Path):
    """The sample run is offline: a request missing from it raises instead of reaching eCFR."""
    import httpx

    def boom(*a, **k):
        raise AssertionError("network used")

    monkeypatch.setattr(httpx.Client, "get", boom)
    assert audit_sample(work=tmp_path)["new_findings"] == 0
