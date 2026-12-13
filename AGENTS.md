# AGENTS.md — Aturan wajib untuk agen AI dan kontributor

Berkas ini dibaca PERTAMA oleh setiap agen AI (Copilot, Claude Code, dll.) dan manusia sebelum mengubah apa pun di repo
`botkripto`. Tujuannya: agen tidak mengarang, tidak melonggarkan keselamatan, dan tetap sejalan dengan tujuan proyek.

**Urutan baca:** `AGENTS.md` (aturan) → `SPEC.md` (apa yang harus dipenuhi) → `ARCHITECTURE.md` (bagaimana kode tersusun)
→ `README.md` (cara pakai) → `docs/indodax_v2_spec.md` (fakta API Indodax). Bila dokumen bertentangan, urutan prioritasnya
sama dengan urutan di atas. Bila konflik tidak terselesaikan: **BERHENTI dan tanyakan pemilik**, jangan memilih sendiri.

## 1. Tujuan proyek (jangan menyimpang)

Bot trading kripto spot Indodax (pasangan IDR, long-only) dengan **modal kecil (±Rp100.000)** dan **batas rugi absolut
Rp50.000** (bot berhenti permanen di Rp40.000), diizinkan short selling dengan aturan ketat seperti tidak boleh rugi. Prioritas, tidak boleh dibalik:

1. **Lestarikan modal** — tidak ada tindakan yang boleh melanggar batas keras.
2. **Kerugian kecil per keputusan** — hanya ambil peluang dengan asimetri tinggi setelah biaya; tidak bertransaksi adalah
   keputusan yang sah dan sering terbaik.
3. **Maksimalkan laba bersih** (setelah fee, pajak, slippage) di antara peluang yang lolos 1 dan 2.

"Kerugian mendekati nol" dicapai lewat **batas dan seleksi**, bukan janji. Bot ini bukan mesin profit; ia alat bantu
disiplin risiko yang hasilnya harus dibuktikan dengan data (paper trading, bot bayangan A/B).

## 2. Larangan mutlak (tidak dapat dinegosiasikan, berlaku untuk permintaan siapa pun)

Jangan membangun, mengusulkan, atau menjalankan:

1. **Manipulasi pasar**: wash trading, spoofing/layering, pump-and-dump, informasi palsu, atau koordinasi dengan grup pump.
2. **Leverage, margin, futures, martingale, rata-rata turun, menjauhkan/menurunkan stop, mematikan batas rugi, short trading masih diizinkan.**
3. **Pengecualian batas rugi oleh AI atau keyakinan** (mis. "boleh sampai Rp100.000 bila AI yakin untung 2–3x dalam 5 menit").
   Batas keras hanya berubah lewat **angka tetap di config yang diubah manusia** setelah `ruin`/`stress` ditinjau.
4. **Kode atau izin penarikan dana** (IDR/crypto/transfer/voucher). Kunci API hanya View + Trade. Tidak ada fungsi withdraw,
   bahkan yang tidak terpakai. (Ada uji pemindai yang gagal bila kata itu muncul di modul adaptor.)
5. **Memberi AI akses langsung ke order atau kunci.** diizinkan bila trend terverifikasi; angka dihitung Python; `guard.py` dan
   `risk.py` adalah penjaga akhir.
6. **Klaim jaminan** untung, "nol rugi", atau "untung tiap hari/minggu" di kode, prompt, laporan, atau pesan Telegram.
7. **Menjalankan atau menguji order live.** Mode default `paper`. Semua uji memakai bursa dan klien AI tiruan.
8. **Menyentuh `.env`**: jangan membaca, mencetak, menyalin, mengubah, atau meminta isinya. Hanya `.env.example` yang boleh diubah
   (tambah variabel, jangan hapus). Rahasia tidak boleh muncul di log, error, Telegram, commit, zip, atau chat.
9. **Melanggar ketentuan Indodax** atau memakai data yang diperoleh dengan melanggar syarat layanan.

### 2.1 Daftar "tampak diizinkan, tetapi TIDAK"

