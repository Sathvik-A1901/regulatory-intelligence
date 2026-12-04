"""A local model through Ollama as the answer writer, explainer and sentence checker (no API key, no quota).

Same prompts, same JSON schemas, same citation and sentence checks as the Claude and Gemini classes: only the
transport differs. Ollama's /api/chat takes the JSON schema in `format` and constrains the output to it.

    ollama pull llama3.2
    REGINTEL_ANSWERER=ollama  REGINTEL_OLLAMA_MODEL=llama3.2  python -m api

OLLAMA_HOST (default http://127.0.0.1:11434) says where Ollama runs. Any failure (Ollama not running, model not
pulled, timeout) becomes WriterUnavailable, so the service falls back to the no-LLM mode with a notice.

The context window is set explicitly: Ollama's default (a few thousand tokens) silently cuts off a prompt with
eight or more regulation passages and their earlier versions.
"""

from __future__ import annotations

import json
import os
from datetime import date

import httpx

from answer.explain import EXPLAIN_SCHEMA, EXPLAIN_SYSTEM, Summary, context_of, explain_prompt, summary_from
from answer.llm import DRAFT_SCHEMA, SYSTEM_PROMPT, Draft, SourceText, WriterUnavailable, draft_from, user_prompt

DEFAULT_OLLAMA_MODEL = "llama3.2"
NUM_CTX = 16384


def ollama_host() -> str:
    host = os.environ.get("OLLAMA_HOST", "http://127.0.0.1:11434")
    return host if host.startswith("http") else f"http://{host}"


class _Ollama:
    provider = "Ollama"

    def __init__(self, model: str | None = None, host: str | None = None, client: httpx.Client | None = None,
                 timeout: float = 300):
        self.model = model or os.environ.get("REGINTEL_OLLAMA_MODEL") or DEFAULT_OLLAMA_MODEL
        self.host = (host or ollama_host()).rstrip("/")
        self.client = client or httpx.Client(timeout=timeout)

    def generate(self, system: str, user: str, schema: dict) -> tuple[dict | None, str]:
        """(parsed JSON or None, done reason). Raises WriterUnavailable when Ollama cannot answer."""
        body = {"model": self.model, "stream": False, "format": schema,
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
                "options": {"temperature": 0, "num_ctx": NUM_CTX}}
        try:
            r = self.client.post(f"{self.host}/api/chat", json=body)
        except httpx.TimeoutException as exc:
            raise WriterUnavailable(f"the local model ({self.model}) did not answer in time") from exc
        except httpx.HTTPError as exc:
            raise WriterUnavailable(f"Ollama is not running at {self.host}") from exc
        if r.status_code == 404:
            raise WriterUnavailable(f"the model {self.model} is not pulled (run: ollama pull {self.model})")
        if r.status_code != 200:
            raise WriterUnavailable(f"Ollama returned an error (HTTP {r.status_code})")
        data = r.json()
        done = str(data.get("done_reason") or "stop")
        text = (data.get("message") or {}).get("content", "")
        if done not in ("stop", "") or not text:
            return None, done or "empty"
        try:
            return json.loads(text), done
        except json.JSONDecodeError:
            return None, "invalid_json"


class OllamaAnswerer(_Ollama):
    mode = "ollama"

    def draft(self, question: str, as_of: date, sources: list[SourceText],
              history: list[SourceText] | None = None) -> Draft:
        data, done = self.generate(SYSTEM_PROMPT, user_prompt(question, as_of, sources, history), DRAFT_SCHEMA)
        if data is None:
            return Draft(answer="", abstain=True, abstain_reason="The model did not return a complete answer.",
                         model=self.model, stop_reason=done)
        return draft_from(data, self.model, done)


class OllamaVerifier(_Ollama):
    mode = "ollama"

    def judge(self, question: str, items: list[dict]) -> list[dict]:
        from answer.verify import VERIFY_SCHEMA, VERIFY_SYSTEM, verify_prompt

        data, _ = self.generate(VERIFY_SYSTEM, verify_prompt(question, items), VERIFY_SCHEMA)
        return (data or {}).get("verdicts", [])


class OllamaExplainer(_Ollama):
    mode = "ollama"

    def explain(self, answer, as_of: date) -> Summary:
        user, cited = explain_prompt(answer, as_of)
        context = context_of(answer, as_of)
        data, _ = self.generate(EXPLAIN_SYSTEM, user, EXPLAIN_SCHEMA)
        if data is None:
            return Summary(mode=self.mode, context=context)  # the checked answer still stands on its own
        return summary_from(data, self.mode, context, cited)
