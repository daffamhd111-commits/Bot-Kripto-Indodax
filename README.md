# bot-kripto — bot trading spot Indodax dengan batas rugi total absolut

Target desain: **rugi total (realisasi + belum realisasi, termasuk biaya) tidak melewati Rp50.000.**
Ini target desain, **bukan jaminan**: harga bisa loncat melewati stop, bursa/API bisa gagal, dan stop loss di sini
berupa stop perangkat lunak (bot harus hidup). Bot mati permanen di 80% batas (Rp40.000) untuk menyisakan ruang slippage.

## Arsitektur singkat
```
data pasar (ccxt/Indodax) ─► sinyal aturan tetap ─┐
berita RSS + Fear&Greed ─► filter kata kunci ─────┼─► Panel AI (Claude + Gemini + Kimi + DeepSeek, hanya veto/perkecil) ─► LAPISAN RISIKO ─► broker (paper/live) ─► Telegram
                                                   └──────────────────────────────────────────  (gerbang wajib)
```
- `signals.py` trend-following lambat (SMA 20/50/200, breakout 20, ATR stop), candle 4 jam (dari 1 jam).
- `risk.py` batas rugi total/harian, ukuran posisi dari anggaran risiko, filter biaya, data basi, harga menyimpang, flag berita.
- `signals.py` juga memberi skor kandidat yang dapat diaudit dari kekuatan tren, momentum 20 candle, volume relatif, ATR/stop, dan RSI. Skor bukan prediksi atau probabilitas profit.
- `ai.py` panel Claude + Gemini + Kimi + DeepSeek: penilaian mandiri lalu satu putaran kritik-silang yang memuat opini semua peer; hanya konsensus bulat yang boleh masuk ke lapisan risiko. JSON tervalidasi, gagal = veto, ukuran tidak bisa diperbesar, berita dianggap tidak tepercaya.
- `broker.py` `PaperBroker` (default) dan `IndodaxBroker` (limit order via ccxt, batal bila tak terisi 30 detik).
- `runner.py` loop, stop loss, halt, rekonsiliasi saldo (live), dan perintah Telegram yang dibatasi.
- `backtest.py` biaya + slippage + batas rugi yang sama (tanpa AI/berita).

## Cara Menjalankan (1 Perintah + Kontrol Penuh via Telegram)

Anda cukup menjalankan **satu perintah** di PowerShell (tanpa perlu mengedit `config/bot.yaml` saat berpindah mode):

```powershell
.\.venv\Scripts\python.exe -m botkripto run
```
*(atau cukup `.\.venv\Scripts\python.exe -m botkripto`)*

Bot akan mulai dalam mode `paper` (simulasi) sambil melayani chat Telegram. Setelah berjalan, seluruh kendali dilakukan langsung dari Telegram:

| Perintah Telegram | Fungsi |
| --- | --- |
| `/status` | Cek mode aktif (`chat` / `paper` / `live`), status entri (`ON`/`OFF`), PnL, dan posisi |
| `/mode chat` | Mode **hanya chat** (tidak memindai pasar atau membuat order; stop loss posisi lama tetap dipantau) |
| `/mode paper` | Pindah ke **paper trading** (simulasi uang virtual dengan data pasar nyata) |
| `/mode live` | Minta aktivasi **live trading** (uang asli) — butuh konfirmasi 2 langkah |
| `/confirm-live YES` | Konfirmasi pindah ke `live` (berlaku 60 detik; modal otomatis disamakan ke saldo IDR bebas Indodax, entri tetap `OFF` sampai `/start`) |
| `/cancel-live` | Batalkan permintaan pindah ke `live` |
| `/start` | Aktifkan entri trading baru (pada mode `paper` atau `live`) |
| `/stop` | Hentikan entri trading baru (posisi lama tetap dipantau stop loss-nya; chat tetap aktif) |
| `/flat` | Jual darurat semua posisi tercatat dan aktifkan `HALT` |
| `/modal` | Lihat modal aktif (`capital_idr`) |
| `/modal <jumlah>` | Ubah batas modal bot secara langsung (contoh: `/modal 2000000`) |
| `/modal auto` | Sinkronkan modal otomatis ke saldo IDR bebas Indodax (khusus mode `live`) |
| `/fee` | Lihat konfigurasi biaya saat ini (`fee`, `cfx`, `pajak_jual`, `slippage`, total roundtrip) |
| `/fee <fee%> [pajak%] [cfx%] [slip%]` | Ubah persentase biaya tanpa mengedit file (contoh: `/fee 0.30 0.21 0.02 0.10`) |
| `/help` | Tampilkan daftar perintah |
| `/reset-chat` | Bersihkan riwayat percakapan chat AI |
| *(teks biasa)* | Tanya analisis kripto/pasar ke Parlemen AI (tidak pernah membuat order) |

