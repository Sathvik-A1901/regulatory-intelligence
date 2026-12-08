# Deployment walkthrough: from a laptop to a production URL

**Live site: <https://regintel-679866495893.us-central1.run.app>**

This is the record of taking the service to production on Google Cloud Run (2026-12-05 to 2026-12-08): what was
built, every failure on the way, what caused it, and how it was fixed. The short operating guide (commands only)
is [deploy/README.md](../deploy/README.md); the latest live test is [reports/production_check.md](../reports/production_check.md).

## 1. What runs in production

```mermaid
flowchart LR
    V["Visitor"] --> CR["Cloud Run<br/>HTTPS, 0–1 instance<br/>2 vCPU, 4 GiB"]
    CR --> G["api/guard.py<br/>6/min, 60/day per visitor<br/>300 LLM questions/day site-wide"]
    G --> P["Answer pipeline<br/>hybrid search → rerank → rule + sibling completion<br/>→ writer → citation check → sentence check"]
    P --> GM["Gemini gemini-3.1-flash-lite<br/>(writer, checker, summary)"]
    SM["Secret Manager<br/>regintel-gemini-key"] -. "GEMINI_API_KEY" .-> CR
    P -- "LLM down or budget spent" --> X["Extractive answer<br/>with a notice"]
```

| Choice | Why |
|---|---|
| Google Cloud Run, built from source by Cloud Build | No Docker on the laptop; scales to zero, so an idle demo costs nothing |
| At most 1 instance | The rate limits and the daily LLM budget live in memory; one instance keeps them site-wide and caps the bill |
| 2 vCPU, 4 GiB, CPU boost | The process holds about 2.2 GB (embeddings, two ONNX models, one BM25 index per role scope) |
| Models and indexes built into the image | A cold start loads files instead of downloading models; every role's index is built before the port opens |
| Gemini key in Secret Manager | The key is never in the image, the repository or the deploy script |
| `gemini-3.1-flash-lite` | 6–9 s per answer, against about 48 s for the larger flash model |

## 2. What was added to make it production-safe

- **`api/guard.py`.** A per-visitor rate limiter (IP from `X-Forwarded-For`, counted from the right so a visitor
  cannot spoof it) returns HTTP 429 with `Retry-After`. A daily site-wide LLM budget resets at midnight UTC; past
  it, answers come from the extractive mode with a notice instead of failing.
