# SPEC.md — Spesifikasi dan persyaratan botkripto

Dokumen ini mendefinisikan **apa** yang harus dipenuhi bot. Cara kode menyusunnya ada di `ARCHITECTURE.md`; aturan kerja
agen ada di `AGENTS.md`. Setiap persyaratan punya ID (`HL-`, `EN-`, `SZ-`, dst.) agar dapat dirujuk di uji, review, dan laporan.
Kata **WAJIB** = tidak boleh dilanggar; **BOLEH** = opsional; **TIDAK BOLEH** = larangan. Angka di tabel adalah nilai
`config/bot.yaml` saat ini; yang berlabel *placeholder* belum terbukti dari data dan **tidak boleh dianggap benar**.

## 1. Tujuan, prioritas, non-tujuan

| ID | Persyaratan |
| --- | --- |
| G-1 | Tujuan: laba bersih (setelah fee, pajak, slippage) dengan rugi kecil, terukur, dan berhenti sendiri, melalui metode yang sah dan dapat diuji. |
| G-2 | Prioritas berurutan, tidak boleh dibalik: (1) lestarikan modal; (2) hanya peluang berasimetri tinggi; (3) maksimalkan ekspektasi laba bersih di antara yang lolos. |
| G-3 | Tidak bertransaksi (diam di Rupiah) adalah keputusan sah. Sedikit trade bukan cacat; trade yang melanggar pagar adalah cacat. |
| G-4 | **TIDAK BOLEH** ada klaim atau jaminan untung/nol rugi/untung harian di kode, prompt, laporan, atau pesan. |
| G-5 | Non-tujuan: short, leverage, margin, futures, penarikan dana, scalping frekuensi tinggi, koordinasi pasar, nasihat keuangan. |

## 2. Lingkup dan lingkungan

| ID | Persyaratan |
| --- | --- |
| E-1 | Bursa: Indodax, pasangan `*/IDR`, spot, long-only. Modal acuan Rp1.000.000 (`capital_idr`). |
| E-2 | Python 3.10+. Pengguna pemula di Windows PowerShell; semua pesan/dokumen Bahasa Indonesia. |
| E-3 | Dependensi dibatasi: ccxt, pandas, numpy, pyyaml, requests, anthropic, openai, httpx, truststore, google-genai, pytest. |
| E-4 | Mode `paper` (default) dan `live`. Live butuh keputusan manual eksplisit (lihat O-6). |

## 3. Batas keras (HL) — tidak boleh dilampaui atau dilonggarkan oleh AI, profil, atau flag

| ID | Persyaratan | Nilai saat ini |
| --- | --- | --- |
| HL-1 | Rugi total absolut diukur dari modal awal. | `max_total_loss_idr` = Rp50.000 |
| HL-2 | Bot **HALT permanen** pada 80% batas (ruang untuk slippage). | `hard_stop_buffer` 0,8 → Rp40.000 |
| HL-3 | Batas rugi harian; melewatinya = tutup posisi + berhenti hari itu. | `max_daily_loss_idr` = Rp20.000 |
| HL-4 | Setiap posisi WAJIB punya stop yang dihitung Python; AI hanya boleh **menaikkan** stop. | — |
| HL-5 | Total risiko (rugi bila semua stop kena) semua posisi terbuka + usulan baru ≤ sisa anggaran. | `guard.check_open_risk`, `risk.size_entry` |
| HL-6 | **Batas gap**: ukuran dibatasi agar gap turun `gap_tolerance_pct` melewati stop pada SEMUA posisi tetap ≤ sisa anggaran. | `gap_tolerance_pct` = 20 (*placeholder*) |
| HL-7 | Ukuran posisi total ≤ `max_exposure_pct` modal; ≥ `min_order_idr`. | 0,5; Rp50.000 (*placeholder*) |
| HL-8 | Pengali ukuran dari AI hanya 0..1 dan hanya memperkecil; di luar rentang = ditolak (0), bukan dipotong. | `guard.apply_ai_multiplier` |
| HL-9 | Satu error tak terduga berulang (`max_consecutive_errors`) = soft halt (entri OFF, coba ulang otomatis); baru HALT permanen bila `soft_halt_max_retries` tercapai. Detail error terakhir (diredaksi) tersimpan di `kv.last_market_error`. | 3 |
| HL-9a | Exponential backoff per pair pada transient error: jeda = base × 2^(n−1), capped. Sukses reset hitungan. | aktif |
| HL-9b | Deteksi celah pasar (price gap, volume spike, regime volatil) sebagai penanda opportunity tambahan. Tidak mengubah pagu risiko. | aktif |
| HL-10 | Status order tidak jelas (`OrderStatusUnknown`) = HALT tanpa flatten otomatis; rekonsiliasi manual. | — |

**Batas jujur (HL-J):** stop adalah perangkat lunak. Saat bot/laptop/internet mati, atau harga loncat melewati stop, rugi dapat
melampaui batas. HL-6 membatasi ukuran agar gap sampai `gap_tolerance_pct` tetap di bawah HL-2, tetapi gap yang lebih besar
(mis. −30%) **tidak terlindungi** (`stress` mencatatnya sebagai pelanggaran, tidak menyembunyikannya).

