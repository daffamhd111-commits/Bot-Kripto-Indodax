# ARCHITECTURE.md — Susunan kode botkripto

Menjelaskan **bagaimana** kode tersusun untuk memenuhi `SPEC.md`. Aturan kerja agen ada di `AGENTS.md`. Dokumen ini harus
diperbarui bersama kode (lihat DoD di `AGENTS.md` bagian 7); bagian 12 menyatakan dengan jujur apa yang terpasang dan apa yang tidak.

## 1. Gambaran

Satu proses Python (`python -m botkripto run`) menjalankan loop 60 detik. Prinsipnya: **satu jalur untuk membeli, satu jalur
terpisah untuk melindungi.** Jalur beli (pemindai → strategi → pagar → ukuran → order) boleh lambat dan boleh gagal tertutup;
jalur pelindung (stop, batas rugi, kill switch) berjalan tiap putaran dan **tidak menunggu AI atau jaringan lambat**.
Python menghitung semua angka; AI hanya menilai/mengusulkan dalam batas; `guard.py` + `risk.py` adalah penjaga akhir.

```mermaid
flowchart TD
  T[Ticker + candle Indodax<br/>data.py] --> U[Universe & filter likuiditas<br/>runner._market_snapshot]
  U --> F[features.frame<br/>fitur vektor]
  F --> S[scanner.scan]
  S -->|anomali pompa / likuiditas / rezim| X1[ditolak + alasan dicatat]
  S --> ST[strategies/core<br/>5 strategi per rezim]
  ST --> RR[guard.reward_risk<br/>RR bersih >= 1,8]
  RR --> EX[gerbang ekspektasi<br/>stats: jurnal / calibrate]
  EX --> C[kandidat berangka]
  C --> A[(Bot A bayangan<br/>aturan tetap)]
  C -->|role=off/shadow| R1[eksekusi aturan tetap<br/>runner.maybe_enter]
  C -->|role=shadow/lead| P[Parlemen AI<br/>parliament_engine]
  P -->|shadow| B[(Bot B bayangan)]
  P -->|lead| I[niat order ber-TTL<br/>guard: band/TTL]
  I --> R1
  R1 --> G[risk.size_entry<br/>profil, Kelly, gap, anggaran]
  G --> BR[broker.buy PaperBroker / Indodax]
  BR --> PM[position_manager.decide<br/>stop, parsial, trailing, time stop]
  PM --> J[journal + bayangan]
  K[kill switch / stop / batas rugi] -.tiap putaran, tanpa AI.-> BR
```

## 2. Lapisan dan peta modul (`src/botkripto/`)

