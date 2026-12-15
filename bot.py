"""XAUUSD Round-Number Liquidity Sweep -> VWAP Reversion Scalper bot.

Runs on Railway and trades an Exness Standard Cent account (Exness
platform account, NOT MetaTrader) via the official Exness Trading API.

Flow (mirrors XAUUSD-Round-Sweep-VWAP-FixedLot.mq5):
  1. Discover the account Access Point, verify the account, load
     limits + instrument conditions (trade mode, volume min/max/step,
     point digits).
  2. Bootstrap M5 candles from the candle-history endpoint (no live
     warm-up needed beyond that; see README).
  3. Count today's trades from the deals history; adopt any open
     position from the snapshot.
  4. Subscribe to live ticks, aggregate them into M5 bars (bid OHLC,
     tick count as tick volume). On each bar close: time-stop check
     first when a position is open, otherwise evaluate the sweep
     signal on the just-closed bar and open a market position with
     SL/TP attached.
  5. Confirm every order via operation-status polling; reconcile
     position state with periodic snapshots.

Credentials only from environment variables. DRY_RUN=true logs the
orders it *would* send and tracks a virtual position, without
touching the API for trading (reads still happen).
"""
from __future__ import annotations

import logging
import math
import os
import signal
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from exness_client import ExnessApiError, ExnessClient, ExnessWS
from strategy import (Candle, Signal, StrategyConfig, atr_wilder,
                      avg_volume, bars_since_open, evaluate_signal,
                      fixed_lot, round_price)
import telegram_notify

log = logging.getLogger("xau-sweep.bot")

BOT_COMMENT = "xau-sweep-v1"


def _env_float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _env_int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _env_bool(name: str, default: bool = False) -> bool:
    return os.getenv(name, str(default)).strip().lower() in ("1", "true", "yes", "on")


@dataclass
class BotConfig:
    api_key: str = field(default_factory=lambda: os.getenv("EXNESS_API_KEY", ""))
    private_key: str = field(default_factory=lambda: os.getenv("EXNESS_PRIVATE_KEY", ""))
    account_id: str = field(default_factory=lambda: os.getenv("EXNESS_ACCOUNT_ID", ""))
    gateway: str = field(default_factory=lambda: os.getenv(
        "EXNESS_GATEWAY_URL", "https://api.exness.com"))
    symbol: str = field(default_factory=lambda: os.getenv("SYMBOL", "XAUUSD"))
    interval: int = field(default_factory=lambda: _env_int("INTERVAL", 5))
    tz_name: str = field(default_factory=lambda: os.getenv("TIMEZONE", "UTC"))
    dry_run: bool = field(default_factory=lambda: _env_bool("DRY_RUN", False))
    snapshot_poll_seconds: int = field(
        default_factory=lambda: _env_int("SNAPSHOT_POLL_SECONDS", 60))
    bootstrap_bars: int = field(
        default_factory=lambda: _env_int("BOOTSTRAP_BARS", 300))
    strategy: StrategyConfig = field(default_factory=lambda: StrategyConfig(
        round_step=_env_float("ROUND_STEP", 5.0),
        sweep_min=_env_float("SWEEP_MIN", 0.15),
        sweep_max=_env_float("SWEEP_MAX", 2.50),
        vol_mult=_env_float("VOL_MULT", 0.0),
        vol_lookback=_env_int("VOL_LOOKBACK", 20),
        wick_ratio=_env_float("WICK_RATIO", 0.4),
        min_wick_usd=_env_float("MIN_WICK_USD", 0.0),
        align_tol_usd=_env_float("ALIGN_TOL_USD", 0.30),
        require_first_color=_env_bool("REQUIRE_FIRST_COLOR", True),
        doji_body_ratio=_env_float("DOJI_BODY_RATIO", 0.10),
        min_body_usd=_env_float("MIN_BODY_USD", 0.8),
        atr_period=_env_int("ATR_PERIOD", 14),
        atr_min=_env_float("ATR_MIN", 0.80),
        atr_max=_env_float("ATR_MAX", 10.00),
        min_rr=_env_float("MIN_RR", 1.2),
        sl_buffer=_env_float("SL_BUFFER", 0.20),
        tp_flat=_env_float("TP_FLAT", 5.0),
        sl_flat=_env_float("SL_FLAT", 5.0),
        require_vwap_side=_env_bool("REQUIRE_VWAP_SIDE", False),
        require_sweep=_env_bool("REQUIRE_SWEEP", False),
        use_atr_filter=_env_bool("USE_ATR_FILTER", False),
        time_stop_bars=_env_int("TIME_STOP_BARS", 8),
        start_hour=_env_int("START_HOUR", 0),
        end_hour=_env_int("END_HOUR", 24),
        fixed_lot=_env_float("FIXED_LOT", 0.15),
        max_spread_usd=_env_float("MAX_SPREAD_USD", 0.60),
        max_trades_day=_env_int("MAX_TRADES_DAY", 0),  # 0 = no cap
    ))