## 4. Profil agresivitas dan pelambat

| ID | Persyaratan |
| --- | --- |
| PR-1 | Profil: `konservatif` (risiko/trade Rp10.000, maksimal 3 posisi, 0 tambahan), `agresif` (15.000, 2, 1), `sangat_agresif` (20.000, 3, 2). Default `konservatif`; batas posisi 3 disetujui pemilik untuk paper/live, tanpa mengubah batas risiko per trade, agregat, harian, atau total. Live pertama WAJIB konservatif. |
| PR-2 | Naik profil HANYA keputusan manual setelah bukti paper. Tidak ada kode yang menaikkan profil otomatis. |
| PR-3 | Pelambat: anggaran terpakai > 50% batas keras → profil turun satu tingkat (hanya mengecilkan dari nilai dasar). |
| PR-4 | Setelah `pause_after_losses` (2) rugi beruntun, entri baru dijeda `pause_hours` (8) jam. |
| PR-5 | Catatan: dengan modal Rp1 juta dan HL-6, total eksposur tertahan ±Rp190 ribu **apa pun profilnya**; profil agresif tidak menambah eksposur pada modal sekecil ini (`stress --all-profiles`). |
| PR-6 | Anggaran gap total yang tersisa dibagi ke slot posisi yang belum terisi; sizing memasukkan biaya posisi terbuka agar posisi tambahan tidak memakai ulang anggaran gap yang sama. Batas kas, korelasi, dan risiko tetap dapat menolak entri. |

## 5. Pipa entri v2 (`entry_engine: v2`)

Urutan filter, semuanya di Python. Setiap penolakan WAJIB dicatat dengan alasan (`scan_summary`) agar terlihat mengapa bot jarang masuk.

| ID | Tahap | Persyaratan |
| --- | --- | --- |
| EN-1 | Universe | Pair IDR dengan volume 24 jam ≥ `min_quote_volume_idr` (Rp500 juta, *placeholder*) dan spread ≤ `max_spread_pct` (1,0%, *placeholder*); pair dalam jeda (cache negatif) dilewati; maks `candle_pairs_per_cycle` (25) per putaran. |
| EN-2 | Data | Candle bersih (NaN/≤0/high<low dibuang), minimal `min_candles` (202). Pair tanpa data/candle cukup dilewati, dan alasan serta jumlah candle dicatat di `data_scan_summary`. |
| EN-3 | Posisi | Pair yang sudah punya posisi atau niat order tidak dipindai ulang. |
| EN-4 | Anomali pompa | Skor dari data pasar (lonjakan harga+volume, naik tanpa volume, spread melebar, order book timpang) ≥ `pump_block_score` (5) = tidak ada entri baru. |
| EN-5 | Rezim | `tren_naik` / `sideways` / `turun`. Rezim `turun` = tidak ada strategi (diam di Rupiah). Python memilih strategi per rezim; parlemen hanya mengonfirmasi. |
| EN-6 | RR bersih | Rasio untung-rugi **bersih** (target vs stop, biaya putaran di kedua sisi) ≥ `min_rr_entry` (1,8), dihitung `guard.reward_risk`. |
| EN-7 | Ekspektasi | Bila statistik setup n ≥ `min_sample_trades` (30) dan ekspektasi ≤ 0 → ditolak. n < 30 → boleh, tetapi **hanya ukuran minimum** (`min_sample_risk_idr`, Rp3.000). |
| EN-8 | Jadwal | Tidak ada entri dalam `event_blackout_hours` (6) sebelum peristiwa di `events:` (diisi & diverifikasi manusia). |
| EN-9 | Order book | Kedalaman 10 level ≥ `depth_multiple` (10) × ukuran order di sisi ask DAN bid; data kedalaman tidak ada = ditolak. |
| EN-10 | Harga segar | Harga diambil ulang setelah panel/debat; di luar band (−2% / +0,3% dari harga acuan) = entri dibatalkan, tidak dikejar. |
| EN-11 | Candle | Satu candle dipindai sekali. Entri hanya pada candle tertutup. |
| EN-12 | Berita keras | Bendera risiko keras (peretasan, delisting, regulasi) dari konteks eksternal memblokir entri baru. |
| EN-13 | Konsensus metode | `analysis.enabled: true` mensyaratkan dukungan ≥ 3 dari 5 kelompok bukti Python (tren/MTF, momentum/RSI, breakout/volume, relative strength, volatilitas/rentang); rezim turun adalah veto. Data yang tidak tersedia bernilai netral, bukan dukungan. Ini filter heuristik, bukan suara statistik independen atau klaim akurasi. |
| EN-14 | Histori tren | Pemindai v2 meneruskan frame tertutup `1h`, timeframe utama, dan `1d` ke perhitungan MTF. Ringkasan parlemen memuat hingga 20 candle tertutup timeframe utama berupa fitur berurutan, bukan harga candle mentah. Timeframe atau indikator yang tidak tersedia tetap tidak diketahui; tidak diturunkan ambangnya. |

## 6. Strategi (ST)

Lima strategi di `strategies/core.py`; masing-masing murni, punya stop dan `target_1` berbasis struktur/ATR (bukan target yang
direkayasa agar lolos RR). Bila setelah biaya RR < 1,8, setup ditolak — itu perilaku yang diharapkan.

