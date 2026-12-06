"""Google Gemini as the answer writer and explainer (REST via httpx; no extra dependency).

Same prompts, same JSON shapes, same citation checks as the Claude classes: only the transport differs.
The key is read from GEMINI_API_KEY (or GOOGLE_API_KEY) and sent in the x-goog-api-key header, never in a
URL. Any API failure becomes WriterUnavailable, so the service falls back to the no-LLM mode with a notice.

    REGINTEL_ANSWERER=gemini  REGINTEL_GEMINI_MODEL=gemini-3.5-flash  python -m api
"""

from __future__ import annotations

import json
import os
from datetime import date

import httpx

from answer.explain import EXPLAIN_SCHEMA, EXPLAIN_SYSTEM, Summary, context_of, explain_prompt, summary_from
from answer.llm import DRAFT_SCHEMA, SYSTEM_PROMPT, Draft, SourceText, WriterUnavailable, draft_from, user_prompt

API = "https://generativelanguage.googleapis.com/v1beta"
# Tried in order: the next one is used when a model is overloaded (503), rate limited (429) or not available
# to this key (404). REGINTEL_GEMINI_MODEL, if set, goes first. Measured 2026-11-30: 3.5-flash and 3.8-flash
# were returning 503 "high demand"; 3.1-flash-lite answered in about 2 s.
DEFAULT_GEMINI_MODELS = ["gemini-3.5-flash", "gemini-3.8-flash", "gemini-3.1-flash-lite"]
TRY_NEXT = {404, 429, 500, 503}


def gemini_key() -> str | None:
    # Stripped: a key stored with a trailing newline (e.g. piped into Secret Manager from PowerShell) is not a valid
    # header value, and httpx would fail before sending anything.
    key = (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY") or "").strip()
    return key or None


def to_gemini_schema(schema: dict) -> dict:
    """JSON Schema -> the OpenAPI subset Gemini's responseSchema takes (no additionalProperties)."""
    out = {k: v for k, v in schema.items() if k not in ("additionalProperties",)}
    if "properties" in out:
        out["properties"] = {k: to_gemini_schema(v) for k, v in out["properties"].items()}
        out["propertyOrdering"] = list(schema["properties"])
    if "items" in out:
        out["items"] = to_gemini_schema(out["items"])
    return out


def _reason(r: httpx.Response) -> str:
    try:
        err = r.json().get("error", {})
    except ValueError:
        err = {}
    msg, status = str(err.get("message", "")).lower(), err.get("status", "")
    if "api key not valid" in msg or status == "UNAUTHENTICATED" or r.status_code == 401:
        return "the Gemini API key was rejected"
    if r.status_code == 503 or status == "UNAVAILABLE":
        return "the Gemini models are overloaded right now"
    if r.status_code == 429 or status == "RESOURCE_EXHAUSTED":
        return "the Gemini API quota is used up or rate limited"
    if r.status_code == 403 or status == "PERMISSION_DENIED":
        return "the Gemini API key is not allowed to use this model"
    if r.status_code == 404:
        return "the Gemini model was not found"
    return f"the Gemini API returned an error (HTTP {r.status_code})"


class _Gemini:
    provider = "Gemini"

    def __init__(self, models: list[str] | None = None, key: str | None = None, client: httpx.Client | None = None):
        first = os.environ.get("REGINTEL_GEMINI_MODEL")
        self.models = models or list(dict.fromkeys([*([first] if first else []), *DEFAULT_GEMINI_MODELS]))
        self.model = self.models[0]  # the model that answered last
        key = key or gemini_key()
        if not key:
            raise WriterUnavailable("no Gemini API key is set")
        self.client = client or httpx.Client(timeout=30, headers={"x-goog-api-key": key})

    def _post(self, body: dict) -> httpx.Response:
        """Try each model in turn; stop at the first answer or the first error that another model won't fix.

        A model that answers moves to the front, so later calls skip models that were just overloaded.
        A timeout counts like an overload (try the next model); a connection failure stops at once.
        """
        last, reason = None, "the Gemini API could not be reached"
        for model in list(self.models):
            try:
                r = self.client.post(f"{API}/models/{model}:generateContent", json=body)
            except httpx.TimeoutException:
                reason = "the Gemini models are not responding in time"
                continue
            except httpx.HTTPError as exc:
                raise WriterUnavailable("the Gemini API could not be reached") from exc
            if r.status_code == 200:
                self.model = model
                self.models.remove(model)
                self.models.insert(0, model)
                return r
            last = r
            if r.status_code not in TRY_NEXT:
                break
        raise WriterUnavailable(_reason(last) if last is not None else reason)

    def generate(self, system: str, user: str, schema: dict) -> tuple[dict | None, str]:
        """(parsed JSON or None, finish reason). Raises WriterUnavailable on any API or network failure."""
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"responseMimeType": "application/json", "responseSchema": to_gemini_schema(schema)},
        }
        data = self._post(body).json()
        if data.get("promptFeedback", {}).get("blockReason"):
            return None, "blocked"
        cand = (data.get("candidates") or [{}])[0]
        finish = str(cand.get("finishReason", ""))
        text = "".join(p.get("text", "") for p in cand.get("content", {}).get("parts", []) if not p.get("thought"))
        if finish not in ("STOP", "") or not text:
            return None, finish or "empty"
        try:
            return json.loads(text), finish
        except json.JSONDecodeError:
            return None, "invalid_json"


class GeminiAnswerer(_Gemini):
    mode = "gemini"

    def draft(self, question: str, as_of: date, sources: list[SourceText],
              history: list[SourceText] | None = None) -> Draft:
        data, finish = self.generate(SYSTEM_PROMPT, user_prompt(question, as_of, sources, history), DRAFT_SCHEMA)
        if data is None:
            why = "The model declined to answer this question." if finish in ("blocked", "SAFETY") else \
                "The model did not return a complete answer."
            return Draft(answer="", abstain=True, abstain_reason=why, model=self.model, stop_reason=finish)
        return draft_from(data, self.model, finish)


class GeminiVerifier(_Gemini):
    mode = "gemini"

    def judge(self, question: str, items: list[dict]) -> list[dict]:
        from answer.verify import VERIFY_SCHEMA, VERIFY_SYSTEM, verify_prompt

        data, _ = self.generate(VERIFY_SYSTEM, verify_prompt(question, items), VERIFY_SCHEMA)
        return (data or {}).get("verdicts", [])


class GeminiExplainer(_Gemini):
    mode = "gemini"

    def explain(self, answer, as_of: date) -> Summary:
        user, cited = explain_prompt(answer, as_of)
        context = context_of(answer, as_of)
        data, _ = self.generate(EXPLAIN_SYSTEM, user, EXPLAIN_SCHEMA)
        if data is None:
            return Summary(mode=self.mode, context=context)  # the checked answer still stands on its own
        return summary_from(data, self.mode, context, cited)