| Lapisan | Modul | Tanggung jawab |
| --- | --- | --- |
| Entry point | `__main__.py`, `cli.py`, `cli_tools.py` | Perintah CLI (`run`, `chat`, `backtest`, `calibrate`, `scan-report`, `report`, `ruin`, `stress`, `check-*`, `watchdog`, `reset-halt`, …). `check-indodax` menguji pembacaan saldo tanpa order (V1 melalui CCXT, V2 melalui TAPI v2). Tipis. |
| Orkestrasi | `runner.py` | `Bot.step()` (satu putaran), `maybe_enter`, `exit_position`, `halt`, mesin v2 (`_step_v2`), niat order, bayangan, jurnal, heartbeat. Satu-satunya pemilik keputusan eksekusi. |
| Konfigurasi | `config.py`, `config_validation.py`, `config/bot.yaml`, `config/env/*.yaml` | Muat YAML + `.env` (tanpa menimpa env yang ada), overlay lingkungan eksplisit (`--env`/`BOT_ENV`), validasi invariant risiko/biaya/parlemen, `cost_fractions`, `apply_profile`. Mode live tetap butuh flag CLI. |
| Data | `data.py`, `context.py` | `IndodaxMarket` (ticker, candle 1 jam → 4 jam/1 hari, order book, cache negatif; cache candle berlaku sampai candle 1 jam berikutnya bila data segar, minimum `candle_cache_seconds`; pacing request publik sendiri `request_interval_ms` karena rate limiter ccxt membebankan `history_v2` 5 unit; `Pacer` bersama trading+chat = satu anggaran 180 permintaan/menit; jeda diperpanjang sementara saat `429`; fetch inkremental 1 request/pair/jam dengan fallback paginasi penuh; retry timeout hanya di paper; paginasi candle di semua mode), konteks eksternal (RSS, Fear & Greed, BTC/USD). |
| Fitur & sinyal | `features.py`, `strategies/core.py`, `signals.py` | Fitur deterministik; 5 strategi ber-target; `signals.py` = strategi lama (hanya `entry_engine: legacy`). |
| Seleksi | `scanner.py` | Filter berurutan (likuiditas → anomali → rezim → strategi → RR → ekspektasi) dan peringkat; mencatat alasan penolakan. |
| Pagar & risiko | `guard.py`, `risk.py`, `position_manager.py` | Pemeriksaan murni yang menolak dengan alasan; `RiskManager.size_entry` membagi anggaran gap ke slot posisi tersisa; keputusan posisi (`decide`). |
| Eksekusi | `broker.py`, `indodax_v2.py` | `PaperBroker`, `IndodaxBroker` (ccxt, API lama), `IndodaxV2Broker` (TAPI v2, pilih lewat `indodax.api_version`). |
| Parlemen AI | `parliament_engine.py`, `proposal.py`, `ai.py`, `ai_resilient_client.py`, `parliament_audit.py` | Sidang 2 babak, kuorum dinamis, usulan & tinjauan posisi; klien AI berantai tahan 404/proxy; audit veto. |
| Evaluasi | `strategies/stats.py`, `journal.py`, `shadow.py`, `ruin.py`, `stress.py`, `feasibility.py`, `live_gate.py`, `report.py` | Simulasi/walk-forward, diagnostik trade per kuartil rank ATR untuk riset momentum, jurnal tersimpan, bayangan A/B, risiko bangkrut, uji stres, kelayakan modal, gerbang live (penasihat), laporan. |
| Operasi | `notify.py`, `chat.py`, `watchdog.py`, `deadman.py`, `scripts/*.ps1` | Telegram (long-poll, format HTML, redaksi, backoff polling sampai 60 detik); runner mengirim ringkasan scan dan hasil kandidat Parlemen dengan membedakan rekomendasi dari order. Chat, pengawas detak, Deadman (tidak terpasang), skrip PowerShell. |
| Keandalan operasi | `operations.py`, `health.py`, `observability.py`, `scripts/backup_bot.ps1`, `docs/OPERATIONS.md` | Integritas, backup konsisten, restore tervalidasi ke target baru, retensi audit `decisions`; health check baca-saja; log JSON + correlation ID + metrik health/risiko/AI/data dengan redaksi. Restore ke database live tetap prosedur manual. |
| Deployabilitas | `Dockerfile`, `.dockerignore`, `scripts/install_windows_service.ps1`, `scripts/uninstall_windows_service.ps1` | Image non-root dengan health check, service Windows manual-start; default paper/select, live tidak diaktifkan otomatis. |
| CI | `.github/workflows/quality.yml`, `pyproject.toml` | pytest (3.10/3.12), kompilasi, Pyrefly seluruh `src`, `pip-audit`, pemindaian secret Gitleaks. |
| Keamanan | `security.py` | `redact`/`redact_keys`, `sanitize_*`, `is_safe_base_url`. Dipakai semua lapisan. |
| Penyimpanan | `store.py` | SQLite: posisi, trade, log keputusan, kv, status HALT; skema berversi (`PRAGMA user_version`) dengan migrasi idempoten. |
| Tidak terpasang | `sentiment.py` (nonaktif), `deadman.py` | Lihat bagian 12. |

### Batas antarlapisan dan typing

Paket kontrak yang stabil memisahkan orkestrator dari implementasi: `adapters.MarketPort` untuk data pasar,
`risk_engine.RiskPort` untuk pagar dan sizing, `execution.ExecutionPort` untuk broker, serta
`ai_panel.AnalystPort` untuk panel. `runner.Bot` menerima kontrak tersebut sebagai type hint; implementasi
yang ada (`IndodaxMarket`, `RiskManager`, broker paper/Indodax, dan `Analyst`) tetap dipakai tanpa perubahan
logika. Kontrak ini tidak memberikan panel AI akses ke broker, kunci, atau `Store`.

`pyproject.toml` sudah memiliki konfigurasi Pyrefly dan seluruh batas baru memakai type hint Python 3.10+.
Analisis statis adalah pemeriksaan tambahan; pytest tetap menjadi gerbang wajib perilaku. Jangan menambah
dependensi pemeriksa tipe tanpa persetujuan pemilik.

Arah dependensi: `cli → runner → {scanner, guard, risk, position_manager, parliament via ai, broker, data, store}`;
`scanner → {features, strategies, guard}`; `strategies → features`; `position_manager → guard`; `parliament_engine → security`
(tidak mengimpor `ai.py`; `proposal.py` mengimpor `parliament_engine`, bukan sebaliknya — impor dalam fungsi bila perlu). Hindari siklus.

