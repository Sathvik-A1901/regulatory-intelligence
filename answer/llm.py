"""Answer writers: Claude (the real one) and an extractive fallback that needs no API key.

Both take the question, the as-of date, the numbered sources in force on that date ([S#]) and, when the
corpus has them, the earlier versions of those provisions ([P#]). They return a Draft that says what is in
effect and, separately, what the rule was before. Neither is trusted: answer.pipeline checks every citation
against the passages it actually sent and abstains when an answer cites nothing it was given.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"


@dataclass
class SourceText:
    id: str  # 'S1', 'S2', ... (in force on the as-of date) or 'P1', 'P2', ... (an earlier version)
    citation: str
    part: str
    heading: str
    valid_from: date
    valid_to: date | None
    text: str
    score: float
    of: str = ""  # for an earlier version: the id of the in-force passage it preceded
    access_class: str = "public"  # public regulation text, or an internal document's class
    context: str = ""  # heading path: section > paragraph headings ("... > (f)(1)(ii) Timing > (A) In general")
    aliases: list[str] = field(default_factory=list)  # forms this part refers to: ['Closing Disclosure']
    sample: bool = False  # quotes sample wording ("XYZ Bank may disclose: '...insured up to $250,000...'")
    other_law: list[str] = field(default_factory=list)  # other laws it names: ['Regulation C', '12 CFR part 1003']
    covers: list[str] = field(default_factory=list)  # list items appended to a lead-in passage ('1026.32(a)(1)(i)(A)')


@dataclass
class Draft:
    answer: str  # what is in effect on the as-of date, citing S# ids
    citations: list[str] = field(default_factory=list)
    previously: str = ""  # what the rule was before, citing P# ids
    previous_citations: list[str] = field(default_factory=list)
    lookups: list[str] = field(default_factory=list)  # when abstaining: citations / phrases that would find more
    outside_scope: bool = False  # the question is about another law (HMDA, FDIC insurance, ...): no lookups
    abstain: bool = False
    abstain_reason: str = ""
    model: str = ""
    stop_reason: str = ""


class WriterUnavailable(RuntimeError):
    """The Claude API could not be used (no credits, bad key, rate limit, network). `reason` is user-facing."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def unavailable_reason(exc) -> str:
    """A short, user-facing reason for a Claude API failure. Never includes the key."""
    import anthropic

    msg = str(getattr(exc, "message", "") or exc).lower()
    if "credit balance" in msg:
        return "the Anthropic account has no API credits"
    if isinstance(exc, anthropic.AuthenticationError):
        return "the API key was rejected"
    if isinstance(exc, anthropic.PermissionDeniedError):
        return "the API key is not allowed to use this model"
    if isinstance(exc, anthropic.RateLimitError):
        return "the Claude API is rate limiting requests"
    if isinstance(exc, anthropic.APIConnectionError):
        return "the Claude API could not be reached"
    if isinstance(exc, anthropic.APIStatusError):
        return f"the Claude API returned an error (HTTP {exc.status_code})"
    return "the Claude API call failed"


def call_claude(fn):
    """Run one Claude API call; turn any API failure into WriterUnavailable."""
    import anthropic

    try:
        return fn()
    except anthropic.APIError as exc:
        raise WriterUnavailable(unavailable_reason(exc)) from exc


class Answerer(Protocol):
    mode: str

    def draft(self, question: str, as_of: date, sources: list[SourceText],
              history: list[SourceText] | None = None) -> Draft: ...