def _parse_ts(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, tz=timezone.utc)
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _floor_bar(dt: datetime, interval: int) -> datetime:
    dt = dt.replace(second=0, microsecond=0)
    return dt - timedelta(minutes=dt.minute % interval)


def _find_number(obj, keys) -> float | None:
    """Depth-first search for the first numeric value under any of keys
    (case-insensitive). API field names vary; stay defensive."""
    wanted = {k.lower() for k in keys}
    if isinstance(obj, dict):
        for k, v in obj.items():
            if str(k).lower() in wanted and isinstance(v, (int, float)) \
                    and not isinstance(v, bool):
                return float(v)
        for v in obj.values():
            found = _find_number(v, keys)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for v in obj:
            found = _find_number(v, keys)
            if found is not None:
                return found
    return None


class Bot:
    def __init__(self, cfg: BotConfig):
        self.cfg = cfg
        self.tz = ZoneInfo(cfg.tz_name)
        self.client = ExnessClient(cfg.api_key, cfg.private_key,
                                   cfg.account_id, gateway=cfg.gateway)
        self.bars: list[Candle] = []
        self.cur: dict | None = None  # forming bar
        self.last_bid: float | None = None
        self.last_ask: float | None = None
        self.last_tick_at: float = 0.0
        self.position: dict | None = None
        self.trades_today = 0
        self.trades_day: datetime | None = None  # date (in tz) counted for
        self.point_digits = 2
        self.point = 0.01
        self.vol_min = 0.01
        self.vol_max = 200.0
        self.vol_step = 0.01
        self._stop = threading.Event()
        self._lock = threading.Lock()
        self._last_snapshot_at = 0.0
        self._snapshot_keys_logged = False

    # -- time helpers ------------------------------------------------------
    def _now_tz(self) -> datetime:
        return datetime.now(timezone.utc).astimezone(self.tz)

    def _day_start(self, dt: datetime) -> datetime:
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)

    # -- startup -------------------------------------------------------------
    def startup(self) -> None:
        cfg = self.cfg
        log.info("Starting XAU sweep bot: %s %dm lot=%s dry_run=%s",
                 cfg.symbol, cfg.interval, cfg.strategy.fixed_lot, cfg.dry_run)
        ap = self.client.discover_access_point()
        log.info("Access Point: %s", ap)
        acct = self.client.get_account()
        settings = acct.get("settings", {}) if isinstance(acct, dict) else {}
        log.info("Account %s ok (currency=%s leverage=%s)",
                 cfg.account_id, settings.get("currency"),
                 settings.get("leverage"))
        try:
            limits = self.client.get_limits()
            log.info("Limits loaded")
            self._max_candles = self._limits_max_candles(limits)
        except ExnessApiError as e:
            log.warning("Could not load limits (%s); using defaults", e)
            self._max_candles = 300
        instruments = self.client.get_instruments()
        if cfg.symbol not in instruments:
            # The Exness platform (Terminal/API) shows symbols WITHOUT the
            # MT suffix: gold is "XAUUSD", while MT4/MT5 cent accounts use
            # "XAUUSDc". Try the obvious variants before giving up, so a
            # wrong default does not crash-loop the deployment.
            for alt in ("XAUUSD", "XAUUSDc", "XAUUSDm"):
                if alt in instruments:
                    log.warning("Symbol %s not available; using %s instead",
                                cfg.symbol, alt)
                    cfg.symbol = alt
                    break
            else:
                gold_like = [s for s in instruments if "XAU" in s.upper()]
                raise SystemExit(
                    f"Instrument {cfg.symbol} is not available on this "
                    f"account. Gold-like symbols on this account: "
                    f"{gold_like or 'none'} "
                    f"(total instruments: {len(instruments)})")
        cond = self.client.get_instrument_condition(cfg.symbol)
        self._apply_condition(cond)
        self._bootstrap()
        self._count_trades_today()
        self._adopt_snapshot_position()
        telegram_notify.notify(telegram_notify.format_start(
            cfg.symbol, cfg.interval, cfg.strategy.fixed_lot,
            cfg.dry_run, cfg.account_id,
            cfg.strategy.tp_flat, cfg.strategy.sl_flat,
            cfg.strategy.max_trades_day,
            balance_usc=self._fetch_balance_usc()))
        log.info("Startup complete: %d closed bars, trades today=%d, "
                 "position=%s", len(self.bars), self.trades_today,
                 bool(self.position))

    def _limits_max_candles(self, limits: dict) -> int:
        try:
            for m in limits["limits"]["rest"]["methods"]:
                if m.get("api_operation_id") == "getCandleHistory":
                    return int(m["limits"]["max_candles_per_request"])
        except Exception:
            pass
        return 300

    def _apply_condition(self, cond: dict) -> None:
        self.point_digits = int(cond.get("point_digits", 2))
        self.point = 10 ** (-self.point_digits)
        for key, attr in (("volume_min", "vol_min"), ("volume_max", "vol_max"),
                          ("volume_step", "vol_step")):
            try:
                val = cond.get(key)
                if val is not None:
                    setattr(self, attr, float(val))
            except (TypeError, ValueError):
                pass
        trade_mode = str(cond.get("trade_mode", "")).lower()
        log.info("Instrument %s: digits=%d contract_size=%s "
                 "volume min/max/step=%s/%s/%s trade_mode=%s",
                 self.cfg.symbol, self.point_digits,
                 cond.get("contract_size"), self.vol_min, self.vol_max,
                 self.vol_step, trade_mode)
        waited = 0
        while "close" in trade_mode or "disable" in trade_mode:
            # XAUUSD on Exness has a daily break (~21:58-23:02 UTC in
            # winter): the instrument reports trading_disabled during it.
            # Wait for trading to resume instead of exiting, otherwise
            # Railway restarts the container every few seconds and the
            # repeated discovery calls hit the API rate limit (429).
            if waited == 0:
                log.warning(
                    "Instrument %s not tradable right now "
                    "(trade_mode=%s) - waiting for the market to reopen "
                    "(XAUUSD daily break is ~21:58-23:02 UTC, "
                    "~04:58-06:02 WIB)", self.cfg.symbol, trade_mode)
            elif waited % 1800 == 0:
                log.info("Still waiting for %s to become tradable "
                         "(%d min elapsed, trade_mode=%s)",
                         self.cfg.symbol, waited // 60, trade_mode)
            time.sleep(60)
            waited += 60
            try:
                cond = self.client.get_instrument_condition(self.cfg.symbol)
            except ExnessApiError as e:
                log.warning("Could not re-check instrument condition (%s)", e)
                continue
            trade_mode = str(cond.get("trade_mode", "")).lower()
        if waited:
            log.info("Instrument %s tradable again after %d min",
                     self.cfg.symbol, waited // 60)
        if cond.get("contract_size") is not None:
            log.info("Contract size: %s (cent account: 1 lot = 1 oz)",
                     cond.get("contract_size"))

    def _bootstrap(self) -> None:
        cfg = self.cfg
        n = min(cfg.bootstrap_bars, getattr(self, "_max_candles", 300))
        now = datetime.now(timezone.utc)
        # Normal lookback first (~25h for 300 M5 bars). After a weekend
        # or holiday that window can contain NO candles at all: gold
        # closes Fri ~21:58 UTC and reopens Sun ~23:02 UTC (~49h), and
        # this runs only after _apply_condition stops waiting for the
        # reopen, so a Saturday redeploy would otherwise start Monday
        # with zero history and stay signal-blocked for ~22 bars
        # (~110 min) while live ticks refill it. Retry with wider
        # windows until enough bars come back. Windows stay under the
        # API's 1000-candle range cap (82h of M5 = 984 slots); a wider
        # result is only accepted when it is longer AND at least as
        # fresh, so a truncated/oldest-first response can never
        # replace better bars, and a failed wider request keeps the
        # best result so far.
        windows_minutes = [(n + 5) * cfg.interval, 48 * 60, 72 * 60,
                           82 * 60]
        bars: list[Candle] = []
        for window in windows_minutes:
            if len(bars) >= n:
                break
            start = now - timedelta(minutes=window)
            try:
                raw = self.client.get_candles(
                    cfg.symbol, f"M{cfg.interval}", start, to_dt=now,
                    price_type="both")
            except ExnessApiError as e:
                log.warning("Bootstrap lookback %d min failed (%s); "
                            "keeping %d bars", window, e, len(bars))
                break
            fetched = []
            for item in raw:
                bar = self._parse_candle(item)
                if bar is None:
                    continue
                bar_start = _floor_bar(bar.time.astimezone(self.tz),
                                       cfg.interval)
                if bar_start + timedelta(minutes=cfg.interval) <= \
                        _floor_bar(self._now_tz(), cfg.interval):
                    fetched.append(Candle(time=bar_start, open=bar.open,
                                          high=bar.high, low=bar.low,
                                          close=bar.close,
                                          volume=bar.volume))
            fetched.sort(key=lambda b: b.time)
            if len(fetched) > len(bars) and (
                    not bars or fetched[-1].time >= bars[-1].time):
                if bars or window != windows_minutes[0]:
                    log.info("Bootstrap lookback widened to %d min: "
                             "%d closed bars", window, len(fetched))
                bars = fetched
        self.bars = bars[-500:]
        if len(self.bars) < self.cfg.strategy.vol_lookback + 2:
            log.warning(
                "Bootstrap returned only %d closed bars (need %d+); signals "
                "stay blocked until live ticks fill the history",
                len(self.bars), self.cfg.strategy.vol_lookback + 2)

    @staticmethod
    def _parse_candle(item: dict) -> Candle | None:
        try:
            t = _parse_ts(item.get("time"))
            if t is None:
                return None
            if isinstance(item.get("bid"), dict):  # CandleBidAsk
                side = item["bid"]
                o, h, l, c = (float(side["open"]), float(side["high"]),
                              float(side["low"]), float(side["close"]))
            else:
                o, h, l, c = (float(item["open"]), float(item["high"]),
                              float(item["low"]), float(item["close"]))
            return Candle(time=t, open=o, high=h, low=l, close=c,
                          volume=float(item.get("volume", 0) or 0))
        except (KeyError, TypeError, ValueError):
            return None

    def _count_trades_today(self) -> None:
        now = self._now_tz()
        day_start = self._day_start(now)
        if (now - day_start).total_seconds() < 60:
            # Day just started: the deals-history range would be empty
            # (from == to) and Exness rejects it with HTTP 400 code 3004
            # REQUEST_INVALID_TIME_RANGE. Nothing could have traded yet.
            self.trades_today = 0
            self.trades_day = day_start.date()
            log.info("Trades today (deals history): %d", self.trades_today)
            return
        try:
            items = self.client.get_deals_history(
                day_start, now, deal_type="open",
                instrument=self.cfg.symbol)
            self.trades_today = len(items)
            self.trades_day = day_start.date()
        except ExnessApiError as e:
            log.warning("Could not count today's trades (%s); starting at 0",
                        e)
            self.trades_today = 0
            self.trades_day = day_start.date()
        log.info("Trades today (deals history): %d", self.trades_today)

    # -- position state -------------------------------------------------------
    @staticmethod
    def _extract_positions(snapshot: dict) -> list[dict]:
        for key in ("positions", "open_positions", "items"):
            val = snapshot.get(key)
            if isinstance(val, list):
                out = []
                for item in val:
                    if isinstance(item, dict) and "position" in item:
                        item = item["position"]
                    if isinstance(item, dict):
                        out.append(item)
                return out
        return []

    def _adopt_snapshot_position(self) -> None:
        try:
            snap = self.client.get_snapshot()
        except ExnessApiError as e:
            log.warning("Snapshot failed at startup (%s); assuming flat", e)
            return
        if not self._snapshot_keys_logged:
            log.info("Snapshot keys: %s", sorted(snap.keys()))
            log.info("Account state: %s", snap.get("account_state"))
            self._snapshot_keys_logged = True
        for pos in self._extract_positions(snap):
            if str(pos.get("instrument")) != self.cfg.symbol:
                continue
            if str(pos.get("state", "open")) != "open":
                continue
            created = _parse_ts(pos.get("create_time"))
            open_bar = (_floor_bar(created.astimezone(self.tz),
                                   self.cfg.interval) if created else
                        _floor_bar(self._now_tz(), self.cfg.interval))
            self.position = {
                "position_id": str(pos.get("position_id")),
                "side": str(pos.get("direction", "")).lower(),
                "open_price": float(pos.get("open_price", 0) or 0),
                "volume": str(pos.get("volume", "")),
                "open_bar_start": open_bar,
            }
            log.info("Adopted open position %s %s @ %s (bar %s)",
                     self.position["position_id"], self.position["side"],
                     self.position["open_price"], open_bar)
            return

    def reconcile_snapshot(self) -> None:
        """Periodic check: did SL/TP close our position, or did a
        position appear that we do not track?"""
        try:
            snap = self.client.get_snapshot()
        except ExnessApiError as e:
            log.warning("Snapshot reconcile failed: %s", e)
            return
        mine = None
        for pos in self._extract_positions(snap):
            if str(pos.get("instrument")) != self.cfg.symbol:
                continue
            if str(pos.get("state", "open")) == "open":
                mine = pos
                break
        closed_id = None
        with self._lock:
            if self.position and not mine:
                log.info("Position %s no longer open (SL/TP hit)",
                         self.position["position_id"])
                closed_id = self.position["position_id"]
                self.position = None
            elif mine and not self.position:
                log.info("Found untracked open position %s; adopting",
                         mine.get("position_id"))
                created = _parse_ts(mine.get("create_time"))
                open_bar = (_floor_bar(created.astimezone(self.tz),
                                       self.cfg.interval) if created else
                            _floor_bar(self._now_tz(), self.cfg.interval))
                self.position = {
                    "position_id": str(mine.get("position_id")),
                    "side": str(mine.get("direction", "")).lower(),
                    "open_price": float(mine.get("open_price", 0) or 0),
                    "volume": str(mine.get("volume", "")),
                    "open_bar_start": open_bar,
                }
        if closed_id is not None:
            self._notify_close("TP / SL kena (posisi tutup oleh server)",
                               closed_id)

    # -- ticks / bars -----------------------------------------------------------
    def on_tick(self, msg: dict) -> None:
        try:
            if msg.get("instrument") != self.cfg.symbol:
                return
            bid = float(msg["bid"])
            ask = float(msg["ask"])
        except (KeyError, TypeError, ValueError):
            return
        ts = _parse_ts(msg.get("timestamp")) or datetime.now(timezone.utc)
        ts_tz = ts.astimezone(self.tz)
        bar_start = _floor_bar(ts_tz, self.cfg.interval)
        with self._lock:
            self.last_bid, self.last_ask = bid, ask
            self.last_tick_at = time.time()
            if self.cur is None:
                self.cur = {"time": bar_start, "open": bid, "high": bid,
                            "low": bid, "close": bid, "volume": 1}
                return
            if bar_start != self.cur["time"]:
                closed = Candle(time=self.cur["time"], open=self.cur["open"],
                                high=self.cur["high"], low=self.cur["low"],
                                close=self.cur["close"],
                                volume=float(self.cur["volume"]))
                self.cur = {"time": bar_start, "open": bid, "high": bid,
                            "low": bid, "close": bid, "volume": 1}
                self._on_bar_close(closed)
            else:
                self.cur["high"] = max(self.cur["high"], bid)
                self.cur["low"] = min(self.cur["low"], bid)
                self.cur["close"] = bid
                self.cur["volume"] += 1

    def on_event(self, msg: dict) -> None:
        # Transaction events: used to notice closes promptly; snapshot
        # polling is the reliable backstop, so this stays defensive.
        if msg.get("event_type") != "transaction_event":
            return
        payload = msg.get("payload") or msg
        positions = payload.get("positions") if isinstance(payload, dict) else None
        if not positions:
            return
        closed_id = None
        with self._lock:
            if not self.position:
                return
            for pos in positions:
                if str(pos.get("position_id")) == self.position["position_id"] \
                        and str(pos.get("state")) == "closed":
                    log.info("Transaction event: position %s closed",
                             self.position["position_id"])
                    closed_id = self.position["position_id"]
                    self.position = None
        if closed_id is not None:
            self._notify_close("TP / SL kena (posisi tutup oleh server)",
                               closed_id)

    # -- bar close: time stop first, then signal ------------------------------
    def _on_bar_close(self, closed: Candle) -> None:
        self.bars.append(closed)
        self.bars = self.bars[-500:]
        new_bar_start = closed.time + timedelta(minutes=self.cfg.interval)
        self._maybe_roll_day(new_bar_start)
        if self.position is not None:
            elapsed = bars_since_open(self.position["open_bar_start"],
                                      new_bar_start, self.cfg.interval)
            if elapsed >= self.cfg.strategy.time_stop_bars:
                log.info("Time stop: position open %d bars, closing",
                         elapsed)
                self._close_position("Time stop (8 bar, harga tidak jalan)")
            else:
                log.info("Scan %s C=%.2f - posisi terbuka (bar %d/%d)",
                         closed.time.strftime("%H:%M"), closed.close,
                         elapsed, self.cfg.strategy.time_stop_bars)
            return
        if self.last_bid is None or self.last_ask is None:
            log.info("Scan %s C=%.2f - nunggu tick harga",
                     closed.time.strftime("%H:%M"), closed.close)
            return
        spread_usd = self.last_ask - self.last_bid
        day_start = self._day_start(new_bar_start)
        sig = evaluate_signal(
            self.bars, day_start, self.last_bid, self.last_ask, spread_usd,
            new_bar_start.hour, self.trades_today, self.cfg.strategy)
        if sig is not None:
            self._open_signal(sig, new_bar_start)
        else:
            cfg = self.cfg.strategy
            atr = atr_wilder(self.bars, cfg.atr_period)
            avg_vol = avg_volume(self.bars, cfg.vol_lookback)
            rng = closed.high - closed.low
            if not (cfg.start_hour <= new_bar_start.hour < cfg.end_hour):
                reason = (f"di luar jam trading "
                          f"({cfg.start_hour:02d}:00-{cfg.end_hour:02d}:00 "
                          f"{self.cfg.tz_name})")
            elif spread_usd > cfg.max_spread_usd:
                reason = f"spread ${spread_usd:.2f} > ${cfg.max_spread_usd:.2f}"
            elif (cfg.max_trades_day > 0
                  and self.trades_today >= cfg.max_trades_day):
                reason = (f"max trade hari ini "
                          f"({self.trades_today}/{cfg.max_trades_day})")
            elif (cfg.use_atr_filter and atr is not None
                  and not (cfg.atr_min <= atr <= cfg.atr_max)):
                reason = (f"ATR {atr:.2f} di luar "
                          f"{cfg.atr_min:.2f}-{cfg.atr_max:.2f}")
            elif (avg_vol is not None
                  and closed.volume < cfg.vol_mult * avg_vol):
                reason = (f"volume kurang ({closed.volume:.0f} < "
                          f"{cfg.vol_mult}x avg {avg_vol:.0f})")
            elif len(self.bars) >= 3:
                c1, c2, c3 = self.bars[-3], self.bars[-2], self.bars[-1]
                cols = "".join("H" if b.close > b.open else
                               "M" if b.close < b.open else "D"
                               for b in (c1, c2, c3))
                align_b = abs(min(c2.open, c2.close)
                              - min(c3.open, c3.close))
                align_s = abs(max(c2.open, c2.close)
                              - max(c3.open, c3.close))
                lw2 = min(c2.open, c2.close) - c2.low
                lw3 = min(c3.open, c3.close) - c3.low
                uw2 = c2.high - max(c2.open, c2.close)
                uw3 = c3.high - max(c3.open, c3.close)
                reason = (f"nggak ada setup alignment (warna {cols}, "
                          f"sejajar bawah ${align_b:.2f} wick bwh "
                          f"${lw2:.2f}v${lw3:.2f}, sejajar atas "
                          f"${align_s:.2f} wick ats ${uw2:.2f}v${uw3:.2f})")
            else:
                reason = "history candle kurang"
            log.info("Scan %s C=%.2f - %s",
                     closed.time.strftime("%H:%M"), closed.close, reason)

    def _maybe_roll_day(self, now_tz: datetime) -> None:
        if self.trades_day != now_tz.date():
            log.info("New trading day, resetting trades-today counter")
            self.trades_day = now_tz.date()
            self._count_trades_today()

    # -- order execution --------------------------------------------------------
    def _open_signal(self, sig: Signal, open_bar_start: datetime) -> None:
        """Open a position for a signal.

        ``open_bar_start`` is the start of the bar during which the
        position opens (the bar after the signal bar) — it anchors the
        8-bar time stop. It comes from feed time, not wall-clock time,
        so the time stop stays correct even if the clock differs.
        """
        cfg = self.cfg
        lot = fixed_lot(cfg.strategy.fixed_lot, self.vol_min, self.vol_max,
                        self.vol_step)
        if lot <= 0:
            msg = (f"Lot {cfg.strategy.fixed_lot} di bawah minimum broker "
                   f"({self.vol_min}); sinyal dilewati")
            log.warning(msg)
            telegram_notify.notify(
                telegram_notify.format_reject(msg, cfg.symbol))
            return
        sl = round_price(sig.sl, self.point_digits)
        tp = round_price(sig.tp, self.point_digits)
        vol_str = f"{lot:.2f}".rstrip("0").rstrip(".") or "0"
        log.info("SIGNAL %s entry=%.2f sl=%.2f tp=%.2f risk=%.2f lot=%s",
                 sig.side, sig.entry_price, sl, tp, sig.risk, vol_str)
        if cfg.dry_run:
            log.info("[DRY RUN] would open %s %s %s SL %s TP %s",
                     sig.side, vol_str, cfg.symbol, sl, tp)
            self.position = {
                "position_id": "dry-run",
                "side": sig.side,
                "open_price": sig.entry_price,
                "volume": vol_str,
                "open_bar_start": open_bar_start,
            }
            self.trades_today += 1
            telegram_notify.notify(
                telegram_notify.format_entry(sig, lot, cfg.symbol,
                                            cfg.interval))
            return
        try:
            ack = self.client.open_position(
                cfg.symbol, sig.side, vol_str,
                stop_loss_price=f"{sl:.{self.point_digits}f}",
                take_profit_price=f"{tp:.{self.point_digits}f}",
                comment=BOT_COMMENT)
        except ExnessApiError as e:
            log.error("open_position failed: %s", e)
            telegram_notify.notify(telegram_notify.format_reject(
                f"Order gagal: {e.code or e}", cfg.symbol))
            return
        op_id = str(ack.get("operation_id", ""))
        log.info("Order ACK operation_id=%s, waiting for confirmation",
                 op_id)
        result = self.client.wait_for_operation(op_id, timeout=30)
        status = result.get("status")
        if status != "confirmed":
            log.error("Order not confirmed: %s (%s)", status,
                      result.get("error_message") or result.get("error_code"))
            log.info("Balance at reject: %s USC", self._fetch_balance_usc())
            try:
                snap = self.client.get_snapshot()
                log.info("Account state at reject: %s",
                         snap.get("account_state"))
            except Exception as e:
                log.warning("Snapshot at reject failed: %s", e)
            telegram_notify.notify(telegram_notify.format_reject(
                f"Order tidak terkonfirmasi: {status}", cfg.symbol))
            # It may still have opened: reconcile immediately.
            self.reconcile_snapshot()
            return
        self.position = {
            "position_id": self._find_our_position_id() or op_id,
            "side": sig.side,
            "open_price": sig.entry_price,
            "volume": vol_str,
            "open_bar_start": open_bar_start,
        }
        self.trades_today += 1
        log.info("Position opened: %s", self.position["position_id"])
        telegram_notify.notify(
            telegram_notify.format_entry(sig, lot, cfg.symbol, cfg.interval))

    def _find_our_position_id(self) -> str | None:
        try:
            snap = self.client.get_snapshot()
        except ExnessApiError:
            return None
        for pos in self._extract_positions(snap):
            if str(pos.get("instrument")) == self.cfg.symbol and \
                    str(pos.get("state", "open")) == "open":
                return str(pos.get("position_id"))
        return None

    # -- close notification (TP/SL + remaining balance) ----------------------
    def _fetch_balance_usc(self) -> float | None:
        try:
            acct = self.client.get_account()
        except Exception as e:  # never let a notif break trading
            log.warning("Balance fetch failed: %s", e)
            return None
        return _find_number(acct, ("balance", "equity", "free_margin",
                                   "margin_free", "available_balance"))

    def _fetch_close_pnl_usc(self, pos_id) -> float | None:
        try:
            now = datetime.now(timezone.utc)
            items = self.client.get_deals_history(
                now - timedelta(hours=6), now, deal_type="close",
                instrument=self.cfg.symbol)
        except Exception as e:
            log.warning("Close-deal fetch failed: %s", e)
            return None
        for deal in items:
            deal_pos = None
            for key in ("position_id", "positionId", "position"):
                if isinstance(deal, dict) and deal.get(key) is not None:
                    deal_pos = str(deal[key])
                    break
            if deal_pos is not None and deal_pos == str(pos_id):
                return _find_number(deal, ("profit", "pnl",
                                           "realized_pnl", "net_profit"))
        return None

    def _notify_close(self, reason: str, pos_id, kind: str | None = None):
        pnl = self._fetch_close_pnl_usc(pos_id) if pos_id else None
        if kind is None and pnl is not None:
            kind = "tp" if pnl > 0 else "sl" if pnl < 0 else None
        balance = self._fetch_balance_usc()
        log.info("Close notify: kind=%s pnl_usc=%s balance_usc=%s",
                 kind, pnl, balance)
        telegram_notify.notify(telegram_notify.format_close(
            reason, self.cfg.symbol, pnl_usc=pnl,
            balance_usc=balance, kind=kind))

    def _close_position(self, reason: str) -> None:
        if self.position is None:
            return
        pos_id = self.position["position_id"]
        side = self.position["side"]
        if self.cfg.dry_run or pos_id == "dry-run":
            log.info("[DRY RUN] would close position (%s)", reason)
            self.position = None
            telegram_notify.notify(
                telegram_notify.format_close(reason, self.cfg.symbol))
            return
        try:
            ack = self.client.close_position(pos_id)
            op_id = str(ack.get("operation_id", ""))
            result = self.client.wait_for_operation(op_id, timeout=30)
            log.info("Close %s: %s", pos_id, result.get("status"))
            if result.get("status") != "confirmed":
                # Not closed (yet): keep tracking the position so the
                # next bar retries the time stop and no second entry
                # opens on top of it. Reconcile will clear it if the
                # server closed it anyway (TP/SL).
                log.error("Close %s not confirmed (%s); position kept",
                          pos_id, result.get("status"))
                telegram_notify.notify(telegram_notify.format_reject(
                    f"Close posisi belum terkonfirmasi "
                    f"({result.get('status')}); bot tetap pegang posisi "
                    f"dan coba lagi bar berikutnya", self.cfg.symbol))
                return
        except ExnessApiError as e:
            log.error("close_position failed: %s; position kept", e)
            telegram_notify.notify(telegram_notify.format_reject(
                f"Close posisi gagal: {e}; bot tetap pegang posisi "
                f"dan coba lagi bar berikutnya", self.cfg.symbol))
            return
        self.position = None
        self._notify_close(reason, pos_id, kind="time")

    # -- main loop ---------------------------------------------------------------
    def run(self) -> None:
        self.startup()
        ticks_ws = ExnessWS(
            self.client,
            f"/v1/server-events/accounts/{self.cfg.account_id}/ws/ticks",
            {"event": "ticks", "instruments": [self.cfg.symbol]},
            self.on_tick, name="ticks")
        events_ws = ExnessWS(
            self.client,
            f"/v1/server-events/accounts/{self.cfg.account_id}/ws/events",
            {"event": "transactions"},
            self.on_event, name="events")
        ticks_ws.start()
        events_ws.start()
        log.info("WebSocket threads started; entering main loop")
        try:
            while not self._stop.is_set():
                now = time.time()
                if now - self._last_snapshot_at >= self.cfg.snapshot_poll_seconds:
                    self._last_snapshot_at = now
                    self.reconcile_snapshot()
                if self.last_tick_at and now - self.last_tick_at > 300:
                    log.warning("No ticks for %.0fs; WS may be down "
                                "(auto-reconnect active)",
                                now - self.last_tick_at)
                    self.last_tick_at = now  # do not spam every second
                self._stop.wait(timeout=5)
        finally:
            ticks_ws.stop()
            events_ws.stop()
            log.info("Bot stopped")

    def stop(self) -> None:
        self._stop.set()


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        stream=sys.stdout,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S")
    cfg = BotConfig()
    missing = [n for n, v in (
        ("EXNESS_API_KEY", cfg.api_key),
        ("EXNESS_PRIVATE_KEY", cfg.private_key),
        ("EXNESS_ACCOUNT_ID", cfg.account_id)) if not v]
    if missing:
        log.error("Missing required environment variables: %s",
                  ", ".join(missing))
        return 2
    bot = Bot(cfg)

    def _sig(*_a):
        log.info("Shutdown signal received")
        bot.stop()

    signal.signal(signal.SIGINT, _sig)
    signal.signal(signal.SIGTERM, _sig)
    try:
        bot.run()
    except SystemExit as e:
        log.error("Startup failed: %s", e)
        return 1
    except ExnessApiError as e:
        log.error("Exness API error, exiting: %s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