## 3. Siklus `Bot.step()` (tiap `loop_seconds` = 60)

1. Tulis `heartbeat_path`; proses pesan Telegram (perintah dijalankan di thread utama; teks biasa → antrean chat).
2. **Kill switch**: bila berkas `kill_path` ada → `halt()` (tutup semua posisi, berhenti). Lalu bila `halted` → kembali.
3. Ambil hasil panel/sidang yang sudah selesai (`_collect_panel`); perbarui `past_mistakes` + evaluasi veto lama (`_refresh_audit`).
4. Snapshot harga + universe (filter volume/spread, lewati pair dalam jeda). Kegagalan snapshot berturut-turut → HALT
   dengan detail error terakhir (diredaksi) yang juga disimpan di `kv.last_market_error`.
5. **Stop loss perangkat lunak** semua posisi (harga ticker). 6. **Batas rugi** (harian/total) → tutup + HALT. 7. Rekonsiliasi saldo (live).
8. Cabang mesin: `entry_engine: v2` → `_step_v2`; `legacy` → blok lama (`signals.evaluate` + panel veto).

`_step_v2`: muat frame tertutup 1 jam, timeframe utama, dan 1 hari (terisolasi per pair; manajemen posisi tetap memakai frame utama) → `_manage_positions_v2` (`pm.decide` tiap posisi, tiap putaran) → `_shadow_manage` →
`_process_intents` → deteksi candle baru → `_entries_allowed` (kalender + pelambat) → `scanner.scan` (filter konsensus bukti Python 3/5) →
bila slot `max_candidates` belum penuh dan `role: lead`, `independent_propose` (AI hanya menunjuk pair dari angka Python) → rencana ATR + pagar Python →
gabungkan kandidat aturan lebih dulu, usulan AI hanya mengisi slot sisa → kedalaman order book + filter anomali → Bot A bayangan membuka (hanya kandidat aturan) → eksekusi menurut `role` (lihat 5).
`run_forever` tidur per detik (`_sleep_responsive`) sambil memproses Telegram dan hasil panel; `step()` dibungkus penghitung
error berturut-turut (HALT bila ≥ `max_consecutive_errors`).

## 4. Penyimpanan (`store.py`, SQLite)

| Objek | Isi |
| --- | --- |
| Tabel `positions` | Posisi terbuka (pair, qty, harga masuk, stop, biaya modal, ts). Penulisan ulang = `INSERT OR REPLACE`. |
| Tabel `trades` | Setiap beli/jual (ts, hari, pair, sisi, harga, qty, fee, pnl, alasan). |
| Tabel `decisions` | Log audit per `kind`: `signal`, `risk`, `candidates` (panel), `ai`, `forecast_gate`, `veto_audit`, `veto_outcome`, `trade_thesis`, `trade_review`, `journal`. Dibaca lewat `Store.decisions(kind)`. |
| Tabel `kv` | `last_candle:{pair}`, `posmeta:{pair}` (strategi, target_1, tp_done, biaya awal, realized_pnl, fees, risk_idr, forecast), `shadow_ab` (buku & kurva A/B), `bt_stats` (hasil `calibrate`), `scan_summary`, `data_scan_summary` (pair diminta, jumlah candle per timeframe, alasan skip/gagal), `last_market_error` (jenis, detail terredaksi, ts), `panel_sessions:{day}`, `entries_disabled`, `halted` (alasan HALT) dan `paused_day` (jeda harian) lewat `Store.halted()/halt()/reset_halt()/pause_day()`. |
| Berkas | `data/heartbeat.json` (detak), `data/KILL` (kill switch, dibuat manusia), `logs/` (skrip PowerShell). Semua di `.gitignore`. |

Aturan: koneksi SQLite hanya di **thread utama**. Skema tidak diubah tanpa migrasi; informasi tambahan memakai `kv`/`decisions` agar DB lama tetap terbaca.

## 5. Parlemen AI