SYSTEM_PROMPT = """\
You answer questions about three CFPB regulations: Regulation Z (12 CFR 1026, Truth in Lending), \
Regulation B (12 CFR 1002, Equal Credit Opportunity) and Regulation E (12 CFR 1005, Electronic Fund \
Transfers), including their official interpretations (Supplement I). Each question comes with an as-of \
date and with numbered source passages [S1], [S2], ...: the regulation text in force on that date, \
retrieved for you. Some come with earlier versions [P1], [P2], ...: the same provision as it read before \
it last changed, each with the dates it was in force.

Rules:
- Answer only from the passages. Do not use outside knowledge of the law, even if you are sure of it.
- `answer` says what is in effect on the as-of date: the rule first, then the conditions or exceptions the \
passages give. End every sentence with the id of the [S#] passage that supports it, in square brackets \
(e.g. "... before consummation [S3]."); every sentence needs its own marker, and each sentence is checked \
against the passages it marks. List those ids in `citations`. When the in-force text took effect after \
2017-01-03, say since when (for example "Since March 1, 2021, ...").
- `previously` says what the rule was before that: what changed and on what date, in one or two sentences \
(for example "Before March 1, 2021, the limit was ... [P1]."). Cite only [P#] passages there and list them \
in `previous_citations`. Leave both empty when no earlier version is given or when the earlier versions do \
not bear on the question. Never present an earlier version as the current rule.
- Abstain (abstain = true, answer = "") when the passages do not contain the answer, when the question is \
about law outside these three regulations, or when the rule asked about was not in force on the as-of date. \
In `abstain_reason`, say plainly what is missing (for example, which regulation or CFR part the question \
needs), without answering from memory.
- A question about what another law requires (for example HMDA / Regulation C, RESPA / Regulation X, FDIC \
deposit insurance, NCUA or SEC rules) is outside these regulations even when a passage mentions that law: \
abstain and set `outside_scope` = true. Passages marked MENTIONS OTHER LAW say what Regulation Z, B or E \
requires in connection with that law; use them only for that.
- Passages marked CONTAINS SAMPLE WORDING quote how a disclosure may be phrased. The rest of such a passage is \
a normal source, but never state something that appears only inside the quoted sample (an amount, a coverage \
limit, a promise to the consumer) as a rule.
- `lookups`: only when you abstain because a passage of Regulation Z, B or E seems to be missing from what you \
were given, list up to three things that would find it: exact citations (for example "1026.19(f)(1)(ii)(A)") \
or short search phrases in the regulation's own wording. They are used to retrieve more passages, which you \
will then see. Leave it empty when you answer, and when the question is outside these regulations.
- Passages marked INTERNAL DOCUMENT are the institution's own procedures or findings, not law. When you use \
one, say so ("Example Bank's procedure ...") and keep it apart from what the regulation requires; when the \
procedure is stricter than the regulation, say that.
- Keep both fields short and direct. Plain sentences, no headings."""

DRAFT_SCHEMA = {
    "type": "object",
    "properties": {
        "abstain": {"type": "boolean"},
        "abstain_reason": {"type": "string"},
        "answer": {"type": "string"},
        "citations": {"type": "array", "items": {"type": "string"}},
        "previously": {"type": "string"},
        "previous_citations": {"type": "array", "items": {"type": "string"}},
        "lookups": {"type": "array", "items": {"type": "string"}},
        "outside_scope": {"type": "boolean"},
    },
    "required": ["abstain", "abstain_reason", "answer", "citations", "previously", "previous_citations",
                 "lookups", "outside_scope"],
    "additionalProperties": False,
}


def render_sources(sources: list[SourceText]) -> str:
    out = []
    for s in sources:
        until = s.valid_to.isoformat() if s.valid_to else "still in force"
        what = f"earlier version of [{s.of}]; " if s.of else ""
        if s.access_class != "public":
            what += f"INTERNAL DOCUMENT, {s.access_class}; "
        also = f"\nForms this part of the section refers to: {', '.join(s.aliases)}." if s.aliases else ""
        if s.sample:
            also += ("\nCONTAINS SAMPLE WORDING: the text in quotation marks shows how a disclosure may be phrased "
                     "and is not a rule; the rest of the passage is.")
        if s.other_law:
            also += f"\nMENTIONS OTHER LAW: {', '.join(s.other_law)} (not part of Regulations Z, B or E)."
        out.append(f"[{s.id}] {s.citation} ({what}{s.heading}; in force {s.valid_from.isoformat()} to {until})"
                   f"{also}\n{s.text}")
    return "\n\n".join(out)


def has_claude_credentials() -> bool:
    """True when the SDK can find a credential the simple way (env var). Other sources are not probed."""
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