| ID | Strategi | Rezim | Syarat inti | Stop | Target_1 |
| --- | --- | --- | --- | --- | --- |
| ST-1 | `tren` | tren_naik | breakout 20 candle, volume ≥ 1,2× rata-rata, RSI < 80, MTF ≥ 2 selaras | 2 × ATR | max(3 ATR, 2 × jarak stop) |
| ST-2 | `pullback` | tren_naik | uji ulang SMA20 (−1,5%..+1%), RSI 38–62 | di bawah swing low 5 candle − 0,25 ATR | max(high 20 candle, 2,5 ATR) |
| ST-3 | `mean_reversion` | sideways | SMA20≈SMA50, RSI ≤ 32, dekat dasar rentang, tidak runtuh dari rezim | di bawah dasar rentang − 0,5 ATR | SMA20 |
| ST-4 | `rotasi` | tren_naik | peringkat kekuatan relatif vs BTC ≥ 75, RS ≥ +3 poin, dekat SMA20, RSI 48–70; butuh data BTC | 1,8 ATR | 3,2 ATR |
| ST-5 | `ekspansi_volatilitas` | tren_naik/sideways | kompresi ATR sebelumnya (≥ 4 dari 5 candle), breakout, volume ≥ 1,5× | 1,5 ATR | 3,5 ATR |

ST-6: fitur hilang/NaN → `hold` (bukan error). ST-7: stop > `max_stop_pct` (6%) → `hold`. ST-8: strategi yang ekspektasi
bergulirnya ≤ 0 (≥ `decay_min_trades` 10 trade, jendela `decay_window` 20) **dinonaktifkan otomatis** dan pemilik diberi tahu.
ST-9: `signals.py` (SMA/breakout/RSI lama, tanpa target) hanya dipakai bila `entry_engine: legacy`; pada mode itu pagar RR **tidak mengikat**.

## 7. Ukuran posisi (SZ)

| ID | Persyaratan |
| --- | --- |
| SZ-1 | Risiko per trade = min(profil, pecahan Kelly `kelly_fraction` (0,25) × statistik setup × modal, sisa anggaran, sisa anggaran harian). Sampel < 30 → ukuran minimum. Ekspektasi ≤ 0 → 0. |
| SZ-2 | Jumlah (IDR) = risiko / (jarak stop + biaya putaran). Urutan: batas risiko → batas eksposur/kas → batas gap → **lalu** pengali AI. |
| SZ-3 | Pengali AI memperkecil ukuran yang sudah dibatasi; tidak pernah memperbesar. |
| SZ-4 | Tambahan posisi (`maks_tambahan` > 0): hanya ke pemenang (untung ≥ 1R, stop ≥ impas), RR bersih tambahan ≥ 3,0, risiko tambahan ≤ 0,5 × risiko per trade, total risiko dalam sisa anggaran, dan ≥ min order. Profil konservatif = tidak pernah. *Status: logika `position_manager.decide_add` + uji ada, **belum dipanggil runner** (tidak ada eksekusi ADD).* |
| SZ-5 | Posisi pada pasangan berkorelasi ≥ `corr_threshold` (0,8, *placeholder*) dihitung satu risiko (`guard.check_portfolio_heat`, dipanggil di `runner.maybe_enter`). |

## 8. Manajemen posisi (PM) — fungsi sama untuk backtest, bayangan, dan runner

| ID | Aturan | Nilai |
| --- | --- | --- |
| PM-1 | Stop perangkat lunak dicek tiap putaran (60 dtk) dengan harga ticker; tidak menunggu AI. | `loop_seconds` 60 |
| PM-2 | Ambil untung bertahap di `target_1`: jual `tp_fraction`, stop naik ke impas. | 0,5 |
| PM-3 | Stop impas saat untung ≥ `breakeven_at_r`; trailing = harga − `trail_atr_mult` × ATR; **hanya naik**. | 1,0R; 2,0 |
| PM-4 | Time stop: `time_stop_bars` candle tanpa progres (< 0,5R) → keluar. | 12 (*placeholder*) |
| PM-5 | Kejenuhan (skor 0–100 dari Python): ≥ 60 trailing diperketat ke 1 ATR; ≥ 80 dan untung → keluar. | 60 / 80 |
| PM-6 | Akuntansi: biaya modal hanya bagian yang dijual; jurnal satu entri per posisi (bagian parsial digabung). | — |

## 9. Parlemen AI (PA)