- **Peran** (`parliament.role`): `off` tanpa panggilan AI; `shadow` aturan tetap mengeksekusi dan parlemen dicatat ke Bot B; `lead` (default paper) parlemen memutus entri. Live v2 memblokir entri sampai role `lead` dan bukti A/B lolos gate.
- **Bukti metode**: kandidat harus didukung ≥3/5 kelompok bukti Python; data hilang netral, rezim turun veto. Nilai ini heuristik dan saling berkorelasi, bukan lima estimasi independen atau bukti akurasi.
- **Usulan kandidat independen** (`ai.propose`, dual-signal): AI hanya **menunjuk pair** dari ringkasan pasar yang dihitung Python (harga, perubahan, gap, RSI, rezim, momentum, ATR%, volume). Rencana entry/stop/target dihitung Python (stop 2×ATR dibatasi 1–6%, target tetap `target_atr`×ATR, bukan dari RR). Usulan wajib lolos likuiditas, premium lokal, rezim BTC, bukti metode 3/5, RR bersih ≥1,8, anomali pompa, parlemen (kuorum), kedalaman order book, dan RiskManager. Hanya aktif saat `role: lead` dan hanya mengisi slot `max_candidates` yang tidak dipakai pemindai; jumlah sidang/entri tidak bertambah, kandidat aturan tidak tergeser, dan Bot A (aturan tetap) tidak menerima usulan AI.
- **Bukti histori untuk voting trade**: kandidat mengirim hingga 20 candle tertutup timeframe utama sebagai deret fitur Python (rezim, gap rata-rata, momentum, ROC, RSI, rasio volume, ATR%), ditambah detail keselarasan 1 jam/timeframe utama/1 hari. Harga mentah candle tidak dikirim dalam deret ini; histori memberi konteks perubahan, bukan prediksi. Fraksi Makro tetap tidak menerima kandidat/telemetri harga, dan veto/gerbang Python tetap berwenang.
- **Sidang** (`CryptoParliament.convene`): rencana kursi dari `ProviderHealth` → Babak 1 paralel dan independen → konflik/round 2; setiap BUY trading wajib mendapat persetujuan bulat di Babak 2 (ringkasan JSON, scratchpad dipangkas) → kebijakan pasca-sidang (kuorum nyata 3, monokultur dan Majelis Ganda tidak boleh entry).
- **Mandat**: fraksi nonaktif → mandat dialihkan ke ahli waris yang aktif; 1 provider hidup → dua kursi virtual; kegagalan di tengah babak → rencana ulang, provider yang gagal tidak dicoba ulang dalam sidang yang sama.
- **Tampilan per fraksi** (`VIEW_EXCLUDE`): Makro tanpa angka harga/telemetri; Kuantitatif tanpa teks berita; Oposisi semuanya.
- **Mode lead**: `Analyst._parliament_verdict` → `Verdict(opinions={"parliament":…, "proposal":{harga_limit, ttl_menit, target_1}})`; `proposal.merge_fields` (limit terendah, ttl/target terkecil) → `runner._make_intent` (guard band + TTL) → `_process_intents` mengeksekusi saat harga ≤ limit lewat `maybe_enter`. Tinjauan posisi: `Analyst.review_positions` → `CryptoParliament.review_positions` → `proposal.tally_review` → `_apply_review`.
- **Rencana awal (forecast) wajib sebagai keterampilan Parlemen**: pada tugas `trade`, Babak 1 setiap kursi/model wajib mengisi arah, horizon jam, target, invalidasi, dan alasan (`parliament_engine._parse_forecast(..., require=True)`; sistem menyisipkan `FORECAST_SKILL`, data pengguna memuat `syarat_forecast` berisi `biaya_putaran_pct`/`target_min_layak`). Forecast hilang/rusak/sebagian atau vote yang tidak koheren (`BUY` wajib `NAIK` dengan target >= `target_min_layak = harga x (1 + roundtrip x forecast_min_edge_multiple)` dan invalidasi < harga; `SELL` wajib `TURUN`; `HOLD` arah apa pun yang konsisten dengan harga) membuat kursi `invalid` dan dihitung `HOLD` (gagal-tertutup). Babak 2 mengirim `forecast`, `forecast_layak_buy`, dan `alasan_forecast_tidak_layak` ke peer; `APPROVE` tanpa forecast Babak 1 yang mendukung `BUY` membuat sidang `HOLD`. `_build_trade_forecast` menggabungkan forecast kursi valid (arah mayoritas, median horizon/level hanya dari yang sepakat) dan mengisi `layak_buy`/`alasan_layak`; `_apply_policy` MEMBLOKIR `BUY` bila `layak_buy` bukan `True` (hanya memperketat; tidak pernah menambah/memperbesar). Di runner, `_parliament_forecast_gate` menolak `BUY` dari opini parlemen tanpa `layak_buy: true` (log `forecast_gate`); jalur tanpa opini parlemen (aturan tetap/AI nonaktif) tidak diubah. Usulan scanner AI (`ai.PROPOSAL_SYSTEM`/`parse_proposals`/`independent_propose`) wajib punya forecast per pair terpilih; pair tanpa forecast/target belum menutup biaya/arah bukan `NAIK` dibuang, dan `_ai_proposal_candidate` menolak usulan tanpa `ai_forecast` layak `BUY`. Level resmi stop/target/size tetap dari Python; forecast gabungan tetap disimpan di `trade_thesis`, `posmeta`, prompt tinjauan posisi (`rencana_forecast`, `umur_jam`), dan dipakai sebagai pembanding veto. Opsi `parliament.forecast_min_edge_multiple` (default 1.0, 1.0-10.0) hanya memperketat target minimum.
- **Pembelajaran berbasis imbalan**: `parliament_audit.evaluate_forecast` menilai arah/level forecast terhadap harga keluar dan `r_multiple` (dari `risk_idr` atau jarak stop) saat `_write_trade_review` (harga masuk aktual + lama posisi) dan `evaluate_pending` (waktu keluar simulasi); horizon dinilai dari elapsed vs `horizon_jam`. `forecast_report` merangkum akurasi, rata-rata R, target/invalidasi, horizon, rincian per arah dan per sumber (`parlemen`/`scanner_ai`/`dasar_python`), plus penanda sampel `< 30` (ikut `report`, `status`, heartbeat harian); forecast meleset masuk `build_lessons` (`past_mistakes`). Evaluasi memakai harga keluar (bukan high/low intra-trade) dan bersifat evaluatif, bukan pengubah keputusan atau pagar.
- **Penilaian kegunaan forecast**: `forecast_usecase.py` + `scripts/uji_forecast.py` menjalankan replay deterministik (momentum/mean-reversion) pada CSV, membandingkan akurasi arah dengan base rate, menghitung R bersih setelah biaya, dan menilai apakah target cukup jauh di atas biaya. Verdict-nya konservatif: `belum_cukup_sampel`, `tidak_terbukti`, atau `layak_diuji_lanjut` (tidak pernah "terbukti untung"). Alat ini tidak dipakai `runner` dan tidak mengubah order/pagar. Hasil 2026-12-22 pada 12 pair: momentum edge −3,5 pp, mean-reversion +3,5 pp, tetapi 0/48 titik operasi menghasilkan R bersih positif.
- **Chat**: `TelegramChat` memilih `parliament_chat` (kripto) atau `general_chat` (non-kripto); pembatas sesi per jam.
- **Klien AI**: `ai.py` adaptor Claude/Gemini/Kimi/DeepSeek-chain/Nemotron (NVIDIA NIM) dengan `complete()` seragam; `ai_resilient_client.py` menangani proxy (diberikan langsung ke transport httpx), cooldown per jalur, dan penemuan model otomatis saat 404.

