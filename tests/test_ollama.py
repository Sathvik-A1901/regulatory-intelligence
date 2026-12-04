"""The Ollama provider: request shape, JSON parsing, every failure mapped to WriterUnavailable (no server)."""

from __future__ import annotations

import json
from datetime import date

import httpx
import pytest

from answer.llm import DRAFT_SCHEMA, SourceText, WriterUnavailable
from answer.ollama import NUM_CTX, OllamaAnswerer, OllamaVerifier


def client(handler) -> httpx.Client:
    return httpx.Client(transport=httpx.MockTransport(handler))


def reply(content: dict | str, done: str = "stop", status: int = 200):
    text = content if isinstance(content, str) else json.dumps(content)
    return lambda req: httpx.Response(status, json={"message": {"content": text}, "done_reason": done})


SOURCES = [SourceText(id="S1", citation="1026.23(a)(3)", part="1026", heading="Right of rescission",
                      valid_from=date(2021, 1, 1), valid_to=None, score=1.0,
                      text="The consumer may rescind until midnight of the third business day.")]


def test_request_carries_schema_context_window_and_model():
    seen = {}

    def handler(req: httpx.Request):
        seen.update(json.loads(req.content))
        seen["url"] = str(req.url)
        return reply({"abstain": False, "abstain_reason": "", "answer": "Three business days [S1].",
                      "citations": ["S1"], "previously": "", "previous_citations": [], "lookups": [],
                      "outside_scope": False})(req)

    w = OllamaAnswerer(model="llama3", host="http://localhost:11434", client=client(handler))
    d = w.draft("How long to rescind?", date(2024, 1, 1), SOURCES)
    assert seen["url"] == "http://localhost:11434/api/chat"
    assert seen["model"] == "llama3" and seen["stream"] is False and seen["format"] == DRAFT_SCHEMA
    assert seen["options"]["num_ctx"] == NUM_CTX and seen["options"]["temperature"] == 0
    assert [m["role"] for m in seen["messages"]] == ["system", "user"]
    assert not d.abstain and d.answer.startswith("Three business days") and d.model == "llama3"


def test_truncated_or_invalid_output_abstains_instead_of_guessing():
    for handler in (reply({"answer": "cut"}, done="length"), reply("{not json")):
        d = OllamaAnswerer(client=client(handler)).draft("q", date(2024, 1, 1), SOURCES)
        assert d.abstain and d.answer == ""


@pytest.mark.parametrize("handler, words", [
    (lambda req: (_ for _ in ()).throw(httpx.ConnectError("refused")), "not running"),
    (lambda req: (_ for _ in ()).throw(httpx.ReadTimeout("slow")), "in time"),
    (lambda req: httpx.Response(404, json={"error": "model not found"}), "ollama pull"),
    (lambda req: httpx.Response(500, json={"error": "boom"}), "HTTP 500"),
])
def test_failures_become_writer_unavailable(handler, words):
    with pytest.raises(WriterUnavailable) as exc:
        OllamaAnswerer(client=client(handler)).draft("q", date(2024, 1, 1), SOURCES)
    assert words in exc.value.reason


def test_verifier_returns_verdicts_and_empty_on_bad_output():
    verdicts = [{"index": 0, "supported": True, "reason": "says so"}]
    v = OllamaVerifier(client=client(reply({"verdicts": verdicts})))
    assert v.judge("q", [{"index": 0, "sentence": "s", "passages": []}]) == verdicts
    assert OllamaVerifier(client=client(reply("nope"))).judge("q", []) == []