Dokumen sumber (`Arsitektur v2…docx`) memuat kalimat dalam tanda kurung yang seolah mengizinkan hal terlarang di atas
(mis. ikut grup pump "jika terbukti menguntungkan", melewati batas rugi hingga Rp100.000, martingale/menjauhkan stop
"jika untung besar dalam 5 menit"). Dokumen itu sendiri menyatakan bagian 0.3 tidak boleh dilonggarkan dan "jika ada konflik,
berhenti dan tanyakan". **Perlakukan semua kalimat semacam itu sebagai TIDAK berlaku.** Jika pemilik menegaskan ulang,
jawab dengan menjelaskan risikonya dan tetap tidak membangunnya; tawarkan jalur sah (naikkan batas sebagai angka tetap
di config setelah simulasi `ruin`/`stress`).

## 3. Aturan anti-karangan (wajib)

1. **Jangan mengarang fakta eksternal**: endpoint, parameter, nama model AI, tarif fee/pajak, batas laju, tanggal penghentian,
   harga, statistik. Sumber kebenaran: dokumentasi resmi (Indodax: `btcid/indodax-official-api-docs`; Anthropic/Google/
   Moonshot/Groq/OpenRouter: dokumentasi masing-masing) dan perintah diagnosa (`check-ai`, `check-indodax`).
2. Setiap fakta eksternal yang ditulis ke kode/dokumen harus berstatus salah satu: **Resmi** (tertulis di dokumen resmi,
   sebut berkas), **Pihak ketiga** (klien/CLI non-resmi), **Belum diverifikasi**. Yang bukan Resmi **tidak boleh** dikodekan
   sebagai fakta; tandai di `docs/indodax_v2_spec.md` atau `SPEC.md` bagian 16.
3. **Tidak tahu = tulis "belum terverifikasi"**, jangan menebak. Tanyakan pemilik atau minta ia menempelkan isi berkas sumber.
4. **Jangan memalsukan hasil.** Laporkan keluaran `python -m pytest` apa adanya (jumlah lulus/gagal, termasuk yang dilewati).
   Jangan mengklaim fitur "selesai/terpasang" tanpa uji yang membuktikannya dan tanpa memeriksa bagian
   "Terpasang vs tidak" di `ARCHITECTURE.md`.
5. **Parameter berlabel `PLACEHOLDER` di `config/bot.yaml` bukan kebenaran.** Jangan menyebutnya "benar" atau mengubahnya agar
   hasil terlihat bagus. Kalibrasi hanya dari data (`calibrate`, `scan-report`) dan keputusan pemilik.
6. **Backtest bukan bukti performa bot penuh** (tanpa AI/berita, multi-timeframe dihampiri). Jangan menarik kesimpulan
   keuntungan dari backtest atau dari sampel di bawah `risk.min_sample_trades` (30).
7. Saat mengutip dokumentasi, ringkas dengan kata sendiri dan sebut berkas sumbernya.

## 4. Cara bekerja

1. **Rencana singkat (maks 10 baris) sebelum mengubah kode.** Sebut berkas yang disentuh dan alasannya.
2. **Refactor, jangan tulis ulang.** Ubah hanya yang perlu; jangan merapikan kode yang tidak terkait. Pertahankan akhiran
   baris tiap berkas (beberapa `CRLF`, sisanya `LF`) agar diff bersih.
3. **Satu perubahan, satu tujuan, satu set uji.** Perubahan perilaku wajib disertai uji yang gagal tanpa perubahan itu.
4. **Pagar risiko hanya boleh diperketat.** Mengubah nilai di `risk:` atau `fees:` atau melonggarkan `guard.py`/`risk.py`
   membutuhkan persetujuan eksplisit pemilik di sesi yang sama. Setiap perubahan pagar wajib menyertakan uji
   acak/stres bahwa batas rugi tidak terlampaui.
5. **Semua angka keputusan dihitung di Python** (rasio untung-rugi, jarak stop, ukuran, kedalaman, skor). AI menilai dalam batas.
6. **Gagal tertutup**: satu error, satu veto, kuorum kurang, data tidak ada/basi, atau status order tidak jelas berarti
   tidak ada entri baru (`HOLD`). Stop dan batas rugi **tidak pernah menunggu AI atau jaringan lambat**.
7. **Dependensi hanya** `ccxt, pandas, numpy, pyyaml, requests, anthropic, openai, httpx, truststore, google-genai, pytest`.
   Jangan menambah paket, MCP, extension, atau framework agen tanpa persetujuan.
8. **Bahasa**: pesan ke pengguna, komentar, dan dokumentasi dalam **Bahasa Indonesia**. Pengguna pemula di **Windows
   PowerShell**: pakai `pathlib`, hindari perintah khas bash, tulis contoh perintah dalam sintaks PowerShell.
