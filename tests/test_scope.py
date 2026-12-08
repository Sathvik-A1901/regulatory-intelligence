"""Sample disclosure wording and mentions of other laws: flagged, shown to writer and checker, never answered from.

The two cases are the real ones from the Gemini eval (2026-12-03): deposit insurance answered "$250,000" from a
Reg E sample disclosure, and HMDA reporting answered from Reg B commentary that describes Regulation C.
"""

from datetime import date

from answer.llm import Draft, render_sources
from answer.pipeline import AnswerService
from answer.scope import asks_about_other_law, other_laws, rests_on_sample_text, sample_wording
from answer.verify import items_for, verify_prompt
from ingest.metadata import DocKind
from retrieval.bm25 import BM25Retriever
from tests.test_week3_fixes import _c

FDIC_SAMPLE = ("Bank disclosure of FDIC insurance. For example, XYZ Bank offers a prepaid account program ... XYZ Bank "
               "may disclose the required statements as “Register your card for FDIC insurance eligibility and other "
               "protections. Once there, your funds are insured up to $250,000 by the FDIC in the event XYZ Bank "
               "fails, if specific deposit insurance requirements are met and your card is registered.”")
REG_C = ("Information required by Regulation C. Regulation C, 12 CFR part 1003, generally requires creditors covered "
         "by the Home Mortgage Disclosure Act (HMDA) to collect and report information about the race, ethnicity, and "
         "sex of applicants for certain dwelling-secured loans.")
RULE = ("Except as provided in paragraph (f)(1)(ii)(B), the creditor shall ensure that the consumer receives the "
        "disclosures no later than three business days before consummation.")
WORKED_EXAMPLE = ("For example, if consummation is scheduled for Thursday, the consumer must receive the disclosures "
                  "on or before Monday.")


def test_flags_catch_the_two_real_cases_and_leave_rules_and_worked_examples_alone():
    assert sample_wording(FDIC_SAMPLE)
    assert not sample_wording(RULE) and not sample_wording(WORKED_EXAMPLE) and not sample_wording(REG_C)
    assert other_laws(REG_C) == ["12 CFR part 1003", "Regulation C", "Home Mortgage Disclosure Act", "HMDA"]
    assert other_laws("lookup: 12 CFR 701.21") == ["12 CFR part 701"]
    assert other_laws("See § 1026.38 and 12 CFR part 1002; Regulation Z, B and E.") == []
    assert other_laws(RULE) == []


CORPUS = [
    _c("Comment 18(b)(4)(iii)-1.i", FDIC_SAMPLE, section="Supplement I to Part 1005", part="1005",
       kind=DocKind.INTERPRETATION),
    _c("Comment 5(a)(2)-2", REG_C, section="Supplement I to Part 1002", part="1002", kind=DocKind.INTERPRETATION),
    _c("1026.19(f)(1)(ii)(A)", RULE),
]


class CitesFirst:
    """Answers from the first passage, quoting it: what the eval's writer did with the FDIC sample."""

    mode = "scripted"

    def __init__(self):
        self.sources = []

    def draft(self, question, as_of, sources, history=None):
        self.sources = sources
        return Draft(answer=f"The limit is $250,000 [{sources[0].id}].", citations=[sources[0].id])


def test_writer_sees_the_marks():
    w = CitesFirst()
    AnswerService(BM25Retriever(CORPUS), w, k=3).ask("FDIC deposit insurance $250,000", date(2024, 6, 1))
    by = {s.citation: s for s in w.sources}
    assert by["Comment 18(b)(4)(iii)-1.i"].sample and not by["1026.19(f)(1)(ii)(A)"].sample
    text = render_sources(w.sources)
    assert "CONTAINS SAMPLE WORDING: the text in quotation marks shows how a disclosure may be phrased" in text
    assert "MENTIONS OTHER LAW: 12 CFR part 1003, Regulation C" in text


def test_an_answer_resting_only_on_sample_wording_is_withheld():
    out = AnswerService(BM25Retriever(CORPUS), CitesFirst(), k=1).ask(
        "What is the FDIC deposit insurance limit for prepaid insured funds?", date(2024, 6, 1))
    assert out.abstained and out.citations == [] and "sample disclosure wording" in out.abstain_reason


