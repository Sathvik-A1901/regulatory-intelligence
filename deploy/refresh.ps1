# Bring the corpus up to date with the eCFR and redeploy, stopping at the first failed gate.
#
#   .\deploy\refresh.ps1 -Project my-gcp-project [-Region us-central1]
#
# 1. ingest.flow fetches only what is new (every earlier version is cached in data/raw).
# 2. The parse audit fails on any new parse problem; the tests and both CI gates must pass.
# 3. Newly added chunks are embedded into the cache that the image ships with.
# 4. ingest.freshness must now find nothing missing.
# 5. cloudrun.ps1 deploys; check_production tests the live site (about 30 questions of the day's quota).
param(
    [Parameter(Mandatory = $true)][string]$Project,
    [string]$Region = "us-central1"
)
$ErrorActionPreference = "Continue"
Set-Location (Split-Path $PSScriptRoot -Parent)
$py = if (Test-Path ".venv/Scripts/python.exe") { ".venv/Scripts/python.exe" } else { "python" }

$deployed = $false
function Step([string]$name, [scriptblock]$run) {
    Write-Host "`n== $name"
    & $run
    if ($LASTEXITCODE -ne 0) {
        $what = if ($script:deployed) { "the new revision is live; see reports/production_check.md" } else { "nothing was deployed" }
        throw "$name failed (exit $LASTEXITCODE); $what."
    }
}

Step "Fetch new eCFR versions and rebuild the corpus" { & $py -m ingest.flow }
Step "Parse audit (no new problems)" { & $py -m evals.parse_audit --fail-on-new }
Step "Tests" { & $py -m pytest -q }
Step "Retrieval gate" { & $py -m evals.run_suite --smoke --min-recall 1.0 }
Step "Permission gate" { & $py -m evals.run_redteam --smoke --max-leaks 0 }
Step "Embed new chunks" {
    $env:REGINTEL_ANSWERER = "extractive"; $env:REGINTEL_FRESHNESS = "0"
    & $py -c "from api.app import default_service; default_service()"
    Remove-Item Env:REGINTEL_ANSWERER, Env:REGINTEL_FRESHNESS
}
Step "Corpus matches the eCFR" { & $py -m ingest.freshness --write --fail-if-stale }
Step "Deploy" { & (Join-Path $PSScriptRoot "cloudrun.ps1") -Project $Project -Region $Region }
$deployed = $true
Step "Production check" { & $py -m deploy.check_production }
Write-Host "`nRefreshed and deployed."
