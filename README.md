# bot-kripto — bot trading spot Indodax dengan batas rugi total absolut

> **Dokumen proyek (baca berurutan, juga oleh agen AI):** [`AGENTS.md`](AGENTS.md) aturan wajib · [`SPEC.md`](SPEC.md) persyaratan ·
> [`ARCHITECTURE.md`](ARCHITECTURE.md) susunan kode · `docs/indodax_v2_spec.md` fakta API Indodax.

Target desain: **rugi total (realisasi + belum realisasi, termasuk biaya) tidak melewati Rp50.000.**
Ini target desain, **bukan jaminan**: harga bisa loncat melewati stop, bursa/API bisa gagal, dan stop loss di sini
berupa stop perangkat lunak (bot harus hidup). Bot mati permanen di 80% batas (Rp40.000) untuk menyisakan ruang slippage.

## Arsitektur singkat
```
data pasar (ccxt/Indodax) ─► sinyal aturan tetap ─┐
berita RSS + Fear&Greed ─► filter kata kunci ─────┼─► Parlemen AI (approve/veto, ukuran hanya diperkecil) ─► LAPISAN RISIKO ─► broker (paper/live) ─► Telegram
                                                   └──────────────────────────────────────────  (gerbang wajib)
```
- `signals.py` adalah mesin lama (`entry_engine: legacy`); mode v2 memakai `features.py` dan lima strategi ber-target.
- `risk.py` batas rugi total/harian, ukuran posisi dari anggaran risiko, filter biaya, data basi, harga menyimpang, flag berita.
- `scanner.py` menyaring strategi v2, RR bersih, dan dukungan 3/5 kelompok bukti Python; skor bukan prediksi atau probabilitas profit.
- `ai.py` Parliament Claude + Gemini + Kimi + DeepSeek + Nemotron (cadangan): opini awal independen, lalu Babak 2 wajib bulat untuk BUY; respons invalid/veto = HOLD, ukuran tidak bisa diperbesar, berita dianggap tidak tepercaya.
- `broker.py` `PaperBroker` (default) dan `IndodaxBroker` (limit order via ccxt, batal bila tak terisi 30 detik).
- `runner.py` loop, stop loss, halt, rekonsiliasi saldo (live), dan perintah Telegram yang dibatasi.
- Backtest v2 memakai strategi yang sama, sinyal candle tertutup diisi pada open candle berikutnya, dan biaya penuh; tetap tanpa AI/berita.

## Cara Menjalankan (1 Perintah + Kontrol Penuh via Telegram)

Anda cukup menjalankan **satu perintah** di PowerShell (tanpa perlu mengedit `config/bot.yaml` saat berpindah mode):

```powershell
.\.venv\Scripts\python.exe -m botkripto run
```
*(atau cukup `.\.venv\Scripts\python.exe -m botkripto`)*

Jika bot berhenti dengan status **HALT** (misal setelah 3 error data berturut-turut atau perintah `/flat`), periksa penyebabnya lalu reset dari PowerShell sebelum menjalankan ulang:

```powershell
.\.venv\Scripts\python.exe -m botkripto status
.\.venv\Scripts\python.exe -m botkripto reset-halt --confirm
```

