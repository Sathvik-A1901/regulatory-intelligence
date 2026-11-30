"""Answer writers: Claude (the real one) and an extractive fallback that needs no API key.

Both take the question, the as-of date and the numbered sources, and return a Draft. Neither is trusted:
answer.pipeline checks every citation against the sources it actually sent and abstains when a draft
cites nothing it was given.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class SourceText:
    id: str  # 'S1', 'S2', ... as shown to the model
    citation: str
    part: str
    heading: str
    valid_from: date
    valid_to: date | None
    text: str
    score: float


@dataclass
class Draft:
    answer: str
    citations: list[str] = field(default_factory=list)  # source ids
    abstain: bool = False
    abstain_reason: str = ""
    model: str = ""
    stop_reason: str = ""


class Answerer(Protocol):
    mode: str

    def draft(self, question: str, as_of: date, sources: list[SourceText]) -> Draft: ...


SYSTEM_PROMPT = """\
You answer questions about three CFPB regulations: Regulation Z (12 CFR 1026, Truth in Lending), \
Regulation B (12 CFR 1002, Equal Credit Opportunity) and Regulation E (12 CFR 1005, Electronic Fund \
Transfers), including their official interpretations (Supplement I). Each question comes with an as-of \
date and with numbered source passages: the regulation text as it read on that date, retrieved for you.

Rules:
- Answer only from the source passages. Do not use outside knowledge of the law, even if you are sure of it.
- Cite every statement with the id of the passage that supports it, in square brackets, e.g. [S2]. \
List every id you cite in `citations`.
- The as-of date matters: the passages are the text in force on that date. Answer for that date, and say \
so when the answer depends on it.
- Abstain (abstain = true, answer = "") when the passages do not contain the answer, when the question is \
about law outside these three regulations, or when the rule asked about was not in force on the as-of date. \
In `abstain_reason`, say plainly what is missing (for example, which regulation or CFR part the question \
needs), without answering from memory.
- Keep the answer short and direct: the rule first, then the conditions or exceptions the passages give. \
Plain sentences, no headings."""

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "abstain": {"type": "boolean"},
        "abstain_reason": {"type": "string"},
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["abstain", "abstain_reason", "answer", "citations"],
    "additionalProperties": False,
}


def render_sources(sources: list[SourceText]) -> str:
    out = []
    for s in sources:
        until = s.valid_to.isoformat() if s.valid_to else "still in force"
        out.append(f"[{s.id}] {s.citation} ({s.heading}; in force {s.valid_from.isoformat()} to {until})\n{s.text}")
    return "\n\n".join(out)


def has_claude_credentials() -> bool:
    """True when the SDK can find a credential the simple way (env var). Other sources are not probed."""
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


class ClaudeAnswerer:
    """Claude writes the answer as JSON (structured output); refusals fall back server-side."""

    mode = "claude"

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "medium", client=None):
        import anthropic

        self.client = client or anthropic.Anthropic()
        self.model = model
        self.effort = effort

    def draft(self, question: str, as_of: date, sources: list[SourceText]) -> Draft:
        user = (f"As-of date: {as_of.isoformat()}\n\nQuestion: {question}\n\n"
                f"Source passages:\n\n{render_sources(sources) if sources else '(none retrieved)'}")
        response = self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=SYSTEM_PROMPT,
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": DRAFT_SCHEMA}},
            messages=[{"role": "user", "content": user}],
        )
        if response.stop_reason == "refusal":
            return Draft(answer="", abstain=True, abstain_reason="The model declined to answer this question.",
                         model=response.model, stop_reason="refusal")
        text = next((b.text for b in response.content if b.type == "text"), "")
        if response.stop_reason == "max_tokens" or not text:
            return Draft(answer="", abstain=True, abstain_reason="The model did not return a complete answer.",
                         model=response.model, stop_reason=str(response.stop_reason))
        data = json.loads(text)
        return Draft(answer=data["answer"], citations=list(data["citations"]), abstain=bool(data["abstain"]),
                     abstain_reason=data["abstain_reason"], model=response.model,
                     stop_reason=str(response.stop_reason))


class ExtractiveAnswerer:
    """No LLM: quotes the best passages. Abstains when the top reranker score is below `min_score`.

    For running without an API key (tests, CI, a demo on a machine with no credentials). It cannot
    reason across passages or explain them; it shows what retrieval found, cited.
    """

    mode = "extractive (no LLM)"

    def __init__(self, min_score: float = 0.0, quote: int = 2):
        self.min_score = min_score
        self.quote = quote

    def draft(self, question: str, as_of: date, sources: list[SourceText]) -> Draft:
        if not sources or sources[0].score < self.min_score:
            return Draft(answer="", abstain=True,
                         abstain_reason="No passage in Regulations Z, B or E in force on that date matches the "
                                        "question closely enough to answer it.")
        top = sources[: self.quote]
        answer = " ".join(f"{s.citation}: {s.text.strip()} [{s.id}]" for s in top)
        return Draft(answer=answer, citations=[s.id for s in top], model="extractive")