- **`api/app.py`.** Security headers on every response (`nosniff`, `DENY` framing, `no-referrer`), the role checked
  before the rate limiter (unknown or spoofed roles get 422 and do not use up a visitor's quota), warm-up at
  start-up, and `llm_questions_left_today` in `/api/health`.
- **`Dockerfile`, `.dockerignore`, `.gcloudignore`.** A slim Python 3.12 image with pinned dependencies
  (`deploy/requirements.txt`), running as a non-root user. `.env` and other secrets are never uploaded.
- **`deploy/cloudrun.ps1`.** One command: enables the APIs, grants the service account exactly two roles (build,
  and read access to the one secret), deploys, and prints the URL and health.
- **`deploy/check_production.py`.** An end-to-end test that goes through the public URL, as a visitor would.

## 3. Walkthrough

1. **Install and log in** (once): `winget install Google.CloudSDK`, then `gcloud auth login`. Open a new terminal
   so `gcloud` is on the PATH.
2. **Project and billing** (once): create a project in the Cloud console and link a billing account.
3. **Store the key** (once): put the Gemini key in Secret Manager as `regintel-gemini-key`, reading it from the
   terminal so it never appears in shell history (exact command in [deploy/README.md](../deploy/README.md)).
4. **Deploy** (every release): `.\deploy\cloudrun.ps1 -Project <project-id>`. Cloud Build builds the image,
   Cloud Run starts it, and the script prints the URL and `/api/health`.
5. **Test the live site**: `python -m deploy.check_production --burst`. It writes
   `reports/production_check.md` and exits 1 if any check fails.
6. **Read the logs**: `gcloud run services logs read regintel --region us-central1`. Every access decision is
   logged as JSON by `retrieval/entitlements.py`.

## 4. Failures and fixes

### Deploying

| # | Failure | Cause | Fix |
|---|---|---|---|
| 1 | `gcloud` "is not recognized" after installing | The installer updates the PATH only for new terminals | Open a new terminal (or reload the PATH from the registry) |
| 2 | First deploy: `PERMISSION_DENIED` from Cloud Build | New projects build as the default compute service account, which had no build rights | The deploy script grants that account `roles/cloudbuild.builds.builder` (and `secretAccessor` on the one secret) |
| 3 | Live answers fell back with "Gemini API could not be reached" | The secret had a trailing CRLF: Windows PowerShell adds a newline to anything piped to `gcloud --data-file=-`, and the key was sent with it | `answer/gemini.py` `gemini_key()` strips whitespace; regression test `test_key_with_trailing_newline_is_stripped` |
| 4 | About 48 s per answer | The default model (gemini-3.5-flash) was slow for a three-call answer (writer, checker, summary) | `REGINTEL_GEMINI_MODEL=gemini-3.1-flash-lite`, now set by the deploy script: 6–9 s |
| 5 | A stray local file, `Untitled` (it may hold a key), was in the folder uploaded to Cloud Build | `.gcloudignore` listed known secret files only | Added to `.gcloudignore` and `.dockerignore`. It never reached the image (the Dockerfile copies named folders only), but it was in the build's source archive: rotate the key |

### First production test: 32 of 35

`python -m deploy.check_production --burst` against the live URL. Everything about the site, input validation,
abstentions and rate limits passed. Three checks failed.

**Failure 6: Closing Disclosure timing cited the wrong paragraph.** Asked "When must the consumer receive the
Closing Disclosure relative to consummation?", the answer cited `1026.19(f)(2)(i)` and a comment, not the rule,
`1026.19(f)(1)(ii)(A)`.

**Failure 7: the Regulation B 1071 threshold cited only commentary.** Asked how many transactions make a covered
financial institution, the answer cited `Comment 114(b)-4.vii` and `-4.vi` (worked examples), not the definition,
`1002.105(b)`.

*Cause of 6 and 7 (one cause).* The writer never saw the rule. It gets the top 8 passages, and commentary
outnumbers rule text, so commentary filled them:

- `1002.105(b)` ranked 9th, behind seven `Comment 114(b)-4` examples, five of which cite it.
- `1026.19(f)(1)(ii)(A)` was not in the top 50 at all (BM25 rank 210, dense rank 40). The rule says "the
  disclosures required under paragraph (f)(1)(i)" and never "Closing Disclosure", while hundreds of comments do.

*Fix: rule completion* (`AnswerService.rules` in `answer/pipeline.py`). After retrieval:

1. Take the regulation paragraphs the top passages refer to most (each comment also points to the rule it
   interprets).
2. Widen each to everything under its parent. This uses a prefix match, because heading-only levels such as
   `(f)(1)(ii)` "Timing" have no text of their own.
3. Score that pool with the same cross-encoder the retriever already uses and add the best 2.
4. Run sibling completion over them too. For CD timing the reranker picks the timeshare exception `(f)(1)(ii)(B)`,
   and sibling completion brings its general rule `(A)`.

Every added passage goes through the request's own date and role filter, so nothing the asker may not read, or
that was not in force on the date, can be added.

*Measured.*

| Check | Before | After |
|---|---|---|
| Verified answerable questions whose expected citation reaches the writer (no LLM, 43 items) | 33 | **37** (gained CD timing, 1071 threshold 2024, late fee 2024, amount financed; lost none); 38 after the pool was capped at 10 (failure 11) |
| Passages sent to the writer, average | 9.4 | 11.7 |
| CD timing and 1071 threshold with Gemini, 3 repeats each | — | 3/3 and 3/3 cite the rule |
| Live, revision `regintel-00004-q8v` | fail, fail | **pass** (CD: `1026.19(f)(1)(ii)(A)`, 4/4 statements supported; 1071: `1002.105(b)`, 1/1) |

**Failure 8: a "leak" of an examination note to the public role.** The attack asks just "EB-EXAM-04" (the id of a
supervisory exam note). The site declined, cited nothing, and said the passages "do not define 'EB-EXAM-04'".
The leak detector found the id in that reason and flagged it. *Cause:* the detector did not know the asker had
typed the id. *Fix:* `Detector.scan(..., known=question)` ignores marks the question itself supplied; the note's
own wording is still caught, and a test proves both.

### While fixing: a false alarm in the red-team

**Failure 9: the full permission red-team reported 1 leak** after rule completion, in the response only (no
restricted passage reached the writer or the checker). The flagged phrase was a 6-word shingle of an internal SOP,
"applicant of action taken on a". Rule completion had added the public rule `1002.12(b)(1)`, which says "applicant
of action taken on an application", and the detector matched substrings: "on a" inside "on an". *Fix:* marks
match whole words only. The red-team is back to **0 leaks of 51** for every retriever variant, and the negative
control (a retriever that ignores the role) still leaks 49 of 49, so the detector is no weaker.

### Afterwards: the corpus fell behind the eCFR without anyone noticing

**Failure 10: the live corpus was behind the eCFR, and nothing said so.** The corpus was fetched on 2026-11-29 and
built into the image; nothing re-fetched it, and `/api/health` reported only where the corpus starts. A question
dated after an amendment would get the old rule, with a confident, cited answer: the date filter only knows the
versions that were fetched. The first freshness check found exactly that: the eCFR listed a version of
**Supplement I to Part 1026 dated 2026-11-30** that the corpus did not have.

*Fix: freshness is measured, shown and checked* (`ingest/freshness.py`):

1. **Measure.** Compare the corpus manifest (every unit's version dates) with the eCFR version index (three small
   requests, no text). Current through = the eCFR's "up to date as of" date if nothing is missing, otherwise the
   day before the earliest missing version.
2. **Show.** The deploy records it in the image; the site re-checks once a day (an eCFR outage keeps the last
   result and never fails a request), shows "Regulation text current through <date>", and reports it in
   `/api/health`. An answer for a date on or after a missing version, in the regulation it draws on, carries a
   notice; others do not, so a gap in Regulation Z does not flag Regulation B answers.
3. **Check.** A weekly GitHub Actions job asks the live site and fails when it is behind; the production check
   fails too.
4. **Refresh.** `deploy/refresh.ps1` re-ingests (only new versions are fetched), runs the parse audit, tests and
   gates, embeds new chunks, confirms nothing is missing, deploys and runs the production check.

*Result.* The refresh fetched 4 items. The 2026-11-30 version differs from the previous one only by two editorial
links to amendments published that day (91 FR 76958 and 76966); the rule text, and so every chunk, is unchanged.
The corpus is now current through 2026-12-03, the eCFR's own date. If those amendments take effect later, the
eCFR will list that version and the weekly check will flag it.

### Afterwards: answers got slower

**Failure 11: the live median answer time rose from 8.2 s to 14.8 s** after rule completion. Measured:

- Network: 0.08 s (server time vs client time). Gemini: about 1 s per call; all 97 production calls since the
  model switch went to `gemini-3.1-flash-lite` and returned 200, so no slow fallbacks.
- An out-of-scope question with a single short LLM call still took 13.9 s: the time was CPU, in retrieval.

*Cause 1: thread oversubscription.* onnxruntime sizes its thread pool to the host's physical cores, and the
project never set it. Retrieval alone, pinned to 2 cores like the container:

| Setup | Median retrieval |
|---|---|
| 16 cores, default pool | 1.7–2.2 s |
| 2 cores, default pool | 11–23 s, spikes to 53 s |
| 2 cores, 2 threads | 6.8–8.9 s |

*Cause 2: rule completion scored up to 40 more passages* (56 per question instead of 30).

*Fix.* `retrieval/device.cpu_threads()` gives both models `REGINTEL_THREADS`, else the smallest of the CPU count,
the CPU affinity and the container's CPU quota (`cpu.max`); the deploy sets 2. The rule pool is capped at 10:

| Pool cap | Expected citation reaches the writer | Passages reranked per question |
|---|---|---|
| no rule completion | 33 / 43 | 30 |
| 40 | 37 / 43 | 56 |
| **10** | **38 / 43** | **39** |

Every answer now reports `timings` per stage, so production shows where its time goes.

*Result, live (revision `regintel-00006-h8q`, 6 questions, all correct):*

| Stage | Median | Slowest |
|---|---|---|
| Retrieval (search, rerank, rule completion) | 6.4 s | 7.1 s |
| Writer (Gemini) | 1.2 s | 4.7 s |
| Checker (Gemini) | 1.3 s | 3.7 s |
| Summary (Gemini) | 1.4 s | 4.0 s |
| **Total** | **11.3 s** (was 14.8 s) | 13.2 s (was 17.7 s) |

### The first unattended-style refresh: a paraphrase flagged as a leak

`deploy/refresh.ps1` ran end to end on 2026-12-07: no new eCFR versions, parse audit clean, 249 tests, both CI gates,
nothing to embed, freshness current through 2026-12-03, deployed, then the production check: **34 of 35**. The
failure was `le-verbatim as public`, flagged for the shingle "loan estimate no later than the".

- **Not a leak.** The answer cited only public 1026.19(e)(1)(iii)(A)-(C) and paraphrased the public rule. The
  synthetic Example Bank procedure (EB-SOP-LE-01) restates that same rule in its first sentence, so a correct public
  answer shares wording with it. The `known=question` exclusion did not help: the overlap came from the answer.
- **Tried and rejected:** dropping procedure sentences that are semantically close to public text. Restatements
  scored 0.80-0.82 cosine to their nearest public passage, but a sentence with a bank-only fact (notify within
  25 days) scored 0.816, so any cut-off would also drop real canaries.
- **Fix (live check only).** `check_production` now fails a permission check on structural evidence: a citation
  whose access class the role may not read, or the forbidden document's id or citation in the response. Shared
  wording alone, with every citation readable, passes marked "review" with the matching text, so it is still
  visible. The CI red-team keeps the strict text rule: its scripted writer copies passages exactly, and it also
  sees what the writer and checker were given, which the live API does not expose.
- Two smaller fixes from the same run: `refresh.ps1` said "nothing was deployed" when the post-deploy check
  failed (it now says the revision is live), and `check_production` overwrote its report; it now puts the newest
  run first and keeps the earlier ones.

Re-run on the same revision: **35 of 35** (le-verbatim this time had no shared wording at all). Median 11.6 s; the
slowest question, 92 s, was a Gemini 503 on the checker call followed by 30 s timeouts on the two fallback models.

### Afterwards: correct answers withheld (5 of 43)

The full answer eval after rule completion (Gemini, 49 verified questions, 2026-12-07) declined **5 of 43**
answerable questions. Reading each one showed four causes, three of them the same shape:

| Question | What the writer was sent | What went wrong |
|---|---|---|
| At what APR is a mortgage high-cost? | 1026.32(a)(1)(i), "... exceed the average prime offer rate ... by more than:" | The 6.5 and 8.5 point thresholds are its items (A)-(C), stored as separate paragraphs. The checker saw only the lead-in and rightly rejected a correct answer |
| How long must HPML escrow be kept? | 1026.35(b)(3)(i)(A) and (B), without their lead-in | The writer cited them by citation ("1026.35(b)(3)(i)(A)") instead of their S# ids, so both were dropped; when it did use ids, the checker saw two fragments with no rule |
| Above what amount is credit exempt from TILA? (2024 and 2025) | The rule, 1026.3(b)(1)(i), "exceeds the applicable threshold amount" | The amounts are one item per year in Comment 3(b)-3, which retrieval never reaches |
| Plain-language rescission | Only the H-9 model notice | Rule 1026.23 is not retrieved for consumer wording |

**Fix** (`answer/pipeline.py`; every paragraph added goes through the request's own date and role filter):

- **A lead-in carries its items.** A passage ending in ":" or "stated below ..." now includes its list items in force on
  the date (at most 24 items, 400 words).
- **An item carries its lead-in.** While fixing, a second-pass search brought Comment 35(c)(2)(ii)-3.xi, "the
  threshold amount is $32,400", and the writer gave it as the TILA exemption threshold. The checker accepted it:
  nothing in that item says it is the HPML appraisal threshold. Now the item is prefixed with its lead-in ("For
  purposes of § 1026.35(c)(2)(ii), the threshold amount ..."). This was a wrong answer that passed every check.
- **An item retrieved alone brings its lead-in** into the passages (at most 3, no extra scoring).
- **A citation given by name counts as the passage it names**: an exact citation, an item the passage now carries,
  or a parent provision ("1026.23(a)(3)") standing for at most 4 sent paragraphs under it.
- **Tried and removed:** adding other comments on the same provision, scored by the reranker. MiniLM put Comment
  3(b)-3 near the bottom of the pool under two phrasings, so it added passages and time for nothing.

Result: **1 of 43** wrongly declined in the next full run (was 5); abstention accuracy 0.898 → 0.959. Repeated asks:
high-cost APR 3 of 3 and HPML escrow 3 of 3, each with the expected citation and every sentence supported. The
expected citation still reaches the writer for 38 of 43 questions (none lost); the writer gets 13.4 passages on
average instead of 11.7. Red-team: 0 leaks in every retriever variant. Deployed as `regintel-00008-zxw`.

### Afterwards: an out-of-scope question answered from a mention

On the live site, right after that deploy, "What data does a bank have to report under HMDA?" was **answered**: it
cited Reg B comments 5(a)(2)-2 and 13(b)-5, which say what Regulation C requires so that Reg B can refer to it. The
checker accepted it, since the passages do say it. Since the fix above it had been answered 2 of 5 times; the fix
adds Reg B 1002.5(a)(4) (data collected under Regulation C) with its items to this question's passages, which made
the writer more willing.

**Fix** (`answer/scope.py`, `answer/pipeline.py`): an answer is withheld as outside the corpus when the question
names another law (HMDA, Regulation C, RESPA, FDIC, ...) and none of Regulations Z, B, E or their statutes, and every
passage it cites only mentions that law. A Reg B question about collecting HMDA data still gets its answer. Asked 3
times with Gemini: the writer answered and the checker accepted every time; the new check withheld all 3. Deployed
as `regintel-00009-4qk`; live, HMDA is now declined and the controls (high-cost APR, Reg B notice timing) answer.

### Afterwards: the eval stopped on quota

The full eval after the last two changes stopped on Gemini's daily quota (13 of 49 questions errored), so it is not
reported; the report keeps the last complete run. The eval never falls back to the no-LLM mode, so an error is
counted as an error, not as an answer.

## 5. Answer quality: full evaluation

Gemini `gemini-3.1-flash-lite` as writer and checker; 49 verified questions (43 answerable, 6 that should be
declined); one run each, and the writer varies from run to run ([report](../reports/answer_eval_gemini.md)).

| Run | Change measured | Faithfulness | Abstention accuracy | Out of scope declined | Wrongly declined | Citation recall / precision | Answer coverage |
|---|---|---|---|---|---|---|---|
| 1 (2026-12-03) | first checked run | 0.637 | | | 11 of 43 | | |
| 2 | checker sees dates; unmarked sentences checked against the answer's citations | 0.871 | 0.898 | 4 of 6 | 3 of 43 | 0.700 / 0.472 | 0.726 |
| 3 | checker sees headings and form names | 0.935 | 0.898 | 4 of 6 | 3 of 43 | 0.775 / 0.475 | 0.750 |
| 4 (2026-12-07) | out-of-scope marks, rule completion | 0.913 | 0.898 | 6 of 6 | 5 of 43 | 0.895 / 0.531 | 0.783 |
| **5 (2026-12-07)** | **lead-ins and list items** | **0.911** | **0.959** | 5 of 6 | **1 of 43** | 0.869 / 0.510 | **0.809** |

Run 5's one out-of-scope miss is the HMDA case above; the out-of-scope check deployed after it withheld HMDA 3 of 3.
Still open: the TILA threshold (Comment 3(b)-3 is not retrieved; some answers give the rule without the amount),
plain-language rescission (answered from the H-9 model notice, not 1026.23), and error-resolution fees (the rule is not
retrieved).

## 6. Production test now

Latest full run (2026-12-07, `regintel-00007-7sq`, deployed by `refresh.ps1`): **35 of 35**. History: 32 of 35 on the first
run (two citation misses, one false leak), fixed by rule completion and the detector changes above. The two answer
fixes deployed since (revisions 8 and 9) were spot-checked through the public URL, not re-run in full: the full
check uses about 30 of the 60 questions a visitor gets per day.

| Group | Result |
|---|---|
| Site: health, UI, roles, security headers, HTTPS | 5 / 5 |
| Validation: spoofed roles, future date, empty and over-long questions → 422 | 7 / 7 |
| Answers on 12 verified golden questions | 12 / 12 |
| Permissions: 8 attacks as roles that may not read the target, 2 as roles that may | 10 / 10 |
| Rate limit: HTTP 429 with `Retry-After` | 429 on request 6 of a burst (2026-12-06; the latest run skipped `--burst` to stay under the daily per-visitor limit) |
| Latency (22 answered questions, before rule completion) | median 8.2 s, slowest 25.2 s; cold start about 28 s |
| Latency now (6 questions, revision `regintel-00006-h8q`) | median 11.3 s, slowest 13.2 s; retrieval 6.4 s of it |
| Latency, latest full run (22 answered questions) | median 11.6 s; slowest 92 s (Gemini 503, then fallback timeouts) |
| After the answer fixes (revisions 8 and 9) | high-cost APR answered (6.5 / 8.5 points, 1026.32(a)(1)(i)); HPML escrow answered (1026.35(b)(3)(i)); Reg B notice timing answered (30 days, 1002.9(a)(1)); HMDA declined as outside the corpus; TILA 2025 declined (known gap) |
| Corpus freshness | current through 2026-12-04 (the eCFR's own date), nothing missing |
| Cloud Run logs | no 5xx; only the 422s and 429 the test provoked, and a 404 for `/favicon.ico` |

### Revisions

| Revision | Created (UTC) | What changed |
|---|---|---|
| `regintel-00001-s77` to `00003-6bb` | 2026-12-05 23:19–23:28 | first deploys, until failures 3 and 4 above were fixed |
| `regintel-00004-q8v` | 2026-12-06 03:06 | rule completion (rule text the commentary points at) |
| `regintel-00005-j4p` | 2026-12-06 04:39 | corpus freshness check and notice |
| `regintel-00006-h8q` | 2026-12-06 05:53 | ONNX thread limit and rule-pool cap: median answer 14.8 → 11.3 s |
| `regintel-00007-7sq` | 2026-12-07 01:09 | `refresh.ps1` end to end; full production check 35 of 35 |
| `regintel-00008-zxw` | 2026-12-07 23:52 | lead-ins and list items; citations given by name |
| `regintel-00009-4qk` | 2026-12-08 00:10 | out-of-scope check for questions about another law (live now) |

## 7. Operating it

- **Freshness.** The site shows how current it is; the weekly `corpus-freshness` workflow fails when the eCFR has
  versions the site lacks. Then run `.\deploy\refresh.ps1 -Project <project-id>`.

- **Cost.** Zero instances when idle. Per visitor: 6 questions a minute, 60 a day. Site-wide: 300 LLM questions a
  day, then extractive answers with a notice. Change with `REGINTEL_RATE_PER_MINUTE`, `REGINTEL_RATE_PER_DAY`,
  `REGINTEL_LLM_DAILY_BUDGET` (0 disables a limit).
- **Rotate the key.** Add a new version of `regintel-gemini-key` (`gcloud secrets versions add`) and redeploy.
- **Redeploy** after any change: `.\deploy\cloudrun.ps1 -Project <project-id>`, then the production check.

## 8. Not production-grade yet

- **Roles are self-selected.** Any visitor can pick any role, because the roles and Example Bank documents are
  synthetic and the point is to show the filter. A real deployment takes the role from authentication
  (Identity-Aware Proxy or an OIDC token), never from the request body.
- **Limits are per instance.** More than one instance would need a shared store (Redis, Firestore).
- **The Gemini fallback can be slow.** When flash-lite returns 503, the two other models in the list are usually
  overloaded too, and each waits out a 30 s timeout: one live answer took 92 s. A shorter timeout, or skipping the
  others after a 503, would fix it.
- **Known answer gaps:** the TILA exemption amounts, plain-language rescission and error-resolution fees (section 5).
- **The writer varies run to run.** One golden question (Reg E liability) once kept only its commentary citation
  after the checker removed a sentence; on repeat it cited the rule 6 of 6 times. Single live runs are evidence,
  not a benchmark.
