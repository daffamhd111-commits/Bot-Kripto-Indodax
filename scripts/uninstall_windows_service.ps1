# Hapus service Windows yang dipasang oleh install_windows_service.ps1.
# Jalankan PowerShell sebagai Administrator.
param(
    [string]$ServiceName = "BotKripto",
    [switch]$Confirm
)
$ErrorActionPreference = "Stop"
if (-not $Confirm) {
    throw "Tambahkan -Confirm. Pastikan bot sudah dihentikan dan posisi/order ditinjau."
}
$service = Get-Service -Name $ServiceName -ErrorAction SilentlyContinue
if (-not $service) {
    Write-Host "Service '$ServiceName' tidak ditemukan."
    exit 0
}
if ($service.Status -ne "Stopped") {
    Stop-Service -Name $ServiceName -Force
}
& sc.exe delete $ServiceName | Out-Null
if ($LASTEXITCODE -ne 0) { throw "sc.exe delete gagal (kode $LASTEXITCODE)." }
Write-Host "Service '$ServiceName' dihapus."