Bot akan meminta pemilihan mode saat pertama kali dijalankan (mode default di `config/bot.yaml` adalah `select`). Setelah mode dipilih, seluruh kendali dilakukan langsung dari Telegram:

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
| `/reset-halt` | Tampilkan alasan `HALT`; balas tepat `/reset-halt YES` dalam 60 detik untuk mereset (entri tetap OFF sampai `/start`) |
| `/modal` | Lihat modal aktif (`capital_idr`) |
| `/modal <jumlah>` | Ubah batas modal bot secara langsung (contoh: `/modal 2000000`) |
| `/modal auto` | Sinkronkan modal otomatis ke saldo IDR bebas Indodax (khusus mode `live`) |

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
| `/reset-halt` | Tampilkan alasan `HALT`; balas tepat `/reset-halt YES` dalam 60 detik untuk mereset (entri tetap OFF sampai `/start`) |
| `/modal` | Lihat modal aktif (`capital_idr`) |
| `/modal <jumlah>` | Ubah batas modal bot secara langsung (contoh: `/modal 2000000`) |
| `/modal auto` | Sinkronkan modal otomatis ke saldo IDR bebas Indodax (khusus mode `live`) |
| `/fee` | Lihat konfigurasi biaya saat ini (`fee`, `cfx`, `pajak_jual`, `slippage`, total roundtrip) |
| `/fee <fee%> [pajak%] [cfx%] [slip%]` | Ubah persentase biaya tanpa mengedit file (contoh: `/fee 0.30 0.21 0.02 0.10`) |
| `/help` | Tampilkan daftar perintah |
| `/reset-chat` | Bersihkan riwayat percakapan chat AI |
| *(teks biasa)* | Tanya analisis kripto/pasar ke Parlemen AI (tidak pernah membuat order) |

Saat pemindaian, data candle trading di-cache sampai candle 1 jam berikutnya (minimum
`trading_market.candle_cache_seconds`) dan request publik diberi jeda `trading_market.request_interval_ms`
(350 ms ≈ 171 permintaan/menit, di bawah batas resmi 180/menit). Satu `Pacer` dipakai bersama jalur trading dan chat
agar laju gabungan tidak berlipat; saat Indodax membalas `429`, jeda diperpanjang sementara lalu dipulihkan otomatis.
Pembaruan tiap jam memakai fetch inkremental (1 request/pair, bukan 3 halaman), sedangkan riwayat penuh dipaginasi
otomatis karena satu respons `history_v2` dipotong server di sekitar 649 candle 1 jam. Ini mengurangi burst request
yang dapat memicu `429`/`NetworkError`, tetapi bukan jaminan bebas gangguan; kegagalan snapshot pasar berulang tetap
membuat bot `HALT` dengan detail error terakhir yang tersimpan.

Saat pemindaian, Telegram memberi ringkasan bila tidak ada kandidat dan melaporkan keputusan Parlemen untuk kandidat
yang dibahas. Pesan BUY adalah rekomendasi/keputusan sidang, bukan bukti order; pesan status membedakan bila order paper
benar-benar dibuat atau bila kandidat ditahan. Polling Telegram mengulang setelah gangguan dengan jeda bertahap sampai
60 detik agar koneksi bermasalah tidak menghasilkan log berulang tanpa jeda.

Catatan otomatis saat mode `live`:
- `capital_idr` otomatis diselaraskan ke saldo IDR bebas akun Indodax saat `/confirm-live YES` berhasil (dapat dibatasi ulang kapan saja dengan `/modal <jumlah>`).
- Batas minimum order per pair otomatis dibaca dari Indodax (`load_markets()`), sehingga order di bawah batas resmi bursa akan ditolak sebelum dikirim.
- Tarif `fee` dan `pajak_jual` tidak disediakan otomatis oleh API Indodax (`ccxt`), jadi gunakan nilai konservatif bawaan atau sesuaikan lewat `/fee` di Telegram.

### Pengaturan Kunci API Indodax (Mode Live)

Buat kunci di `https://indodax.com/trade_api` (tidak tersedia di aplikasi HP):
- **Reading / View Only:** Aktifkan (baca saldo & order)
- **Spot Trading:** Aktifkan (buat & batalkan order)
- **IDR & Crypto Withdrawal:** **JANGAN diaktifkan** (bot tidak pernah menarik dana)

Ticker dan candle pasar yang dipakai mode `paper` diambil melalui adaptor pasar publik di `data.py`, jadi tidak memerlukan
kunci privat. Konfigurasi saat ini memilih V2; `check-indodax` memakai TAPI v2 untuk pemeriksaan akun baca-saja dan tidak
mengirim order. Jalur V1 melalui CCXT tetap tersedia bila versi konfigurasi diubah secara sengaja, tetapi bukan pilihan
repo saat ini. Kegagalan ticker/candle publik perlu didiagnosis sebagai masalah koneksi/data, bukan otomatis dianggap
masalah kunci.

