# Pasang bot sebagai service Windows (mode paper/select; live tetap ditolak tanpa --i-understand).
# Jalankan PowerShell sebagai Administrator dari akar repo:
#   .\scripts\install_windows_service.ps1 -Confirm
# Service tidak menyimpan kunci API; rahasia tetap dibaca dari .env oleh proses.
param(
    [string]$ServiceName = "BotKripto",
    [string]$Config = "config/bot.yaml",
    [string]$Python = ".\.venv\Scripts\python.exe",
    [switch]$Confirm
)
$ErrorActionPreference = "Stop"
if (-not $Confirm) {
    throw "Tambahkan -Confirm setelah meninjau config. Service akan berjalan dengan mode dari config (default paper/select)."
}
$repo = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
$pythonPath = (Resolve-Path (Join-Path $repo $Python)).Path
$configPath = (Resolve-Path (Join-Path $repo $Config)).Path
if (Get-Service -Name $ServiceName -ErrorAction SilentlyContinue) {
    throw "Service '$ServiceName' sudah ada. Hentikan dan hapus dulu bila ingin memasang ulang."
}
$binPath = "cmd.exe /c cd /d `"$repo`" && `"$pythonPath`" -m botkripto --config `"$configPath`" run"
& sc.exe create $ServiceName binPath= $binPath start= demand DisplayName= "Bot Kripto (paper)" | Out-Null
if ($LASTEXITCODE -ne 0) { throw "sc.exe create gagal (kode $LASTEXITCODE)." }
& sc.exe description $ServiceName "Bot paper/select dengan batas rugi keras; live butuh --i-understand manual." | Out-Null
Write-Host "Service '$ServiceName' terpasang (manual start)."
Write-Host "Mulai : Start-Service -Name $ServiceName"
Write-Host "Cek   : python -m botkripto health"
Write-Host "Hapus : .\scripts\uninstall_windows_service.ps1 -Confirm"
