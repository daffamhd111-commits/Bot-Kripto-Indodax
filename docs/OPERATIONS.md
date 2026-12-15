# Runbook Operasional

Dokumen ini melengkapi `README.md`; tidak mengubah pagar risiko atau memberi izin order live.
Semua contoh memakai PowerShell dari akar repo.

## 1. Quality gate

Sebelum merge, CI menjalankan:

- kompilasi `src`;
- Pyrefly pada batas antarlapisan (`adapters`, `ai_panel`, `execution`, `risk_engine`), modul observability/config/health/operations, dan `runner.py`;
- seluruh pytest pada Python 3.10 dan 3.12;
- `pip-audit` untuk kerentanan dependensi;
- pemindaian secret Gitleaks.

Workflow tidak menerima secret, tidak menjalankan `check-ai`, `check-indodax`, atau bot. Pemeriksaan AI/Indodax nyata tetap
dilakukan manual oleh pemilik.

Lokal:

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m compileall -q src
.\.venv\Scripts\pyrefly.exe check src\botkripto\adapters src\botkripto\ai_panel src\botkripto\execution src\botkripto\risk_engine src\botkripto\observability.py src\botkripto\config_validation.py src\botkripto\health.py src\botkripto\operations.py src\botkripto\runner.py
.\.venv\Scripts\python.exe -m pytest -q
pip-audit --skip-editable --ignore-vuln PYSEC-2026-4403 --ignore-vuln PYSEC-2026-4405 --ignore-vuln PYSEC-2026-4406
```

Pyrefly saat ini menjadi gerbang wajib pada batas antarlapisan dan modul operasi baru. Modul lain masih memiliki
diagnostik tipe yang diperbaiki bertahap; jangan mengklaim seluruh `src` bersih sebelum `pyrefly check src` benar-benar 0 error.

**Catatan pip-audit:** `orjson` (transitif via `anthropic`→`propcache`) melaporkan kerentanan
`PYSEC-2026-4403/4405/4406` di semua versi ≥3.11.9, yang diperlukan `propcache`. Tidak ada versi `orjson` yang aman
dan memenuhi `propcache`. CVE diabaikan hingga `propcache`/`anthropic` diperbarui. Lihat `.github/workflows/quality.yml`.

## 2. Konfigurasi dan lingkungan

Pilih overlay secara eksplisit (tanpa `--env`/`BOT_ENV`, perilaku lama tanpa overlay):

```powershell
.\.venv\Scripts\python.exe -m botkripto --env production validate-config
.\.venv\Scripts\python.exe -m botkripto --env production health
$env:BOT_ENV = "production"
```

- `config/env/dev.yaml`: paper, izin live lewat Telegram dimatikan.
- `config/env/test.yaml`: paper, AI dan parlemen dimatikan untuk uji otomatis.
- `config/env/production.yaml`: paper secara default, memperketat keragaman vendor dan melarang kursi virtual memutus entri.
- Overlay **tidak** memuat kunci API. Rahasia tetap di `.env` yang tidak boleh dibaca/di-commit.
- Mode live hanya diubah manual di config dan tetap memerlukan `--i-understand`.

`validate-config` menolak invariant yang tidak konsisten (mis. `max_total_loss_idr` nol, risk per trade melebihi batas total,
URL kunci non-HTTPS). Validasi tidak pernah melonggarkan pagar.

## 3. Observability

- Log JSON ditulis ke stderr dengan `correlation_id` per putaran; field `secret`, `token`, `api_key`, `password`, dan
  `authorization` diredaksi, begitu juga pola kunci di teks bebas.
- Metrik lokal mencakup `data.snapshots_ok/errors`, `risk.used_pct`, `risk.open_positions`, `ai.proposals/selected/veto`,
  dan durasi snapshot. Metrik ikut diringkas di `data/heartbeat.json`.
- `BOT_LOG_LEVEL=debug|info|warning|error` mengatur ambang log. Tidak ada backend monitoring terpusat; ini batas jujur.

## 4. Backup, restore, dan retensi

Buat backup SQLite konsisten; perintah memverifikasi integritas dan menolak menimpa berkas yang sudah ada:

```powershell
.\scripts\backup_bot.ps1
.\.venv\Scripts\python.exe -m botkripto verify-db
```

Backup berada di `data\backups\` dan tidak masuk Git.

**Backup offsite:** salin berkas backup ke lokasi lain (komputer lain, penyimpanan cloud, atau drive eksternal)
secara berkala. Backup lokal di mesin yang sama tidak melindungi dari kehilangan mesin, korupsi sistem, atau
kehilangan fisik. Contoh:

```powershell
# Salin backup terbaru ke drive eksternal atau lokasi lain
Copy-Item -Path data\backups\bot-*.db -Destination D:\Backup\BotKripto\ -Force
# atau unggah ke penyimpanan cloud sesuai kebijakan organisasi
```

Restore hanya menyalin backup tervalidasi ke target setelah konfirmasi:

```powershell
.\.venv\Scripts\python.exe -m botkripto restore-db --from data\backups\bot-20260101-120000.db --to data\restore-uji.db --confirm
.\.venv\Scripts\python.exe -m botkripto restore-db --from data\backups\bot-20260101-120000.db --to data\bot.db --overwrite --confirm
```

Untuk database live, hentikan bot lebih dulu, simpan salinan database saat ini, verifikasi salinan pemulihan dengan
`verify-db`, ganti berkas secara sadar, lalu periksa saldo dan order di bursa sebelum menjalankan ulang atau mereset HALT.

Retensi audit (hanya `decisions`; trade dan posisi tidak dihapus):

```powershell
.\.venv\Scripts\python.exe -m botkripto prune-logs --days 90 --dry-run
.\.venv\Scripts\python.exe -m botkripto prune-logs --days 90
```

Skema SQLite memakai `PRAGMA user_version`. Jangan menurunkan versi aplikasi terhadap database yang lebih baru; pulihkan
backup yang sesuai.

## 5. Rotasi secret dan keamanan

Rahasia (Telegram bot token, kunci API Indodax) tetap di `.env` yang **tidak boleh dibaca, dicetak, dicopy, atau
di-commit**. Untuk rotasi secret:

1. Buat kunci/token baru di penyedia (Telegram Bot Father, Indodax API).
2. Perbarui `.env` dengan nilai baru (jangan edit file yang sudah di-commit).
3. Mulai ulang bot agar membaca secret baru.
4. Cabut kunci/token lama di penyedia setelah memastikan bot berjalan dengan yang baru.
5. Jangan pernah menuliskan secret ke log, pesan Telegram, error, atau commit.

## 6. Monitoring terpusat (batas)

Bot ini mencatat log JSON terstruktur ke stderr dengan `correlation_id` dan metrik lokal (`data/heartbeat.json`).
**Belum ada backend monitoring terpusat** (mis. Prometheus, Grafana, atau Elastic). Untuk produksi, disarankan:

- Mengumpulkan log JSON dari stderr ke sistem logging terpusat organisasi.
- Memantau file `data/heartbeat.json` secara berkala (bila tidak diperbarui, bot mungkin mati).
- Menggunakan health check container (`health --require-heartbeat`) sebagai probe監 external.
- Memberitahu operator jika status health `degraded` atau `unhealthy` berlanjut lebih dari beberapa menit.

Ini adalah batas jujur yang tetap tercatat; tidak ada jaminan monitoring otomatis tanpa penambahan infrastruktur.

## 7. Health check dan container

```powershell
.\.venv\Scripts\python.exe -m botkripto health
.\.venv\Scripts\python.exe -m botkripto health --strict
.\.venv\Scripts\python.exe -m botkripto health --require-heartbeat
```

Status:

- `ok`: DB sehat, tidak HALT, heartbeat segar, config valid.
- `degraded`: bot hidup tetapi DB belum ada, HALT/soft halt, atau heartbeat hilang/basi.
- `unhealthy`: config tidak valid atau integritas DB gagal; `--strict`/`--require-heartbeat` juga membuat degraded gagal.

Container:

```powershell
docker build -t botkripto:local .
docker run --rm -v ${PWD}/data:/app/data -v ${PWD}/logs:/app/logs botkripto:local
```

Image berjalan non-root, memakai `BOT_ENV=production`, dan health check `health --require-heartbeat`.

## 8. Service Windows

```powershell
# PowerShell sebagai Administrator
.\scripts\install_windows_service.ps1 -Confirm
Start-Service -Name BotKripto
Get-Service -Name BotKripto