## 6. Model thread dan konkurensi

| Thread | Tugas | Batasan |
| --- | --- | --- |
| Utama | `Bot.step`, perintah Telegram, SQLite, broker, stop loss | Satu-satunya yang menyentuh `Store` dan broker. |
| `panel` (1 worker) | `analyst.select_candidates` / `review_positions` (mode nyata) | Tidak menyentuh `Store`; hasil diambil thread utama (`_collect_panel`). Timeout 3× `stage_timeout_seconds`. |
| `chat-worker` | `TelegramChat.handle` | Instance pasar sendiri (ccxt tidak thread-safe); tanpa `Store`. |
| `telegram-poll`, `telegram-typing` | Long-poll & indikator mengetik | Daemon. |
| `sidang`/`ai` (pool singkat) | Provider dipanggil paralel per babak | Semafor per provider (`provider_concurrency`, Kimi = 1). |

## 7. Penanganan kegagalan (gagal tertutup)

| Kegagalan | Perilaku |
| --- | --- |
| Pair tanpa candle / jaringan / `NoCandlesError` | Dilewati dengan alasan tersimpan di `data_scan_summary`, cache negatif; Telegram hanya ringkasan (DT-1..DT-3). |
| Exception di satu pair | Terisolasi; 3× berturut-turut → karantina 1 jam; pesan hanya bila pair itu punya posisi. |
| Exception tak terduga di `step()` | Dihitung berturut-turut; ≥ 3 → HALT dengan alasan terredaksi. |
| Snapshot harga gagal berulang | HALT dengan detail error terakhir (diredaksi); reset lewat CLI `reset-halt --confirm` atau Telegram `/reset-halt` + `/reset-halt YES` dalam 60 detik. |
| Status order tidak jelas | HALT tanpa flatten; periksa manual. |
| Provider AI mati | Standby + mandat dialihkan; entri trading → HOLD bila kuorum nyata < 3. Stop tidak terpengaruh. |
| Sidang menggantung | Dibatalkan setelah batas waktu; stop tetap berjalan. |
| Harga bergerak jauh selama debat | Entri/niat dibatalkan (band), bukan dikejar. |
| Bot/laptop/internet mati | **Stop tidak berjalan.** Mitigasi: batas gap pada ukuran, `watchdog` memberi tahu, skrip menyalakan ulang. Tidak ada stop di sisi bursa. |

