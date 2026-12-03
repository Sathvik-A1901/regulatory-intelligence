"""Plain-language explainer: turns a checked, cited answer into something a non-lawyer can follow.

It runs after answer.pipeline.check(), so it only ever sees an answer whose citations were verified, and
the passages those citations point to. Two modes:

  ClaudeExplainer   one Claude call: a short explanation in everyday words, key points, and the jargon
                    defined, citing only the [S#]/[P#] ids the checked answer cited (checked again here).
  ContextExplainer  no LLM: says plainly where the answer comes from (regulation, section, dates, changes)
                    and defines terms from a small glossary. It does not restate the rule in its own words.

Neither gives advice. The cited regulation text stays the authority; the explanation is a reading aid.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

from answer.llm import DEFAULT_MODEL, FALLBACK_BETA, call_claude, split_grouped

REGULATIONS = {
    "1026": "Regulation Z (12 CFR 1026, Truth in Lending)",
    "1002": "Regulation B (12 CFR 1002, Equal Credit Opportunity)",
    "1005": "Regulation E (12 CFR 1005, Electronic Fund Transfers)",
    "EB": "Example Bank's internal documents (synthetic)",
}

# Plain-language glosses, each paraphrasing the regulation's own definition (cited). Matched case-insensitively
# in the answer and passages; shown in the offline mode only. Not a substitute for the defined term.
GLOSSARY: list[tuple[str, str, str]] = [
    ("consummation", "the moment the borrower becomes legally bound by the loan contract; for a mortgage, "
                     "usually the closing", "12 CFR 1026.2(a)(13)"),
    ("business day", "depends on the rule: usually a day the lender's offices are open for business, but for "
                     "some timing rules (such as rescission and mortgage disclosures) every day except Sundays "
                     "and federal public holidays", "12 CFR 1026.2(a)(6)"),
    ("creditor", "the lender: a business that regularly offers consumer credit and to whom the loan is "
                 "first payable", "12 CFR 1026.2(a)(17)"),
    ("finance charge", "the cost of the credit in dollars: interest and other charges you pay as a condition "
                       "of getting the loan", "12 CFR 1026.4(a)"),
    ("annual percentage rate", "the yearly cost of the credit, including certain fees, expressed as a "
                               "percentage", "12 CFR 1026.22"),
    ("average prime offer rate", "a benchmark rate based on what lenders currently offer low-risk borrowers "
                                 "for comparable mortgages", "12 CFR 1026.35(a)(2)"),
    ("covered transaction", "a consumer loan secured by a home (a dwelling), unless the rule exempts it",
     "12 CFR 1026.43(b)(1)"),
    ("access device", "a card, code or other way to get into your account to make electronic transfers, such "
                      "as a debit card and PIN", "12 CFR 1005.2(a)(1)"),
    ("electronic fund transfer", "a transfer of money to or from your account started electronically, for "
                                 "example by card, phone or computer", "12 CFR 1005.3(b)(1)"),
    ("adverse action", "a lender's refusal of credit or another unfavourable decision on an application or "
                       "account", "12 CFR 1002.2(c)"),
]


@dataclass
class Term:
    term: str
    meaning: str
    source: str = ""  # where the definition comes from, when known


@dataclass
class Summary:
    mode: str
    context: str  # where the answer comes from: regulation, provision, dates (always set)
    plain: str = ""  # the explanation in everyday words (Claude mode only)
    key_points: list[str] = field(default_factory=list)
    terms: list[Term] = field(default_factory=list)
    citations: list[str] = field(default_factory=list)  # [S#]/[P#] ids the explanation relies on
    dropped_citations: list[str] = field(default_factory=list)


class Explainer(Protocol):
    mode: str

    def explain(self, answer, as_of: date) -> Summary: ...


def long_date(d: str) -> str:
    """'2021-03-01' -> 'March 1, 2021' (portable: no %-d, which Windows lacks)."""
    x = date.fromisoformat(d)
    return f"{x.strftime('%B')} {x.day}, {x.year}"


def context_of(answer, as_of: date) -> str:
    """Where the answer comes from, in plain sentences, from the checked answer's metadata only."""
    if not answer.citations:
        return ""
    parts = list(dict.fromkeys(c.part for c in answer.citations))
    regs = " and ".join(REGULATIONS.get(p, f"12 CFR {p}") for p in parts)
    internal = [c for c in answer.citations if c.access_class != "public"]
    lead = answer.citations[0]
    s = [f"You asked how the rules read on {long_date(as_of.isoformat())}. The answer comes from {regs}, "
         f"mainly {lead.citation} ({lead.heading.strip()})."]
    t = answer.timeline[0] if answer.timeline else None
    if t:
        if t.in_effect_since == "2017-01-03":
            s.append("That text was already in force when this record starts (January 3, 2017).")
        elif t.renumbered_from:
            s.append(f"It has been numbered this way since {long_date(t.in_effect_since)}; before that the same "
                     f"text sat under {t.renumbered_from}.")
        else:
            s.append(f"That text took effect on {long_date(t.in_effect_since)}.")
        if t.in_effect_until:
            s.append(f"It changed on {long_date(t.in_effect_until)}, after the date you asked about, so today's "
                     "rule may be different.")
    if answer.previously:
        s.append("An earlier version said something different; see \"Previously\".")
    if internal:
        classes = sorted({c.access_class for c in internal})
        s.append(f"It also uses internal documents ({', '.join(classes)}) that your role "
                 f"({answer.role}) is allowed to read; they are bank policy, not law.")
    return " ".join(s)