| ID | Persyaratan |
| --- | --- |
| PA-1 | `parliament.role`: `off` (aturan tetap, tanpa panggilan AI), `shadow` (aturan tetap mengeksekusi; parlemen dicatat di bot bayangan B), `lead` (parlemen memutus entri: usulan → pagar → order; **default paper**). |
| PA-2 | Parlemen **hanya memberi suara/usulan**. Ia tidak membuat order, tidak menurunkan stop, tidak memperbesar ukuran, tidak melampaui batas keras. |
| PA-3 | Tiga fraksi: Makro (peluang/berita; **tanpa angka harga**), Kuantitatif (angka; tanpa teks mentah berita), Oposisi (semua + hak VETO). Tiap fraksi punya rantai fallback provider. |
| PA-4 | Kuorum dinamis (chat/analisis): fraksi nonaktif hanya bila seluruh rantainya gagal; mandatnya diambil alih anggota aktif; 1 provider hidup → Sidang Majelis Ganda (2 kursi virtual); 0 anggota → `HOLD`. Standby sementara + auto-rejoin. |
| PA-5 | **Entri trading lebih ketat dari chat**: butuh `min_quorum` (3) kursi NYATA; satu fraksi mati = HOLD; Majelis Ganda dan monokultur vendor tidak boleh memutus entri. |
| PA-6 | Babak 1 paralel dan independen dengan `<critical_scratchpad>` lalu JSON; tag tak tertutup / JSON terpotong / enum salah = **error = HOLD/VETO**. BUY trading wajib melalui Babak 2 meski Babak 1 bulat; BUY vs SELL = HOLD; tanpa BUY = Babak 2 dilewati. |
| PA-7 | Babak 2 hanya menerima ringkasan JSON Babak 1 (scratchpad dipangkas Python); semua APPROVE → `min(agreed_position_multiplier)`; satu VETO → HOLD. |
| PA-8 | Usulan entri (mode `lead`): `harga_limit` (band −2%/+0,3%), `ttl_menit` (≤ 60), `target_1`; digabung di `proposal.merge_fields` (limit terendah, ttl & target terkecil); di luar batas = **ditolak**, tidak dipotong. Order = niat ber-TTL yang dieksekusi saat harga ≤ limit; kedaluwarsa/drift = batal. |
| PA-9 | Tinjauan posisi tiap candle (mode `lead`): `KETATKAN_STOP` 1 suara (stop baru harus lebih tinggi), `JUAL_DINI` 2 dari 3 suara. Keduanya hanya mengurangi risiko. |
| PA-10 | Data tak tepercaya (berita, ringkasan model lain) disanitasi; teks mentah forum tidak pernah ke parlemen. Sentimen forum `sentiment.enabled: false` (tahap ditunda). |
| PA-11 | Chat: pertanyaan kripto → sidang parlemen; non-kripto → satu AI aktif yang pintar & hemat (`general_chat_order`); pembatas `chat_sessions_per_hour` (40). |
| PA-12 | Parlemen hanya boleh memimpin live bila bot bayangan B terbukti mengungguli A setelah biaya pada sampel cukup (`report` → `keputusan_live.approved`). |
| PA-13 | Dalam voting trade, fraksi yang menerima bukti kandidat membandingkan ringkasan fitur 20 candle tertutup timeframe utama dengan keselarasan MTF. Histori adalah bukti kondisi masa lalu, bukan prediksi atau pengganti veto/gerbang Python; fraksi Makro tetap tidak menerima telemetri harga/kandidat. |
| PA-14 | Usulan kandidat independen (`ai.propose`) hanya **menunjuk pair** dari ringkasan yang angkanya dihitung Python (tidak boleh pair di luar daftar). Entry/stop/target dihitung Python (stop 2×ATR, target tetap `target_atr`×ATR — bukan dihitung dari RR); usulan wajib lolos likuiditas, premium lokal, rezim BTC, bukti metode 3/5, RR bersih, anomali, parlemen, kedalaman, dan RiskManager. Hanya `role: lead` dan hanya mengisi slot `max_candidates` yang tidak dipakai pemindai: sidang/entri tidak bertambah, kandidat aturan tidak tergeser, Bot A tetap aturan saja. |
| PA-15 | **Forecast wajib sebagai variabel keputusan (tugas `trade`)**: setiap kursi/faksi/model di Babak 1 wajib mengisi arah (NAIK/TURUN/SAMPING), horizon 1–168 jam, target, invalidasi, dan alasan. Vote harus koheren: `BUY` hanya sah dengan forecast `NAIK`, level konsisten dengan harga (NAIK: target > harga > invalidasi; TURUN: target < harga < invalidasi; SAMPING: invalidasi < harga < target), dan target ≥ `target_min_layak = harga × (1 + biaya_putaran × forecast_min_edge_multiple)`; `SELL` wajib `TURUN`; `HOLD` boleh dengan arah apa pun yang konsisten. Forecast hilang/rusak/sebagian/angka non-hingga/boolean/tidak koheren = suara kursi **tidak sah dan dihitung HOLD** (gagal-tertutup). Babak 2 hanya sah `APPROVE` bila forecast Babak 1 kursi mendukung `BUY`. `_build_trade_forecast` menggabungkan forecast kursi valid (arah mayoritas; median horizon/level hanya dari kursi dengan arah itu) menjadi sumber `parlemen` dan mengisi `layak_buy`; `BUY` wajib `layak_buy: true` (semua kursi aktif valid dan mendukung `BUY`), jika tidak sidang/runner `HOLD`. Usulan scanner AI wajib menyertakan forecast tervalidasi untuk setiap pair terpilih; pair tanpa forecast, arah bukan `NAIK`, atau target di bawah biaya putaran dibuang. Urutan fallback `scanner_ai` → `dasar_python` tetap ada untuk audit/evaluasi veto, tetapi keduanya **tidak pernah** `layak_buy` untuk entri `trade`. Forecast **tidak** mengubah stop/target/ukuran/order resmi Python dan hanya dapat memblokir/memperkecil. `parliament.forecast_min_edge_multiple` default 1.0 (1.0–10.0) hanya memperketat. |
| PA-16 | Parlemen dan scanner AI **belajar dari kesalahan**: forecast dan imbalan R aktual disimpan pada `trade_thesis`/`veto_audit` (veto tanpa forecast memakai rencana dasar Python), dinilai pada `trade_review`/`veto_outcome` (arah benar/salah, target/invalidasi, horizon dari waktu keluar, R setelah biaya), lalu dipakai untuk laporan akurasi forecast (total, per arah, per sumber, peringatan sampel < 30) dan `past_mistakes`. Evaluasi memakai harga keluar, bukan high/low intra-trade. Ini tidak mengubah pagar risiko atau kuorum. |
| PA-17 | **Forecast belum terbukti untung atau layak dijadikan sinyal entry yang menambah ukuran.** `forecast_usecase`/`scripts/uji_forecast.py` menjalankan replay deterministik pada CSV (momentum/mean-reversion) dengan biaya penuh, membandingkan akurasi arah dengan base rate, menghitung R bersih dan kelayakan target vs biaya, lalu memberi verdict konservatif (`belum_cukup_sampel`/`tidak_terbukti`/`layak_diuji_lanjut`). Alat ini tidak dipakai `runner`, tidak menyentuh order/pagar, dan forecast tidak boleh menjadi alasan menaikkan ukuran posisi; ia hanya dipakai sebagai gerbang abstain (fail-closed) dan audit. |