## 8. Peta konfigurasi → kode

`entry_engine` → `runner._v2` · `strategies.*` → `strategies/core._params` · `risk.*` → `risk.py`, `guard.py`, `position_manager.py` ·
`trading_market.*` → `data.IndodaxMarket`, `runner._tradable` · `profil*`, `pause_*` → `guard.apply_profile/throttle` ·
`parliament.*` → `parliament_engine`, `runner._role/_dispatch_panel` · `ai.*` → `ai.py` · `indodax.*` → `cli.build_bot`, `indodax_v2.py` ·
`kill_path`, `heartbeat_path` → `runner.step/_heartbeat`, `watchdog.py` · `events` → `guard.check_event_blackout`.
Nilai berlabel *placeholder* dikalibrasi lewat `calibrate`, `scan-report`, `check-modal`, `stress`; jangan diubah tanpa data.

## 9. Titik perluasan (dan aturannya)

- **Strategi baru**: fungsi murni `(feat, ctx, cfg) -> StrategySignal` di `strategies/core.py`, daftarkan di `STRATEGIES` dan `REGIME_STRATEGIES`; wajib punya stop + `target_1` berbasis struktur; uji unit + masuk simulasi `stats.simulate`. Dilarang membuat target agar RR lolos.
- **Pagar baru**: fungsi murni di `guard.py` yang **menolak dengan alasan**; panggil di `scanner`/`maybe_enter`/`risk`. Hanya memperketat.
- **Provider AI baru**: adaptor dengan `chat_configured()` dan `complete()` di `ai.py`; tambahkan ke rantai fraksi di `parliament.factions`. Verifikasi nama model lewat dokumentasi resmi + `check-ai`.
- **Aturan posisi**: ubah `position_manager.decide` (dipakai backtest, bayangan, runner sekaligus); stop hanya boleh naik.

## 10. Peta uji (`tests/`, semua tanpa jaringan nyata)

`test_features_strategies` (fitur, strategi, stats, scanner, position manager) · `test_engine_v2` (runner v2 end-to-end tiruan) ·
`test_guard_proposal` (guard, proposal, risiko acak 300 seed, panel async) · `test_parliament` (sidang, kuorum, mandat, keamanan) · `test_forecast_learning` (parsing forecast wajib/koheren, rencana awal parlemen/scanner, gate `layak_buy`, evaluasi R trade/veto, lessons, laporan) · `test_forecast_usecase` (replay deterministik, target/invalidasi, R biaya, verdict sampel) ·
`test_router_dynamic` (penemuan model, cooldown, proxy) · `test_data_resilience` (bursa kotor, cache negatif, error counter) ·
`test_chaos_boundaries` (timeout/lambat, 429 berulang, panel AI mati, candle rusak sambil stop dan batas rugi tetap berjalan) ·
`test_ops_tools` (stres, kelayakan, watchdog, deadman, kalibrasi, kill switch, gerbang live, CLI) · `test_indodax_v2` + `fake_indodax`
(adaptor V2 vs server tiruan) · `test_enterprise_ops` (migrasi SQLite, validasi config/lingkungan, backup/restore, retensi audit, health,
redaksi observability, pemindaian pola kunci) · `test_contracts` (kontrak read-only Indodax + provider AI tanpa jaringan/order live) ·
`test_risk`, `test_bot`, `test_chat`, `test_notify`, `test_market_data`, `test_signals_backtest`, `test_robustness`, `test_ai_context`.
`tests/helpers.cfg()` memuat `bot.yaml` tetapi memaksa `entry_engine: legacy`, konsensus dinonaktifkan, parlemen mati, tanpa heartbeat/kill switch agar uji lama
deterministik; uji v2 mengaktifkannya sendiri.

## 11. Keputusan arsitektur (ADR ringkas)

