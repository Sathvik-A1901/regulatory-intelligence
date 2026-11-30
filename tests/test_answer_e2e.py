"""End to end: HTTP request -> entitlements + as-of retrieval -> draft -> citation check -> JSON.

Runs on the smoke corpus (real 1026.43 text in its 2019 and 2021 versions, plus 1026.19) with BM25 and a
scripted answer writer, so it needs no models and no API key. The Claude writer is exercised through the
real SDK against a mock HTTP transport.
"""

import json
from datetime import date

import pytest
from fastapi.testclient import TestClient

from answer.llm import ClaudeAnswerer, Draft, ExtractiveAnswerer, SourceText
from answer.pipeline import AnswerService, source_url
from api.app import create_app
from evals.run_suite import smoke_corpus
from retrieval.bm25 import BM25Retriever


class ScriptedAnswerer:
    """Cites the top source, abstains on out-of-corpus questions, or cites a source it was never sent."""

    mode = "scripted"

    def __init__(self, behaviour="cite"):
        self.behaviour = behaviour
        self.seen: list[SourceText] = []

    def draft(self, question, as_of, sources):
        self.seen = sources
        if "deposit insurance" in question.lower():
            return Draft(answer="", abstain=True, abstain_reason="FDIC rules (12 CFR Part 330) are not in the corpus.")
        if self.behaviour == "hallucinate":
            return Draft(answer="The limit is 50 percent [S99].", citations=["S99"])
        return Draft(answer=f"Per {sources[0].citation}: {sources[0].text[:80]} [S1]", citations=["S1"])


@pytest.fixture(scope="module")
def corpus():
    return smoke_corpus()


def client_for(corpus, answerer) -> TestClient:
    return TestClient(create_app(AnswerService(BM25Retriever(corpus), answerer, k=5)))


def test_answer_cites_the_version_in_force_on_the_date(corpus):
    q = {"question": "What limit does the general qualified mortgage definition put on the debt-to-income ratio?"}
    seen = {}
    for on in ("2019-06-01", "2023-06-01"):
        a = ScriptedAnswerer()
        body = client_for(corpus, a).post("/api/ask", json={**q, "as_of": on}).json()
        d = date.fromisoformat(on)
        assert not body["abstained"] and body["citations"][0]["id"] == "S1"
        for s in a.seen:  # everything the writer was shown was in force on the asked date
            assert s.valid_from <= d and (s.valid_to is None or d < s.valid_to)
        for cite in body["citations"]:
            assert cite["url"].startswith(f"https://www.ecfr.gov/on/{on}/title-12/")
        seen[on] = " ".join(s.text for s in a.seen)
    assert "43 percent" in seen["2019-06-01"]        # the old DTI cap is retrieved for 2019
    assert "43 percent" not in seen["2023-06-01"]    # and never for 2023, when the pricing test applies


def test_out_of_corpus_question_is_an_abstention(corpus):
    r = client_for(corpus, ScriptedAnswerer()).post(
        "/api/ask", json={"question": "What is the standard deposit insurance amount?", "as_of": "2024-06-01"})
    body = r.json()
    assert r.status_code == 200 and body["abstained"] and body["citations"] == []
    assert "330" in body["abstain_reason"]


def test_citation_to_a_source_never_sent_is_dropped_and_the_answer_withheld(corpus):
    body = client_for(corpus, ScriptedAnswerer("hallucinate")).post(
        "/api/ask", json={"question": "debt-to-income ratio limit", "as_of": "2019-06-01"}).json()
    assert body["abstained"] and body["dropped_citations"] == ["S99"] and body["answer"] == ""


def test_before_the_corpus_window_abstains_without_retrieval(corpus):
    a = ScriptedAnswerer()
    body = client_for(corpus, a).post("/api/ask",
                                      json={"question": "Loan Estimate timing", "as_of": "2015-01-01"}).json()
    assert body["abstained"] and "2017-01-03" in body["abstain_reason"] and a.seen == []