## 10. Pagar keras `guard.py` (GD)

GD-1 band harga (−2%/+0,3%) · GD-2 TTL ≤ 60 menit · GD-3 stop wajib & di bawah harga masuk · GD-4 stop baru harus lebih tinggi ·
GD-5 RR bersih ≥ 1,8 (entri) / 3,0 (tambah) · GD-6 ukuran = min(profil, Kelly, sisa anggaran), pengali 0..1 ·
GD-7 total risiko ≤ sisa anggaran · GD-8 panas portofolio · GD-9 kalender peristiwa · GD-10 kuorum & keragaman vendor ·
GD-11 kedalaman order book · GD-12 batas gap · GD-13 pelambat/jeda. **Semua pemeriksaan menolak dengan alasan; tidak ada yang memotong diam-diam.**

## 11. Data dan ketahanan (DT)

| ID | Persyaratan |
| --- | --- |
| DT-1 | Satu pair bermasalah TIDAK BOLEH menghentikan pair lain; kegagalan berulang = karantina 1 jam. |
| DT-2 | Cache negatif: pair tanpa candle dijeda `no_data_cooldown_seconds` (3600); gangguan jaringan `transient_cooldown_seconds` (120); lainnya 600. Tidak ada panggilan jaringan selama jeda. |
| DT-3 | Pelaporan Telegram ringkas: tidak mengirim pesan untuk setiap pair yang dipindai atau tiap putaran; laporkan ringkasan saat tidak ada kandidat serta hasil kandidat yang dikirim ke Parlemen. Masalah berulang diberi `report_cooldown_seconds` (3600). |
| DT-4 | Penghitung error berturut-turut dihitung benar (reset hanya saat `step()` sukses); pesan error memuat alasan yang diredaksi. |
| DT-5 | Candle 1 jam diturunkan ke timeframe utama dan 1 hari. Mode paper dapat mengambil halaman candle yang lebih lama bila halaman awal kurang, maksimum 4 halaman per pair; tiap timeout koneksi pada pembacaan publik dapat dicoba ulang sekali. Mode lain tetap satu halaman tanpa retry. |
| DT-6 | Hanya mode paper yang mengulang satu kali pembacaan publik saat timeout koneksi. Error rate-limit tidak diulang; setelah kegagalan, cache jeda per pair tetap berlaku. |

## 12. Keamanan (SC)

SC-1 kunci hanya di `.env` (di `.gitignore`), tidak pernah di log/Telegram/error/zip · SC-2 `security.redact` untuk semua teks keluar,
`redact_keys` sebagai lapis terakhir di `Notifier` · SC-3 hanya HTTPS untuk kunci API · SC-4 kunci Indodax: View + Trade saja,
tanpa izin tarik · SC-5 Telegram hanya menerima pesan dari `TELEGRAM_CHAT_ID`/`TELEGRAM_USER_ID`; pesan lama (> 300 dtk) diabaikan ·
SC-6 pembatas biaya: `chat_sessions_per_hour`, `shadow_daily_sessions` · SC-7 prompt injection: data tak tepercaya disanitasi,
scratchpad dipangkas sebelum diteruskan · SC-8 aktivasi live dua langkah dan tidak lewat flag tunggal.

## 13. Operasi (OP)