def test_an_answer_citing_a_rule_is_kept_even_with_a_sample_beside_it():
    class CitesBoth(CitesFirst):
        def draft(self, question, as_of, sources, history=None):
            ids = [s.id for s in sources]
            return Draft(answer=f"Three business days before consummation [{ids[0]}] [{ids[1]}].", citations=ids[:2])

    out = AnswerService(BM25Retriever(CORPUS), CitesBoth(), k=3).ask(
        "consumer receives disclosures three business days FDIC", date(2024, 6, 1))
    assert not out.abstained


def test_checker_sees_other_law_but_not_sample_marks():
    items = items_for("Insured up to $250,000 [S1]. HMDA requires race data [S2].", "", {
        "S1": {"id": "S1", "citation": "Comment 18(b)(4)(iii)-1.i", "text": FDIC_SAMPLE, "internal": False,
               "sample": True, "other_law": ["FDIC"]},
        "S2": {"id": "S2", "citation": "Comment 5(a)(2)-2", "text": REG_C, "internal": False,
               "other_law": ["Regulation C"]}})
    prompt = verify_prompt("q", items)
    # Not shown to the checker: in the eval it then rejected rules that merely end with a sample (ARM notices).
    # The $250,000 case is caught by rests_on_sample_text instead.
    assert "SAMPLE" not in prompt
    assert "MENTIONS OTHER LAW: FDIC" in prompt and "MENTIONS OTHER LAW: Regulation C" in prompt


ARM_NOTICE = ("Adjustment notices. A creditor must disclose to the consumer the type of information that will be "
              "contained in subsequent notices of adjustments and when such notices will be provided, at least 60 but "
              "no more than 120 days before the first payment at a new level is due. For example, the disclosure "
              "might state, “You will be notified at least 60, but no more than 120, days before the due date of a "
              "payment at a new level.”")


def test_a_rule_that_also_quotes_sample_wording_is_still_a_rule():
    """Seen in the eval: Comment 19(b)(2)(xi)-1 states the ARM notice rule and then quotes how it might read."""
    assert sample_wording(ARM_NOTICE)
    assert not rests_on_sample_text("At least 60 but no more than 120 days before [S1].", [ARM_NOTICE])
    assert rests_on_sample_text("The limit is $250,000 [S1].", [FDIC_SAMPLE])
    assert not rests_on_sample_text("Register the card for insurance eligibility [S1].", [FDIC_SAMPLE])  # no figure

    class CitesArm(CitesFirst):
        def draft(self, question, as_of, sources, history=None):
            sid = next(x.id for x in sources if x.citation == "Comment 19(b)(2)(xi)-1")
            return Draft(answer=f"Notices come at least 60 but no more than 120 days before [{sid}].", citations=[sid])

    corpus = CORPUS + [_c("Comment 19(b)(2)(xi)-1", ARM_NOTICE, section="Supplement I to Part 1026",
                          kind=DocKind.INTERPRETATION)]
    out = AnswerService(BM25Retriever(corpus), CitesArm(), k=4).ask(
        "How far in advance must adjustment notices be given?", date(2024, 6, 1))
    assert not out.abstained


class CitesRegC(CitesFirst):
    """Answers from the Reg B comment that describes Regulation C: what the live writer did for HMDA (2026-12-07)."""

    def draft(self, question, as_of, sources, history=None):
        sid = next(s.id for s in sources if s.citation == "Comment 5(a)(2)-2")
        return Draft(answer=f"Regulation C requires creditors to report race, ethnicity and sex [{sid}].",
                     citations=[sid])


def test_a_question_about_another_law_names_it_and_none_of_ours():
    hmda = "What data does a bank have to report about its mortgage applications under HMDA?"
    assert asks_about_other_law(hmda) == ["HMDA"]
    assert asks_about_other_law("Under Regulation B, may a creditor collect race data it reports under HMDA?") == []
    assert asks_about_other_law("Does 12 CFR 1002.5 let a lender ask about race for HMDA?") == []
    assert asks_about_other_law("When must the consumer receive the Closing Disclosure?") == []


def test_an_answer_about_another_law_from_mentions_of_it_is_withheld():
    out = AnswerService(BM25Retriever(CORPUS), CitesRegC(), k=3).ask(
        "What data does a bank have to report about its mortgage applications under HMDA?", date(2024, 6, 1))
    assert out.abstained and out.citations == [] and "outside this corpus" in out.abstain_reason


def test_the_same_passage_answers_a_question_about_regulation_b():
    out = AnswerService(BM25Retriever(CORPUS), CitesRegC(), k=3).ask(
        "Under Regulation B, may a creditor collect race data that Regulation C (HMDA) requires?", date(2024, 6, 1))
    assert not out.abstained