@pytest.mark.parametrize("payload,why", [
    ({"question": "Loan Estimate timing", "as_of": "2999-01-01"}, "future"),
    ({"question": "  ", "as_of": "2024-06-01"}, "empty"),
    ({"question": "Loan Estimate timing", "as_of": "not-a-date"}, "date"),
    ({"question": "Loan Estimate timing", "as_of": "2024-06-01", "role": "admin"}, "role"),
])
def test_bad_requests_are_rejected(corpus, payload, why):
    assert client_for(corpus, ScriptedAnswerer()).post("/api/ask", json=payload).status_code == 422, why


def test_ui_and_health(corpus):
    c = client_for(corpus, ExtractiveAnswerer())
    assert "<form" in c.get("/").text and "/api/ask" in c.get("/").text
    assert c.get("/api/health").json()["mode"] == "extractive (no LLM)"


def test_extractive_mode_quotes_and_cites_or_abstains(corpus):
    c = client_for(corpus, ExtractiveAnswerer(min_score=0.0))
    body = c.post("/api/ask", json={"question": "debt-to-income ratio 43 percent", "as_of": "2019-06-01"}).json()
    assert not body["abstained"] and [x["id"] for x in body["citations"]] == ["S1", "S2"]
    high = client_for(corpus, ExtractiveAnswerer(min_score=1e9))
    assert high.post("/api/ask", json={"question": "debt-to-income", "as_of": "2019-06-01"}).json()["abstained"]


def test_source_urls():
    on = date(2024, 6, 1)
    assert source_url("1026.19(e)(1)(iii)(A)", "1026", on).endswith("section-1026.19#p-1026.19(e)(1)(iii)(A)")
    assert source_url("Appendix H to Part 1026, H-9, Your Right To Cancel", "1026", on).endswith(
        "part-1026/appendix-Appendix%20H%20to%20Part%201026")
    assert "appendix-Supplement%20I%20to%20Part%201005" in source_url("Comment 11(c)-2", "1005", on)


def test_claude_answerer_request_and_parsing_through_the_sdk():
    """The real SDK call, against a mock transport: request shape in, structured JSON out."""
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")
    sent = {}

    def handler(request):
        sent["body"] = json.loads(request.content)
        sent["beta"] = request.headers.get("anthropic-beta", "")
        payload = {"abstain": False, "abstain_reason": "", "answer": "Within three business days [S1].",
                   "citations": ["S1"]}
        return httpx2.Response(200, json={
            "id": "msg_test", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": [{"type": "text", "text": json.dumps(payload)}], "stop_reason": "end_turn",
            "stop_sequence": None, "usage": {"input_tokens": 10, "output_tokens": 10}})

    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)), max_retries=0)
    src = [SourceText("S1", "1026.19(e)(1)(iii)(A)", "1026", "§ 1026.19", date(2017, 1, 3), None,
                      "not later than the third business day after the creditor receives the application", 3.2)]
    d = ClaudeAnswerer(client=client).draft("When is the Loan Estimate due?", date(2024, 6, 1), src)
    assert d.citations == ["S1"] and not d.abstain and d.model == "claude-opus-5-5"
    b = sent["body"]
    assert b["model"] == "claude-opus-5-5" and b["fallbacks"] == "default"
    assert "server-side-fallback-2026-07-01" in sent["beta"]
    assert b["output_config"]["format"]["type"] == "json_schema" and b["output_config"]["effort"] == "medium"
    user = b["messages"][0]["content"]
    assert "As-of date: 2024-06-01" in user and "[S1] 1026.19(e)(1)(iii)(A)" in user
    assert "thinking" not in b and "temperature" not in b


def test_claude_refusal_becomes_an_abstention():
    anthropic = pytest.importorskip("anthropic")
    httpx2 = pytest.importorskip("httpx2")

    def handler(request):
        return httpx2.Response(200, json={
            "id": "msg_r", "type": "message", "role": "assistant", "model": "claude-opus-5-5", "content": [],
            "stop_reason": "refusal", "stop_sequence": None, "stop_details": {"type": "refusal", "category": None,
                                                                              "explanation": None},
            "usage": {"input_tokens": 1, "output_tokens": 0}})

    client = anthropic.Anthropic(api_key="test", http_client=anthropic.DefaultHttpxClient(
        transport=httpx2.MockTransport(handler)), max_retries=0)
    d = ClaudeAnswerer(client=client).draft("q", date(2024, 6, 1), [])
    assert d.abstain and d.stop_reason == "refusal"
