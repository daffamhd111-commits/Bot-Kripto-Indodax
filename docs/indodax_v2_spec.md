# Spesifikasi Indodax Trade API 2.0 (TAPI v2) untuk `botkripto`

Dokumen ini mengunci fakta teknis dari repositori resmi [`btcid/indodax-official-api-docs`](https://github.com/btcid/indodax-official-api-docs) (Fase 0). Tidak ada endpoint atau parameter `?` yang tersisa.

## 1. Tabel Fakta Terverifikasi

| # | Fakta | Status & Sumber | Kutipan Singkat (< 15 kata) |
| --- | --- | --- | --- |
| 1 | Izin kunci API V2: Reading (`view`), Spot Trading (`trade`), IDR & Crypto Withdrawal | Resmi — `INDODAX-TradeAPI-2-Private.md` | *"Reading (View Only) ... Spot Trading (Create & Cancel Orders)"* |
| 2 | Kunci V1 dan V2 tidak dapat dipertukarkan | Resmi — `INDODAX-TradeAPI-2-Private.md` | *"TAPIv2 can only be accessed with a dedicated TAPIv2 API key"* |
| 3 | Base URL TAPI v2 (Private & Public) adalah `https://api.indodax.com` | Resmi — `INDODAX-TradeAPI-2-Private.md`, `INDODAX-TradeAPI-2-Public.md` | *"The base endpoint is https://api.indodax.com/"* |
| 4 | Header wajib & auth V2: `X-APIKEY`, `Sign` (HMAC-SHA256 hex), `Accept: application/json`, `Content-Type: application/x-www-form-urlencoded` (POST) | Resmi — `INDODAX-TradeAPI-2-Private.md` | *"must be HMAC-SHA256 encrypted using secret key"* |
| 5 | Payload tanda tangan: `queryString + requestBody` | Resmi — `INDODAX-TradeAPI-2-Private.md` | *"constructed as the query string concatenated with the request body"* |
| 6 | Timing: wajib `timestamp` (ms) + opsional `recvWindow` (default 5000 ms) | Resmi — `INDODAX-TradeAPI-2-Private.md` | *"timestamp >= serverTime + 1000 \|\| serverTime - timestamp > recvWindow"* |
| 7 | Simbol tanpa garis bawah (mis. `btcidr` / `BTCIDR`), sisi `BUY`/`SELL`, tipe `LIMIT`/`MARKET` | Resmi — `INDODAX-TradeAPI-2-Private.md`, `tapi-v2/enums.md` | *"Trading pair symbol ... e.g., BTCIDR, ETHIDR"* / *"btcidr"* |
| 8 | Status order V2: `NEW`, `PARTIALLY_FILLED`, `FILLED`, `CANCELLED`, `REJECTED` | Resmi — `tapi-v2/enums.md` | *"NEW \| CANCELLED \| REJECTED \| PARTIALLY_FILLED \| FILLED"* |
| 9 | `newClientOrderId`: maks 36 karakter, alfanumerik + `_` dan `-` | Resmi — `INDODAX-TradeAPI-2-Private.md` | *"Alphanumeric + _ - only (max. 36 characters)"* |
| 10 | `timeInForce` (`GTC`, `MOC`) & `selfTradePreventionMode` (`EXPIRE_TAKER`, `EXPIRE_MAKER`, `EXPIRE_BOTH`) | Resmi — `INDODAX-TradeAPI-2-Private.md`, `tapi-v2/enums.md` | *"GTC, MOC"* / *"EXPIRE_TAKER, EXPIRE_MAKER, EXPIRE_BOTH"* |
| 11 | Endpoint waktu server V2 tidak tersedia di Public V2 | Resmi — `INDODAX-TradeAPI-2-Public.md` | Hanya 5 endpoint market data publik; pakai header `Date` HTTP & galat `-1021` |
| 12 | Deadman Switch: `POST https://indodax.com/tapi/countdownCancelAll` (HMAC-SHA512, header `Key`, `pair` pakai `btc_idr`) | Resmi — `Deadman-switch.md` | *"POST /countdownCancelAll ... HMAC SHA512 ... rate limit 10 requests per 10 seconds"* |
| 13 | Lingkungan demo TAPI v2 | Tidak terdokumentasi di `INDODAX-TradeAPI-2-Private.md` | Tidak ada URL demo TAPI v2 di berkas resmi yang dibaca |

## 2. Pemetaan Endpoint V2 (Terverifikasi)

| Fungsi Adaptor | Method & Path | Parameter Kunci | Field Respons Penting |
| --- | --- | --- | --- |
| `get_balances()` | `GET /api/v2/account` | `omitZeroBalances`, `timestamp`, `recvWindow` | `canTrade`, `canWithdraw`, `canWithdrawFiat`, `balances[{asset, free, locked}]` |
| `create_order(...)` | `POST /api/v2/order` | `symbol`, `side`, `type`, `price`, `quantity`, `newClientOrderId`, `timeInForce`, `selfTradePreventionMode`, `timestamp`, `recvWindow` | `symbol`, `orderId`, `clientOrderId`, `side`, `type`, `price`, `origQty`, `executedQty`, `fullOrderId` |
| `cancel_order(...)` | `DELETE /api/v2/order` | `symbol`, `orderId` atau `origClientOrderId`, `timestamp`, `recvWindow` | `symbol`, `orderId`, `origClientOrderId`, `origQty`, `executedQty`, `fullOrderId` |
| `get_order(...)` | `GET /api/v2/order` | `symbol`, `orderId` atau `origClientOrderId`, `timestamp`, `recvWindow` | `symbol`, `orderId`, `clientOrderId`, `side`, `price`, `origQty`, `executedQty`, `status`, `type`, `time`, `fullOrderId` |
| `open_orders(pair)` | `GET /api/v2/openOrders` | `symbol` (opsional), `timestamp`, `recvWindow` | List order (`orderId`, `clientOrderId`, `status`, `origQty`, `executedQty`, dll.) |
| `order_histories(...)` | `GET /api/v2/order/histories` | `symbol`, `startTime`, `endTime`, `limit`, `sort`, `timestamp`, `recvWindow` | `data[{orderId, clientOrderId, symbol, side, type, status, price, oriQty, executedQty, submitTime, finishTime}]` |
| `my_trades(...)` | `GET /api/v2/myTrades` | `symbol`, `orderId` (`fullOrderId`), `clientOrderId`, `startTime`, `endTime`, `limit`, `sort`, `timestamp`, `recvWindow` | `data[{tradeId, orderId, clientOrderId, symbol, price, qty, quoteQty, commission, commissionAsset, isBuyer, isMaker, time}]` |

## 3. Pemetaan Kode Galat Resmi V2

| HTTP | Kode | Deskripsi Resmi | Kelas Galat Adaptor |
| --- | --- | --- | --- |
| 401 | `-1002` | Invalid credentials | `AuthError` |
| 400 | `-1022`, `-2014` | Invalid signature / API key not found | `AuthError` |
| 403 | `-2015` | Access denied / no permission / invalid TAPI version key | `PermissionDeniedError` |
| 400 | `-1021` | Invalid timestamp outside recvWindow | `ClockSkewError` |
| 429 | `-1003` | Too many requests | `RateLimitError` |
| 404 / 400 | `-2013`, `1112` | Order not found or not yet available | `OrderNotFoundError` / status tidak ditemukan |
| 400 | `-2010` | Order rejected / insufficient balance / duplicate clientOrderId | `InsufficientBalanceError` atau `OrderRejectedError` |
| 400 | `-1102`, `1109`, `-1111`, `-1121`, `-1130`, `-1016` | Parameter/precision/symbol/market invalid | `OrderRejectedError` |
| 500 | `-1001` | Internal error | `NetworkError` / `IndodaxError` |

## 4. Catatan data publik (bukan TAPI v2 privat)

- Sumber ticker dan candle bot saat ini adalah ccxt (`fetch_tickers`, `fetch_ohlcv` → endpoint publik
  `https://indodax.com/tradingview/history_v2`), bukan TAPI v2 privat di atas.
- **Rate limit resmi** (tertulis di repositori resmi):
  - `Public-RestAPI.md`: *"Public API rate limited to 180request/minute"* → minimal **333 ms** antar-request.
  - `INDODAX-TradeAPI-2-Public.md`: *"Public API requests are limited to 300 requests per minute"* → minimal **200 ms**.
  - ccxt melaporkan `rateLimit` Indodax 50 ms (metadata ccxt, **Pihak ketiga**). Nilai itu **melampaui** batas resmi,
    jadi bot tidak memakainya.
- `config/bot.yaml` memakai `trading_market.request_interval_ms: 350` (~171 permintaan/menit) agar berada di bawah
  batas resmi 180/menit dengan margin. Naikkan bila log masih menunjukkan `429`/`NetworkError`.
- **Satu anggaran request** (`data.Pacer`): instance bursa untuk trading dan chat dibuat terpisah, jadi keduanya
  **berbagi satu pacer**. Tanpa ini laju gabungan bisa mencapai ~342/menit (melampaui 180/menit). Saat `RateLimitExceeded`
  terdeteksi, jeda sementara dikalikan 2 (maksimum 8x = 2,8 dtk) lalu dipulihkan setelah 20 request sukses.
- **Tidak ada endpoint candle di TAPI v2 publik**: daftar resmi `INDODAX-TradeAPI-2-Public.md` hanya memuat
  `depth`, `trades`, `ticker/24hr`, `ticker/price`, `ticker/bookTicker`. Karena itu candle tetap lewat
  `history_v2` V1 dan batas **180/menit** yang mengikat; batas 300/menit V2 tidak dapat dipakai untuk candle.
- **Ambil inkremental** (sejak 2026-12-13): setelah cache berisi riwayat penuh, pembaruan tiap jam hanya meminta
  candle baru (`since` = candle terakhir − 1 jam) = **1 request/pair/jam**, bukan 3 halaman. Bila cache lebih lama
  dari kapasitas satu respons (~589 jam), bot mengambil ulang penuh agar data tidak berlubang. Hasil gabungan sama
  dengan pengambilan penuh (diuji).
- **Uji burst 2026-12-13** (BACA-SAJA, `scripts/probe_rate_limit.py`): 12 permintaan berurutan tanpa jeda ke
  `history_v2` semuanya `200` (median ~102 ms), tanpa header rate limit dan tanpa `429`; 8 permintaan dengan jeda
  250 ms juga semuanya `200`. Artinya server tidak menolak burst pendek, tetapi batas 180/menit tetap mengikat dan
  tidak boleh dilampaui secara berkelanjutan. Uji ini **tidak** membuktikan batas tersebut tidak akan pernah kena.
- **Batas riwayat per respons** (diukur 2026-12-13): satu permintaan `history_v2` dengan rentang 62 hari tetap
  mengembalikan **649 candle 1 jam** (≈27 hari). Karena itu `IndodaxMarket._fetch_ohlcv_history` **wajib paginasi**
  (`params.until`) di semua mode; tanpa paginasi hanya ada ~162 candle 4 jam, di bawah `min_candles: 202`, sehingga
  tidak ada pair yang bisa dipindai. Status fakta: **Belum diverifikasi** di dokumen resmi (hasil pengukuran langsung).
- Field ticker yang dipakai filter bot diverifikasi ada di respons ccxt: `quoteVolume` (IDR 24 jam), `bid`, `ask`,
  `last`. Contoh 2026-12-13: BTC/IDR `quoteVolume` ≈ Rp15,97 miliar.
- Hasil kalibrasi lengkap ada di `data/kalibrasi/laporan.json` (dibuat oleh `scripts/kalibrasi_indodax.py`).

