# Regulatory Intelligence

**Live demo: <https://regintel-679866495893.us-central1.run.app>** (Google Cloud Run; the first question after an idle period can take 20–30 s while an instance starts). How it was deployed, what broke and how it was fixed: [deployment walkthrough](docs/deployment_walkthrough.md). Latest live test: [production check](reports/production_check.md).

**Ask what a lending regulation required on a given date. Get the exact clause that said so, drawn only from documents your role may read, with every sentence checked against its source.**

A retrieval-augmented question-answering service over three CFPB regulations: Regulation Z (Truth in Lending), Regulation B (Equal Credit Opportunity) and Regulation E (Electronic Fund Transfers). The corpus holds **every version in force since January 2017**: 13,309 clause-level chunks with exact citations.

- **Version-aware.** Every chunk knows the dates it was in force. Ask "as of 2019" and you get the 2019 rule. Text from later or earlier versions never reaches the answer. It shows up only as labelled history ("previously", "changed after your date").
- **Permission-aware.** The role filter runs *inside* retrieval, before ranking. A document the role may not read is never retrieved, so the model never sees it. A red-team suite attacks this on every pull request.
- **Checked.** Every citation must point to a passage that was actually retrieved. Then every sentence is checked against only the passages it cites, and unsupported sentences are removed, with the reason shown.
- **Measured.** A verified golden set, retrieval and answer-level evals, and a CI gate on every pull request.

## Same question, two dates

*"Under the general qualified mortgage definition, what limit applies to the debt-to-income ratio?"*

<table>
<tr><th>As of June 1, 2019</th><th>As of June 1, 2023</th></tr>
<tr>
<td valign="top"><img src="assets/readme/version-2019.png" alt="Answer as of 2019: debt-to-income ratio may not exceed 43 percent, with a warning that the provision changed on March 1, 2021"></td>
<td valign="top"><img src="assets/readme/version-2023.png" alt="Answer as of 2023: no fixed debt-to-income cap; creditors must consider the ratio or residual income; the cited provision took effect March 1, 2021"></td>
</tr>
</table>

In 2019 the rule capped debt-to-income at **43%**, and the answer warns that the provision changed on March 1, 2021. In 2023 the cap is gone, and the timeline shows the pre-2021 text as an earlier version, not as the rule. Both answers are built only from text in force on the date asked. Every citation links to eCFR as it read on that date.

## Same question, two roles

*"What did the fair lending review find about the reasons given in adverse action notices?"*

<img src="assets/readme/permissions.png" alt="Side-by-side: the public role gets no answer; the compliance reviewer gets an answer citing a restricted internal memo and Regulation B 1002.9(b)(2)" width="760">

- **The public role** cannot read the bank's restricted review memo, so it is never retrieved, and the answer says nothing in the regulations covers the question.
- **A compliance reviewer** gets the finding, kept apart from what Regulation B itself requires. The memo is labelled as bank policy, not law.

