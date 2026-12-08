# Deploying to Google Cloud Run

Live: <https://regintel-679866495893.us-central1.run.app>. The full story (design, every failure on the way and its
fix) is in [docs/deployment_walkthrough.md](../docs/deployment_walkthrough.md).

The container (`Dockerfile`) runs the API and UI on CPU: hybrid retrieval with the MiniLM reranker, Gemini as the
writer and checker, and the no-LLM mode as the fallback. Cloud Build builds it from this checkout, so Docker is not
needed locally. The processed corpus (`data/processed/chunks.jsonl` and the embedding cache) is gitignored but is
uploaded with the source (see `.gcloudignore`). `.env` is never uploaded.

## What it costs and how it is limited

| Setting | Value | Why |
|---|---|---|
| CPU / memory | 2 vCPU, 4 GiB | the process uses about 2.2 GB; a question takes about 1.5 s of retrieval on CPU |
| Instances | 0 to 1 | scales to zero when idle (no charge); one instance keeps the in-memory limits site-wide and caps the bill |
| Answer time | median 11.3 s (retrieval 6.4 s on 2 vCPU, three Gemini calls about 1–1.5 s each); every answer reports `timings` per stage |
| Cold start | about 10–30 s | models are baked into the image; every role's index is built before the port opens |
| Per visitor | 6 questions a minute, 60 a day | over the limit: HTTP 429 with a wait time |
| Whole site | 300 LLM questions a day | after that, answers come from the no-LLM mode with a notice, until midnight UTC |

Change the limits with `REGINTEL_RATE_PER_MINUTE`, `REGINTEL_RATE_PER_DAY` and `REGINTEL_LLM_DAILY_BUDGET`
(0 disables a limit).

## One-time setup (yours: accounts and keys)

1. Install the gcloud CLI and log in:
   ```powershell
   winget install Google.CloudSDK
   ```
   ```powershell
   gcloud auth login
   ```
2. Create a project and link a billing account (console.cloud.google.com → New project → Billing). Note the
   project id.
3. Put the Gemini key in Secret Manager. This reads it from your terminal, so it never appears in shell history.
   (PowerShell adds a newline to anything piped to gcloud; the app strips it, so the key still works.)
   ```powershell
   gcloud services enable secretmanager.googleapis.com --project YOUR_PROJECT
   ```
   ```powershell
   $k = Read-Host "Gemini API key" -AsSecureString; [Runtime.InteropServices.Marshal]::PtrToStringAuto([Runtime.InteropServices.Marshal]::SecureStringToBSTR($k)) | gcloud secrets create regintel-gemini-key --data-file=- --project YOUR_PROJECT
   ```

## Deploy (and every redeploy)

```powershell
.\deploy\cloudrun.ps1 -Project YOUR_PROJECT
```

It enables the APIs, lets the service read the secret, builds and deploys, and prints the URL and `/api/health`.
To rotate the key: `gcloud secrets versions add regintel-gemini-key --data-file=-` and redeploy.

## Keeping the regulation text current

The site knows how current its corpus is. `python -m ingest.freshness` compares the corpus with the eCFR's own
version index: a version the eCFR lists and the corpus lacks means it is behind. The deploy script records the
result (`data/processed/freshness.json`, baked into the image); the running site re-checks the eCFR once a day,
shows "Regulation text current through <date>" and reports it in `/api/health` under `corpus`. An answer for a
date on or after a missing version, in the regulation it draws on, carries a notice.

A weekly GitHub Actions job (`.github/workflows/freshness.yml`) asks the live site and fails when it is behind,
so GitHub notifies the repository owner. To catch up:

```powershell
.\deploy\refresh.ps1 -Project YOUR_PROJECT
```

It fetches only the new versions, runs the parse audit, tests and both CI gates, embeds new chunks, confirms
nothing is missing, deploys and runs the production check, stopping at the first failure.

Test the live site end to end (paced under the rate limit; about 30 questions):
`python -m deploy.check_production --burst [--url https://...]` -> `reports/production_check.md` (newest run first,
earlier runs kept). A permission check fails on a citation the role may not read or the internal document's id; wording
shared with an internal document that restates public law is shown as "pass (review)".

Logs: `gcloud run services logs read regintel --region us-central1`. Every access decision is logged as JSON by
`retrieval/entitlements.py` (logger `regintel.audit`).

## Before calling it production

- **Roles are self-selected.** The UI lets any visitor pick any role, because the roles and Example Bank documents
  are synthetic and the point is to show the filter. A real deployment would take the role from authentication
  (for example Identity-Aware Proxy or an OIDC token), never from the request body.
- **Limits are per instance.** With more than one instance they would need a shared store (Redis, Firestore).