| ID | Persyaratan |
| --- | --- |
| OP-1 | Berkas detak `data/heartbeat.json` diperbarui tiap putaran; `watchdog` (proses terpisah) memberi peringatan Telegram saat basi (> 300 dtk), HALT, atau pulih — hanya saat status berubah. |
| OP-2 | `scripts/jalankan_bot.ps1` menyalakan ulang bot; **tidak melindungi posisi saat bot mati**. |
| OP-3 | Deadman Switch (`deadman.py`) opsional, **nonaktif dan tidak terpasang ke runner**: hanya membatalkan order terbuka (bukan stop), memakai API lama + kunci V1, parameter belum terverifikasi. Bot tidak meninggalkan order terbuka, jadi manfaatnya kecil. |
| OP-4 | Perintah Telegram: `/status`, `/start`, `/stop`, `/flat`, `/reset-halt`, `/live`, `/confirm-live`, `/cancel-live`, `/help`; reset HALT wajib dua langkah (`/reset-halt` lalu tepat `/reset-halt YES` dalam 60 detik) dan entri tetap OFF sampai `/start`; kill switch berkas `data/KILL`. |
| OP-5 | Panel/sidang berjalan di thread terpisah pada mode nyata; stop dan batas rugi tidak menunggu. |
| OP-6 | `check-indodax` menguji baca saldo tanpa membuat order: V1 melalui `fetch_balance` CCXT dan V2 melalui TAPI v2. Diagnosa V1 tidak membuktikan izin Spot Trading. Data ticker/candle publik tidak membutuhkan autentikasi pada adaptor pasar. |
| OP-7 | Telegram merangkum pemindaian saat tidak ada kandidat, membedakan rekomendasi BUY/HOLD Parlemen dari order yang benar-benar dibuat, serta menyebut tidak ada order bila kandidat ditahan. |
| OP-8 | Kegagalan polling Telegram memakai jeda ulang eksponensial hingga 60 detik; error polling berulang dicatat maksimal sekali per 60 detik. |
| OP-9 | Candle publik di-cache sampai candle 1 jam berikutnya selama data segar (minimum `candle_cache_seconds`) dan request publik memakai jeda `request_interval_ms` (350 ms ≈ 171/menit, di bawah batas resmi 180/menit V1); ini mengurangi burst, bukan jaminan bebas rate limit. Kegagalan snapshot berulang tetap HALT. |
| OP-9a | Soft halt + auto-recovery: gagal snapshot berulang → soft halt (entri OFF) + coba ulang otomatis; baru HALT permanen bila retries habis. Pulih otomatis saat data berhasil kembali. |
| OP-9b | Exponential backoff per pair pada transient error; deteksi celah (gap/volume/volatil) sebagai penanda opportunity tanpa mengubah pagu risiko. |
| OP-9c | Riwayat candle dipaginasi di **semua mode** (`select`/`paper`/`live`). Satu respons `history_v2` dipotong server di ~649 candle 1 jam; tanpa paginasi hanya ada ~162 candle 4 jam (< `min_candles`) sehingga tidak ada pair yang bisa dipindai. Pacing request diatur `IndodaxMarket._pace`, bukan rate limiter ccxt (ccxt membebankan endpoint ini 5 unit). |
| OP-9d | Satu `Pacer` dipakai bersama bursa trading dan chat agar laju gabungan tidak melewati 180 permintaan/menit. Saat `RateLimitExceeded`, jeda sementara dikalikan 2 (maks 8x) lalu dipulihkan setelah 20 request sukses; tidak ada keputusan trading yang diubah. |
| OP-9e | Setelah riwayat penuh ter-cache, pembaruan jam berikutnya memakai fetch inkremental (`since` = candle terakhir − 1 jam) = 1 request/pair, bukan 3 halaman; bila cache lebih lama dari kapasitas satu respons, bot mengambil ulang penuh agar data tidak berlubang. |
| OP-10 | Konfigurasi divalidasi sebelum bot dibangun (`validate-config`/`build_bot`): invariant risiko, biaya, strategi, parlemen, dan URL HTTPS. Overlay `config/env/{dev,test,production}.yaml` hanya menimpa nilai secara eksplisit lewat `--env`/`BOT_ENV`, tidak memuat rahasia, dan default tetap paper. Mode live tetap butuh `--i-understand`. |
| OP-11 | Skema SQLite berversi dengan `PRAGMA user_version`; migrasi idempoten, hanya menambah tabel/indeks, dan menolak database dari versi aplikasi yang lebih baru. |
| OP-12 | Backup memakai API backup SQLite dan diverifikasi; restore hanya menyalin backup tervalidasi ke target baru/lama dengan `--confirm`, setelah bot dihentikan dan saldo/order ditinjau. Retensi `prune-logs` hanya menghapus audit `decisions`, tidak menghapus trade. |
| OP-13 | `health` adalah pemeriksaan baca-saja: status `ok/degraded/unhealthy` dari integritas DB, HALT/soft halt, heartbeat, dan validasi config. Container/service boleh memakai `health --require-heartbeat` untuk health check. |
| OP-14 | Log terstruktur memakai JSON + correlation ID dan metrik health/risiko/AI/data; field sensitif diredaksi. Ini tidak mengubah keputusan trading dan bukan backend monitoring terpusat. |
| OP-15 | Deployability menyediakan Dockerfile non-root, `.dockerignore`, health check container, serta skrip pemasangan/penghapusan service Windows. Tidak ada jalur live otomatis; penggantian versi harus punya backup dan prosedur rollback di `docs/OPERATIONS.md`. |

