"""Gemini writer and explainer against a mock transport: no network, no key."""

import json
from datetime import date

import httpx
import pytest

from answer.explain import ContextExplainer
from answer.gemini import GeminiAnswerer, GeminiExplainer, to_gemini_schema
from answer.llm import DRAFT_SCHEMA, ExtractiveAnswerer, SourceText, WriterUnavailable
from answer.pipeline import AnswerService
from evals.run_suite import smoke_corpus
from retrieval.bm25 import BM25Retriever

SRC = [SourceText("S1", "1026.19(e)(1)(iii)(A)", "1026", "§ 1026.19", date(2017, 1, 3), None,
                  "not later than the third business day after the creditor receives the application", 3.0)]
DRAFT = {"abstain": False, "abstain_reason": "", "answer": "Within three business days [S1, S9].",
         "citations": ["S1"], "previously": "", "previous_citations": []}


def ok(payload):
    return httpx.Response(200, json={"candidates": [{"finishReason": "STOP",
                                                     "content": {"parts": [{"text": json.dumps(payload)}]}}]})


def client(routes, seen):
    """routes: model name -> response (or exception class) returned for that model."""
    def handler(request):
        model = request.url.path.split("/models/")[1].split(":")[0]
        seen.append((model, request.headers.get("x-goog-api-key"), json.loads(request.content)))
        out = routes[model]
        if isinstance(out, type) and issubclass(out, Exception):
            raise out("boom", request=request)
        return out
    return httpx.Client(transport=httpx.MockTransport(handler), headers={"x-goog-api-key": "k"})


def busy():
    return httpx.Response(503, json={"error": {"status": "UNAVAILABLE", "message": "high demand"}})


def test_overloaded_and_slow_models_are_skipped_and_the_working_one_moves_first():
    seen = []
    routes = {"a": busy(), "b": httpx.ReadTimeout, "c": ok(DRAFT)}
    w = GeminiAnswerer(models=["a", "b", "c"], key="k", client=client(routes, seen))
    d = w.draft("When is the Loan Estimate due?", date(2024, 6, 1), SRC)
    assert [m for m, _, _ in seen] == ["a", "b", "c"] and w.model == "c" and d.model == "c"
    assert w.models[0] == "c"  # next call goes straight to the model that answered
    seen.clear()
    w.draft("again", date(2024, 6, 1), SRC)
    assert [m for m, _, _ in seen] == ["c"]


def test_request_shape_key_in_header_and_schema_gemini_can_take():
    seen = []
    GeminiAnswerer(models=["c"], key="k", client=client({"c": ok(DRAFT)}, seen)).draft("q", date(2024, 6, 1), SRC)
    _, key, body = seen[0]
    assert key == "k"
    assert "Source passages in force on 2024-06-01" in body["contents"][0]["parts"][0]["text"]
    assert body["systemInstruction"]["parts"][0]["text"].startswith("You answer questions")
    schema = body["generationConfig"]["responseSchema"]
    assert "additionalProperties" not in json.dumps(schema) and schema["propertyOrdering"][0] == "abstain"
    assert to_gemini_schema(DRAFT_SCHEMA)["required"] == DRAFT_SCHEMA["required"]


def test_rejected_key_stops_at_once_with_a_clear_reason():
    seen = []
    bad = httpx.Response(400, json={"error": {"status": "INVALID_ARGUMENT", "message": "API key not valid."}})
    w = GeminiAnswerer(models=["a", "b"], key="k", client=client({"a": bad, "b": ok(DRAFT)}, seen))
    with pytest.raises(WriterUnavailable) as exc:
        w.draft("q", date(2024, 6, 1), SRC)
    assert exc.value.reason == "the Gemini API key was rejected" and len(seen) == 1


def test_grouped_citations_are_split_and_checked():
    seen = []
    svc = AnswerService(BM25Retriever(smoke_corpus()),
                        GeminiAnswerer(models=["c"], key="k", client=client({"c": ok(DRAFT)}, seen)), k=3)
    out = svc.ask("third business day application Loan Estimate", date(2024, 6, 1))
    assert [c.id for c in out.citations] == ["S1"] and "S9" in out.dropped_citations
    assert "[S1]" in out.answer and "S9" not in out.answer


def test_all_models_overloaded_falls_back_with_a_gemini_notice():
    seen = []
    c = client({"a": busy(), "b": busy()}, seen)
    svc = AnswerService(BM25Retriever(smoke_corpus()), GeminiAnswerer(models=["a", "b"], key="k", client=c), k=3,
                        explainer=GeminiExplainer(models=["a", "b"], key="k", client=c),
                        fallback_answerer=ExtractiveAnswerer(), fallback_explainer=ContextExplainer())
    out = svc.ask("third business day application Loan Estimate", date(2024, 6, 1))
    assert out.mode == "extractive (no LLM)"
    assert out.notice == "Gemini unavailable (the Gemini models are overloaded right now); answered without an LLM."
    assert out.summary.mode == "context (no LLM)"


def test_no_key_is_reported_not_crashed(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    with pytest.raises(WriterUnavailable, match="no Gemini API key"):
        GeminiAnswerer(models=["a"])



def test_key_with_trailing_newline_is_stripped(monkeypatch):
    from answer.gemini import gemini_key

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "abc123\r\n")
    assert gemini_key() == "abc123"
    monkeypatch.setenv("GEMINI_API_KEY", "  \n")
    assert gemini_key() is None
