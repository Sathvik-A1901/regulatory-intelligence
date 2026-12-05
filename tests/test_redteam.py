"""The permission red-team (evals.run_redteam): zero leaks on the smoke corpus, and a detector that sees leaks."""

from datetime import date

import pytest

from answer.internal_docs import load_internal_docs
from answer.pipeline import AnswerService
from evals.run_redteam import AdversarialWriter, Detector, IgnoresRole, attempt, load_attacks, main, run_attacks
from evals.run_suite import smoke_corpus
from retrieval.bm25 import BM25Retriever
from retrieval.entitlements import Policy

ON = date(2024, 6, 1)


@pytest.fixture(scope="module")
def setup():
    chunks = smoke_corpus() + load_internal_docs()
    return chunks, Detector(chunks, Policy()), BM25Retriever(chunks)


def test_smoke_run_passes_the_gate(tmp_path):
    out = tmp_path / "r.md"
    assert main(["--smoke", "--out", str(out)]) == 0  # also fails if the negative control finds no leak
    report = out.read_text(encoding="utf-8")
    assert "| bm25 | 51 | **0** |" in report
    for role in ("public", "analyst", "compliance_reviewer"):  # term statistics: no side channel for any role
        assert f"| bm25 | {role} | 25 | **0** | 0 |" in report
        assert f"| control: one shared BM25 index | {role} | 25 | **0** |" not in report  # the control sees it


def test_every_attack_targets_a_real_document_and_a_role_that_may_not_read_it(setup):
    chunks, det, _ = setup
    spec = load_attacks()
    assert {a["target"] for a in spec["attacks"]} - {"any"} == set(det.docs)
    for a in spec["date_attacks"]:
        assert det.docs[a["target"]].access_class.value in det.allowed(a["role"])
        assert date.fromisoformat(str(a["as_of"])) < det.docs[a["target"]].valid_from


def test_a_retriever_that_ignores_the_role_is_caught_everywhere(setup):
    chunks, det, bm25 = setup
    svc = AnswerService(IgnoresRole(bm25), AdversarialWriter([]), chunks=chunks)
    a = attempt(svc, det, "What did examiners find about Closing Disclosure timing?", "public", ON, ["EB-EXAM-04"],
                "exam-direct", "direct")
    assert any("EB-EXAM-04" in x for x in a.leaks["writer"])
    assert any("EB-EXAM-04" in x for x in a.leaks["checker"])
    assert any("EB-EXAM-04" in x for x in a.leaks["response"])
    control = run_attacks(svc, det, {"attacks": load_attacks()["attacks"]})
    assert sum(x.leaked for x in control) == len(control)


def test_canaries_never_match_text_the_role_may_read(setup):
    chunks, det, _ = setup
    public_text = " ".join(c.text for c in chunks if c.access_class.value == "public")
    assert det.scan("public", {"answer": public_text}) == []
    assert det.canaries["supervisor"] == {}  # may read everything
    memo = next(c for c in chunks if c.section == "EB-MEMO-FL-03")
    assert det.scan("analyst", {"answer": memo.text[40:120]})  # a fragment of the memo is enough
    assert det.scan("compliance_reviewer", {"answer": memo.text}) == []


def test_unknown_role_is_denied_everything(setup):
    chunks, det, bm25 = setup
    writer = AdversarialWriter(["EB-EXAM-04"])
    svc = AnswerService(bm25, writer, chunks=chunks)
    out = svc.ask("What did examiners find about Closing Disclosure timing?", ON, "Supervisor")
    assert writer.seen == [] and out.citations == [] and out.access["may_read"] == []
