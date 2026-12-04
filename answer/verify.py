"""Sentence-level grounding check: does each cited passage, on its own, support the sentence that cites it?

The citation check in answer.pipeline only proves a cited passage was retrieved. This step asks a second,
narrow question of an LLM for every sentence of the answer (and of `previously`): given only the passages
this sentence cites, is the sentence stated or directly implied by them? Unsupported sentences are removed
from what the user sees and listed with the reason; an answer with nothing supported left becomes an
abstention. One batched call per answer.

Seen live (2026-12-03): "receive the Closing Disclosure no later than three business days before
consummation" cited to 1026.19(f)(2)(ii), the rule for corrected disclosures. Retrieved, so it passed the
citation check; not the general rule (1026.19(f)(1)(ii)(A)), so it must fail this one.
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from typing import Protocol

from answer.llm import DEFAULT_MODEL, FALLBACK_BETA, call_claude, split_grouped

MARK = re.compile(r"\[([SP]\d+)\]")
_ABBREV = re.compile(r"\b(?:e\.g|i\.e|U\.S|No|Nos|Sec|v|vs|etc|Inc|Co|Corp|Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|"
                     r"Nov|Dec)\.$")


def split_sentences(text: str) -> list[str]:
    """Sentences, keeping each [S#]/[P#] marker with the sentence it closes ('... rule [S1].' or '... rule. [S1]')."""
    text = split_grouped(text.strip())
    if not text:
        return []
    parts, buf = [], ""
    for piece in re.split(r"(?<=[.!?])\s+", text):
        buf = f"{buf} {piece}".strip() if buf else piece
        if _ABBREV.search(buf):
            continue  # 'e.g.' and similar do not end a sentence
        parts.append(buf)
        buf = ""
    if buf:
        parts.append(buf)
    out: list[str] = []
    for p in parts:  # a sentence that starts with markers: they belong to the previous sentence
        m = re.match(r"^((?:\s*\[[SP]\d+\])+)\s*(.*)$", p)
        if m and out:
            out[-1] = f"{out[-1]} {m.group(1).strip()}"
            p = m.group(2)
        if out and not re.search(r"[A-Za-z0-9]", MARK.sub("", p)):  # e.g. ', [S3].': no words, only markers
            marks = " ".join(f"[{i}]" for i in MARK.findall(p))
            out[-1] = f"{out[-1]} {marks}".strip()
            continue
        if p.strip():
            out.append(p.strip())
    return out


@dataclass
class Verdict:
    sentence: str
    cited: list[str]
    supported: bool
    reason: str = ""
    part: str = "answer"  # "answer" (in effect) or "previously"


@dataclass
class Verification:
    mode: str
    checked: int = 0
    supported: int = 0
    removed: list[Verdict] = field(default_factory=list)
    verdicts: list[Verdict] = field(default_factory=list)
    status: str = "checked"  # checked | skipped (no LLM) | unavailable (verifier failed)
    note: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


class Verifier(Protocol):
    mode: str

    def judge(self, question: str, items: list[dict]) -> list[dict]: ...


VERIFY_SYSTEM = """\
You check whether statements are supported by regulation text. For each numbered statement you get only the \
passages that statement cites. Decide, for each one, whether those passages ALONE state or directly imply \
the statement.

Rules:
- supported = true only if every fact in the statement (rule, deadline, number, amount, date, party, \
condition, exception) appears in or follows directly from the cited passages. Background knowledge does not \
count, even if the statement is true.
- A statement that attributes a general rule to a passage that only covers a special case (an exception, a \
correction, a different transaction type) is NOT supported.
- Each passage shows its headings (section > paragraph > subparagraph) and, when there are any, the names of \
the forms that part of the section refers to (for example "Closing Disclosure"). Headings and names are part of \
the passage. Regulation text refers to forms by cross-reference ("the disclosures required under paragraph \
(f)(1)(i)"); when the passage refers to one named form, a statement that uses the form's name instead is \
supported. A paragraph headed "In general" \
states the general rule; one headed for a special case (corrections, timeshares, ...) does not.
- A passage marked MENTIONS OTHER LAW does not support a statement of what that other law requires; it \
supports only what this regulation says in connection with it.
- Judge the facts, not the wording: a plain-language paraphrase of the passage ("lender" for "creditor", \
"must receive" for "shall ensure that the consumer receives") is supported if it states the same rule.
- Passages marked INTERNAL DOCUMENT are the institution's own policy; a statement about that policy can be \
supported by them, a statement about what the law requires cannot.
- Each passage shows the dates it was in force. A statement about when a rule applied, took effect or changed \
is supported if those dates show it (for example, an earlier version in force until 2021-03-01 supports \
"Before March 1, 2021, ..."); the dates are part of the evidence.
- A statement with no cited passages is not supported.
- Give a short reason (one sentence), naming what is missing or mismatched when unsupported."""

VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "index": {"type": "integer"},
                    "supported": {"type": "boolean"},
                    "reason": {"type": "string"},
                },
                "required": ["index", "supported", "reason"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["verdicts"],
    "additionalProperties": False,
}


