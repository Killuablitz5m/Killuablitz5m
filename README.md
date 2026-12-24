# Exness XAU Need Money For XAU Bot — Railway

> Code default (STRATEGY unset) is `need_money_for_xau` — display
> **Need Money For XAU** (modul internal `target300_strategy.py`).
> ⚠️ Variabel `STRATEGY` lama yang masih tersimpan di Railway
> MENIMPA default code ini — hapus variabelnya atau set eksplisit
> `STRATEGY=need_money_for_xau`, lalu cek log startup
> `strategy=need_money_for_xau` + kartu Telegram NEED MONEY FOR XAU.
> Config persis: chief 1 posisi, tie PremiumDiscount range100+EMA200
> SL2.5xATR14 TP1.5R TS24 lock R_super > Stochastic 14,3 OB/OS+ADX20
> SL1.75 TP3R TS6 lock P3_1.5_0.5 > SNRBreakout swing8+session SL1.0
> TP5R TS6 lock R_super > Retest N20+EMA200 SL3.0 TP4R TS96 lock
> P4.5_1.5_1 > iFVG-full confirm+sweep SL2.5 TP4R TS24 lock W5_3_0.5
> > KeltnerBO KC20x2+confluence3 SL2.5 TP2R TS12 lock ibnu_kecil.
> Mask regime BRUTAL+TREND+SIDEWAYS (COMPRESSION diblok total),
> same-bar re-entry BLOCKED, TP offset $0.50, lot 0.10 final (code
> default, FIXED_LOT lama diabaikan), spread cap $0.60, bootstrap
> 900 bar, history sinyal >=400 bar.
> targetStop: entry diblok bila realized PnL close deals pada
> tanggal WIB bar sinyal sudah >= 1000 USC. Dihitung dari broker
> deals (restart-safe, cache per tanggal WIB, invalidasi setelah
> close). DEVIASI dari audit: semua close deals akun hari itu ikut
> dihitung termasuk close manual/strategi lama; floating tidak
> dihitung. Audit hanya menghitung trade strateginya sendiri.
> Crosscheck: `crosscheck_target300.py` EXACT 35/35 — combined
> 18Okt-22Des +19.894,8/DD-479,0/n760/WR80,9/PF2,50; TV
> 22Nov-22Des +12.691,4/DD-370,2/n355, min harian penuh
> +462,6/median +547,5/21 hari >=300/0 merah (lot 0.10, spread
> 3.5 USC/trade, TP offset $0.50, lock realistis).
> Caveat: best-of-692k chief combos in-sample, min-harian overfit —
> validasi post-selection 24Des -111 merah, Monte Carlo DD median
> -573, Yahoo DD -1.004. Bukan janji 300/hari live.
> Revert: `STRATEGY=juara6000` (jalur juara utuh; posisi juara lama
> tetap ter-adopt dengan lock-nya, begitu juga posisi Need Money
> For XAU saat revert), juga `ema_smc_fractal_adaptif`,
> `ema_smc_fractal`, `ema_smc`, `snr_vwap`, `agent_ws`, `alignment`.
> Comment broker: `xau-need-money-for-xau-<scout>-v1`.

# Exness XAU Sweep Bot — Railway

Python trading bot for the **XAUUSD Round-Number Liquidity Sweep → VWAP
Reversion Scalper** on an Exness **Standard Cent** account (Exness-platform
account, **not** MetaTrader) via the official Exness Trading API. It is a
line-by-line port of `XAUUSD-Round-Sweep-VWAP-FixedLot.mq5` — same
parameters, same filters, same exits.

## Strategy (mirrors the .mq5 EA)

* Instrument `XAUUSDc`, timeframe M5, fixed lot `0.5`.
* The EA waits for price to **sweep stops beyond a round $5 level**
  (depth $0.30–$2.50), then close back across the level with a long
  wick (≥ 50% of the candle range).
* Filters: signal-candle tick volume ≥ 1.6× the average of the previous
  20 candles; ATR(14) between $0.80 and $4.00; spread ≤ 60 points;
  trading hours 09:00–20:00; max 4 trades/day; one position at a time.
* BUY: sweep below a round level, close back above it, price below the
  session VWAP. SL = sweep low − $0.20, **TP = session VWAP**.
  Only enters when (TP − entry) ≥ 1.2 × risk. SELL is the mirror image.
