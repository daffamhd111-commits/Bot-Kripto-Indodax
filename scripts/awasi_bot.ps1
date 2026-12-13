# Pengawas terpisah: kirim peringatan Telegram bila bot berhenti mengirim detak (data/heartbeat.json).
# Jalankan di jendela PowerShell lain:  .\scripts\awasi_bot.ps1
# Ini hanya PEMBERI TAHU. Ia tidak menutup posisi dan tidak menggantikan stop.
param([double]$MaksUmurDetik = 300, [double]$Interval = 30, [string]$Config = "config/bot.yaml")
Set-Location (Split-Path -Parent $PSScriptRoot)
& .\.venv\Scripts\python.exe -m botkripto --config $Config watchdog --max-age $MaksUmurDetik --interval $Interval