_GROUPED = re.compile(r"\[\s*([SP]\d+(?:\s*[,;]\s*[SP]\d+)+)\s*\]")


def split_grouped(text: str) -> str:
    """'[S3, S1]' -> '[S3] [S1]': some models group ids in one bracket; checks and the UI expect one per bracket."""
    return _GROUPED.sub(lambda m: " ".join(f"[{x.strip()}]" for x in re.split(r"[,;]", m.group(1))), text)


def user_prompt(question: str, as_of: date, sources: list[SourceText], history: list[SourceText] | None) -> str:
    """The writer's user message, the same for every LLM provider."""
    on = as_of.isoformat()
    user = (f"As-of date: {on}\n\nQuestion: {question}\n\n"
            f"Source passages in force on {on}:\n\n{render_sources(sources) if sources else '(none retrieved)'}")
    if history:
        user += f"\n\nEarlier versions (not in force on {on}; for `previously` only):\n\n{render_sources(history)}"
    return user


def draft_from(data: dict, model: str, stop_reason: str) -> Draft:
    """A Draft from the writer's JSON (DRAFT_SCHEMA), whichever provider produced it."""
    return Draft(answer=data.get("answer", ""), citations=list(data.get("citations", [])),
                 previously=data.get("previously", ""), previous_citations=list(data.get("previous_citations", [])),
                 lookups=[x for x in data.get("lookups", []) if isinstance(x, str) and x.strip()][:3],
                 outside_scope=bool(data.get("outside_scope", False)),
                 abstain=bool(data.get("abstain", False)), abstain_reason=data.get("abstain_reason", ""),
                 model=model, stop_reason=stop_reason)


class ClaudeAnswerer:
    """Claude writes the answer as JSON (structured output); refusals fall back server-side."""

    mode = "claude"
    provider = "Claude"

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "medium", client=None):
        import anthropic

        self.client = client or anthropic.Anthropic()
        self.model = model
        self.effort = effort

    def draft(self, question: str, as_of: date, sources: list[SourceText],
              history: list[SourceText] | None = None) -> Draft:
        user = user_prompt(question, as_of, sources, history)
        response = call_claude(lambda: self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=SYSTEM_PROMPT,
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": DRAFT_SCHEMA}},
            messages=[{"role": "user", "content": user}],
        ))
        if response.stop_reason == "refusal":
            return Draft(answer="", abstain=True, abstain_reason="The model declined to answer this question.",
                         model=response.model, stop_reason="refusal")
        text = next((b.text for b in response.content if b.type == "text"), "")
        if response.stop_reason == "max_tokens" or not text:
            return Draft(answer="", abstain=True, abstain_reason="The model did not return a complete answer.",
                         model=response.model, stop_reason=str(response.stop_reason))
        return draft_from(json.loads(text), response.model, str(response.stop_reason))


class ExtractiveAnswerer:
    """No LLM: quotes the best passages. Abstains when the top reranker score is below `min_score`.

    For running without an API key (tests, CI, a demo on a machine with no credentials). It cannot
    reason across passages or explain them; it shows what retrieval found, cited, and quotes the version
    the top passage replaced, if there is one.
    """

    mode = "extractive (no LLM)"

    def __init__(self, min_score: float = 0.0, quote: int = 2):
        self.min_score = min_score
        self.quote = quote

    def draft(self, question: str, as_of: date, sources: list[SourceText],
              history: list[SourceText] | None = None) -> Draft:
        if not sources or sources[0].score < self.min_score:
            return Draft(answer="", abstain=True,
                         abstain_reason="No passage in Regulations Z, B or E in force on that date matches the "
                                        "question closely enough to answer it.")
        top = sources[: self.quote]
        answer = " ".join(f"{s.citation}: {s.text.strip()} [{s.id}]" for s in top)
        prior = [h for h in (history or []) if h.of == top[0].id and h.valid_to][:1]
        previously = " ".join(f"Before {h.valid_to.isoformat()}, {h.citation} read: {h.text.strip()} [{h.id}]"
                              for h in prior)
        return Draft(answer=answer, citations=[s.id for s in top], previously=previously,
                     previous_citations=[h.id for h in prior], model="extractive")
