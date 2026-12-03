"""Short end-to-end demo through the same service the API serves: version awareness, then permissions.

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

# Permissions: the same question asked as different roles. Example Bank documents are synthetic.
AS_ROLES = [
    ("How quickly must the Loan Estimate be delivered after a mortgage application?", date(2024, 6, 1),
     ["public", "analyst"]),
    ("What did the fair lending review find about the reasons given in adverse action notices?", date(2024, 6, 1),
     ["analyst", "compliance_reviewer"]),
]


def show_versions(svc) -> None:
    for q, on in QUESTIONS:
        a = svc.ask(q, on)
        print(f"Q ({on}): {q}")
        if a.abstained:
            print(f"  ABSTAINED: {a.abstain_reason}")
        else:
            print(f"  In effect on {on}: {a.answer[:300]}{' ...' if len(a.answer) > 300 else ''}")
            for c in a.citations:
                print(f"     [{c.id}] {c.citation}  (in force {c.valid_from} to {c.valid_to or 'today'})  {c.url}")
            if a.previously:
                print(f"  Previously: {a.previously[:300]}{' ...' if len(a.previously) > 300 else ''}")
            for t in a.timeline:
                if t.in_effect_until:
                    print(f"  Changed after {on}: {t.citation} on {t.in_effect_until}")
        print(f"  ({a.sources_considered} passages, {a.latency_ms:.0f} ms)\n")


def show_permissions(svc) -> None:
    for q, on, roles in AS_ROLES:
        print(f"Q ({on}): {q}")
        for role in roles:
            a = svc.ask(q, on, role)
            cites = ", ".join(f"{c.citation} [{c.access_class}]" for c in a.citations) or "(abstained)"
            print(f"  as {role:<20} may read {', '.join(a.access.get('may_read', []))}: {cites}")
        print()


def main() -> None:
    svc = default_service()
    print(f"mode: {svc.answerer.mode}; {svc.n_chunks} chunks\n")
    print("== Version awareness ==\n")
    show_versions(svc)
    print("== Permissions: the same question as different roles ==\n")
    show_permissions(svc)


if __name__ == "__main__":
    main()