1. **Fungsi murni untuk keputusan** (`guard`, `position_manager.decide`, strategi): bisa diuji tanpa jaringan dan dipakai sama oleh backtest, bayangan, dan live.
2. **Parlemen memimpin paper secara default**: satu kegagalan/ketidakvalidan/veto menahan entry; A/B tetap mengukur keputusan panel versus aturan tetap sebelum live.
3. **Batas gap pada ukuran** karena stop perangkat lunak: satu-satunya perlindungan yang bekerja saat bot mati.
4. **Niat order ber-TTL, bukan order menggantung**: tidak ada order terbuka tanpa pengawasan → Deadman Switch hampir tidak berguna.
5. **Cache negatif + isolasi per pair**: pair jarang diperdagangkan adalah kondisi normal bursa, bukan error.
6. **`kv`/`decisions` untuk data baru**: skema SQLite berversi (`PRAGMA user_version`); migrasi hanya menambah tabel/indeks, data lama dipertahankan.
7. **Ketahanan data paper**: retry timeout koneksi sekali dan pengambilan candle lama berhalaman dibatasi; error rate-limit tidak diulang. Perilaku endpoint Indodax asli belum diverifikasi.
8. **Cache candle per batas jam + pacing request publik**: request candle tidak diulang tiap putaran selama candle 1 jam belum berganti; jeda request `request_interval_ms` (350 ms ≈ 171/menit, batas resmi V1 180/menit) mengurangi burst. Satu `Pacer` dipakai bersama trading+chat agar laju gabungan tidak berlipat; saat `429` jeda diperpanjang sementara (maks 8x) lalu dipulihkan. Pembaruan jam berikutnya memakai fetch inkremental (1 request/pair, bukan 3) dengan fallback paginasi penuh bila cache terlalu lama. Ini bukan jaminan bebas `429`/`NetworkError`. Paginasi `history_v2` wajib karena satu respons dipotong di ~649 candle 1 jam.
9. **Soft halt + auto-recovery**: gagal snapshot berturut-turut tidak langsung HALT permanen. Masuk soft halt (entri OFF), coba ulang otomatis setiap `soft_halt_retry_minutes`. Bila retries habis, baru HALT permanen. Pulih otomatis saat data berhasil kembali.
10. **Exponential backoff per pair**: jeda antar-coba pada pair yang sama diperpanjang eksponensial (`base × 2^(n-1)`, capped) untuk transient error.
11. **Deteksi celah (gap/inefficiency)**: price gap, volume spike, dan regime volatil terdeteksi sebagai opportunity tambahan, tidak mengubah pagu risiko. Hanya tanda untuk strategi/Parlemen.
12. **Mesin lama dipertahankan (`legacy`)** untuk pembanding dan uji lama; mesin v2 default di `bot.yaml`.

## 12. Terpasang vs tidak (jujur)