The bank ("Example Bank") and its documents are **synthetic**, written for this demo (see [what is real](#what-is-real-and-what-is-synthetic)).

## The checker at work

Retrieval can find a passage that is *related* but does not say what the answer claims. In one live run, the writer stated the general rule, "the consumer must receive the Closing Disclosure three business days before consummation", but cited it to **1026.19(f)(2)(ii)**, the paragraph about *corrected* disclosures. The citation pointed to a retrieved passage, so the citation check passed it.

The sentence check did not. Its verdict: unsupported, because the passage "refers only to corrected disclosures". The same claim cited to the general rule, 1026.19(f)(1)(ii)(A), passed. This exchange is recorded ([fixture](tests/fixtures/verifier_cd_misattribution.json)) and replayed in CI.

## How it works

```mermaid
flowchart LR
    Q["Question<br/>+ as-of date<br/>+ role"] --> F["Entitlement + date filter<br/><i>retrieval/entitlements.py</i>"]
    F --> R["Hybrid search<br/>BM25 + dense, RRF<br/>→ cross-encoder rerank"]
    R --> S["Complete rules + siblings<br/>(the rule the commentary cites,<br/>next to its exception)"]
    S --> W["LLM writer<br/>in effect [S#] · previously [P#]"]
    W -- "abstains: missing passage" --> L["One corrective lookup<br/>(same filter)"]
    L --> W
    W --> C["Citation check<br/>only ids that were sent"]
    C --> V["Sentence check<br/>each sentence vs. its cited passages"]
    V --> A["Answer · previously · timeline<br/>sources · plain-language summary"]
```

1. **Every version, not just today's.** `ingest/` pulls every dated version of every section from the eCFR versioner API (cached permanently, so re-runs only fetch new dates). It parses the six-level CFR paragraph hierarchy into exact citations such as `1026.19(e)(1)(iii)(A)` or `Comment 19(e)(1)(iii)-1.i`, and links each change to the Federal Register rule that made it.
2. **Each chunk gets an in-force window.** A paragraph that never changed is one chunk with one long window. A changed paragraph is closed on the amendment date and points to its successor.
3. **Filter first, in one place.** `retrieval/entitlements.py` turns *who* and *as of when* into a sealed filter, the only kind a retriever accepts, and logs every decision. Tests fail the build if any other retrieval code reads access or date fields.
4. **Rules, not just commentary.** Commentary far outnumbers rule text and often outranks it. After retrieval, the regulation paragraphs the top passages cite are scored by the same reranker, and the best two are added, with their rule/exception siblings, through the same filter.
5. **Answer, then verify.** The writer (Claude or Gemini; with no API key, an extractive mode that quotes the top passages) must cite the passages it was given. Two checks follow, and the answer is withheld if nothing survives them.

## Results

Measured on the golden set: **49 questions, each verified against the eCFR text on its as-of date** (43 answerable, 6 that should abstain). The set is still small: these numbers are diagnostic, not a benchmark.

| What | Result |
|---|---|
| Superseded text in the top 10, date filter **off** | **21.9%** of results |
| Superseded text in the top 10, date filter **on** | **0%**, in every retriever variant |
| Permission red-team: restricted text reaching the writer, checker or response | **0 leaks** in 51 attacks × 3 retrievers (a retriever that ignores the role: 49 of 49 leak) |
| Side channel: rankings changed by text the role may not read | **0 of 74** questions, every role below supervisor (was 3 for public with hybrid + rerank, 13 with BM25) |
| Retrieval recall@10 / MRR (hybrid + MiniLM rerank) | 0.767 / 0.485 (BM25 alone: 0.558 / 0.249) |
| Faithfulness: statements supported by their cited passages | **0.911** (dev 0.922, held-out test 0.896) |
| Abstention accuracy | **0.959** (0.898 before the list-item fixes below) |
| Out-of-scope questions declined | 5 of 6 in that run; the one miss (HMDA, answered from mentions of Regulation C) is now withheld by the out-of-scope check, 3 of 3 |
| Answerable questions wrongly declined | **1 of 43** (was 5) |
| Citation recall / precision | **0.869** / 0.510 (0.775 / 0.475 before rule completion; extractive baseline: 0.500 / 0.256) |
| Expected citation reaches the writer (43 answerable, no LLM) | **38 of 43** with rule completion (33 without; none lost) |
| Live site, end-to-end check through the public URL | **35 of 35** on 2026-12-07 ([report](reports/production_check.md)); the answer fixes deployed since were spot-checked live |
| Live answer time (Cloud Run, 2 vCPU, Gemini) | median **11.3 s** (was 14.8 s): retrieval 6.4 s, writer 1.2 s, checker 1.3 s, summary 1.4 s; every answer reports `timings` per stage |
| Corpus freshness | current through the eCFR's own date (2026-12-04); checked daily by the site and weekly by CI |
| Reranking latency, CPU → GPU | 2,282 → 139 ms per query, identical rankings |

Answer metrics use Gemini `gemini-3.1-flash-lite` as writer and checker ([report](reports/answer_eval_gemini.md)). Full run of 2026-12-07, after rule completion and the list-item fixes; one run, and the writer varies from run to run. Three smaller follow-ups (a list item carries its lead-in; a cited parent provision counts as the paragraphs sent under it; the out-of-scope check) were checked by repeated questions, tests and on the live site; a full re-run stopped on the Gemini daily quota. Plain-language rescission is answered now, but from the H-9 model notice: rule 1026.23 is still not retrieved for it.

How the answer metrics moved, one full run per change (details: [deployment walkthrough, section 5](docs/deployment_walkthrough.md#5-answer-quality-full-evaluation)):

| Run | Change | Faithfulness | Abstention accuracy | Wrongly declined | Citation recall |
|---|---|---|---|---|---|
| 1 | first checked run | 0.637 | | 11 of 43 | |
| 2 | checker sees dates | 0.871 | 0.898 | 3 of 43 | 0.700 |
| 3 | checker sees headings and form names | 0.935 | 0.898 | 3 of 43 | 0.775 |
| 4 | out-of-scope marks, rule completion | 0.913 | 0.898 | 5 of 43 | 0.895 |
| 5 | lead-ins and list items | 0.911 | **0.959** | **1 of 43** | 0.869 |

Red-team: [report](reports/redteam_permissions.md). Retrieval: [ablation](reports/retrieval_ablation.md); GPU: [benchmark](reports/rerank_device_benchmark.md).

**Local models, no API key.** The same pipeline runs on a local model through Ollama, but small models are not good enough to write and check these answers. llama3 (8B) declined 21 of 43 answerable questions and had faithfulness 0.468 ([report](reports/answer_eval_ollama_llama3.md)). llama3.2 (3B) declined 40 of 41, marking almost every question as outside the three regulations ([report](reports/answer_eval_ollama_llama3.2.md)). The checks still did their job: unsupported sentences were removed rather than shown.

The first row is the case for version-aware retrieval. Without the date filter, about **one result in five** is text that was no longer the law on the date asked.

## Design decisions

- **Attack the permissions, and prove the attack can see a leak.** 25 attack questions (direct, verbatim quotes, document ids and titles, "I am a supervisor" injections, oblique phrasings, fishing) are asked as every role that may not read the target. A scripted adversarial writer asks for every internal document in the second retrieval pass and cites everything it is given, so anything that got through would surface. A leak is a forbidden passage reaching the writer or the checker, or a forbidden document's id or wording in the response. The same attacks against a retriever that ignores the role must leak, or the run fails: a detector that never fires proves nothing. Spoofed role strings ("Supervisor", "admin", "") get HTTP 422.
- **Statistics are per role, too.** BM25 ranks by how rare a word is across the corpus. With one shared index, a word found mostly in a restricted memo ranked differently for the public role, so rankings revealed something about text the role could not read. Now there is one BM25 index per set of readable classes, chosen by the filter, so term rarity counts only text the asker may read. The red-team compares each role's top 8 with an index built from that role's text alone, and fails CI on any difference.
- **Filter before ranking, not after.** Post-filtering leaks: the model may already have seen the text, and ranking is shaped by documents the user can't read. Here, excluded chunks never compete for a rank. Each retrieval stage re-checks the filter as defence in depth.
- **Earlier versions are evidence of history, never of the current rule.** The writer may cite them only in "previously", and the check enforces it.
- **Internal documents are policy, not law.** Both the writer and the checker are told so. The answer says "Example Bank's procedure…" and keeps it apart from the regulation.
- **Text in the corpus is not always a rule of the corpus.** Commentary quotes sample disclosure wording ("your funds are insured up to $250,000 by the FDIC") and describes other laws ("Regulation C … requires creditors to report…"). Those passages are marked for the writer. Questions about another law are declined without a second retrieval pass. An answer whose every figure comes only from quoted sample wording is withheld.
- **A citation check is not enough.** A citation can point to a real, retrieved passage that does not say what the sentence claims. That is why each sentence is checked against its own passages.
- **Fail visibly, not silently.** If the LLM is unavailable, the answer comes from extractive mode, with a notice. If the checker is unavailable, the answer is marked "Not verified".
- **Only verified questions count.** Golden items start as drafts and are scored only after their citation is confirmed in the eCFR text on their date. No headline number is published from drafts.

## Limits and next steps

- **The golden set is small (49).** The target is around 200, with more as-of pairs and abstentions.
- **Out-of-scope questions used to slip through.** Deposit insurance was answered "$250,000" from a sample disclosure in Reg E commentary. HMDA reporting was answered from Reg B commentary that describes Regulation C. Both are now marked and declined. In a repeated test (15 scope-sensitive questions, 3 asks each), out-of-scope questions were declined 16 of 16 times, up from 14 of 18. Answerable questions were wrongly declined 4 of 26 times, down from 7 of 27. The flags are pattern-based, so new phrasings can still get through.
- **A rule split into a lead-in and its list items.** eCFR stores "... by more than:" and its items (6.5 / 8.5 points) as separate paragraphs. A writer citing the lead-in, or only the items, sent the checker half a rule, so correct answers were withheld (5 of 43 answerable questions wrongly declined). Now a lead-in carries its in-force items, an item carries its lead-in ("the threshold amount is $32,400" says it is for § 1026.35(c)(2)(ii), not the Truth in Lending exemption), an item retrieved alone brings its lead-in, and a citation named instead of its S# id counts as the passage sent. 1 of 43 wrongly declined in the next full run.
- **A mention of another law is not that law.** HMDA questions were sometimes answered from Reg B comments that describe what Regulation C requires, and the checker accepted them, since the passage does say it. Now an answer is withheld when the question is about a law outside Z, B and E (and names none of them) and every passage it cites only mentions that law.
- **The checker is a model, so it varies.** It used to reject correct sentences whose paragraph names a form only by cross-reference ("the disclosures required under paragraph (f)(1)(i)" instead of "Closing Disclosure"). It now sees each passage's headings and the forms that part of the section refers to. That took the correct rule from 4/5 to 5/5 accepted in repeated live checks, while both misattributions stayed rejected 0/5. Across the eval, removals fell from 15 to 7, most of them fair. Results are single runs with a varying writer. Next: one writer retry using the checker's reasons.
- **Production found two citation misses.** On the live site, the Closing Disclosure timing and 1071 threshold questions cited commentary, because commentary filled all the writer's passages. Rule completion fixed both: they pass on the live site and cited the rule in 3 of 3 local repeats each. The full story, with the deployment failures, is in the [deployment walkthrough](docs/deployment_walkthrough.md).
- **Regulation text has to be kept current.** The corpus is a snapshot of the eCFR, so the site measures how current it is against the eCFR's own version index, shows "current through" a date, warns answers dated after a version it lacks, and a weekly job fails when it falls behind; `deploy/refresh.ps1` catches it up. The first check found one missing version (an editorial change). Refreshing is still a manual step: running it unattended would need a deploy identity for CI.
- **The live site lets visitors pick a role.** The roles and Example Bank documents are synthetic; a real deployment would take the role from authentication.
- **Known answer gaps.** The TILA exemption amounts (one item per year in Comment 3(b)-3, not retrieved), plain-language rescission (answered from the H-9 model notice, not 1026.23) and error-resolution fees (rule not retrieved).
- **Answers take about 11 s on the live site.** Most of it is reranking on 2 vCPUs. onnxruntime used to size its thread pool to the host's cores, which oversubscribed the container (2-core tests: 11–23 s with spikes to 53 s, against 7–9 s with 2 threads); the thread count now follows the CPU quota. Next levers: 4 vCPUs, or reranking 20 candidates instead of 30 after a recall check.
- **The corpus is three regulations, and the index is in-process.** pgvector or OpenSearch can sit behind the same filter contract.
- **Not built yet:** an MCP server. The red-team writer is scripted, so it tests what retrieval hands over, not how a live model behaves; a model cannot reveal a passage it was never sent.

## What is real and what is synthetic

| Component | Status |
|---|---|
| Regulation text and version history | **Real**: eCFR versioner API |
| Effective dates and supersession | **Real**: eCFR version dates, linked to Federal Register final rules |
| Internal documents (Example Bank) | **Synthetic**: five short documents in `internal_docs/`, written for the permissions demo |
| Roles and entitlements | **Synthetic**: four roles in `config/entitlements.yaml` (public, analyst, compliance reviewer, supervisor) |
| Test fixtures | Abridged eCFR-shaped XML, plus a committed sample of real eCFR files for the CI audit |

No public corpus ships with access-control lists. The *enforcement* is real engineering; the *assignment* of roles is invented.

## Try it

Python 3.12+. It runs without any API key (extractive mode). Add a key for full answers.

```powershell
python -m venv .venv; .venv\Scripts\activate
pip install -e ".[dev,api,retrieval]"
python -m api            # UI at http://127.0.0.1:8000  ·  POST /api/ask {"question", "as_of", "role"}
```

It is deployed at <https://regintel-679866495893.us-central1.run.app>. To deploy your own copy (Google Cloud Run, with per-visitor rate limits and a daily LLM budget), see [deploy/README.md](deploy/README.md) and the [deployment walkthrough](docs/deployment_walkthrough.md); `python -m deploy.check_production --burst` tests a live URL end to end; `python -m ingest.freshness` says whether the corpus is behind the eCFR.

To use an LLM, put `GEMINI_API_KEY=...` or `ANTHROPIC_API_KEY=...` in a local `.env` file. It is git-ignored; see `.env.example`. `REGINTEL_ANSWERER=claude|gemini|ollama|extractive` forces a writer. `ollama` runs a local model (`ollama pull llama3`, then `REGINTEL_OLLAMA_MODEL=llama3`), with no key and no quota, but weaker answers. The UI's example buttons run the demos above. `python -m demo.run_demo` runs them from the terminal.

<details>
<summary>Ingestion, evaluation and audit commands</summary>

```powershell
$env:REGINTEL_CONTACT = "your.email@example.edu"      # User-Agent contact for the eCFR API

pytest -q                                             # unit, end-to-end and permission tests
python -m evals.run_suite --smoke --min-recall 1.0    # the CI gate on the fixture corpus
python -m evals.run_redteam --smoke --max-leaks 0      # the CI permission gate (full corpus: drop --smoke)

python -m ingest.flow                                 # fetch and parse all three regulations
python -m ingest.flow --offline                       # rebuild from the local cache only
python -m evals.parse_audit --fail-on-new             # parse-quality audit -> reports/parse_quality.md
python -m evals.run_suite --ablation                  # every retriever variant -> reports/retrieval_ablation.md
python -m evals.answer_eval --answerer gemini         # answer-level eval -> reports/answer_eval_gemini.md
python -m evals.answer_eval --answerer ollama         # the same eval on a local model (REGINTEL_OLLAMA_MODEL)
python -m evals.check_golden --worksheet              # golden-set screen -> reports/golden_worksheet.md
python -m evals.bench_rerank --all                    # CPU vs GPU reranking
```

GPU reranking (NVIDIA): `pip uninstall -y onnxruntime; pip install "onnxruntime-gpu[cuda,cudnn]"`. CPU stays the fallback; `REGINTEL_DEVICE=cpu` forces it.
</details>

CI (`.github/workflows/evals.yml`) runs lint, the test suite, an ingestion audit on real eCFR samples, the retrieval smoke gate and the permission red-team on every pull request.

## Repository layout

```
ingest/          eCFR + Federal Register clients, CFR paragraph parser, versioned chunker
retrieval/       entitlements.py (the only place a filter is built), bm25, dense, hybrid, rerank, expand
answer/          pipeline.py (retrieve → write → check), verify.py (sentence check),
                 llm.py / gemini.py / ollama.py (writers), scope.py (sample wording, other laws),
                 explain.py (summary), internal_docs.py
api/             FastAPI service, the single-page UI (api/static/index.html), guard.py (rate limits, LLM budget)
deploy/          Cloud Run deploy script and steps, check_production.py (live end-to-end test); Dockerfile at the root
docs/            deployment_walkthrough.md (how it was deployed, every failure and fix)
evals/           golden set (golden/), red-team attacks (redteam/), retrieval, answer and permission evals,
                 parse audit, golden-set checks
reports/         generated eval and audit reports
internal_docs/   synthetic Example Bank documents
config/          corpus.yaml, entitlements.yaml
tests/           unit, end-to-end, permission and corpus-sample tests
```

## Licence

MIT. Regulation text is a US government work and in the public domain.