## 14. Evaluasi dan rollout (EV)

| ID | Persyaratan |
| --- | --- |
| EV-1 | Bot bayangan A (aturan tetap) vs B (parlemen) pada data yang sama, buku virtual dengan aturan posisi dan biaya yang sama. |
| EV-2 | `calibrate`: statistik per strategi dari simulasi v2 walk-forward (biaya penuh, sinyal candle tertutup diisi pada open candle berikutnya, stop gap di harga buka); MTF memakai candle harian selesai dari timeframe utama, RS rank memerlukan ≥ 4 pair. **Tanpa AI/berita dan 1h live**; bukan bukti performa bot penuh. |
| EV-3 | Veto parlemen dievaluasi (apakah menyelamatkan atau membuang untung) setelah `audit_horizon_hours` (48). |
| EV-4 | Gerbang live (berurutan): paper lama + sampel ≥ 30 trade + ekspektasi bersih > 0 + drawdown terkendali → `check-indodax` lolos → live dengan profil konservatif dan modal kecil. Parlemen memimpin hanya bila PA-12 terpenuhi. |
| EV-5 | `ruin`: peluang menyentuh batas keras per profil; sampel kecil ditandai tidak andal. |
| EV-6 | `calibrate` melaporkan statistik trade menurut kuartil rank ATR 100 candle pada candle sinyal, beserta momentum 20 candle rata-rata. Ini diagnostik deskriptif saja; tidak mengubah strategi, konsensus, atau ukuran posisi. |
| EV-7 | `forecast_report` (ikut di `report`, `status`, dan heartbeat harian) melaporkan akurasi arah forecast, jumlah benar/salah, rata-rata R keseluruhan dan saat benar/salah, target/invalidasi tercapai, hasil dalam horizon, rincian per arah dan per sumber (`parlemen`/`scanner_ai`/`dasar_python`), serta peringatan bila sampel < `min_sample_trades` (30), dari trade nyata dan veto hipotetis. Evaluasi memakai harga keluar dan elapsed, bukan high/low intra-trade. Angka ini evaluatif; belum membuktikan kemampuan prediksi AI. |
| EV-8 | `uji_forecast` menilai kegunaan struktur forecast pada CSV historis: edge arah vs base rate, R bersih setelah biaya, target/invalidasi/horizon, dan verdict. Hasil 2026-12-22 pada 12 pair IDR: momentum edge −3,5 pp, mean-reversion +3,5 pp, tetapi 0/48 titik operasi R bersih positif; forecast belum terbukti sebagai sinyal entry. |

## 15. Kriteria penerimaan (AC) dan uji yang membuktikannya

| ID | Kriteria | Uji |
| --- | --- | --- |
| AC-1 | Usulan di luar band/TTL/stop ditolak, bukan dipotong | `test_guard_proposal.py` |
| AC-2 | Usulan yang menurunkan stop ditolak; KETATKAN 1 suara, JUAL_DINI 2 suara | `test_guard_proposal.py`, `test_engine_v2.py` |
| AC-3 | Satu error/veto/kuorum < 3 = HOLD untuk entri | `test_parliament.py` |
| AC-4 | Semua vendor sama = tanpa entri di live | `test_parliament.py` |
| AC-5 | JSON terpotong / scratchpad tak tertutup = error | `test_parliament.py`, `test_guard_proposal.py` |
| AC-6 | Total risiko posisi terbuka ≤ sisa anggaran (acak 300 seed) | `test_guard_proposal.py` |
| AC-7 | Stop tetap jalan saat panel menggantung / timeout | `test_guard_proposal.py`, `test_engine_v2.py` |
| AC-8 | Rugi ≤ batas keras pada gap sampai −20%; pelanggaran >−20% dicatat | `test_ops_tools.py` |
| AC-9 | Harga dicek ulang setelah debat; selisih besar membatalkan entri | `test_guard_proposal.py`, `test_engine_v2.py` |
| AC-10 | Satu pair bermasalah/kosong tidak menghentikan pair lain dan tidak membanjiri Telegram | `test_data_resilience.py` |
| AC-11 | Pagar RR mengikat strategi ber-target; kedalaman & anomali memblokir | `test_features_strategies.py`, `test_engine_v2.py` |
| AC-12 | Parsial, trailing hanya naik, time stop, jurnal per strategi, pembusukan | `test_engine_v2.py` |
| AC-13 | Tidak ada kunci di log/pesan/error; tidak ada kode withdraw | `test_parliament.py`, `test_indodax_v2.py`, `test_ops_tools.py`, `test_enterprise_ops.py` |
| AC-14 | Migrasi SQLite idempoten, data lama dipertahankan; restore tervalidasi; retensi tidak menghapus trade | `test_enterprise_ops.py` |
| AC-15 | Config tidak valid ditolak; overlay lingkungan tidak mengaktifkan live; health membedakan ok/degraded/unhealthy | `test_enterprise_ops.py` |
| AC-16 | Adaptor data hanya memanggil endpoint baca; permintaan AI tidak memuat field order/withdraw | `test_contracts.py` |
| AC-17 | Forecast wajib di Babak 1 tugas `trade`; hilang/rusak/tidak koheren dengan harga, biaya, atau vote = kursi HOLD; `APPROVE` tanpa forecast pendukung `BUY` = HOLD; usulan scanner wajib forecast tervalidasi; `BUY` tanpa `layak_buy` ditolak di parlemen dan runner; stop/target/ukuran/order resmi tetap Python; evaluasi R, horizon, laporan per sumber, dan lessons tersimpan | `test_forecast_learning.py`, `test_parliament.py`, `test_ai_proposals.py`, `test_engine_v2.py` |
| AC-18 | Alat use case forecast menghitung edge/R/verdict dan menolak menyimpulkan bila sampel < 30; tidak dipakai runner/order | `test_forecast_usecase.py` |
| AC-14 | Bot bayangan A/B, laporan, ruin, stres, kelayakan modal menghasilkan keluaran | `test_ops_tools.py`, `test_engine_v2.py` |
| AC-15 | `python -m pytest` hijau | seluruh `tests/` |