Catatan otomatis saat mode `live`:
- `capital_idr` otomatis diselaraskan ke saldo IDR bebas akun Indodax saat `/confirm-live YES` berhasil (dapat dibatasi ulang kapan saja dengan `/modal <jumlah>`).
- Batas minimum order per pair otomatis dibaca dari Indodax (`load_markets()`), sehingga order di bawah batas resmi bursa akan ditolak sebelum dikirim.
- Tarif `fee` dan `pajak_jual` tidak disediakan otomatis oleh API Indodax (`ccxt`), jadi gunakan nilai konservatif bawaan atau sesuaikan lewat `/fee` di Telegram.

### Pengaturan Kunci API Indodax (Mode Live)

Buat kunci di `https://indodax.com/trade_api` (tidak tersedia di aplikasi HP):
- **Reading / View Only:** Aktifkan (baca saldo & order)
- **Spot Trading:** Aktifkan (buat & batalkan order)
- **IDR & Crypto Withdrawal:** **JANGAN diaktifkan** (bot tidak pernah menarik dana)

Untuk memakai **Indodax Trade API 2.0 (TAPI v2)**, pilih versi kunci **V2** saat membuat di website (kunci V1 dan V2 tidak dapat dipertukarkan), lalu set `indodax.api_version: v2` di [config/bot.yaml](file:///c:/Kerjaan/kripto/bot-kripto/config/bot.yaml) dan uji baca-saja terlebih dahulu:

```powershell
.\.venv\Scripts\python.exe -m botkripto check-indodax
```

## Mulai (Setup Awal)
```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env        # isi kunci; JANGAN commit .env
pytest                      # semua uji harus lolos

python -m botkripto download --pair BTC/IDR --days 365 --out data/btc.csv
python -m botkripto backtest --csv data/btc.csv --pair BTC/IDR
python -m botkripto run     # mode paper (default di config/bot.yaml)
python -m botkripto check-ai   # DNS, TCP/TLS, API/kuota, dan route fallback; exit 0 jika tiap role sehat
python -m botkripto chat   # chat Telegram saja; tidak menjalankan trading
```

### Chat Telegram tanpa koneksi akun Indodax

Isi `TELEGRAM_BOT_TOKEN` dan `TELEGRAM_CHAT_ID`, lalu isi pasangan kunci/model provider yang ingin dipakai
di `.env`: `ANTHROPIC_API_KEY` + `CLAUDE_MODEL`, `GEMINI_API_KEY` + `GEMINI_MODEL`,
`MOONSHOT_API_KEY` + `KIMI_MODEL` untuk Kimi, serta konfigurasi auditor DeepSeek berantai
OpenRouter -> Groq -> Gemini dari `.env.example`.
Jalankan `python -m botkripto chat`. Mode ini tidak membuat broker dan tidak membutuhkan
`INDODAX_API_KEY`/`INDODAX_API_SECRET`; harga dan candle diambil dari endpoint publik Indodax,
sementara konteks tambahan berasal dari RSS dan layanan publik yang dikonfigurasi. Kunci AI
memberi akses ke model, bukan otomatis ke seluruh internet; jawaban pasar memakai sumber yang
disediakan aplikasi dan bisa tidak tersedia/terlambat. Di Telegram gunakan `/help` atau
`/reset-chat`. Pesan teks juga bisa dikirim saat menjalankan `run`.
Chat pribadi hanya menerima akun yang membuka chat tersebut. Jika bot digunakan di grup, isi
`TELEGRAM_USER_ID` dengan ID numerik pengguna yang diizinkan; tanpa itu pesan dari grup ditolak.

Untuk memakai satu proses yang sekaligus memantau pasar dan menerima chat, jalankan
`python -m botkripto run` (default `paper`). Kirim pertanyaan biasa; tidak perlu perintah harga
khusus. Setiap pertanyaan mengambil snapshot seluruh ticker pair IDR Indodax, menganalisis candle
4 jam maksimal 25 pair berlikuiditas tertinggi (pair yang disebut secara spesifik diprioritaskan), dan
menyertakan seluruh ticker pair IDR Indodax serta CoinGecko top 100 berdasarkan kapitalisasi pasar.
Ticker lengkap dikirim ke diskusi AI; candle historis tetap dibatasi agar pemindaian menghormati rate limit.
Data CoinGecko disegarkan paling
lama setiap 60 detik; ticker Indodax diambil saat pertanyaan masuk. Koin yang tidak terdaftar
Indodax hanya mendapat informasi publik; bila koin disebut secara spesifik dan tidak ada di
top 100, bot mencoba mencarinya di CoinGecko. Aset non-Indodax tidak bisa dibeli oleh bot.
Peringkat/sinyal bukan jaminan koin tersebut akan untung.
Untuk pertanyaan seperti “koin apa yang layak dibeli sekarang?”, chat menyusun watchlist dari kandidat
yang benar-benar mendapat sinyal `BUY` aturan tetap, beserta skor dan stop indikatif. Jika tidak ada
kandidat yang lolos, bot harus menyatakannya; hasil ini bukan instruksi beli dan tidak membuat order.

**Cara kerja chat (setelah optimasi).** Pesan diterima lewat long-polling (balasan masuk seketika, bukan tiap
60 detik); pesan yang dikirim saat bot mati diabaikan. Selama menjawab, Telegram menampilkan "sedang mengetik".
Pada `run`, chat diproses di thread terpisah dengan instance pasar sendiri sehingga **stop loss dan perintah
`/stop` `/flat` tidak pernah menunggu LLM**. Ticker, CoinGecko, dan berita diambil paralel; candle di-cache
(`chat_market.candle_cache_seconds`), CoinGecko memakai data basi berlabel bila kena rate limit. Tahap diskusi
berjalan paralel antar-provider; provider yang gagal/timeout dilewati dan diskusi tetap berjalan bila masih
ada >=2 provider (jika <2, dipakai satu jawaban tunggal dengan catatan). Provider yang tidak dikonfigurasi
dilewati tanpa membatalkan diskusi. `ai.chat_peer_review: false` memangkas tahap kritik-silang (lebih cepat/murah).

Chat dapat menjelaskan kondisi teknikal dan skenario bersyarat, tetapi tidak dapat memastikan
koin, waktu, atau harga beli/jual terbaik. Teks percakapan tidak pernah mengeksekusi order.
Provider yang aktif memberi analisis mandiri, menelaah semua jawaban provider lain, lalu provider
pertama yang masih sehat menyintesis kesepakatan dan perbedaan. Provider yang gagal pada tahap awal
atau peer-review dilewati; diskusi dilanjutkan selama minimal dua provider tetap sehat. Jika yang
selamat kurang dari dua, satu jawaban mandiri digunakan. Pertanyaan non-kripto tetap dijawab
AI tanpa mengambil ticker, candle, RSS, atau data CoinGecko. Pertanyaan kripto mengambil konteks pasar.
Semua model menerima snapshot internet terstruktur yang sama dari endpoint publik Indodax, CoinGecko,
RSS, dan Fear & Greed. Model tidak diberi akses browsing bebas; ini membatasi prompt injection dari
halaman web arbitrer. Auto-trading juga mengambil seluruh ticker pair IDR Indodax dalam satu batch,
lalu memproses candle dengan rotasi maksimal `trading_market.candle_pairs_per_cycle` (default 25)
pair per loop. Pair yang memiliki posisi terbuka selalu disertakan; universe bergilir agar aset di
luar BTC/ETH ikut dievaluasi tanpa meminta candle semua pair pada setiap loop. Stop-loss posisi tetap
memakai snapshot ticker batch setiap loop. Pasangan non-IDR tidak termasuk karena akuntansi risiko
dan modal bot menggunakan IDR. `pairs` hanya menjadi fallback bila scan dinamis dimatikan atau adapter
market tidak menyediakan snapshot batch.

Kimi dan DeepSeek dikonfigurasi untuk ikut diskusi chat dan panel keputusan trading. Auditor DeepSeek
mencoba OpenRouter, lalu Groq, lalu Gemini melalui endpoint OpenAI-compatible. Route yang key/model-nya
kosong dilewati; fallback Gemini menggunakan `GEMINI_API_KEY` yang sama kecuali `DEEPSEEK_FALLBACK2_KEY`
diisi tersendiri. Isi URL/key/model route sesuai `.env.example`; ID model Groq harus dipilih dari model
yang masih aktif pada Groq Console, sedangkan slug OpenRouter mengikuti katalog akun. `FORCE_IPV4=true` mengikat koneksi langsung ke IPv4, `USE_SYSTEM_SSL=true`
memakai root certificate OS, dan HTTPX membaca konfigurasi proxy sistem. Setiap route tetap perlu key dan
kuota/kredit valid; fallback gratis tidak dijamin tersedia atau tanpa batas. Setelah mengubah dependency
router, perbarui virtualenv proyek dengan `python -m pip install -e ".[dev]"`.

`check-ai` melakukan probe DNS/TCP-TLS dan satu panggilan API auditor untuk menguji kuota serta fallback;
tes API dapat memakai kredit. Exit code `0` berarti semua provider/role wajib sehat, `1` berarti ada role
yang gagal. Baris DeepSeek menampilkan jika OpenRouter/Groq gagal tetapi Gemini fallback berhasil.

Kimi API dikonfigurasi dengan `chat_enabled: true` dan `enabled: true` pada `config/bot.yaml`:
Kimi ikut diskusi chat dan panel keputusan trading. Isi `MOONSHOT_API_KEY` dan `KIMI_MODEL`
di `.env`; `KIMI_BASE_URL` hanya perlu diubah jika memakai endpoint kompatibel lain. Akses API Kimi
memerlukan API key dan kuota/kredit sesuai akun; gratisnya chat web tidak otomatis berarti API gratis.
Periksa kuota dan harga terkini di [dokumentasi Kimi](https://platform.kimi.ai/docs/api/chat) sebelum
memakai Kimi. Kimi sudah aktif dalam konfigurasi panel trading; sebelum menjalankan mode live, pastikan
key/model valid dan pahami biaya API. Bila Kimi belum terkonfigurasi atau gagal, gerbang trading menolak
entry karena panel wajib gagal-tertutup.

Live hanya setelah paper trading minimal 1 bulan: ubah `mode: live`, lalu `python -m botkripto run --i-understand`.
Kunci Indodax: izin lihat + trade saja, **tanpa izin tarik dana**. Aktifkan 2FA.

### Mengaktifkan dan mematikan trading otomatis

Mode bawaan adalah `paper`, jadi order hanya simulasi. Untuk live, pastikan strategi dan nilai
risiko sudah ditinjau, ubah `mode: live` di `config/bot.yaml`, isi kredensial API Indodax dengan
izin baca dan trading saja (tanpa penarikan), lalu jalankan:

```bash
python -m botkripto run --i-understand
```

Saat proses ini berjalan, bot **otomatis** memeriksa pasar. Order live hanya dicoba pada candle
baru jika sinyal, panel AI, dan seluruh gerbang risiko menyetujuinya; bot tidak selalu langsung
membeli saat dinyalakan.

Sebagai alternatif, proses boleh dimulai dalam `paper` dan mode live diminta via Telegram hanya
jika konfigurasi `telegram.allow_live_switch: true` serta flag `--allow-telegram-live` diberikan:

```bash
python -m botkripto run --allow-telegram-live
```

Kirim `/live`, lalu dalam 60 detik konfirmasi tepat dengan `/confirm-live YES`. Ini hanya mengganti
broker ke live; entri tetap OFF sampai `/start` dikirim terpisah. Aktivasi ditolak jika bot HALT,
masih memiliki posisi tercatat, saldo IDR bebas di bawah minimum order, atau salah satu gate opt-in
tidak aktif. `/cancel-live` membatalkan permintaan. Perintah ini hanya untuk proses `run` yang sudah
berjalan dan bukan cara menghidupkan kembali bot setelah proses mati.

- Telegram `/stop`: matikan entri/beli baru, tetapi bot tetap hidup untuk memantau dan mengelola
  posisi yang sudah terbuka.
- Telegram `/start`: izinkan entri baru lagi selama bot tidak dalam kondisi HALT.
- Telegram `/flat`: set HALT dan coba menutup posisi yang tercatat. Periksa notifikasi dan saldo/
  order di Indodax; order jual yang tidak terisi harus ditangani manual.
- Telegram `/live`: meminta aktivasi live dua langkah hanya jika operator mengaktifkan kedua opt-in.
  Teks chat biasa tetap hanya untuk analisis, tidak pernah menjadi perintah trading.
- HALT keselamatan tidak bisa dibuka dengan `/start`. Setelah memeriksa penyebab dan memastikan
  posisi aman, hentikan proses, lalu reset secara lokal dengan
  `python -m botkripto reset-halt --confirm`. Jangan reset jika belum siap menjalankan ulang.
- `Ctrl+C` hanya mematikan proses; itu **bukan** perintah jual dan stop loss perangkat lunak tidak
  berjalan setelah proses mati. Pastikan posisi sudah ditutup atau siap dikelola manual.

Kredensial trading memberi bot kewenangan membuat order beli/jual di akun tersebut. Gunakan akun
khusus bila memungkinkan, jangan beri izin penarikan, dan jangan bagikan atau kirim API secret ke
chat. Batas rugi di kode bukan jaminan batas kerugian nyata: bot harus hidup, dan harga/API dapat
bergerak atau gagal.

## Yang HARUS kamu cek/isi sebelum uang asli
1. `fees:` di `config/bot.yaml` adalah placeholder konservatif. Isi dengan fee Indodax resmi. Dengan fee 0,30% per sisi,
   filter biaya membuat bot jarang sekali trading (backtest data sintetis tenang: 0 trade). Itu sengaja: lebih baik diam daripada rugi biaya.
2. `min_order_idr` placeholder; cek minimum order Indodax.
3. `capital_idr` isi modal yang benar-benar dialokasikan.
4. URL RSS di `news.feeds` belum diverifikasi dari lingkungan pembuatan; ganti bila perlu.
5. Isi key/model Claude, Gemini, Kimi, dan DeepSeek sesuai `.env.example`. Untuk route auditor, sediakan minimal OpenRouter; Groq opsional sebagai fallback pertama dan Gemini memakai `GEMINI_API_KEY` sebagai fallback terakhir. Nama model harus tersedia di console provider; akses API dan biaya dapat berbeda dari langganan chat.
6. Keempat provider aktif wajib mengizinkan entry. Kegagalan semua route auditor DeepSeek atau perbedaan keputusan membuat panel veto; hasil model bukan prediksi pasti.
7. `ai.max_candidates` membatasi rekomendasi panel menjadi satu atau dua pair per candle. `risk.max_open_positions` tetap menjadi batas final order; biarkan `1` saat paper test pertama.

## Catatan model reasoning (penyebab umum jawaban kosong/error)
Provider yang memakai *reasoning* menghitung token reasoning dalam batas output, sehingga batas kecil
menghasilkan jawaban kosong. Karena itu `bot.yaml` mengatur: Claude Sonnet 5.5 `effort: medium` (adaptif, default
`high`), Gemini 4 Hydrogen `thinking_level: LOW` (default `HIGH`), Kimi K3.1 Pro `reasoning_effort: low` (default
`max`, thinking selalu aktif), dengan `chat_max_tokens: 4000`. DeepSeek lewat OpenRouter memakai parameter default model kecuali model tertentu dikonfigurasi mendukung reasoning. Respons Claude dibaca per blok `text` (blok `thinking`
dapat muncul lebih dulu). Kimi K3.1 Pro baru terbuka setelah top-up minimal $1; tier terendah hanya 3 permintaan/menit.
Jalankan `python -m botkripto check-ai` setelah mengubah `.env`. Variabel yang sudah ada di lingkungan shell
**tidak** ditimpa oleh `.env`.

## Batasan yang jujur
- Dibuat di lingkungan tanpa akses ke Indodax: **jalur data/order live belum pernah diuji ke bursa asli**. Diuji dengan bursa palsu (fake) dan uji otomatis.
- Panggilan Claude/Gemini diuji dengan klien palsu, bukan API asli.
- Deadman Switch Indodax belum diimplementasikan di kode (ada di dokumen resmi); stop hanya di sisi bot.
- Backtest tidak mencakup AI dan berita, jadi hasilnya bukan bukti performa bot penuh.
- Tidak ada model atau skor yang dapat menjamin kripto akan naik atau probabilitas kemenangan tertentu. Panel hanya filter tambahan; semua order tetap berisiko.
- Batas mingguan di blueprint diganti batas total absolut Rp50.000 + batas harian Rp20.000.
- Bukan nasihat keuangan.

## Arsitektur v2: Parlemen AI dinamis + pagar keras (PowerShell)

```powershell
cd C:\lokasi\bot-kripto
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
.\.venv\Scripts\python.exe -m pytest -q                       # semua harus hijau
.\.venv\Scripts\python.exe -m botkripto check-ai              # uji tiap provider + susunan sidang
.\.venv\Scripts\python.exe -m botkripto check-ai --sidang     # 1 sidang nyata (memakai sedikit token)
.\.venv\Scripts\python.exe -m botkripto check-ai --sidang --matikan claude,kimi   # simulasi mandat diambil alih
.\.venv\Scripts\python.exe -m botkripto run                   # paper (default). Jangan live sebelum paper terbukti.
```

**Parlemen AI dinamis.** Tiga fraksi (Makro, Kuantitatif, Oposisi), masing-masing dengan rantai fallback provider.
Fraksi nonaktif hanya bila SELURUH rantainya gagal (401/402/404/429/timeout/jaringan): ia standby sementara dan otomatis
ikut bersidang lagi setelah jeda (auto-rejoin). Mandatnya dialihkan ke anggota aktif. Bila hanya 1 provider hidup terbentuk
Sidang Majelis Ganda (2 kursi virtual); bila 0, keputusan dikunci HOLD. Sidang 2 babak: Babak 1 paralel dengan
`<critical_scratchpad>` (tag terbuka = respons terpotong = error), Fast-Path bila bulat, BUY vs SELL langsung HOLD,
Babak 2 hanya menerima ringkasan JSON (scratchpad dipangkas Python) dan mengambil `min(agreed_position_multiplier)`.

**Entri trading lebih ketat daripada chat:** butuh 3 kursi NYATA (`parliament.min_quorum: 3`); satu fraksi mati = HOLD.
Majelis Ganda hanya untuk chat. Di mode live, semua anggota lewat vendor yang sama = tidak ada entri.

**Pagar keras (`guard.py`)** menolak, tidak memotong diam-diam: band harga (-2% / +0,3%), TTL maks 60 menit, stop wajib dan
hanya boleh dinaikkan, rasio untung-rugi bersih >= 1:1,8 (entri) / 1:3 (tambah), ukuran = min(profil, 25% Kelly, sisa
anggaran), pengali AI hanya 0..1, total risiko posisi terbuka <= sisa anggaran, panas portofolio, kalender peristiwa
(`events:` diisi manual), pelambat otomatis (turun profil bila anggaran terpakai > 50%; jeda setelah 2 rugi beruntun).
`proposal.py` memvalidasi skema usulan (di luar skema = error = HOLD) dan menggabungkan hasil tiga fraksi di Python.
Panel AI berjalan di thread terpisah pada mode nyata: **stop dan batas rugi tidak menunggu AI**.

| Tahap (dokumen 10.5) | Status |
| --- | --- |
| 1. Perbaikan keselamatan | Selesai (kuorum 3, keragaman vendor, jalur cadangan diganti, proxy ke transport, scratchpad terbuka = error, harga dicek ulang setelah debat, jeda jalur gagal) |
| 2. `proposal.py`, `guard.py` | Selesai + diuji |
| 3. `features.py`, `strategies/`, `scanner.py` | BELUM |
| 4. Parlemen sebagai pengusul (skema 10.3 dipasang ke runner) | BELUM (parser dan penggabungan siap; belum dihubungkan ke order) |
| 5. `position_manager.py` | BELUM (stop tetap dikelola `runner.py` lama) |
| 6. `shadow.py`, `journal.py`, `report.py`, `ruin.py`, `stress.py` | BELUM (audit veto parlemen sudah ada di `parliament_audit.py`) |
| 7. `sentiment.py` | BELUM, nonaktif default |

Aturan `min_rr_entry` belum dipasang ke strategi lama karena strategi itu tidak punya target (keluar lewat trailing/SMA);
memasangnya sekarang akan memblokir semua entri. Ia aktif saat usulan membawa `target_1` (tahap 4).
Tidak ada jaminan untung atau batas rugi: stop ada di sisi bot, jadi gap harga, laptop mati, atau internet putus dapat
membuat rugi melewati batas. Ini bukan nasihat keuangan.