| Komponen | Status |
| --- | --- |
| Pemindai, 5 strategi, fitur, rezim, MTF, kekuatan relatif, kejenuhan, anomali pompa | **Terpasang & teruji** (jalur entri v2; runner meneruskan frame MTF saat tersedia) |
| Histori fitur 20 candle tertutup untuk voting trade Parlemen | **Terpasang & teruji**; konteks historis, bukan klaim akurasi/prediksi; Indodax nyata belum diverifikasi |
| Konsensus 3/5 metode bukti Python, transparansi dukungan/pertentangan | **Terpasang & teruji**; heuristik, belum membuktikan akurasi |
| Kalibrasi v2: fill candle berikutnya, MTF harian selesai, RS rank lintas pair | **Terpasang & teruji**; tetap tanpa AI/berita dan candle 1h |
| Pagar: band, TTL, stop, RR bersih, kedalaman, gap, risiko terbuka, panas portofolio, kalender, pelambat | **Terpasang & teruji** |
| Manajer posisi: stop, parsial, impas, trailing, time stop, kejenuhan; jurnal & pembusukan | **Terpasang & teruji** |
| Statistik/Kelly: `calibrate` (CSV) + jurnal nyata; sampel < 30 = ukuran minimum | **Terpasang**; hasil `calibrate` harus dijalankan pemilik |
| Diagnostik momentum vs kuartil rank ATR pada candle sinyal | **Terpasang di `calibrate`**; deskriptif saja, bukan filter entry atau bukti keunggulan |
| Bayangan A/B + laporan + gerbang live (`report`, `check-live`) | **Terpasang & teruji** |
| Parlemen `shadow` dan `lead` (usulan, niat ber-TTL, tinjauan posisi), kuorum dinamis | **Terpasang & teruji dengan klien AI tiruan**; belum diuji ke provider nyata |
| Usulan kandidat independen AI (`ai.propose`: AI menunjuk pair, rencana & pagar Python) | **Terpasang & teruji**; hanya mengisi slot kosong saat `role: lead`, tidak menambah sidang/entri, Bot A tidak tercemar; keandalan provider nyata belum diuji |
| Rencana awal (forecast) wajib Parlemen/scanner AI + gerbang `layak_buy` + evaluasi R + `forecast_report`/lessons | **Terpasang & teruji dengan klien AI tiruan**; hilang/tidak koheren = HOLD (gagal-tertutup); tidak mengubah stop/target/order resmi; akurasi/profit nyata belum terbukti |
| Alat use case forecast historis (`forecast_usecase` + `scripts/uji_forecast.py`) | **Terpasang & teruji**; replay deterministik, bukan AI; hasil 2026-12-22 pada 12 pair: belum terbukti sebagai sinyal entry (0/48 titik operasi R positif), hanya audit/abstain |
| Kill switch, heartbeat, `watchdog`, skrip PowerShell | **Terpasang & teruji** |
| Observability: log JSON + correlation ID + metrik health/risiko/AI/data, redaksi | **Terpasang & teruji**; metrik lokal di proses/heartbeat, belum ada backend monitoring terpusat |
| Validasi konfigurasi + overlay `dev/test/production` | **Terpasang & teruji**; overlay tidak memuat rahasia dan default tetap paper |
| Migrasi SQLite berversi, backup/restore tervalidasi, retensi audit | **Terpasang & teruji**; restore ke DB live tetap prosedur manual; backup offsite belum disediakan |
| Deployabilitas: Dockerfile non-root + health check, service Windows | **Terpasang sebagai skrip/berkas**; image dan service belum dijalankan pada infrastruktur pemilik |
| Uji kontrak read-only Indodax + provider AI | **Terpasang & teruji dengan tiruan/MockTransport**; kontrak endpoint nyata tetap diverifikasi lewat `check-indodax`/`check-ai` |
| Cache candle sampai batas jam + pacing request publik | **Terpasang & teruji**; pacing 350 ms mengikuti batas resmi 180/menit, `Pacer` bersama trading+chat, jeda adaptif saat `429`; burst pendek diuji 2026-12-13 tanpa `429` (bukan jaminan bebas rate limit) |
| Fetch inkremental candle (1 request/pair/jam) + fallback paginasi penuh | **Terpasang & teruji**; hasil gabungan sama dengan pengambilan penuh (diuji), diukur 0,44 dtk vs 0,95 dtk per pair pada Indodax nyata |
| Paginasi riwayat candle di semua mode | **Terpasang & teruji**; wajib karena respons `history_v2` dipotong ~649 candle 1 jam (diukur 2026-12-13) |
| Soft halt + auto-recovery, exponential backoff per pair | **Terpasang & teruji dengan fake exchange**; auto-recovery belum diuji pada jaringan nyata |
| Deteksi celah (gap/volume/volatil regime) | **Terpasang & teruji**; penanda opportunity, tidak mengubah pagu risiko |
| Detail error snapshot tersimpan + reset HALT via Telegram dua langkah | **Terpasang & teruji dengan notifier tiruan**; reset tetap membutuhkan pemeriksaan order/saldo manual |
| `stress`, `ruin`, `check-modal` | **Terpasang & teruji**; hasil bergantung parameter *placeholder* |
| Adaptor Indodax V2 | Ada & diuji vs server tiruan; `api_version: v2`; `check-indodax` baca-saja berhasil ke akun asli pada 2026-12-07; order live belum diuji |
| Dukungan Indodax V1 | Jalur CCXT tetap tersedia tetapi bukan versi yang dipilih konfigurasi |
| Batas posisi konservatif | Maksimal 3 posisi terbuka sesuai persetujuan pemilik; risk per trade dan pagar agregat tetap aktif |
| Retry timeout dan pagination OHLCV mode paper | **Terpasang & diuji dengan bursa tiruan**; jumlah historis dan perilaku paging Indodax asli belum diverifikasi |
| `position_manager.decide_add` (tambah posisi) | Logika + uji ada; **runner belum mengeksekusi ADD** |
| `proposal.parse_proposal` + `merge` (skema usulan penuh 10.3) | Ada + uji; **tidak dipakai runtime** (mesin memakai skema suara + `merge_fields`) |
| `deadman.py` | Ada + uji tiruan; **tidak terpasang ke runner**, nonaktif, parameter belum diuji ke server |
| `sentiment.py` | **Ditunda/nonaktif** (`sentiment.enabled: false`) |
| Stop di sisi bursa | **Tidak ada** |
| Bukti keunggulan strategi / nilai tambah parlemen | **Belum ada** — hanya paper trading dan bayangan A/B ke depan yang dapat membuktikannya |
| Kontrak paket data/risk/eksekusi/panel + regresi chaos deterministik | **Terpasang & teruji dengan tiruan**; ini tidak menggantikan uji jaringan atau provider nyata |
| Quality gate CI, backup SQLite konsisten, dan runbook operasi | **Terpasang & diuji lokal**; CI baru berjalan setelah workflow dipush ke GitHub, restore tetap manual |