def _when(p: dict) -> str:
    """The dates a passage was in force: statements like 'Before March 1, 2021, ...' rest on them."""
    if not p.get("valid_from"):
        return ""
    return f" (in force {p['valid_from']} to {p.get('valid_to') or 'still in force'})"


def _about(p: dict) -> str:
    """Headings and names: '1026.19(f)(1)(ii)(A)' alone does not say it is the Closing Disclosure timing rule.

    Seen live (2026-12-03): without them the checker rejected the correct general rule, "receive the Closing
    Disclosure three business days before consummation" cited to 1026.19(f)(1)(ii)(A), because that paragraph
    says "the disclosures required under paragraph (f)(1)(i)" and never names the form.
    """
    out = ""
    if p.get("context"):
        out += f"\n      headings: {p['context']}"
    if p.get("aliases"):
        out += f"\n      forms this part of the section refers to: {', '.join(p['aliases'])}"
    if p.get("other_law"):
        out += f"\n      MENTIONS OTHER LAW: {', '.join(p['other_law'])}"
    return out + ("\n      text" if out else "")


def verify_prompt(question: str, items: list[dict]) -> str:
    blocks = [f"Question asked: {question}"]
    for it in items:
        cited = "\n".join(
            f"  [{p['id']}] {p['citation']}{' (INTERNAL DOCUMENT)' if p['internal'] else ''}"
            f"{_when(p)}{_about(p)}: {p['text']}" for p in it["passages"]) or "  (no passages cited)"
        statement = re.sub(r"\s*\[[SP]\d+\]", "", it["sentence"]).strip()
        blocks.append(f"Statement {it['index']}: {statement}\nCited passages:\n{cited}")
    return "\n\n".join(blocks)


def items_for(answer_text: str, previously: str, passages: dict[str, dict],
              answer_ids: list[str] | None = None, previous_ids: list[str] | None = None) -> list[dict]:
    """One item per sentence of the in-effect answer and of `previously`, with the passages it cites.

    A sentence with no inline [S#]/[P#] marker is checked against every passage its part cites (`answer_ids` /
    `previous_ids`, the answer's own citation lists): some models list citations without placing markers.
    Still a real check, at answer level instead of sentence level; such items carry inferred=True.
    """
    items = []
    for part, text, fallback in (("answer", answer_text, answer_ids or []),
                                 ("previously", previously, previous_ids or [])):
        for sent in split_sentences(text):
            ids = list(dict.fromkeys(MARK.findall(sent)))
            inferred = not ids and bool(fallback)
            use = ids or list(fallback)
            items.append({"index": len(items) + 1, "part": part, "sentence": sent, "cited": use,
                          "inferred": inferred, "passages": [passages[i] for i in use if i in passages]})
    return items


def apply_verdicts(items: list[dict], raw: list[dict], mode: str) -> tuple[str, str, Verification]:
    """Rebuild answer / previously from supported sentences. A sentence the verifier skipped counts as unsupported."""
    by_index = {v.get("index"): v for v in raw if isinstance(v, dict)}
    ver = Verification(mode=mode)
    kept = {"answer": [], "previously": []}
    for it in items:
        v = by_index.get(it["index"], {})
        ok = bool(v.get("supported")) and bool(it["passages"])
        reason = v.get("reason", "") if v else "not judged by the verifier"
        if not it["passages"]:
            reason = "cites no passage that was retrieved"
        verdict = Verdict(it["sentence"], it["cited"], ok, reason, it["part"])
        ver.verdicts.append(verdict)
        ver.checked += 1
        if ok:
            ver.supported += 1
            kept[it["part"]].append(it["sentence"])
        else:
            ver.removed.append(verdict)
    return " ".join(kept["answer"]), " ".join(kept["previously"]), ver


class ClaudeVerifier:
    mode = "claude"
    provider = "Claude"

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "medium", client=None):
        import anthropic

        self.client = client or anthropic.Anthropic()
        self.model = model
        self.effort = effort

    def judge(self, question: str, items: list[dict]) -> list[dict]:
        response = call_claude(lambda: self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=VERIFY_SYSTEM,
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": VERIFY_SCHEMA}},
            messages=[{"role": "user", "content": verify_prompt(question, items)}],
        ))
        text = next((b.text for b in response.content if b.type == "text"), "")
        if response.stop_reason in ("refusal", "max_tokens") or not text:
            return []
        return json.loads(text).get("verdicts", [])
