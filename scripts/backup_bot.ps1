# Backup konsisten SQLite tanpa mematikan bot. Tidak pernah menimpa backup lama.
param(
    [string]$Config = "config/bot.yaml",
    [string]$OutputDirectory = "data/backups"
)
$ErrorActionPreference = "Stop"
Set-Location (Split-Path -Parent $PSScriptRoot)
$python = ".\.venv\Scripts\python.exe"
if (-not (Test-Path -LiteralPath $python)) {
    throw "venv tidak ditemukan. Jalankan instalasi proyek terlebih dahulu."
}
New-Item -ItemType Directory -Force -Path $OutputDirectory | Out-Null
$stamp = Get-Date -Format "yyyyMMdd-HHmmss"
$output = Join-Path $OutputDirectory "bot-$stamp.db"
& $python -m botkripto --config $Config backup-db --out $output
if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
Write-Host "Backup selesai dan telah diverifikasi: $output"
