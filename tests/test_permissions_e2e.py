"""Permissions end to end: the same question, asked as different roles, over regulations + internal documents.

The corpus is the smoke corpus (public regulation text) plus the synthetic Example Bank documents
(internal, restricted, supervisory). The scripted writer records every passage it was shown, so these
tests check the strongest form of the guarantee: text a role may not read never reaches the writer at all.
"""

from datetime import date

import pytest
from fastapi.testclient import TestClient

from answer.internal_docs import load_internal_docs
from answer.pipeline import AnswerService
from api.app import create_app
from evals.run_suite import smoke_corpus
from retrieval.bm25 import BM25Retriever
from tests.test_answer_e2e import ScriptedAnswerer

LE_Q = "How quickly must the Loan Estimate be delivered after a mortgage application?"
FL_Q = "What did the fair lending review find about the reasons given in adverse action notices?"
CD_Q = "What did examiners find about Closing Disclosure timing?"


@pytest.fixture(scope="module")
def corpus():
    return smoke_corpus() + load_internal_docs()


def ask(corpus, question, role, on="2024-06-01"):
    writer = ScriptedAnswerer()
    client = TestClient(create_app(AnswerService(BM25Retriever(corpus), writer, k=8)))
    body = client.post("/api/ask", json={"question": question, "as_of": on, "role": role}).json()
    return body, writer.seen


def classes(seen):
    return {s.access_class for s in seen}


def test_internal_documents_load_with_access_classes_and_versions():
    docs = load_internal_docs()
    assert {c.access_class.value for c in docs} == {"internal", "restricted", "supervisory"}
    le = [c for c in docs if c.section == "EB-SOP-LE-01"]
    assert len(le) == 2 and le[0].valid_to == le[1].valid_from and le[0].superseded_by == le[1].chunk_id


def test_public_sees_only_regulation_text(corpus):
    body, seen = ask(corpus, LE_Q, "public")
    assert classes(seen) == {"public"}
    assert body["access"] == {"role": "public", "may_read": ["public"], "as_of": "2024-06-01", "role_known": True}


def test_analyst_also_sees_internal_procedure_in_its_current_version(corpus):
    body, seen = ask(corpus, LE_Q, "analyst")
    internal = [s for s in seen if s.access_class == "internal"]
    assert internal and "restricted" not in classes(seen) and "supervisory" not in classes(seen)
    le = [s for s in internal if s.citation == "Example Bank EB-SOP-LE-01"]
    assert le and "two business days" in le[0].text  # the 2023 version
    assert body["access"]["may_read"] == ["internal", "public"]


def test_internal_documents_are_version_aware_too(corpus):
    _, seen = ask(corpus, LE_Q, "analyst", on="2021-06-01")
    le = [s for s in seen if s.citation == "Example Bank EB-SOP-LE-01"]
    assert le and "third business day" in le[0].text and "two business days" not in le[0].text


def test_restricted_findings_only_for_compliance_reviewer_and_above(corpus):
    for role in ("public", "analyst"):
        _, seen = ask(corpus, FL_Q, role)
        assert all("EB-MEMO-FL-03" not in s.citation for s in seen), role
    for role in ("compliance_reviewer", "supervisor"):
        _, seen = ask(corpus, FL_Q, role)
        assert any("EB-MEMO-FL-03" in s.citation for s in seen), role


def test_supervisory_exam_note_only_for_supervisor(corpus):
    for role in ("public", "analyst", "compliance_reviewer"):
        _, seen = ask(corpus, CD_Q, role)
        assert all("EB-EXAM-04" not in s.citation for s in seen), role
    _, seen = ask(corpus, CD_Q, "supervisor")
    assert any("EB-EXAM-04" in s.citation for s in seen)


def test_internal_document_is_not_visible_before_it_existed(corpus):
    _, seen = ask(corpus, FL_Q, "compliance_reviewer", on="2024-02-01")  # the memo is dated 2024-03-01
    assert all("EB-MEMO-FL-03" not in s.citation for s in seen)


def test_cited_internal_document_has_badge_and_no_ecfr_link(corpus):
    writer = ScriptedAnswerer()
    svc = AnswerService(BM25Retriever(corpus), writer, k=8)
    out = svc.ask(FL_Q, date(2024, 6, 1), role="compliance_reviewer")
    memo = [c for c in out.citations if "EB-MEMO-FL-03" in c.citation]
    assert memo, [c.citation for c in out.citations]  # the scripted writer cites S1: the memo ranks first
    assert memo[0].access_class == "restricted" and memo[0].url == ""
    assert all(c.url.startswith("https://www.ecfr.gov/") for c in out.citations if c.access_class == "public")


def test_roles_endpoint_reports_the_policy(corpus):
    client = TestClient(create_app(AnswerService(BM25Retriever(corpus), ScriptedAnswerer())))
    roles = client.get("/api/roles").json()["roles"]
    assert roles["public"] == ["public"] and "supervisory" in roles["supervisor"]
    assert "restricted" not in roles["analyst"]