Konfigurasi repo ini memilih **Indodax Trade API 2.0 (TAPI v2)** (`indodax.api_version: v2`); kunci V1 dan V2 tidak dapat dipertukarkan. Pastikan pasangan key/secret di environment adalah kunci V2, lalu jalankan diagnosa baca-saja berikut. Perintah ini membaca saldo dan status izin yang dilaporkan API, tidak mengirim order:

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
python -m botkripto run     # pilih mode via tombol Telegram (default: select)
python -m botkripto check-ai   # DNS, TCP/TLS, API/kuota, dan route fallback; exit 0 jika tiap role sehat
python -m botkripto chat   # chat Telegram saja; tidak menjalankan trading
python -m botkripto validate-config   # periksa invariant config sebelum menjalankan bot
python -m botkripto health            # status baca-saja: DB, HALT, heartbeat, config
python -m botkripto backup-db --out data/backups/bot-manual.db
```

Pada `entry_engine: v2`, backtest/kalibrasi memakai filter dukungan 3/5 metode, candle harian selesai untuk MTF,
dan tidak mengarang peringkat relative strength jika kurang dari empat pair tersedia. Ini memperbaiki keselarasan
simulasi, bukan bukti profitabilitas atau akurasi.
Saat pemindaian v2, runtime memakai frame tertutup 1 jam, timeframe utama, dan 1 hari untuk MTF bila tersedia.
Voting trade Parlemen mendapat hingga 20 candle tertutup timeframe utama sebagai deret indikator dan ringkasan
keselarasan MTF; candle historis mentah tidak disertakan dalam deret tersebut. Ini konteks perubahan tren masa lalu,
bukan prediksi atau jaminan akurasi. Indikator yang belum cukup histori tetap tidak diketahui.
`calibrate` juga merangkum hasil trade menurut kuartil rank ATR 100 candle pada candle sinyal dan momentum 20 candle.
Diagnostik ini hanya untuk melihat apakah hasil historis berbeda saat volatilitas relatif tinggi; tidak mengubah entry
bot, dan sampel kecil tetap lemah.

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
`python -m botkripto run` (pilih mode via tombol Telegram). Kirim pertanyaan biasa; tidak perlu perintah harga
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

Pada mode `paper`, pengambilan candle historis mencoba mengambil halaman yang lebih lama bila halaman
awal belum cukup (maksimal 4 halaman per pair), dan pembacaan publik mengulang satu kali untuk timeout
koneksi saja; error rate-limit tidak diulang. Mode lain tidak memakai retry atau pagination tambahan.
Perintah `report` menampilkan `cakupan_data_terakhir`: pair yang diminta, jumlah candle yang siap, serta
alasan pair dilewati/gagal. Pengambilan berhalaman memakai adapter CCXT dan sudah diuji dengan bursa
tiruan; kecukupan historis dan perilaku paging Indodax asli belum diverifikasi.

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

Nemotron 3.5 Super VL (NVIDIA NIM, `nvidia/nemotron-3.5-super-vl-120b-a12b`) dikonfigurasi dengan
`enabled: true` dan masuk rantai cadangan ketiga fraksi parlemen. Isi `NEMOTRON_API_KEY` di `.env`
(kunci hanya satu nama; ambil di build.nvidia.com). Mode berpikir (`enable_thinking`) mati untuk
keputusan JSON dan nyala untuk chat; `NEMOTRON_BASE_URL` opsional. Bila kunci kosong atau panggilan
gagal, gerbang trading tetap gagal-tertutup (tidak ada entry).

Live hanya setelah paper trading minimal 1 bulan: ubah `mode: live`, lalu `python -m botkripto run --i-understand`.
Kunci Indodax: izin lihat + trade saja, **tanpa izin tarik dana**. Aktifkan 2FA.

### Mengaktifkan dan mematikan trading otomatis

Mode bawaan adalah `paper`, jadi order hanya simulasi. Untuk live, pastikan strategi dan nilai
risiko sudah ditinjau, ubah `mode: live` di `config/bot.yaml`, isi kredensial API Indodax dengan
izin baca dan trading saja (tanpa penarikan), lalu jalankan:

```bash
python -m botkripto run --i-understand
```

Entri live v2 ditahan kecuali Parliament berperan `lead` dan bukti bot bayangan A/B memenuhi syarat `check-live`.
Order harus tetap lolos kandidat Python, persetujuan dua babak, dan seluruh gerbang risiko; perpindahan mode saja
tidak membuat entry.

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
  posisi aman, reset secara lokal dengan `python -m botkripto reset-halt --confirm`, atau dari
  Telegram dengan `/reset-halt` lalu `/reset-halt YES` dalam 60 detik. Reset Telegram tidak
  menggantikan pemeriksaan order/saldo di Indodax; setelah reset entri tetap OFF sampai `/start`.
  Jangan reset jika belum siap menjalankan ulang.
- `Ctrl+C` hanya mematikan proses; itu **bukan** perintah jual dan stop loss perangkat lunak tidak
  berjalan setelah proses mati. Pastikan posisi sudah ditutup atau siap dikelola manual.

## Sambutan dan Format Pesan Telegram

Saat bot pertama kali dijalankan (`run_forever`), bot mengirim sambutan pembuka ke Telegram:

```
👋 Halo! Bot Kripto Indodax siap.
Mode: PAPER (Paper trading — simulasi, uang virtual)

