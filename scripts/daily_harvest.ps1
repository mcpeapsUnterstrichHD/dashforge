param(
    [int]$Seconds = 7200,
    [switch]$Publish
)

$ErrorActionPreference = "Stop"
Set-Location $PSScriptRoot\..
$env:PYTHONIOENCODING = "utf-8"

Write-Host "[dashforge] daily harvest: realtime events + freshness + dorks + validation ($Seconds s)" -ForegroundColor Cyan
python -m dashforge run --seconds $Seconds
python -m dashforge export
python -m dashforge status

if ($Publish) {
    if (-not $env:VAULT_TOKEN -or -not $env:VAULT_REPO) {
        Write-Host "Set VAULT_TOKEN and VAULT_REPO to publish to the private vault." -ForegroundColor Yellow
    } else {
        python -m dashforge publish
    }
}

Write-Host "`nWorking keys: exports/working_keys.txt" -ForegroundColor Green
Write-Host "Proof pack:   exports/proof_pack.md" -ForegroundColor Green
Write-Host "Report:       exports/report.md" -ForegroundColor Green