## 16. Status verifikasi dan batasan yang jujur

| Hal | Status |
| --- | --- |
| Kunci TAPI v2: tanda tangan HMAC-SHA256, header `X-APIKEY`, nonce/timestamp+recvWindow | Resmi (`docs/indodax_v2_spec.md`) |
| Diagnosa akun dengan konfigurasi V2 | Berhasil baca-saja pada 2026-12-07: autentikasi, izin View, dan status `canTrade` terbaca; tidak ada order yang dikirim |
| Deadman Switch: `POST /tapi/countdownCancelAll`, HMAC-SHA512, header `Key`, batas 10 req/10 dtk | Resmi (endpoint & autentikasi); nama parameter **belum diuji ke server** |
| Fee 0,30%/sisi, CFX 0,02%, slippage 0,1%, min order Rp50.000, `gap_tolerance_pct`, `min_quote_volume_idr`, `depth_multiple`, `corr_threshold`, `time_stop_bars`, `event_blackout_hours` | **Placeholder**: cocokkan dengan akun Indodax dan kalibrasi data. Pajak jual 0,21% sesuai sumber yang dibaca. |
| Order live, data Indodax asli, `check-ai` ke provider (kunci/jaringan pengguna) | **Belum pernah diuji** dari lingkungan pengembangan |
| Strategi menghasilkan ekspektasi positif | **Belum terbukti**. Pada data acak, simulasi menghasilkan ekspektasi negatif setelah biaya (tidak mengarang edge). |
| Parlemen menambah nilai dibanding aturan tetap | **Belum terbukti**; dibuktikan hanya oleh bot bayangan A/B ke depan |
| Akurasi/kegunaan forecast | **Belum terbukti dan tidak didukung data sebagai sinyal entry**: replay 12 pair (2026-12-22) menunjukkan edge arah kecil (momentum −3,5 pp; mean-reversion +3,5 pp) dan R bersih negatif; 0/48 titik operasi positif. Forecast dipakai sebagai gerbang abstain fail-closed dan audit, bukan alasan menambah ukuran. Evaluasi produksi memakai harga keluar (bukan high/low). Diuji dengan klien tiruan; belum ada sampel paper/provider nyata. |
| Pengambilan candle berhalaman `since`/`until` | **Pihak ketiga**: memakai perilaku adapter CCXT yang terpasang; uji memakai bursa tiruan. Respons dan cakupan historis Indodax asli belum diverifikasi. |
| Diagnosa saldo privat V1 | **Pihak ketiga**: memakai CCXT `fetch_balance`; cakupan izin dan respons akun Indodax asli belum diverifikasi. Diagnosa tidak membuat order. |
| Ticker/candle di mode paper | Adaptor pasar memakai permintaan publik tanpa kunci privat; kesehatan koneksi dan ketersediaan data Indodax asli perlu diuji terpisah dari autentikasi akun. |
| Sentimen forum | Ditunda, nonaktif |
| Stop bursa (exchange-side) | Tidak ada/tidak terverifikasi di Indodax spot; stop tetap perangkat lunak |

## 17. Keputusan terbuka (milik pemilik, bukan agen)

O-1 profil untuk live pertama · O-2 batas Rp50.000 diukur dari modal awal atau puncak modal (default: modal awal) ·
O-3 sentimen forum dipakai sejak awal atau ditunda (default: ditunda) · O-4 model parlemen gratis saja atau satu jalur
berbayar murah per fraksi · O-5 nilai `gap_tolerance_pct` (kompromi ukuran vs perlindungan gap) ·
O-6 kapan beralih ke live dan ke kunci API V2 (API lama dijadwalkan dihentikan; tanggal tidak diketahui).

## 18. Glosarium

**RR bersih**: rasio untung-rugi setelah biaya putaran. **R**: kelipatan risiko awal. **Kuorum nyata**: jumlah fraksi berbeda yang hidup
(bukan kursi virtual). **Monokultur vendor**: semua anggota memakai vendor model yang sama. **Bayangan**: buku virtual tanpa order sungguhan.
**Cache negatif**: ingatan bahwa sebuah pair gagal/kosong sehingga tidak dicoba ulang sampai jeda habis.