📝 Status Bot
Mode: PAPER | Entri: OFF | ✅ HALT: TIDAK
Realized: Rp0 | Unrealized: Rp0 | Batas: Rp50.000
Posisi: tanpa posisi

Perintah cepat:
• /status — lihat status, posisi, dan batas rugi
• /start — izinkan entri beli baru
• /stop — matikan entri baru (posisi lama tetap dipantau)
• /flat — tutup semua posisi dan HALT
• /reset-halt — lihat alasan HALT, lalu /reset-halt YES (60 detik)
• /help — daftar semua perintah

Jika bot HALT: gunakan /reset-halt lalu /reset-halt YES (60 detik).
Selalu periksa saldo dan order di Indodax sebelum reset.
```

Semua pesan Telegram menggunakan plain text dengan emoji agar rapi dan mudah dibaca:
- ✅ / ⛔ / 🛑 — status aman / dinonaktifkan / HALT
- 📊 / 💰 / ⚠️ — informasi data dan peringatan
- 🔴 / 📝 / 💬 — mode live / paper / chat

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
5. Isi key/model Claude, Gemini, Kimi, DeepSeek, dan Nemotron sesuai `.env.example`. Untuk route auditor, sediakan minimal OpenRouter; Groq opsional sebagai fallback pertama dan Gemini memakai `GEMINI_API_KEY` sebagai fallback terakhir. Nama model harus tersedia di console provider; akses API dan biaya dapat berbeda dari langganan chat.
6. Keempat provider aktif (Claude, Gemini, Kimi, DeepSeek; Nemotron cadangan) wajib mengizinkan entry. Kegagalan semua route auditor DeepSeek atau perbedaan keputusan membuat panel veto; hasil model bukan prediksi pasti.
7. `ai.max_candidates` membatasi rekomendasi panel menjadi satu atau dua pair per candle. Batas posisi simultan konservatif saat ini `3` atas persetujuan pemilik; risiko per trade, eksposur, korelasi, batas harian, dan HALT tetap membatasi order. Validasi hasil di paper dan jangan anggap jumlah posisi ini sebagai bukti siap live.
8. `ai.propose` (dual-signal) mengizinkan AI **menunjuk** pair tambahan dari candle baru yang angkanya dihitung Python. Entry/stop/target, RR bersih, bukti metode 3/5, anomali, parlemen, kedalaman, dan RiskManager tetap di Python; usulan hanya mengisi slot `max_candidates` yang tidak dipakai pemindai saat `parliament.role: lead`. Matikan dengan `ai.propose.enabled: false` bila ingin aturan tetap saja.
9. **Forecast wajib sebagai variabel keputusan (khusus tugas `trade`).** Setiap kursi/faksi/model di Babak 1 wajib mengisi forecast lengkap: arah (`NAIK`/`TURUN`/`SAMPING`), horizon 1-168 jam, target, invalidasi, dan alasan singkat. Vote harus koheren: `BUY` hanya sah dengan forecast `NAIK`, target di atas harga, invalidasi di bawah harga, dan target minimal `target_min_layak = harga x (1 + biaya_putaran x forecast_min_edge_multiple)`; `SELL` wajib forecast `TURUN`; `HOLD` boleh dengan arah apa pun yang levelnya konsisten dengan harga. Forecast hilang/rusak/tidak koheren membuat suara kursi **tidak sah dan dihitung HOLD** (gagal-tertutup). Di Babak 2, `APPROVE` hanya sah bila forecast Babak 1 kursi itu mendukung `BUY`; bila tidak, sidang `HOLD`. Usulan scanner AI (`ai.propose`) juga wajib menyertakan forecast tervalidasi untuk setiap pair terpilih; pair tanpa forecast atau yang targetnya belum menutup biaya putaran/arahnya bukan `NAIK` dibuang. Di runner ada gerbang akhir: opini parlemen yang mengizinkan `BUY` tanpa `layak_buy: true` ditolak. Forecast **tidak** mengubah stop, target, ukuran, atau order resmi yang dihitung Python; ia hanya dapat memblokir/memperkecil (tidak pernah menambah atau memperbesar). Gabungan forecast parlemen memakai arah mayoritas dan median hanya dari kursi yang sepakat dengan arah itu; sumber `layak_buy` mensyaratkan semua kursi aktif punya forecast valid yang mendukung `BUY`. `parliament.forecast_min_edge_multiple` (default `1.0`, dibatasi 1.0-10.0) hanya memperketat target minimum; nilainya belum dikalibrasi. Evaluasi pembelajaran tetap memakai harga keluar dan lama posisi terhadap horizon (bukan high/low intra-trade), dan untuk veto tanpa forecast parlemen/AI dipakai rencana dasar Python sebagai pembanding. Ringkasan akurasi, R, target/invalidasi, horizon, rincian per sumber, dan peringatan sampel `< 30` tampil di `report`, `status`, dan heartbeat harian; forecast yang meleset ikut menjadi pelajaran di `past_mistakes`. Forecast belum terbukti sebagai sinyal/profit; ia dipakai sebagai gerbang abstain dan alat audit, bukan alasan menaikkan ukuran posisi. Belum ada bukti akurasi prediksi sebelum terkumpul data paper dari provider nyata.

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
`<critical_scratchpad>` (tag terbuka = respons terpotong = error), pendapat Babak 1 independen, BUY vs SELL langsung HOLD,
Babak 2 hanya menerima ringkasan JSON (scratchpad dipangkas Python); entri BUY wajib disetujui bulat pada Babak 2.

Sebelum sidang, Python mensyaratkan dukungan minimal 3 dari 5 kelompok bukti (tren/MTF, momentum/RSI,
breakout/volume, relative strength, volatilitas/rentang). Data hilang bersifat netral dan tren turun memveto.
Ini filter heuristik yang dapat saling berkorelasi, bukan lima estimasi independen atau klaim akurasi lebih tinggi.
`scan-report` menampilkan dukungan, pertentangan, dan alasan penolakan.

**Entri trading lebih ketat daripada chat:** butuh 3 kursi NYATA (`parliament.min_quorum: 3`); satu fraksi mati = HOLD.
Majelis Ganda atau satu vendor saja tidak boleh memutus entry. Peran default paper adalah `lead`; live v2 menahan entry
sampai bot bayangan A/B memenuhi syarat bukti.

**Pagar keras (`guard.py`)** menolak, tidak memotong diam-diam: band harga (-2% / +0,3%), TTL maks 60 menit, stop wajib dan
hanya boleh dinaikkan, rasio untung-rugi bersih >= 1:1,8 (entri) / 1:3 (tambah), ukuran = min(profil, 25% Kelly, sisa
anggaran), pengali AI hanya 0..1, total risiko posisi terbuka <= sisa anggaran, panas portofolio, kalender peristiwa
(`events:` diisi manual), pelambat otomatis (turun profil bila anggaran terpakai > 50%; jeda setelah 2 rugi beruntun).
`proposal.py` memvalidasi skema usulan (di luar skema = error = HOLD) dan menggabungkan hasil tiga fraksi di Python.
Panel AI berjalan di thread terpisah pada mode nyata: **stop dan batas rugi tidak menunggu AI**.

### Status arsitektur v2 (jujur; rincian di `ARCHITECTURE.md` bagian 12)

| Komponen | Status |
| --- | --- |
| Pemindai, 5 strategi ber-target, fitur, pagar RR bersih (mengikat), kedalaman, batas gap | Terpasang dan teruji (`entry_engine: v2`, default) |
| Manajer posisi (parsial, impas, trailing, time stop), jurnal, pembusukan strategi | Terpasang dan teruji |
| Parlemen: `lead` (default paper), `shadow`, dan `off` (usulan, niat ber-TTL, tinjauan posisi) | Terpasang; teruji dengan klien AI tiruan, belum ke provider nyata |
| Usulan kandidat independen AI (`ai.propose`): AI menunjuk pair, rencana & pagar dihitung Python | Terpasang; hanya mengisi slot kosong saat `role: lead`; provider nyata belum diuji |
| Rencana awal (forecast) wajib per kursi Parlemen/scanner AI + gerbang `layak_buy` + evaluasi R + laporan forecast | Terpasang dan teruji dengan klien AI tiruan; hilang/tidak koheren = HOLD (gagal-tertutup); tidak mengubah order/stop/target resmi; akurasi/profit nyata belum terbukti |
| Bot bayangan A/B, `report`, `check-live`, `calibrate`, `stress`, `ruin`, `check-modal` | Terpasang dan teruji |
| Kill switch (`data/KILL`), heartbeat + `watchdog`, skrip PowerShell | Terpasang dan teruji |
| Observability: log JSON + correlation ID + metrik health/risiko/AI/data | Terpasang dan teruji; metrik lokal, belum ada backend monitoring terpusat |
| Validasi config + overlay `dev/test/production` | Terpasang dan teruji; overlay tidak memuat rahasia dan default tetap paper |
| Migrasi SQLite berversi, backup/restore tervalidasi, retensi audit | Terpasang dan teruji; restore ke DB live tetap manual, backup offsite belum ada |
| Dockerfile non-root + health check, skrip service Windows | Tersedia; image/service belum dijalankan pada infrastruktur pemilik |
| Uji kontrak read-only Indodax + provider AI | Terpasang dan teruji dengan tiruan; endpoint nyata tetap lewat `check-indodax`/`check-ai` |
| Backup SQLite konsisten + pemeriksaan integritas + runbook operasi | Terpasang; restore tetap prosedur manual agar tidak menimpa data tanpa tinjauan |
| Kontrak paket data/risk/eksekusi/panel + regresi chaos | Terpasang dan teruji dengan tiruan; menguji timeout, 429, panel AI mati, dan candle rusak tanpa jaringan atau order live |
| Tambah posisi (`decide_add`), skema usulan penuh (`parse_proposal`), `deadman.py`, `sentiment.py` | Ada, **tidak dipanggil runner** / nonaktif |
| Stop di sisi bursa | **Tidak ada**: stop adalah perangkat lunak |
| Bukti keunggulan strategi / nilai tambah parlemen | **Belum ada** (butuh paper trading + bayangan A/B) |

### Operasional singkat (PowerShell)

```powershell
# Validasi config dan overlay lingkungan secara eksplisit
.\.venv\Scripts\python.exe -m botkripto --env production validate-config
.\.venv\Scripts\python.exe -m botkripto --env production health