# Hapus setelah bot dihentikan dan posisi/order ditinjau
.\scripts\uninstall_windows_service.ps1 -Confirm
```

Service berjalan manual-start dan memakai mode dari config (default paper/select). Live tidak diaktifkan otomatis dan
tetap memerlukan `--i-understand` manual.

## 9. Insiden

1. Jika heartbeat basi atau proses mati, jangan menganggap stop loss masih aktif; periksa posisi dan order secara manual.
2. Buat atau pertahankan `data\KILL` untuk menghentikan dan mencoba menutup posisi saat proses masih berjalan.
3. Jangan reset HALT sebelum penyebab, posisi, saldo, dan order ditinjau.
4. Simpan log dan backup untuk audit; log yang keluar harus melalui redaksi keamanan.
5. Bila AI/data bermasalah berulang, jangan menurunkan pagar risiko. Matikan entri (`/stop` atau HALT) dan investigasi.

## 10. Rollback rilis

1. Hentikan bot (service/container) dan buat backup database.
2. Simpan image/commit versi saat ini; checkout versi sebelumnya yang sudah lulus uji.
3. Pulihkan database hanya bila migrasi versi baru tidak kompatibel; verifikasi dengan `verify-db`.
4. Jalankan `pytest`, `validate-config`, lalu `health`. Periksa posisi/order di bursa sebelum `/start`.
5. Catat alasan rollback, versi, waktu, dan hasil pemeriksaan.

## 11. Batas yang jujur

Panduan backup offsite (section 4), rotasi secret (section 5), dan monitoring terpusat (section 6)
sudah didokumentasikan, tetapi belum diimplementasikan otomatis dalam bot. Operator wajib melakukan
backup offsite secara manual, merotasi secret sesuai kebijakan, dan memantau health check secara berkala.

Image/service/health check belum dijalankan pada infrastruktur pemilik. Sebelum deploy ke produksi,
pemilik wajib membangun image, menjalankan container/service di lingkungan target, dan memverifikasi
health check lolos. Tidak ada jaminan bebas kerugian; batas Rp50.000 adalah target desain yang dapat
terlampaui oleh gap harga, laptop mati, atau internet putus.
