# Demo

Ask a question about Regulation Z, B or E **as the rules read on a date**. The answer cites the regulation
text that was in force on that date, or the system says why it can't answer.

## Run it

```powershell
pip install -e ".[dev,api,retrieval]"
python -m demo.run_demo          # four questions through the same service the API serves
python -m api                    # UI at http://127.0.0.1:8000, API at POST /api/ask
```

With `ANTHROPIC_API_KEY` set, Claude (`claude-opus-5-5`) writes the answers; with `GEMINI_API_KEY` set,
Google Gemini does. Without either, the service runs in **extractive mode**: it quotes the best retrieved
passages with their citations and abstains when the top reranker score is low. Set
`REGINTEL_ANSWERER=claude|gemini|extractive` to force a mode. If the LLM call fails, the answer falls back to
extractive mode and says so.

```powershell
curl -s -X POST http://127.0.0.1:8000/api/ask -H "Content-Type: application/json" `
  -d '{"question": "How soon must the creditor deliver the Loan Estimate?", "as_of": "2024-06-01"}'
```

## What the demo shows

Output of `python -m demo.run_demo` on 2026-11-29, extractive mode (no API key on this machine), full corpus
(13,309 chunks), hybrid + MiniLM rerank on GPU. Long passages are cut at 400 characters.

```text
mode: extractive (no LLM); 13309 chunks

Q (2024-06-01): How soon after receiving a mortgage application must the creditor deliver the Loan Estimate?
  A: 1026.19(e)(1)(iii)(A): The creditor shall deliver or place in the mail the disclosures required under
     paragraph (e)(1)(i) of this section not later than the third business day after the creditor receives
     the consumer's application, as defined in § 1026.2(a)(3). [S1] Comment 19(e)(3)(iv)(A)-3: ...
     [S1] 1026.19(e)(1)(iii)(A)  (in force 2017-01-03 to today)
          https://www.ecfr.gov/on/2024-06-01/title-12/section-1026.19#p-1026.19(e)(1)(iii)(A)
     [S2] Comment 19(e)(3)(iv)(A)-3  (in force 2017-01-03 to today)

Q (2019-06-01): Under the general qualified mortgage definition, what limit applies to the debt-to-income ratio?
  A: 1026.43(e)(2)(vi): For which the ratio of the consumer's total monthly debt to total monthly income at
     the time of consummation does not exceed 43 percent. ... [S1]
     [S1] 1026.43(e)(2)(vi)  (in force 2017-01-03 to 2021-03-01)
          https://www.ecfr.gov/on/2019-06-01/title-12/section-1026.43#p-1026.43(e)(2)(vi)

Q (2023-06-01): Under the general qualified mortgage definition, what limit applies to the debt-to-income ratio?
  A: 1026.43(e)(2)(v)(A): Considers the consumer's current or reasonably expected income or assets ...
     and monthly debt-to-income ratio or residual income ... [S1]
     [S1] 1026.43(e)(2)(v)(A)  (in force 2021-03-01 to today)

Q (2024-06-01): What is the standard maximum deposit insurance amount per depositor?
  ABSTAINED: No passage in Regulations Z, B or E in force on that date matches the question closely enough
  to answer it.
```

`python -m demo.run_demo` now has two sections. **Version awareness**: the questions below. **Permissions**:
the same question as different roles, e.g. the Loan Estimate question as `public` (Regulation Z only) and as
`analyst` (also Example Bank's internal 2-day procedure), and the fair lending question as `analyst` (public
text only) and `compliance_reviewer` (also the restricted review memo). Example Bank documents are synthetic.

Each answer says what is **in effect on the date** (cited [S#]), what the rule **was before** (cited [P#],
earlier versions of the same provisions), and when each cited provision changed, including after the date
asked about. On 2019-06-01 the QM answer warns that 1026.43(e)(2)(vi) changed on 2021-03-01; on 2023-06-01 it
shows the pre-2021 text of 1026.43(e)(2)(v)(A) as "previously". The output above predates that addition.

1. **Cited answer.** The Loan Estimate rule, cited to 1026.19(e)(1)(iii)(A) with a point-in-time eCFR link.
2. **Same question, two dates.** In 2019 the general QM definition had a 43 percent DTI cap; on 2023-06-01
   that text is no longer in force and is never retrieved (the 2021 rule replaced it with a pricing test).
   Extractive mode shows the limit of quoting: it surfaces the 2021 paragraph that mentions DTI but cannot
   explain that the cap is gone. That is the writer's job (Claude), not retrieval's.
3. **Abstention.** FDIC deposit insurance (12 CFR Part 330) is not in the corpus, so the service declines.

Every answer is checked before it is returned: a citation to a passage the writer was not given is dropped,
and an answer left with no valid citation is withheld (`tests/test_answer_e2e.py`).