def glossary_terms(text: str) -> list[Term]:
    low = text.lower()
    return [Term(t, m, src) for t, m, src in GLOSSARY if re.search(rf"\b{re.escape(t)}s?\b", low)]


class ContextExplainer:
    """No LLM: context from metadata plus glossary terms that appear in the answer or its passages."""

    mode = "context (no LLM)"

    def explain(self, answer, as_of: date) -> Summary:
        text = " ".join([answer.answer, answer.previously, *(c.text for c in answer.citations)])
        return Summary(mode=self.mode, context=context_of(answer, as_of), terms=glossary_terms(text))


EXPLAIN_SYSTEM = """\
You explain U.S. consumer-finance regulations to people who are not lawyers. You get a question, an as-of \
date, an answer that has already been checked against the regulation, and the regulation passages it cites \
([S#] = in force on the date, [P#] = an earlier version).

Write for a reader with no legal background:
- `plain`: two to four short sentences in everyday words that say what the rule means for the person asking, \
as of that date. If an earlier version is given, say in one sentence what changed and when. Cite the passage \
ids you rely on in square brackets, e.g. [S1], and list them in `citations`.
- `key_points`: up to four short bullet-style points (deadlines, amounts, conditions, exceptions), each \
traceable to the passages.
- `terms`: the legal terms the answer or passages use that a non-lawyer may not know (for example \
"consummation"), each with a one-sentence meaning taken from the passages or common usage in this context.

Rules: use only the answer and passages given; add no facts, numbers or exceptions they do not contain. \
Do not give advice or tell the reader what to do; explain what the rule says. Avoid legal jargon in `plain` \
and `key_points`, or define it in `terms`."""

EXPLAIN_SCHEMA = {
    "type": "object",
    "properties": {
        "plain": {"type": "string"},
        "key_points": {"type": "array", "items": {"type": "string"}},
        "terms": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"term": {"type": "string"}, "meaning": {"type": "string"}},
                "required": ["term", "meaning"],
                "additionalProperties": False,
            },
        },
        "citations": {"type": "array", "items": {"type": "string"}},
    },
    "required": ["plain", "key_points", "terms", "citations"],
    "additionalProperties": False,
}


def explain_prompt(answer, as_of: date) -> tuple[str, list]:
    """The explainer's user message and the cited passages it may rely on, for every LLM provider."""
    cited = [*answer.citations, *answer.previous_citations]
    passages = "\n\n".join(
        f"[{c.id}] {c.citation} ({'earlier version, ' if c.id.startswith('P') else ''}in force {c.valid_from} "
        f"to {c.valid_to or 'still in force'})\n{c.text}" for c in cited)
    user = (f"As-of date: {as_of.isoformat()}\n\nQuestion: {answer.question}\n\n"
            f"Checked answer (in effect on {as_of.isoformat()}):\n{answer.answer}\n\n"
            + (f"Previously:\n{answer.previously}\n\n" if answer.previously else "")
            + f"Cited passages:\n\n{passages}")
    return user, cited


def summary_from(data: dict, mode: str, context: str, cited: list) -> Summary:
    """A Summary from the explainer's JSON; citations re-checked against the answer's own passages."""
    allowed = {c.id for c in cited}
    raw = split_grouped(data.get("plain", ""))
    ids = list(dict.fromkeys([*data.get("citations", []), *re.findall(r"\[([SP]\d+)\]", raw)]))
    plain = re.sub(r"\s*\[([SP]\d+)\]", lambda m: m.group(0) if m.group(1) in allowed else "", raw).strip()
    return Summary(mode=mode, context=context, plain=plain,
                   key_points=[p for p in data.get("key_points", []) if p.strip()][:4],
                   terms=[Term(t["term"], t["meaning"]) for t in data.get("terms", []) if t.get("term")],
                   citations=[i for i in ids if i in allowed], dropped_citations=[i for i in ids if i not in allowed])


class ClaudeExplainer:
    """One Claude call over the checked answer and its cited passages; citations re-checked on return."""

    mode = "claude"
    provider = "Claude"

    def __init__(self, model: str = DEFAULT_MODEL, effort: str = "medium", client=None):
        import anthropic

        self.client = client or anthropic.Anthropic()
        self.model = model
        self.effort = effort

    def explain(self, answer, as_of: date) -> Summary:
        user, cited = explain_prompt(answer, as_of)
        context = context_of(answer, as_of)
        response = call_claude(lambda: self.client.beta.messages.create(
            model=self.model,
            max_tokens=16000,
            betas=[FALLBACK_BETA],
            fallbacks="default",
            system=EXPLAIN_SYSTEM,
            output_config={"effort": self.effort, "format": {"type": "json_schema", "schema": EXPLAIN_SCHEMA}},
            messages=[{"role": "user", "content": user}],
        ))
        text = next((b.text for b in response.content if b.type == "text"), "")
        if response.stop_reason in ("refusal", "max_tokens") or not text:
            return Summary(mode=self.mode, context=context)  # the checked answer still stands on its own
        return summary_from(json.loads(text), self.mode, context, cited)
