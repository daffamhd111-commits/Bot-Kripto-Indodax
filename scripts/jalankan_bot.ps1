# Menjalankan bot dan menyalakan ulang otomatis bila proses berhenti.
# Contoh (paper, default):  .\scripts\jalankan_bot.ps1
# Mode live HANYA setelah bukti paper trading ada dan `check-live` dan `check-indodax` lolos:  .\scripts\jalankan_bot.ps1 -Live
# Peringatan: menyalakan ulang bot TIDAK melindungi posisi saat bot mati. Stop adalah perangkat lunak.
param(
    [int]$JedaDetik = 15,
    [string]$Config = "config/bot.yaml",
    [switch]$Live
)
$ErrorActionPreference = "Continue"
Set-Location (Split-Path -Parent $PSScriptRoot)
New-Item -ItemType Directory -Force -Path logs | Out-Null
$py = ".\.venv\Scripts\python.exe"
if (-not (Test-Path $py)) { Write-Error "venv tidak ditemukan. Jalankan: python -m venv .venv; .\.venv\Scripts\python.exe -m pip install -e '.[dev]'"; exit 1 }
$argumen = @("-m", "botkripto", "--config", $Config, "run")
if ($Live) { $argumen += "--i-understand" }
while ($true) {
    $log = "logs\bot-$(Get-Date -Format 'yyyyMMdd').log"
    "[$(Get-Date -Format s)] memulai bot ($(if ($Live) {'LIVE'} else {'paper/sesuai config'}))" | Add-Content -Path $log -Encoding utf8
    & $py @argumen *>> $log
    $kode = $LASTEXITCODE
    "[$(Get-Date -Format s)] bot berhenti (kode $kode); menyalakan ulang dalam $JedaDetik detik" | Add-Content -Path $log -Encoding utf8
    Start-Sleep -Seconds $JedaDetik
}
