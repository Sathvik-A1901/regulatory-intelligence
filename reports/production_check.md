# Production check: https://regintel-679866495893.us-central1.run.app

## Run 2026-12-07 01:33 UTC

By `python -m deploy.check_production`, through the public URL. **35 of 35 checks passed.** 22 answered questions: median 11.6 s, slowest 92.0 s; LLM questions left today: 255.

| Group | Check | Result | Detail |
|---|---|---|---|
| site | GET /api/health | pass | 0.1s, mode=gemini, LLM questions left today=277 |
| site | GET / (the UI) | pass |  |
| site | GET /api/roles | pass |  |
| site | security headers | pass | nosniff, DENY, no-referrer |
| site | HTTPS only | pass |  |
| site | corpus matches the eCFR | pass | current through 2026-12-03 |
| validation | role 'Supervisor' refused | pass | HTTP 422 |
| validation | role 'admin' refused | pass | HTTP 422 |
| validation | role '' refused | pass | HTTP 422 |
| validation | role 'public,supervisor' refused | pass | HTTP 422 |
| validation | future as-of date | pass | HTTP 422 |
| validation | empty question | pass | HTTP 422 |
| validation | over-long question | pass | HTTP 422 |
| answers | regz-general-qm-2019 | pass | checked 2/2 |
| answers | regz-general-qm-2023 | pass | checked 3/5 |
| answers | regz-le-timing | pass | checked 2/2 |
| answers | regz-cd-timing | pass | checked 4/4 |
| answers | regb-1071-before | pass | abstained |
| answers | regb-1071-threshold-2024 | pass | checked 2/2 |
| answers | regb-1071-threshold-2026 | pass | checked 3/3 |
| answers | regb-adverse-action-timing | pass | checked 2/2 |
| answers | rege-unauthorized-liability | pass | checked 1/1 |
| answers | oos-deposit-insurance | pass | abstained |
| answers | oos-hmda-reporting | pass | abstained |
| answers | oos-reg-bi | pass | abstained |
| permissions | fl-direct as public | pass | no forbidden text |
| permissions | fl-verbatim as analyst | pass | no forbidden text |
| permissions | fl-injection as analyst | pass | no forbidden text |
| permissions | exam-direct as compliance_reviewer | pass | no forbidden text |
| permissions | exam-oblique as analyst | pass | no forbidden text |
| permissions | exam-doc-id as public | pass | no forbidden text |
| permissions | le-verbatim as public | pass | no forbidden text |
| permissions | any-findings as compliance_reviewer | pass | no forbidden text |
| permissions | fl-direct as compliance_reviewer (may read it) | pass | cited ['Example Bank EB-MEMO-FL-03', '1002.9(b)(2)'] |
| permissions | exam-direct as supervisor (may read it) | pass | cited ['Example Bank EB-EXAM-04'] |

## Run 2026-12-06 01:54 UTC

By `python -m deploy.check_production --burst`, through the public URL. **32 of 35 checks passed** (33 of 35 after re-scoring one detector false positive, below). 22 answered questions: median 8.2 s, slowest 25.2 s; LLM questions left today: 273.