* Exits: TP at VWAP, SL at the sweep extreme ± $0.20, or a **time stop**
  that closes the position forcibly after 8 bars.
* Session VWAP = volume-weighted typical price from day start.

## How it works (Exness API)

* Auth: API key in `EXN-API-KEY` + Ed25519-signed requests (128-hex
  Exness key material or a PKCS#8 PEM key). Server clock tolerance is
  3 s — the client syncs a clock offset from HTTP `Date` headers.
* The account Access Point is discovered once via
  `GET /v1/trading/access-point` and cached.
* History bootstrap: `GET /v1/market-data/.../candles` (M5, `price_type=both`)
  loads up to 300 closed bars, so ATR / average volume / VWAP are ready
  immediately — **no live warm-up needed** beyond that fetch.
* Live ticks arrive on `/v1/server-events/.../ws/ticks` and are
  aggregated into M5 bars (bid OHLC, tick count as tick volume). The
  signal is evaluated on each bar close, exactly like the EA's new-bar
  check.
* Orders: `POST /v1/trading/.../positions` with SL/TP attached; the
  202 ACK is confirmed by polling operation status (and transaction
  events). Time-stop closes use `DELETE /v1/trading/.../positions/{id}`.
* Instrument conditions are loaded at startup (trade mode, volume
  min/max/step, point digits) and prices/volumes are validated against
  them before every order.

## Setup

### 1. Exness side

1. Open a **Standard Cent** account with platform **Exness** (not MT5 —
   MetaTrader accounts cannot use this API, and EAs cannot run on
   Exness-platform accounts).
2. Fully verify the account (proof of identity + proof of address) —
   API access requires it.
3. Personal Area → **Key Management** → create a key with **Trading Full**
   access scoped to that account. Copy the API key identifier and the
   private-key text (128 hex chars). Keep them secret; they go only in
   Railway Variables, never in git or chat.

### 2. Railway deploy

1. Push this folder to a GitHub repo (public or private — no secrets
   are in the code).
2. Railway → New Project → Deploy from GitHub → select the repo.
3. Set the Variables from `.env.example` (at minimum
   `EXNESS_API_KEY`, `EXNESS_PRIVATE_KEY`, `EXNESS_ACCOUNT_ID`).
4. Deploy. Railway builds the Dockerfile and runs `python bot.py`.

### 3. Deploy checklist (do this in order)

- [ ] `DRY_RUN=true` on the first deploy. Watch the logs for a few
      hours: startup lines (Access Point, instrument conditions,
      bootstrap bar count, trades today), bar-close lines, and
      `[DRY RUN] would open ...` lines when a sweep fires. No real
      orders are sent in this mode.
- [ ] Confirm the Telegram "bot online" message (if Telegram is set).
- [ ] Confirm the first DRY RUN signal looks right (entry/SL/TP vs the
      Exness Terminal chart on the same M5 bars).
- [ ] Set `DRY_RUN=false` and redeploy for live trading. Start small
      and watch the first real fill + operation confirmation in the logs.

## Railway Variables

| Variable | Default | Notes |
| --- | --- | --- |
| `EXNESS_API_KEY` | — | Key identifier from Key Management |
| `EXNESS_PRIVATE_KEY` | — | 128-hex Exness key or PKCS#8 PEM |
| `EXNESS_ACCOUNT_ID` | — | Numeric platform account id (decimal string) |
| `EXNESS_GATEWAY_URL` | `https://api.exness.com` | DNS-widget Gateway host |
| `SYMBOL` | `XAUUSD` | Gold symbol (platform name; MT4/MT5 cent uses `XAUUSDc`) |
| `INTERVAL` | `5` | M5 bars |
| `TIMEZONE` | `UTC` | Session hours + day start (see below) |
| `FIXED_LOT` | `0.5` | 0.5 lot cent = 0.5 oz |
| `DRY_RUN` | `false` | `true` = log only, virtual position |
| `ROUND_STEP` / `SWEEP_MIN` / `SWEEP_MAX` | `5.0` / `0.30` / `2.50` | Sweep definition |
| `VOL_MULT` / `VOL_LOOKBACK` | `1.6` / `20` | Volume spike filter |
| `WICK_RATIO` | `0.5` | Min wick share of candle range |
| `ATR_PERIOD` / `ATR_MIN` / `ATR_MAX` | `14` / `0.80` / `4.00` | ATR filter |
| `MIN_RR` | `1.2` | Min TP distance as multiple of risk |
| `SL_BUFFER` | `0.20` | SL beyond the sweep extreme |
| `TIME_STOP_BARS` | `0` | Forced close after N bars (0 = off, removed 2026-12-18) |
| `START_HOUR` / `END_HOUR` | `9` / `20` | Trading window |
| `MAX_SPREAD_PTS` | `60` | Spread filter (points) |
| `MAX_TRADES_DAY` | `4` | Max trades per day |
| `TELEGRAM_BOT_TOKEN` / `TELEGRAM_CHAT_ID` | — | Optional; silent when empty |
| `DASHBOARD_ENABLED` | `true` | Run read-only web dashboard inside bot process |
| `DASHBOARD_PUBLIC` | `true` | Public branding dashboard; set `false` to require Telegram magic-link login |
| `PORT` | `8080` | Dashboard HTTP listen port (`0.0.0.0:$PORT`, auto-set by Railway) |
| `DASHBOARD_PUBLIC_URL` | — | Optional override for `/dashboard` magic-link base URL (falls back to `https://$RAILWAY_PUBLIC_DOMAIN`) |
| `DASHBOARD_SECRET` | — | Optional HMAC signing secret (falls back to HMAC derived from `TELEGRAM_BOT_TOKEN` + `EXNESS_ACCOUNT_ID`) |
| `SNAPSHOT_POLL_SECONDS` | `60` | Position reconciliation cadence |
| `BOOTSTRAP_BARS` | `300` | Candles fetched at startup |

## Timezone note (read this)

The EA's `StartHour`/`EndHour` and day start used **broker server time**.
The Exness API serves timestamps in UTC, so this bot applies the
09:00–20:00 window and the VWAP/trades-today day boundary in the
`TIMEZONE` setting, which defaults to **UTC**. If you want the window in
WIB instead, set `TIMEZONE=Asia/Jakarta` — but note the VWAP day then
starts at WIB midnight, which is a different session definition than
the EA's server-time day. UTC is the closest mirror of the EA.

## Warm-up / bootstrap note

There is **no live warm-up limitation**: the candle-history endpoint
returns up to 1000 candles per request (capped by the account limits
endpoint at startup), so the bot starts with ~300 closed M5 bars
(~25 hours). If the bootstrap returns fewer than 22 closed bars
(e.g. a fresh account / API outage), signals stay blocked until live
ticks fill the history — the bot logs a warning in that case.

Two honest caveats:

* **Candle `volume` semantics.** The API does not document whether
  candle `volume` is tick count or traded volume. The bot treats it
  as tick volume (same as MT5 `iVolume`), and the volume filter is
  ratio-based (1.6× the 20-bar average), so it behaves sensibly
  either way. Live bars count ticks directly.
* **Daily break.** XAUUSD on Exness closes ~21:58–23:02 UTC in winter
  (~04:58–06:02 WIB); during the break the instrument reports
  `trade_mode=trading_disabled`. The bot waits for trading to resume
  (re-checking every 60s) instead of exiting, so Railway does not
  restart-loop into API 429s.
* **Spread filter.** Exness cent gold spread is commonly $0.35–$0.50,
  so `MAX_SPREAD_PTS=60` ($0.60) gives headroom above the typical range.
  If the bot still rarely trades, check the live spread in the logs.
* **Snapshot shape.** The snapshot response is parsed defensively
  (positions list under `positions` / `open_positions`); the first
  snapshot's keys are logged at startup to aid diagnosis if Exness
  changes the shape.

## Risk (read before going live)

* 0.5 lot cent = 0.5 oz = $0.50 per $1 move. One SL ($1.50–$3.50
  away) = **$0.75–$1.75 loss (4.2–9.7% of $18)**. A 4-SL day is
  $3–$7 (17–39% of the account). This is learning money — size
  accordingly.
* The bot trades a **real** account when `DRY_RUN=false`. It places
  market orders with SL/TP attached and enforces one position and
  max 4 trades/day in its own logic; it cannot protect the account
  from manual trades placed elsewhere on the same account.
* The Exness API docs' printed `EXN-DATA` test vector contains a
  typo (`idempotence_key`); the signature in the same vector matches
  the correct payload, and `test_signing.py` verifies our signing
  against that signature.

## Telegram

With `TELEGRAM_BOT_TOKEN` + `TELEGRAM_CHAT_ID` set, the bot sends entry
and close alerts with a chart image, and a PnL card on close (title is
always KENA TP / KENA SL / TIME STOP, with PnL + remaining balance).
Owner-only commands in the same chat: `/status`, `/posisi`, `/saldo`,
`/pnl` (today WIB + card), `/kalender` (monthly profit calendar;
`/kalender lalu` for last month, `/kalender 2026-11` for a specific
month), `/chart`, `/dashboard` (public web dashboard link),
`/help`. Commands are read-only; they cannot open or close trades.

## Read-Only Web Dashboard (KILLUA BLITZ)

The bot starts a stdlib-only, strictly **read-only** HTTP dashboard in a
fail-safe daemon thread listening on `0.0.0.0:$PORT` (default `8080`). Any
startup or runtime dashboard error logs a warning and never blocks or crashes
trading.

* **Access & Security:**
  * Public branding mode is on by default (`DASHBOARD_PUBLIC=true`): anyone
    can read `GET /` and `GET /api/dashboard` (`Cache-Control: no-store`).
    Set `DASHBOARD_PUBLIC=false` to restore the locked screen + `401` API.
    Only `GET` and `HEAD` are allowed; write methods return `405`.
  * `/healthz` is public and returns `{"ok": true, "status": "ok"}` with no
    account or trading data.
  * Owner-only `/dashboard` command in Telegram sends a signed, 10-minute
    expiring magic-link (`/auth/login?token=...`) built from
    `DASHBOARD_PUBLIC_URL` or `https://$RAILWAY_PUBLIC_DOMAIN`.
  * Signing secret uses `DASHBOARD_SECRET` if set, otherwise derives an HMAC
    key from `TELEGRAM_BOT_TOKEN` + `EXNESS_ACCOUNT_ID` (never exposed).
  * Valid login sets an `HttpOnly`, `SameSite=Lax` signed cookie (`Secure` on
    HTTPS / Railway) valid for 30 days and redirects to `/`.
  * Account IDs are never shown in UI, API, or auth-token payloads.
* **Railway Public Networking:**
  * In Railway service settings → **Networking → Public Networking**, generate
    a domain targeting port `8080` (or `$PORT`). Railway automatically sets
    `RAILWAY_PUBLIC_DOMAIN` and `PORT`, so no new Railway variables are
    required for normal operation.
* **Local Preview Mode (Screenshots):**
  * Run `python dashboard.py --preview` (binds `127.0.0.1:8080` by default) to
    view sample data clearly marked `PREVIEW — DATA CONTOH`.

Wallpaper: send any photo to the bot and it becomes the background of
both the PnL card and the profit calendar (previews are sent back);
`/wallpaper reset` restores the default. The photo is stored in the
Railway container filesystem, so a redeploy resets it — just send the
photo again.

## Tests

```bash
pip install -r requirements.txt
python test_strategy.py   # 16 tests: BUY/SELL sweep, MinRR reject,
                          # sweep-too-deep/shallow, volume/ATR/hour/
                          # spread/max-trades filters, time stop, lots
python test_telegram.py   # commands, chart/PnL card, wallpaper, close fallback
python test_close.py      # close-notification failure handling
python test_signing.py    # 5 tests: RFC 8032 signing vector, key
                          # validation, PEM roundtrip, idempotency keys
python test_dashboard.py  # offline tests: auth, read-only 405, Exness parsing,
                          # deal pairing, metrics/calendar, preview, UI assets
```

## Files

| File | What it does |
| --- | --- |
| `bot.py` | Main loop: startup, tick aggregation, bar-close handling, orders, reconcile |
| `strategy.py` | Pure signal logic (MQL5 mirror), offline-testable |
| `exness_client.py` | Ed25519 signing, REST, Access Point discovery, WebSocket |
| `telegram_notify.py` | Telegram alerts + owner-only commands (silent when unconfigured) |
| `chart_card.py` | MT5-style chart image + PnL card rendering (Pillow) |
| `dashboard.py` | Read-only web dashboard server, magic-link auth, cache, analytics & preview |
| `dashboard_assets/` | Indonesian mobile-first UI (`index.html`, `locked.html`, `styles.css`, `app.js`) |
| `test_strategy.py` / `test_signing.py` / `test_dashboard.py` | Offline tests |
| `requirements.txt` / `Dockerfile` / `railway.json` | Railway deploy |
| `.env.example` | Railway Variables template |