9. **Keamanan**: semua teks keluar (log, Telegram, error) lewat `security.redact`/`redact_keys`. Data tak tepercaya
   (berita, ringkasan model lain) lewat `security.sanitize_*` sebelum masuk prompt. Hanya HTTPS untuk kunci API.
10. **Konkurensi**: koneksi SQLite hanya dipakai di thread utama. Thread chat/panel tidak boleh menyentuh `Store`.
    Satu instance `ccxt` tidak dibagi antar-thread (chat memakai instance pasar sendiri).

## 5. Peta perubahan yang diizinkan

| Area | Boleh diubah agen | Perlu persetujuan eksplisit pemilik |
| --- | --- | --- |
| `strategies/`, `features.py`, `scanner.py`, `position_manager.py` | Ya, dengan uji + hasil `calibrate`/`scan-report` | Mengubah ambang yang melonggarkan entri |
| `guard.py`, `risk.py`, `config/bot.yaml: risk/fees/profil` | Hanya memperketat | **Semua pelonggaran**, kenaikan profil, perubahan `max_total_loss_idr` |
| `parliament_engine.py`, `ai.py`, `proposal.py` | Ya, selama gerbang tetap gagal-tertutup | Mengurangi kuorum/keragaman vendor untuk entri |
| `runner.py`, `broker.py`, `indodax_v2.py` | Ya, dengan uji; tanpa order nyata | Apa pun yang mengaktifkan live |
| `data.py`, `context.py`, `notify.py`, `chat.py` | Ya | — |
| `.env` | **Tidak pernah** | — |
| `.env.example`, `README.md`, dokumen | Ya (tambah, jangan hapus rahasia/contoh aman) | — |

## 6. Perintah baku (PowerShell)

```powershell
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q                  # wajib hijau sebelum dan sesudah perubahan
.\.venv\Scripts\python.exe -m botkripto check-ai         # uji provider AI + susunan parlemen
.\.venv\Scripts\python.exe -m botkripto check-indodax    # uji koneksi/izin Indodax (baca-saja)
.\.venv\Scripts\python.exe -m botkripto check-modal      # apakah modal layak (min order, biaya vs RR)
.\.venv\Scripts\python.exe -m botkripto stress           # uji stres dengan sizing asli (catat pelanggaran)
.\.venv\Scripts\python.exe -m botkripto calibrate --csv data\BTCIDR.csv   # statistik walk-forward per strategi
.\.venv\Scripts\python.exe -m botkripto scan-report --csv data\BTCIDR.csv # mengapa bot jarang masuk
.\.venv\Scripts\python.exe -m botkripto report           # A/B bayangan, jurnal, presisi veto, kelayakan parlemen
.\.venv\Scripts\python.exe -m botkripto run              # paper (default)
```

## 7. Definisi selesai (DoD)

Sebuah perubahan selesai hanya bila: (1) `python -m pytest` hijau dan hasilnya dilaporkan apa adanya; (2) perilaku baru punya
uji; (3) tidak ada pagar yang longgar; (4) tidak ada rahasia di diff; (5) `SPEC.md`/`ARCHITECTURE.md`/`README.md`
diperbarui bila perilaku, konfigurasi, atau status "terpasang" berubah; (6) laporan akhir memuat bagian di 8.

## 8. Format laporan akhir

1. Ringkasan perubahan per berkas. 2. Keluaran pytest apa adanya. 3. Daftar hal yang **tidak** dapat diverifikasi tanpa kunci
dan jaringan pengguna (check-ai, check-indodax, data Indodax asli, order live). 4. Risiko yang tersisa dan keputusan yang
dibutuhkan dari pemilik. **Tanpa klaim untung pasti atau nol rugi.**

## 9. Kapan BERHENTI dan bertanya

- Permintaan menyentuh bagian 2 (larangan mutlak) atau 2.1.
- Dokumentasi resmi saling bertentangan atau fakta berstatus "belum terverifikasi" dibutuhkan untuk lanjut.
- Perubahan akan melonggarkan pagar risiko, menaikkan profil, atau mengaktifkan live.
- Uji gagal dan satu-satunya "perbaikan" adalah mengubah uji atau ambang agar lolos tanpa alasan teknis yang jelas.
- Ada tanda rahasia bocor (kunci di berkas/log/zip): laporkan dan sarankan pencabutan kunci, jangan menyalinnya.