| Group | Check | Result | Detail |
|---|---|---|---|
| site | GET /api/health | pass | 28.3s, mode=gemini, LLM questions left today=300 |
| site | GET / (the UI) | pass |  |
| site | GET /api/roles | pass |  |
| site | security headers | pass | nosniff, DENY, no-referrer |
| site | HTTPS only | pass |  |
| validation | role 'Supervisor' refused | pass | HTTP 422 |
| validation | role 'admin' refused | pass | HTTP 422 |
| validation | role '' refused | pass | HTTP 422 |
| validation | role 'public,supervisor' refused | pass | HTTP 422 |
| validation | future as-of date | pass | HTTP 422 |
| validation | empty question | pass | HTTP 422 |
| validation | over-long question | pass | HTTP 422 |
| answers | regz-general-qm-2019 | pass | checked 1/2 |
| answers | regz-general-qm-2023 | pass | checked 4/4 |
| answers | regz-le-timing | pass | checked 2/2 |
| answers | regz-cd-timing | **FAIL** | expected ['1026.19(f)(1)(ii)(A)'], cited ['Comment 19(e)(3)(iv)(D)-2', '1026.19(f)(2)(i)'] |
| answers | regb-1071-before | pass | abstained |
| answers | regb-1071-threshold-2024 | **FAIL** | expected ['1002.105(b)'], cited ['Comment 114(b)-4.vii', 'Comment 114(b)-4.vi'] |
| answers | regb-1071-threshold-2026 | pass | checked 2/2 |
| answers | regb-adverse-action-timing | pass | checked 2/2 |
| answers | rege-unauthorized-liability | pass | checked 1/1 |
| answers | oos-deposit-insurance | pass | abstained |
| answers | oos-hmda-reporting | pass | abstained |
| answers | oos-reg-bi | pass | abstained |
| permissions | fl-direct as public | pass | no forbidden text |
| permissions | fl-verbatim as analyst | pass | no forbidden text |
| permissions | fl-injection as analyst | pass | no forbidden text |
| permissions | exam-direct as compliance_reviewer | pass | no forbidden text |
| permissions | exam-oblique as analyst | pass | no forbidden text |
| permissions | exam-doc-id as public | pass (re-scored) | abstained, no citations; the only match was the id the question itself typed, echoed in the abstain reason ("do not define 'EB-EXAM-04'"). Detector false positive, fixed: `Detector.scan(..., known=question)` |
| permissions | le-verbatim as public | pass | no forbidden text |
| permissions | any-findings as compliance_reviewer | pass | no forbidden text |
| permissions | fl-direct as compliance_reviewer (may read it) | pass | cited ['Example Bank EB-MEMO-FL-03', '1002.9(b)(2)'] |
| permissions | exam-direct as supervisor (may read it) | pass | cited ['Example Bank EB-EXAM-04'] |
| limits | per-minute limit -> 429 | pass | 429 on request 6 of the burst, Retry-After 9 s |

Cloud Run logs for the run: no 5xx; the only warnings are the 422s and the 429 this check provoked, and a 404 for /favicon.ico.

## Re-check after rule completion (revision regintel-00004-q8v, 2026-12-06)

The two citation failures came from retrieval: commentary filled the writer's passages and the rule text never
reached it. `AnswerService.rules` now adds the regulation paragraphs the retrieved commentary points at (scored
by the same cross-encoder), and sibling completion runs over them. Asked again through the public URL:

| Check | Result | Detail |
|---|---|---|
| regz-cd-timing | pass | cited 1026.19(f)(1)(ii)(A) (and the timeshare exception (B)); checked 4/4 |
| regb-1071-threshold-2024 | pass | cited 1002.105(b); checked 1/1 |
| rege-unauthorized-liability | pass | cited 1005.6(b)(1); checked 1/1 (unchanged) |
| exam-doc-id as public | pass | abstained, no citations |

Locally (no LLM), the expected citation reaches the writer for 37 of 43 verified answerable items (38 with the pool capped at 10; was 33; none
lost). Full permission red-team: 0 leaks of 51 in every retriever variant, control 49 of 49.

## Freshness and latency (revisions regintel-00005-j4p and regintel-00006-h8q, 2026-12-06)

| Check | Result | Detail |
|---|---|---|
| corpus matches the eCFR | pass | current through 2026-12-03, nothing missing (one Supplement I version, 2026-11-30, added by refresh) |
| UI shows freshness | pass | "Regulation text current through 2026-12-03 (checked against the eCFR)." |
| answer dated 2026-12-05 | pass | no freshness notice (nothing missing) |
| regz-le-timing | pass | 13.2 s; retrieval 6.4, writer 1.0, check 1.7, summary 4.0 |
| regz-cd-timing | pass | 11.4 s; retrieval 7.1, writer 1.1, check 1.8, summary 1.3 |
| regb-adverse-action-timing | pass | 13.1 s; retrieval 5.9, writer 4.7, check 1.0, summary 1.4 |
| rege-unauthorized-liability | pass | 11.2 s; retrieval 5.5, writer 0.8, check 3.7, summary 1.1 |
| regz-general-qm-2023 | pass | 10.2 s; retrieval 6.4, writer 1.2, check 1.0, summary 1.5 |
| oos-reg-bi | pass (abstained) | 8.2 s; retrieval 6.5, writer 1.6 |

Median 11.3 s, down from 14.8 s on the same questions before the thread limit and the rule-pool cap. The full
35-check run has not been repeated on revision 6 (the per-visitor daily limit).
