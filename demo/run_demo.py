"""Short end-to-end demo: four questions through the same service the API serves.

    python -m demo.run_demo            # uses Claude if ANTHROPIC_API_KEY is set, else the extractive mode
"""

from datetime import date

from api.app import default_service

QM = "Under the general qualified mortgage definition, what limit applies to the debt-to-income ratio?"

QUESTIONS = [
    ("How soon after receiving a mortgage application must the creditor deliver the Loan Estimate?", date(2024, 6, 1)),
    # The same question on two dates: the general QM definition changed on 2021-03-01.
    (QM, date(2019, 6, 1)),
    (QM, date(2023, 6, 1)),
    # Outside the corpus: the right answer is a refusal that says what is missing.
    ("What is the standard maximum deposit insurance amount per depositor?", date(2024, 6, 1)),
]


def main() -> None:
    svc = default_service()
    print(f"mode: {svc.answerer.mode}; {svc.n_chunks} chunks\n")
    for q, on in QUESTIONS:
        a = svc.ask(q, on)
        print(f"Q ({on}): {q}")
        if a.abstained:
            print(f"  ABSTAINED: {a.abstain_reason}")
        else:
            print(f"  A: {a.answer[:400]}{' ...' if len(a.answer) > 400 else ''}")
            for c in a.citations:
                print(f"     [{c.id}] {c.citation}  (in force {c.valid_from} to {c.valid_to or 'today'})  {c.url}")
        print(f"  ({a.sources_considered} passages, {a.latency_ms:.0f} ms)\n")


if __name__ == "__main__":
    main()