# Backup terverifikasi; restore hanya ke target setelah bot berhenti
.\scripts\backup_bot.ps1
.\.venv\Scripts\python.exe -m botkripto restore-db --from data\backups\bot-YYYYMMDD-HHMMSS.db --to data\restore-uji.db --confirm
.\.venv\Scripts\python.exe -m botkripto health --strict

# Retensi audit (data trade tidak dihapus)
.\.venv\Scripts\python.exe -m botkripto prune-logs --days 90 --dry-run
```

Container dan service Windows (default paper/select, live tidak otomatis):

```powershell
docker build -t botkripto:local .
docker run --rm -v ${PWD}/data:/app/data -v ${PWD}/logs:/app/logs botkripto:local
.\scripts\install_windows_service.ps1 -Confirm
```

Rincian insiden, rollback, dan batas jujur ada di [`docs/OPERATIONS.md`](docs/OPERATIONS.md).

Mode `entry_engine: legacy` mempertahankan strategi lama (tanpa target; pagar RR tidak mengikat) untuk pembanding.
Tidak ada jaminan untung atau batas rugi: gap harga, laptop mati, atau internet putus dapat membuat rugi melewati batas
(`python -m botkripto stress` mencatat gap yang tidak terlindungi). Ini bukan nasihat keuangan.

## Ketahanan data dan pemulihan otomatis

**Soft halt + auto-recovery.** Ketika snapshot pasar gagal berturut-turut mencapai `max_consecutive_errors`, bot tidak langsung HALT permanen. Sebelumnya, bot masuk **soft halt**: entri baru dimatikan, data dicoba ulang otomatis setiap `soft_halt_retry_minutes` (default 30 menit). Jika data pulih, soft halt berakhir otomatis (entri masih butuh `/start`). Bila soft halt mencapai `soft_halt_max_retries` tanpa pulih, baru bot HALT permanen yang butuh reset manual (`reset-halt --confirm` atau Telegram `/reset-halt` + YES).

**Exponential backoff per pair.** Setiap kegagalan transient (NetworkError, rate limit, dll.) pada pair yang sama memperpanjang jeda sebelum mencoba lagi (`base × 2^(n-1)`, capped di `_BACKOFF_MAX_SECONDS`). Pair yang sukses mengembalikan hitungan kegagalan ke nol.

**Toleransi candle usang.** Jika bursa terlambat menerbitkan candle terbaru, bot tidak langsung menganggapnya sebagai error (implementasi penuh disesuaikan saat kalibrasi data Indodax nyata).

## Deteksi opportunity di celah (gap / inefficiency)

Bot mendeteksi celah pasar sebagai sinyal tambahan untuk strategi dan Parlemen:

- **Price gap:** perbandingan open candle terbaru vs prev close. Gap >= `gap_min_pct` dan >= `gap_volatility_multiplier × ATR` ditandai sebagai significant.
- **Volume spike:** volume candle terbaru >= `volume_spike_multiplier × rata-rata volume 20 candle`.
- **Regime volatil:** ATR dalam rentang `volatility_regime_min_atr_pct`–`max_atr_pct`.

Arah opportunity: **gap_down_buy** (harga terbuka jauh di bawah, potensi mean reversion ke atas) atau **gap_up_sell** (harga terbuka jauh di atas, potensi ambil untung). Informasi gap dikirim ke Telegram dan disertakan pada setiap kandidat pemindaian. Deteksi ini **tidak mengubah pagu risiko**; hanya menandai pair layak diperhatikan.

### Kalibrasi parameter pasar (2026-12-13)

Nilai `trading_market:` yang menyangkut likuiditas, spread, pacing, gap, dan premium lokal sudah **dikalibrasi dari
data publik Indodax nyata** (bukan lagi tebakan). Lihat `data/kalibrasi/laporan.json` dan `docs/indodax_v2_spec.md`
bagian 4. Ulangi kapan saja:

```powershell
.\.venv\Scripts\python.exe scripts\kalibrasi_indodax.py          # ticker, order book, candle 120 hari, premium
.\.venv\Scripts\python.exe scripts\probe_rate_limit.py          # uji burst read-only + catat 429
.\.venv\Scripts\python.exe scripts\uji_scan_nyata.py            # uji jalur scan nyata (tanpa order)
.\.venv\Scripts\python.exe -m botkripto calibrate --no-save --csv data\kalibrasi\BTCIDR.csv data\kalibrasi\ETHIDR.csv
.\.venv\Scripts\python.exe -m botkripto scan-report --csv data\kalibrasi\BTCIDR.csv data\kalibrasi\ETHIDR.csv
```

Hasil pokok: 377 pair IDR aktif; ambang volume Rp500 juta menyisakan 25 pair (spread median 0,28%, p95 1,16%);
slippage order Rp50–200 ribu di pair teratas ~0%; rate limit resmi 180 permintaan/menit (V1) sehingga pacing 350 ms;
`history_v2` memotong satu respons di ~649 candle 1 jam sehingga paginasi wajib di semua mode; fee taker resmi 0,20%
(config tetap 0,30% agar pagar RR konservatif); minimum order resmi Rp10.000 (bot tetap Rp50.000).

### Menilai kegunaan forecast (use case 2026-12-22)

Forecast **bukan sinyal entry yang menambah ukuran**. Di kode, forecast kini wajib bagi tiap kursi/model dan
dipakai sebagai variabel keputusan yang hanya dapat memblokir/memperkecil (gerbang `layak_buy`), bukan menambah entri.
Untuk menguji apakah strukturnya (arah, target, invalidasi, horizon) berguna, jalankan replay historis dengan aturan
deterministik dan biaya penuh dari `fees:`:

```powershell
.\.venv\Scripts\python.exe scripts\uji_forecast.py            # 12 pair IDR, 2.881 candle 1 jam/pair
.\.venv\Scripts\python.exe scripts\uji_forecast.py --sweep    # grid target/stop/horizon
```

Hasil apa adanya pada 12 pair IDR (15 Agu–13 Des 2026, biaya roundtrip 1,05%):

- **Momentum**: edge arah **−3,5 pp** vs base rate; rata-rata R **−0,53**; 0/12 pair R positif.
- **Mean-reversion**: edge arah **+3,5 pp**; rata-rata R **−0,42**; 1/12 pair R positif.
- **Grid 48 titik operasi** (target 5–15%, stop 2–5%, horizon 24–96 jam): **0/48** menghasilkan R bersih positif.

Kesimpulan: forecast **belum terbukti berguna sebagai penentu arah/entry**. Edge arah hanya beberapa poin
persentase dan tidak menutup biaya roundtrip 1,05% (2,26× ATR median BTC/IDR; 1,23× ATR median 12 pair).
Karena itu forecast hanya dipakai sebagai **gerbang abstain (fail-closed) dan alat audit/pembelajaran** — mencatat
hipotesis, menilai arah/target/horizon, dan menolak entri yang forecast-nya tidak koheren dengan biaya — bukan sebagai
sinyal beli. Jangan menaikkan ukuran posisi atau melonggarkan pagar karena forecast. Replay ini memakai aturan
deterministik, bukan model AI; akurasi provider nyata tetap belum terbukti sampai ada ≥ 30 forecast nyata yang dinilai.

**Masih berstatus placeholder / belum terverifikasi:** `min_sample_trades`, `min_sample_risk_idr`, `corr_threshold`,
`depth_multiple`, `time_stop_bars`, `event_blackout_hours`, tarif pajak penjualan, serta parameter strategi. Backtest
120 hari hanya menghasilkan 6 trade — **terlalu kecil untuk menyimpulkan performa**; jalankan paper trading minimal
30 trade sebelum menilai apa pun.
