"""Passages that are not rules of Regulation Z, B or E, even though they are in the corpus.

Two kinds made the service answer questions it should have declined (Gemini eval, 2026-12-03):

* Sample wording. Comment 18(b)(4)(iii)-1.i (Reg E) shows how a bank "may disclose" FDIC coverage, and the
  quoted sample says funds are "insured up to $250,000". The figure is the FDIC's, quoted in an example of
  disclosure wording; the writer answered a deposit insurance question with it.
* Mentions of another law. Comment 5(a)(2)-2 (Reg B) says what Regulation C (12 CFR part 1003, HMDA) requires
  so that Reg B's own rule can refer to it; the writer answered an HMDA reporting question from it.

These are flags shown to the writer and the checker, not filters: such passages are still the right source for
questions about Regulation Z, B or E itself (what a disclosure may say; how Reg E treats a Regulation T account).
"""

from __future__ import annotations

import re

CORPUS_PARTS = {"1026", "1002", "1005"}
OWN_REGULATIONS = {"Z", "B", "E"}

# Wording a creditor or institution "may disclose" / a model clause, with the sample text quoted.
_SAMPLE = re.compile(r"\b(?:may|could|might) (?:disclose|state|read|use the following)\b|"
                     r"\bsample (?:form|clause|disclosure|language|notice)s?\b|\bmodel (?:form|clause|notice)s?\b",
                     re.I)
_QUOTED = re.compile(r"“[^”]{30,}”|\"[^\"]{30,}\"")
_CFR_PART = re.compile(r"\b(12|17) CFR (?:[Pp]art )?(\d{3,4})(?:\.\d+)?")
_REGULATION = re.compile(r"\bRegulation ([A-Z]{1,2})\b")
_NAMED = re.compile(r"\b(Home Mortgage Disclosure Act|HMDA|Real Estate Settlement Procedures Act|RESPA|"
                    r"Federal Deposit Insurance|FDIC|NCUA|Securities and Exchange Commission)\b")


def sample_wording(text: str) -> bool:
    """True when the passage quotes sample wording (what a disclosure 'may' say).

    Most such passages also state a rule ("A creditor must disclose ... For example, the disclosure might read
    '...'"), so only the quoted text is sample: the rest of the passage is as good a source as any other.
    """
    return bool(_SAMPLE.search(text) and _QUOTED.search(text))


_FIGURE = re.compile(r"\$\s?\d[\d,]*(?:\.\d+)?|\b\d[\d,]*(?:\.\d+)?\s?(?:%|percent\b)|\b\d{1,3}(?:,\d{3})+\b")


def _figures(text: str) -> set[str]:
    return {re.sub(r"[\s,]|percent", "", f).replace("%", "") for f in _FIGURE.findall(text)}


def rests_on_sample_text(answer: str, passages: list[str]) -> bool:
    """True when every figure in the answer ($250,000, 43 percent) appears in these passages only inside quoted
    sample wording. An answer with no figures is never judged by this test.
    """
    figures = _figures(answer)
    if not figures:
        return False
    quoted = " ".join(m.group(0) for p in passages for m in _QUOTED.finditer(p))
    outside = " ".join(_QUOTED.sub(" ", p) for p in passages)
    return figures <= _figures(quoted) and not (figures & _figures(outside))


def other_laws(text: str) -> list[str]:
    """Laws outside Regulations Z, B and E that the text names: 'Regulation C', '12 CFR part 1003', 'HMDA'."""
    found = [f"{t} CFR part {p}" for t, p in _CFR_PART.findall(text) if not (t == "12" and p in CORPUS_PARTS)]
    found += [f"Regulation {r}" for r in _REGULATION.findall(text) if r not in OWN_REGULATIONS]
    found += _NAMED.findall(text)
    return list(dict.fromkeys(found))


_OWN = re.compile(r"\bRegulations? [ZBE]\b|\bTruth in Lending\b|\bTILA\b|\bEqual Credit Opportunity\b|\bECOA\b|"
                  r"\bElectronic Fund Transfer\b|\bEFTA\b|\b(?:12 CFR )?(?:part )?10(?:26|02|05)\b")


def asks_about_other_law(question: str) -> list[str]:
    """Other laws a question is about: it names them and names none of Regulations Z, B, E or their statutes.

    "What must a bank report under HMDA?" is about HMDA. "Under Regulation B, may a creditor collect race data it
    reports under HMDA?" is about Regulation B, and passages that mention Regulation C are its right sources.
    """
    return [] if _OWN.search(question) else other_laws(question)
