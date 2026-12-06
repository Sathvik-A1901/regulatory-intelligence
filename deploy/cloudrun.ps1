# Deploy the API and UI to Google Cloud Run from this checkout (no local Docker: Cloud Build builds the image).
#
#   .\deploy\cloudrun.ps1 -Project my-gcp-project [-Region us-central1] [-Service regintel]
#
# Before the first run (once): gcloud CLI installed and logged in, a project with billing, and the Gemini key in
# Secret Manager as "regintel-gemini-key" (see deploy/README.md). The key never passes through this script.
param(
    [Parameter(Mandatory = $true)][string]$Project,
    [string]$Region = "us-central1",
    [string]$Service = "regintel",
    [string]$Secret = "regintel-gemini-key"
)
# gcloud reports progress on stderr, which Windows PowerShell turns into error records: check exit codes instead.
$ErrorActionPreference = "Continue"
Set-Location (Split-Path $PSScriptRoot -Parent)

foreach ($f in @("data/processed/chunks.jsonl", "data/processed/embeddings/emb_BAAI_bge-small-en-v1.5.npz")) {
    if (-not (Test-Path $f)) { throw "$f is missing: build the corpus first (python -m ingest.flow --offline)." }
}

# Record how current the corpus is (data/processed/freshness.json, baked into the image). A stale corpus still
# deploys, but says so: the site shows it and answers for later dates carry a notice. Refresh: deploy/refresh.ps1.
$py = if (Test-Path ".venv/Scripts/python.exe") { ".venv/Scripts/python.exe" } else { "python" }
& $py -m ingest.freshness --write
if ($LASTEXITCODE -ne 0) { throw "freshness check failed (is the eCFR reachable?)" }

gcloud config set project $Project | Out-Null
gcloud services enable run.googleapis.com cloudbuild.googleapis.com artifactregistry.googleapis.com secretmanager.googleapis.com
if ($LASTEXITCODE -ne 0) { throw "could not enable the APIs (is billing linked?)" }

gcloud secrets describe $Secret --format="value(name)" *> $null
if ($LASTEXITCODE -ne 0) { throw "Secret '$Secret' not found. Create it first (deploy/README.md, step 3)." }

# The build and the service both run as the default compute service account (the default for new projects). It
# needs the Cloud Build builder role to build from source, and read access to the one secret the service uses.
$number = gcloud projects describe $Project --format="value(projectNumber)"
$sa = "serviceAccount:$number-compute@developer.gserviceaccount.com"
gcloud projects add-iam-policy-binding $Project --member=$sa --role="roles/cloudbuild.builds.builder" `
    --condition=None | Out-Null
if ($LASTEXITCODE -ne 0) { throw "could not grant the build role" }
gcloud secrets add-iam-policy-binding $Secret --member=$sa --role="roles/secretmanager.secretAccessor" `
    --condition=None | Out-Null

# One instance at most: the rate limits and the daily LLM budget are kept in memory (api/guard.py), and it caps
# the bill. 2 vCPU / 4 GiB: the process uses about 2.2 GB (models, embeddings, one BM25 index per role).
gcloud run deploy $Service --source . --region $Region --allow-unauthenticated --quiet `
    --cpu 2 --memory 4Gi --cpu-boost --min-instances 0 --max-instances 1 --concurrency 8 --timeout 120 `
    --set-secrets "GEMINI_API_KEY=${Secret}:latest" `
    --set-env-vars "REGINTEL_ANSWERER=gemini,REGINTEL_GEMINI_MODEL=gemini-3.1-flash-lite,REGINTEL_LLM_DAILY_BUDGET=300,REGINTEL_RATE_PER_MINUTE=6,REGINTEL_RATE_PER_DAY=60,REGINTEL_THREADS=2"
if ($LASTEXITCODE -ne 0) { throw "deploy failed" }

$url = gcloud run services describe $Service --region $Region --format="value(status.url)"
Write-Host "Deployed: $url"
Invoke-RestMethod "$url/api/health" | ConvertTo-Json -Compress
