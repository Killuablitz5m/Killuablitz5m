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

import json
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
from strategy import (Candle, Signal, StrategyConfig, adaptif_diagnostics,
                      agent_diagnostics, atr_wilder, avg_volume,
                      bars_since_open, ema_smc_diagnostics,
                      ema_smc_fractal_diagnostics, evaluate_adaptif_signal,
                      evaluate_agent_signal, evaluate_ema_smc_fractal_signal,
                      evaluate_ema_smc_signal, evaluate_signal,
                      evaluate_snr_vwap_signal, fixed_lot, ibnu_lock_offset,
                      lock_exit_hit, round_price, snr_vwap_diagnostics,
                      step_lock_offset)
import chart_card
import telegram_notify
from juara_strategy import (JUARA_SCOUTS, evaluate_juara_signal,
                            juara_diagnostics, lock_offset as juara_lock_offset)
from target300_strategy import (
    TARGET300_DAILY_TARGET_USC, TARGET300_LOCK_BY_SCOUT,
    TARGET300_LOCK_STYLES, TARGET300_MIN_HISTORY, TARGET300_SCOUT_NAMES,
    evaluate_target300_signal,
    lock_offset as target300_lock_offset, target300_diagnostics)

log = logging.getLogger("xau-sweep.bot")

BOT_COMMENT = "xau-agent-ema-smc-fractal-v1"
# Adaptif positions carry their own comment so a restart that lost
# position_state.json (Railway redeploy) can still prove the open
# position is ours and reconstruct the Ibnu lock (see
# _tracked_position). Without the comment match we never guess.
BOT_COMMENT_ADAPTIF = "xau-agent-ema-smc-fractal-adaptif-v1"
ADAPTIF_STRATEGY = "ema_smc_fractal_adaptif"
JUARA_STRATEGY = "juara6000"
BOT_COMMENT_JUARA_PREFIX = "xau-juara6000-"
JUARA_SCOUT_NAMES = tuple(s[0] for s in JUARA_SCOUTS)
JUARA_LOCK_BY_SCOUT = {s[0]: s[5] for s in JUARA_SCOUTS}
# Display "Need Money For XAU"; nama modul target300_strategy internal.
NEED_MONEY_STRATEGY = "need_money_for_xau"
BOT_COMMENT_NEED_MONEY_PREFIX = "xau-need-money-for-xau-"
NEED_MONEY_SCOUT_NAMES = TARGET300_SCOUT_NAMES
NEED_MONEY_LOCK_BY_SCOUT = TARGET300_LOCK_BY_SCOUT
WIB = ZoneInfo("Asia/Jakarta")
# Agent position state (scout/R/lock) persisted next to the process so
# a restart can resume step-lock on OUR position. A Railway redeploy
# resets the container filesystem; then the position is adopted as
# unknown and managed broker-TP/SL only (see _adopt_snapshot_position).
POSITION_STATE_PATH = os.getenv("POSITION_STATE_PATH",
                                "position_state.json")
# PnL-card wallpaper sent by the owner via Telegram. Lives in the
# container filesystem: survives restarts of the process, but a
# Railway redeploy resets it to the default card background.
WALLPAPER_PATH = os.getenv("PNL_WALLPAPER_PATH", "pnl_wallpaper.jpg")
# Profit calendar counts trading history from this date only
# (user request 2026-12-18: "dari 15 Desember aja").
HISTORY_START = datetime(2026, 12, 15, tzinfo=ZoneInfo("Asia/Jakarta"))
# Consecutive snapshots (60s poll) that must miss a tracked position
# before reconcile believes it closed, absent a matching close deal.
MISSING_SNAPSHOT_LIMIT = 3
# How long a declared-closed agent position can reappear and still
# resume its scout/lock/time-stop management.
REAPPEAR_RESTORE_SECONDS = 1800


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
        default_factory=lambda: _env_int("BOOTSTRAP_BARS", 900))
    dashboard_enabled: bool = field(
        default_factory=lambda: _env_bool("DASHBOARD_ENABLED", True))
    dashboard_port: int = field(
        default_factory=lambda: _env_int("PORT", 8080))
    dashboard_public_url: str = field(
        default_factory=lambda: os.getenv("DASHBOARD_PUBLIC_URL", ""))
    dashboard_secret: str = field(
        default_factory=lambda: os.getenv("DASHBOARD_SECRET", ""))
    # need_money_for_xau (default, display "Need Money For XAU") |
    # juara6000 (revert) | ema_smc_fractal_adaptif (revert) |
    # ema_smc_fractal | ema_smc | snr_vwap | agent_ws | alignment
    # PERINGATAN: variabel STRATEGY lama di Railway menimpa default ini.
    strategy_name: str = field(default_factory=lambda: os.getenv(
        "STRATEGY", "need_money_for_xau").strip().lower())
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
        ema_smc_atr_period=_env_int("ATR_LEN", 12),
        ema_smc_tp_offset_usd=_env_float("TP_OFFSET_USD", 0.5),
        atr_min=_env_float("ATR_MIN", 0.80),
        atr_max=_env_float("ATR_MAX", 10.00),
        min_rr=_env_float("MIN_RR", 1.2),
        sl_buffer=_env_float("SL_BUFFER", 0.20),
        tp_flat=_env_float("TP_FLAT", 5.0),
        sl_flat=_env_float("SL_FLAT", 5.5),
        require_vwap_side=_env_bool("REQUIRE_VWAP_SIDE", False),
        require_sweep=_env_bool("REQUIRE_SWEEP", False),
        use_atr_filter=_env_bool("USE_ATR_FILTER", False),
        time_stop_bars=_env_int("TIME_STOP_BARS", 0),
        start_hour=_env_int("START_HOUR", 0),
        end_hour=_env_int("END_HOUR", 24),
        fixed_lot=_env_float("FIXED_LOT", 0.1),
        max_spread_usd=_env_float("MAX_SPREAD_USD", 0.60),
        max_trades_day=_env_int("MAX_TRADES_DAY", 0),  # 0 = no cap
    ))


def _parse_ts(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        if value > 1e12:  # epoch milliseconds
            value = value / 1000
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
            if str(k).lower() in wanted and not isinstance(v, bool):
                if isinstance(v, (int, float)):
                    return float(v)
                if isinstance(v, str):
                    try:
                        return float(v.replace(",", ""))
                    except ValueError:
                        pass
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


def _brand_for(scout=None, reason=None, strategy_name=None) -> str:
    """Brand kartu/chart dari identitas posisi/sinyal, bukan lock
    style (keltnerbo ibnu_kecil ada di juara DAN need-money)."""
    reason = str(reason or "")
    if strategy_name == NEED_MONEY_STRATEGY or \
            reason.startswith("need-money-for-xau-") or scout in (
                "premiumdiscount", "stochastic", "snrbreakout",
                "retest", "ifvg"):
        return "NEED MONEY FOR XAU"
    if strategy_name == JUARA_STRATEGY or \
            reason.startswith("juara6000-") or scout in (
                "awesomeosc", "rangebreakout", "vpvaluearea"):
        return "XAU JUARA6000"
    if strategy_name == ADAPTIF_STRATEGY or scout == "adaptif-adopted":
        return "XAU ADAPTIF BEBAS"
    if scout == "keltnerbo":
        return "NEED MONEY FOR XAU"  # default strategi sekarang
    return "NEED MONEY FOR XAU"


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
        # False-close guard (2026-12-23 incident): a snapshot taken
        # ~1s after entry did not contain the just-opened position
        # (broker eventual consistency), and reconcile declared it
        # SL-closed, sent a phantom PnL from an older deal, deleted
        # the saved state, then re-adopted the same position as
        # unknown with step-lock OFF. A position is only declared
        # closed after MISSING_SNAPSHOT_LIMIT consecutive snapshots
        # without it, or immediately when a close deal matching its
        # position_id exists. _last_agent_position lets a position
        # that reappears after a declared close resume agent
        # management (scout/lock/time-stop) instead of unknown.
        self._missing_snapshot_count = 0
        self._last_agent_position: tuple[dict, float] | None = None
        self.started_at = time.time()
        self.last_bar_time: datetime | None = None
        self._dashboard_server = None
        self._lock_thread_running = False
        self._exit_bar_override: datetime | None = None
        # Chief rule from the Python backtest: no re-entry on the bar
        # where the previous position exited (audit 2026-12-18:
        # same-bar re-entry cost -1,918 USC vs backtest). Persisted
        # in the position state file so a restart mid-bar keeps it.
        self.last_exit_bar: datetime | None = None
        # targetStop Need Money For XAU: cache realized PnL close
        # deals per tanggal WIB (date, usc); diinvalidasi saat close
        # terkonfirmasi + rollover, di-refresh startup/scan pertama.
        self._daily_realized_cache: tuple | None = None
        self._daily_realized_fail_at: float = 0.0
        saved = self._load_position_state()
        if saved and saved.get("last_exit_bar"):
            self.last_exit_bar = _parse_ts(saved["last_exit_bar"])

    def dashboard_state(self) -> dict:
        """Thread-safe snapshot of bot state for the read-only web dashboard."""
        lock = getattr(self, "_lock", None)
        if lock is not None:
            lock.acquire()
        try:
            return {
                "client": getattr(self, "client", None),
                "account_id": self.cfg.account_id,
                "symbol": self.cfg.symbol,
                "interval": self.cfg.interval,
                "dry_run": self.cfg.dry_run,
                "strategy_name": self.cfg.strategy_name,
                "strategy_cfg": self.cfg.strategy,
                "bars": list(getattr(self, "bars", []) or []),
                "cur": dict(self.cur) if getattr(self, "cur", None) else None,
                "last_bid": getattr(self, "last_bid", None),
                "last_ask": getattr(self, "last_ask", None),
                "last_tick_at": getattr(self, "last_tick_at", 0.0),
                "last_bar_time": getattr(self, "last_bar_time", None),
                "position": dict(self.position) if getattr(self, "position", None) else None,
                "trades_today": getattr(self, "trades_today", 0),
                "started_at": getattr(self, "started_at", time.time()),
                "point_digits": getattr(self, "point_digits", 2),
                "vol_min": getattr(self, "vol_min", 0.01),
                "vol_max": getattr(self, "vol_max", 200.0),
                "vol_step": getattr(self, "vol_step", 0.01),
            }
        finally:
            if lock is not None:
                lock.release()

    # -- time helpers ------------------------------------------------------
    def _now_tz(self) -> datetime:
        return datetime.now(timezone.utc).astimezone(self.tz)

    def _day_start(self, dt: datetime) -> datetime:
        return dt.replace(hour=0, minute=0, second=0, microsecond=0)

    # -- startup -------------------------------------------------------------
    def startup(self) -> None:
        cfg = self.cfg
        if cfg.strategy_name not in ("need_money_for_xau", "juara6000",
                                     "ema_smc_fractal_adaptif",
                                     "ema_smc_fractal", "ema_smc",
                                     "snr_vwap", "agent_ws", "alignment"):
            log.warning("STRATEGY=%r tidak dikenal; pakai juara6000",
                        cfg.strategy_name)
            cfg.strategy_name = "juara6000"
        if cfg.strategy_name in ("need_money_for_xau", "juara6000",
                                 "ema_smc_fractal_adaptif"):
            # Setting inti dari code defaults, BUKAN Railway Variables:
            # variabel lama yang nyangkut tidak boleh diam-diam
            # mengubah lot/spread cap/history strategi ini.
            if cfg.strategy.fixed_lot != 0.10:
                log.warning("FIXED_LOT=%s diabaikan untuk %s; "
                            "lot final 0.10 (code default)",
                            cfg.strategy.fixed_lot,
                            cfg.strategy_name)
                cfg.strategy.fixed_lot = 0.10
            if cfg.strategy.max_spread_usd != 0.60:
                log.warning("MAX_SPREAD_USD=%s diabaikan untuk %s; "
                            "spread cap $0.60 (code default)",
                            cfg.strategy.max_spread_usd,
                            cfg.strategy_name)
                cfg.strategy.max_spread_usd = 0.60
            if cfg.bootstrap_bars < 900:
                log.warning("BOOTSTRAP_BARS=%d diabaikan untuk %s; "
                            "history target 900 bar (EMA200/regime "
                            "warmup)", cfg.bootstrap_bars,
                            cfg.strategy_name)
                cfg.bootstrap_bars = 900
        log.info("Starting XAU bot: strategy=%s %s %dm lot=%s dry_run=%s",
                 cfg.strategy_name, cfg.symbol, cfg.interval,
                 cfg.strategy.fixed_lot, cfg.dry_run)
        if cfg.strategy_name == "ema_smc_fractal_adaptif":
            s = cfg.strategy
            log.info(
                "Agent gates ADAPTIF BEBAS: history>=%d bars "
                "(bootstrap target %d), spread<=$%.2f, 1 posisi, "
                "re-entry diblokir di bar exit yang sama "
                "(blocker=reentry-same-bar), tie SMC>EMA>FRACTAL, "
                "EMA%d/%d cross + filter EMA%d SL %.1fxATR%d TP %.1fR "
                "tanpa time stop, SMC CHoCH swing%d tanpa filter "
                "SL %.1fxATR%d TP %.1fR time stop %d bar, FRACTAL "
                "Drift rebuild len%d dim%d drift%d disp%.1f press%d "
                "thr%.1f prot%.1f impulse%.2f + filter EMA%d "
                "SL %.1fxATR%d TP %.1fR time stop %d bar, TP dimajukan "
                "$%.2f, lock Ibnu $6->$5 $10->$9 $15->$14 $20->$19 "
                "$25->$24 (level aktif hanya lock<TP distance), gate "
                "regime: BRUTAL atr_ratio>=%.1f semua scout, "
                "COMPRESSION width_ratio<=%.2f block total, TREND "
                "ADX>=%.0f & |slope EMA200|>=%.1f hanya EMA+Fractal, "
                "SIDEWAYS hanya EMA+SMC; lot final %.2f code default, "
                "TANPA alignment/jam trading/max-trade/ATR filter",
                s.adaptif_min_history_bars, cfg.bootstrap_bars,
                s.max_spread_usd,
                s.adaptif_ema_fast, s.adaptif_ema_slow,
                s.adaptif_ema_filter, s.adaptif_ema_sl_atr_mult,
                s.adaptif_ema_atr_period, s.adaptif_ema_tp_rr,
                s.adaptif_smc_swing, s.adaptif_smc_sl_atr_mult,
                s.adaptif_smc_atr_period, s.adaptif_smc_tp_rr,
                s.adaptif_smc_time_stop_bars,
                s.adaptif_fractal_length, s.adaptif_fractal_dim_smooth,
                s.adaptif_fractal_drift_lb, s.adaptif_fractal_disp_w,
                s.adaptif_fractal_press_smooth,
                s.adaptif_fractal_base_thr,
                s.adaptif_fractal_protection,
                s.adaptif_fractal_impulse_atr, s.adaptif_ema_filter,
                s.adaptif_fractal_sl_atr_mult,
                s.adaptif_fractal_exit_atr_period,
                s.adaptif_fractal_tp_rr,
                s.adaptif_fractal_time_stop_bars,
                s.adaptif_tp_offset_usd,
                s.adaptif_brutal_atr_ratio,
                s.adaptif_compression_width_ratio,
                s.adaptif_trend_adx_min, s.adaptif_trend_slope_min,
                s.fixed_lot)
        if cfg.strategy_name == "need_money_for_xau":
            log.info(
                "Agent gates NEED MONEY FOR XAU: history>=%d bars "
                "(bootstrap target %d), spread<=$%.2f, 1 posisi, "
                "re-entry diblokir di bar exit yang sama, tie "
                "PREMIUMDISCOUNT>STOCHASTIC>SNRBREAKOUT>RETEST>IFVG>"
                "KELTNERBO, mask regime BRUTAL+TREND+SIDEWAYS "
                "(COMPRESSION diblok total), targetStop entry diblok "
                "bila realized PnL close deals tanggal WIB bar sinyal "
                ">= %.0f USC (semua deals akun hari itu termasuk "
                "manual ikut dihitung; floating tidak), SL/TP/TS/lock: "
                "PremiumDiscount range100+EMA200 2.5ATR14/1.5R/24 "
                "R_super, Stochastic 14,3 OB/OS+ADX20 1.75/3R/6 "
                "P3_1.5_0.5, SNRBreakout swing8+session 1.0/5R/6 "
                "R_super, Retest N20+EMA200 3.0/4R/96 P4.5_1.5_1, "
                "iFVG-full confirm+sweep 2.5/4R/24 W5_3_0.5, "
                "KeltnerBO KC20x2+confluence3 2.5/2R/12 ibnu_kecil, "
                "TP dimajukan $0.50; lot final 0.10 code default",
                TARGET300_MIN_HISTORY, cfg.bootstrap_bars,
                cfg.strategy.max_spread_usd,
                TARGET300_DAILY_TARGET_USC)
        if cfg.strategy_name == "juara6000":
            log.info(
                "Agent gates JUARA6000: history>=261 bars (bootstrap "
                "target %d), spread<=$%.2f, 1 posisi, re-entry diblokir "
                "di bar exit yang sama, tie AWESOMEOSC>KELTNERBO>"
                "RANGEBREAKOUT>VPVALUEAREA, confluence3 (family lain "
                "searah bar ini/3 bar sebelumnya) untuk 3 scout pertama, "
                "VP POC200+filter EMA200, SL/TP/TS: AO 2.0ATR14/4R/96, "
                "Keltner 2.5/2R/48, Range 2.5/4R/48, VP 2.5/3R/96, "
                "TP dimajukan $0.50, lock tick ibnu_super "
                "$2->$1 $3->$2 $4->$3 $6->$5 $8->$7 $12->$10 $18->$15 "
                "(Keltner ibnu_kecil $3->$2 $5->$4 $7->$6 $10->$9 "
                "$15->$14; level aktif hanya lock<TP distance), gate "
                "regime: AO TREND+BRUTAL, Keltner semua kecuali "
                "COMPRESSION, Range+VP SIDEWAYS+BRUTAL, COMPRESSION "
                "block total; lot final 0.10 code default",
                cfg.bootstrap_bars, cfg.strategy.max_spread_usd)
        if cfg.strategy_name == "ema_smc_fractal":
            s = cfg.strategy
            log.info(
                "Agent gates: history>=%d bars, spread<=$%.2f, 1 posisi, "
                "re-entry diblokir di bar exit yang sama "
                "(blocker=reentry-same-bar), tie EMA>SMC>FRACTAL, "
                "EMA%d/%d cross SL %.1fxATR%d TP %.1fR tanpa time stop, "
                "SMC CHoCH swing%d SL %.1fxATR%d TP %.1fR time stop %d "
                "bar, FRACTAL Drift rebuild len%d dim%d drift%d disp%.1f "
                "press%d thr%.1f prot%.1f impulse%.2f SL %.1fxATR%d "
                "TP %.1fR time stop %d bar, TP dimajukan $%.2f (offset "
                "spread), TANPA step-lock/alignment/jam trading/max-trade/"
                "ATR filter; lot dari FIXED_LOT=%.2f",
                s.ema_smc_min_history_bars, s.max_spread_usd,
                s.ema_fast, s.ema_slow, s.ema_sl_atr_mult,
                s.ema_smc_atr_period, s.ema_tp_rr,
                s.ema_smc_swing, s.ema_smc_sl_atr_mult,
                s.ema_smc_atr_period, s.ema_smc_tp_rr,
                s.ema_smc_time_stop_bars,
                s.fractal_length, s.fractal_dim_smooth, s.fractal_drift_lb,
                s.fractal_disp_w, s.fractal_press_smooth, s.fractal_base_thr,
                s.fractal_protection, s.fractal_impulse_atr,
                s.fractal_sl_atr_mult, s.ema_smc_atr_period,
                s.fractal_tp_rr, s.fractal_time_stop_bars,
                s.ema_smc_tp_offset_usd, s.fixed_lot)
        if cfg.strategy_name == "ema_smc":
            s = cfg.strategy
            log.info(
                "Agent gates: history>=%d bars, spread<=$%.2f, 1 posisi, "
                "re-entry diblokir di bar exit yang sama "
                "(blocker=reentry-same-bar), tie EMA menang atas SMC, "
                "EMA%d/%d cross SL %.1fxATR%d TP %.1fR tanpa time stop, "
                "SMC CHoCH swing%d SL %.1fxATR%d TP %.1fR time stop %d "
                "bar, TP dimajukan $%.2f (offset spread), TANPA step-lock/alignment/jam trading/max-trade/"
                "ATR filter; lot dari FIXED_LOT=%.2f",
                s.ema_smc_min_history_bars, s.max_spread_usd,
                s.ema_fast, s.ema_slow, s.ema_sl_atr_mult,
                s.ema_smc_atr_period, s.ema_tp_rr,
                s.ema_smc_swing, s.ema_smc_sl_atr_mult,
                s.ema_smc_atr_period, s.ema_smc_tp_rr,
                s.ema_smc_time_stop_bars, s.ema_smc_tp_offset_usd,
                s.fixed_lot)
        if cfg.strategy_name == "snr_vwap":
            s = cfg.strategy
            log.info(
                "Agent gates: history>=%d bars, spread<=$%.2f, 1 posisi, "
                "re-entry diblokir di bar exit yang sama "
                "(blocker=reentry-same-bar), "
                "SNR swing%d SL %.1fxATR TP %.1fR time stop %d bar, "
                "VWAP reclaim harian WIB SL %.1fxATR TP %.1fR tanpa "
                "time stop, TANPA step-lock/alignment/jam trading/"
                "max-trade/ATR filter; volume VWAP live = tick count "
                "Exness (backtest OANDA, bisa divergen)",
                s.snr_vwap_min_history_bars, s.max_spread_usd,
                s.snr_swing, s.snr_sl_atr_mult, s.snr_tp_rr,
                s.snr_time_stop_bars, s.vwap_sl_atr_mult, s.vwap_tp_rr)
        if cfg.strategy_name == "agent_ws":
            s = cfg.strategy
            log.info(
                "Agent gates: history>=%d bars, spread<=$%.2f, 1 posisi, "
                "Wyckoff range%d vol%.1fx, SMC swing%d, SL %.1fxATR "
                "TP %.1fR, SMC time stop %d bar, step-lock +1R BE "
                "+1.5R lock +0.5R; TANPA jam trading/max-trade/ATR "
                "filter/alignment gates",
                s.agent_min_history_bars, s.max_spread_usd,
                s.agent_range_bars, s.agent_vol_mult, s.agent_swing,
                s.agent_sl_atr_mult, s.agent_tp_rr,
                s.agent_smc_time_stop_bars)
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
        if cfg.strategy_name == "need_money_for_xau":
            # Refresh cache targetStop saat startup (restart-safe:
            # dihitung ulang dari broker close deals hari WIB ini).
            self._daily_realized_usc(datetime.now(WIB))
        self._adopt_snapshot_position()
        telegram_notify.set_commands()
        telegram_notify.notify(telegram_notify.format_start(
            cfg.symbol, cfg.interval, cfg.strategy.fixed_lot,
            cfg.dry_run, cfg.account_id,
            cfg.strategy.tp_flat, cfg.strategy.sl_flat,
            cfg.strategy.max_trades_day,
            balance_usc=self._fetch_balance_usc(),
            strategy_name=cfg.strategy_name))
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
        adaptif = cfg.strategy_name in ("need_money_for_xau", "juara6000",
                                        "ema_smc_fractal_adaptif")
        cap = max(1, getattr(self, "_max_candles", 300))
        # Adaptif needs a long warmup (EMA200 seeded on first close,
        # SMA100(ATR14), SMA50(width20), ADX14): target 900 bars
        # (~3.1 hari M5) so the EMA200 seed weight is negligible,
        # even when the per-request candle cap is smaller (chunked
        # older fetches below). Other strategies keep the old
        # min(bootstrap, cap) behaviour.
        n = max(cfg.bootstrap_bars, 900) if adaptif else min(
            cfg.bootstrap_bars, cap)
        now = datetime.now(timezone.utc)

        def fetch(start, end):
            raw = self.client.get_candles(
                cfg.symbol, f"M{cfg.interval}", start, to_dt=end,
                price_type="both")
            out = []
            for item in raw:
                bar = self._parse_candle(item)
                if bar is None:
                    continue
                bar_start = _floor_bar(bar.time.astimezone(self.tz),
                                       cfg.interval)
                if bar_start + timedelta(minutes=cfg.interval) <= \
                        _floor_bar(self._now_tz(), cfg.interval):
                    out.append(Candle(time=bar_start, open=bar.open,
                                      high=bar.high, low=bar.low,
                                      close=bar.close,
                                      volume=bar.volume))
            out.sort(key=lambda b: b.time)
            return out

        def merge(bars, extra):
            by_time = {b.time: b for b in bars}
            for b in extra:
                by_time.setdefault(b.time, b)
            return [by_time[t] for t in sorted(by_time)]

        # Normal lookback first. After a weekend/holiday that window
        # can contain NO candles: gold closes Fri ~21:58 UTC, reopens
        # Sun ~23:02 UTC (~49h), and this runs only after
        # _apply_condition stops waiting for the reopen. Retry wider
        # windows (under the API 1000-candle range cap, 82h M5=984
        # slots); a wider result is only accepted when longer AND at
        # least as fresh, so a truncated/oldest-first response can
        # never replace better bars.
        windows_minutes = [min((n + 5) * cfg.interval, 82 * 60),
                           48 * 60, 72 * 60, 82 * 60]
        bars: list[Candle] = []
        for window in windows_minutes:
            if len(bars) >= n:
                break
            try:
                fetched = fetch(now - timedelta(minutes=window), now)
            except ExnessApiError as e:
                log.warning("Bootstrap lookback %d min failed (%s); "
                            "keeping %d bars", window, e, len(bars))
                break
            if len(fetched) > len(bars) and (
                    not bars or fetched[-1].time >= bars[-1].time):
                if bars or window != windows_minutes[0]:
                    log.info("Bootstrap lookback widened to %d min: "
                             "%d closed bars", window, len(fetched))
                bars = fetched
        # Per-request cap smaller than target (e.g. 300 < 900): page
        # backwards in cap-sized windows ending at the oldest bar
        # held, merging contiguous history until the target is met.
        chunks = 0
        while len(bars) >= cap and len(bars) < n and chunks < 6:
            end = bars[0].time
            start = end - timedelta(minutes=(cap + 2) * cfg.interval)
            try:
                older = fetch(start, end)
            except ExnessApiError as e:
                log.warning("Bootstrap older chunk failed (%s); "
                            "keeping %d bars", e, len(bars))
                break
            merged = merge(bars, [b for b in older if b.time < end])
            chunks += 1
            if len(merged) == len(bars):
                break
            bars = merged
            log.info("Bootstrap older chunk %d: %d closed bars total",
                     chunks, len(bars))
        # Freshness guard: an oldest-first truncated response can
        # leave the newest bar hours old while the market is open.
        # Top up with a recent cap-sized window and merge.
        if bars and bars[-1].time < now - timedelta(hours=3):
            try:
                recent = fetch(
                    now - timedelta(minutes=(cap + 5) * cfg.interval),
                    now)
                merged = merge(bars, recent)
                if len(merged) > len(bars):
                    log.info("Bootstrap freshness top-up: %d -> %d bars",
                             len(bars), len(merged))
                    bars = merged
            except ExnessApiError as e:
                log.warning("Bootstrap freshness top-up failed (%s)", e)
        self.bars = bars[-1500:]
        need = (TARGET300_MIN_HISTORY
                if self.cfg.strategy_name == "need_money_for_xau"
                else 261 if self.cfg.strategy_name == "juara6000"
                else self.cfg.strategy.adaptif_min_history_bars
                if adaptif
                else self.cfg.strategy.ema_smc_min_history_bars
                if self.cfg.strategy_name in ("ema_smc", "ema_smc_fractal")
                else self.cfg.strategy.snr_vwap_min_history_bars
                if self.cfg.strategy_name == "snr_vwap"
                else self.cfg.strategy.agent_min_history_bars
                if self.cfg.strategy_name == "agent_ws"
                else self.cfg.strategy.vol_lookback + 2)
        if len(self.bars) < need:
            log.warning(
                "Bootstrap returned only %d closed bars (need %d+); signals "
                "stay blocked until live ticks fill the history",
                len(self.bars), need)
        else:
            log.info("Bootstrap history ok: %d closed bars (need %d+, "
                     "target %d), last bar %s", len(self.bars), need, n,
                     self.bars[-1].time if self.bars else None)
            if adaptif and len(self.bars) < 900:
                log.warning(
                    "Warmup adaptif %d/900 bar: EMA200/regime awal "
                    "belum se-identik backtest (seed lebih pendek); "
                    "makin panjang history makin konvergen",
                    len(self.bars))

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

    # -- agent position state persistence ---------------------------------
    def _save_position_state(self) -> None:
        pos = self.position
        try:
            state: dict = {}
            if pos and pos.get("agent_managed"):
                state = {k: pos.get(k) for k in (
                    "position_id", "side", "open_price", "volume", "tp",
                    "sl", "scout", "reason", "risk", "locked_offset",
                    "lock_mode", "sltp_order_id", "time_stop_bars",
                    "step_lock", "regime", "lock_style", "tp_dist",
                    "fav_max", "atr", "strategy_name")}
                state["open_bar_start"] = (
                    pos["open_bar_start"].isoformat()
                    if pos.get("open_bar_start") else None)
                state["open_time"] = (
                    pos["open_time"].isoformat()
                    if pos.get("open_time") else None)
            # last_exit_bar persists even when flat: it is the
            # same-bar re-entry block (see __init__). A stale value
            # is harmless — it only blocks its exact bar.
            exit_bar = getattr(self, "last_exit_bar", None)
            if exit_bar is not None:
                state["last_exit_bar"] = exit_bar.isoformat()
            if not state:
                if os.path.exists(POSITION_STATE_PATH):
                    os.remove(POSITION_STATE_PATH)
                return
            with open(POSITION_STATE_PATH, "w") as f:
                json.dump(state, f)
        except Exception as e:
            log.warning("Position state save failed: %s", e)

    def _record_exit_bar(self, exit_bar: datetime | None = None) -> None:
        """Record the bar on which the previous position exited.

        Entry is blocked on that bar's signal (blocker=
        reentry-same-bar) and allowed from the next bar, matching
        the Python backtest chief (signal_i <= last_exit rejected).
        Broker TP/SL exits are observed via snapshot/event during
        (or just after) the exit bar, so the current forming bar
        is recorded; if observation is late, the first flat scan
        is blocked instead — conservative, never looser than the
        backtest. Adopted-unknown positions count too."""
        bar = exit_bar or (getattr(self, "cur", None) or {}).get("time") \
            or getattr(self, "last_bar_time", None)
        if bar is None:
            try:
                bar = _floor_bar(self._now_tz(), self.cfg.interval)
            except Exception:
                bar = _floor_bar(datetime.now(timezone.utc),
                                 self.cfg.interval)
        self.last_exit_bar = _floor_bar(bar, self.cfg.interval)
        log.info("Exit bar tercatat %s: entry diblokir di bar ini "
                 "(blocker=reentry-same-bar), boleh lagi bar "
                 "berikutnya", self.last_exit_bar.strftime("%H:%M"))

    @staticmethod
    def _load_position_state() -> dict | None:
        try:
            with open(POSITION_STATE_PATH) as f:
                return json.load(f)
        except Exception:
            return None

    @staticmethod
    def _sltp_order_for(snapshot: dict, position_id: str) -> dict | None:
        """The position's SL/TP live on a separate active order of
        type 'sltp' linked by position_id (official Order schema)."""
        orders = snapshot.get("orders") if isinstance(snapshot, dict) \
            else None
        for order in orders or []:
            if not isinstance(order, dict):
                continue
            if str(order.get("order_type", "")).lower() != "sltp":
                continue
            if str(order.get("position_id")) != str(position_id):
                continue
            if str(order.get("state", "placed")).lower() in (
                    "placed", "pending_new"):
                return order
        return None

    def _tracked_position(self, pos: dict, open_bar,
                          snapshot: dict | None = None) -> dict:
        """Adopt a broker position. Agent management (step-lock /
        time stop) resumes ONLY when persisted state matches this
        position_id; otherwise it is adopted-unknown: broker TP/SL
        (read from its sltp order) stay untouched."""
        pos_id = str(pos.get("position_id"))
        sltp = self._sltp_order_for(snapshot or {}, pos_id)
        tracked = {
            "position_id": pos_id,
            "side": str(pos.get("direction", "")).lower(),
            "open_price": float(pos.get("open_price", 0) or 0),
            "volume": str(pos.get("volume", "")),
            "open_bar_start": open_bar,
            "open_time": _parse_ts(pos.get("create_time")),
            "tp": _find_number(sltp or pos, ("take_profit_price",
                                             "take_profit", "tp")),
            "sl": _find_number(sltp or pos, ("stop_loss_price",
                                             "stop_loss", "sl")),
            "sltp_order_id": (str(sltp.get("order_id"))
                              if sltp and sltp.get("order_id") else None),
            "scout": "unknown",
            "reason": "adopted",
            "risk": None,
            "locked_offset": None,
            "lock_mode": None,
            "time_stop_bars": 0,
            "step_lock": False,
            "agent_managed": False,
            "regime": "",
            "lock_style": "",
            "tp_dist": None,
            "fav_max": 0.0,
            "atr": None,
            "strategy_name": "",
        }
        saved = self._load_position_state()
        # Scout milik strategi mana pun yang dikenal: posisi juara
        # lama harus tetap ter-adopt (lock+TS+risk utuh) setelah
        # switch ke need_money_for_xau, dan sebaliknya saat revert.
        # Bukti kepemilikan = position_id persis cocok state file.
        own_scouts = (NEED_MONEY_SCOUT_NAMES + JUARA_SCOUT_NAMES
                      + ("ema", "smc", "fractal", "snr", "vwap",
                         "wyckoff"))
        if saved and str(saved.get("position_id")) == pos_id \
                and saved.get("scout") in own_scouts:
            for key in ("scout", "reason", "risk", "locked_offset",
                        "lock_mode", "time_stop_bars", "step_lock",
                        "regime", "lock_style", "tp_dist", "fav_max",
                        "atr", "strategy_name"):
                if saved.get(key) is not None:
                    tracked[key] = saved.get(key)
            tracked["sltp_order_id"] = (
                tracked["sltp_order_id"] or saved.get("sltp_order_id"))
            if saved.get("open_bar_start"):
                tracked["open_bar_start"] = _parse_ts(
                    saved["open_bar_start"]) or open_bar
            tracked["agent_managed"] = True
            log.info("Resumed agent position %s scout=%s R=%s lock=%s",
                     pos_id, tracked["scout"], tracked["risk"],
                     tracked["locked_offset"])
        if not tracked["agent_managed"]:
            # Same position reappearing after a declared close (the
            # 2026-12-23 false-close): the saved state was already
            # cleared and the snapshot may not carry our comment, so
            # restore management from the in-memory copy. Position
            # id must match exactly — never guess for foreign ids.
            last = getattr(self, "_last_agent_position", None)
            if last and str(last[0].get("position_id")) == pos_id \
                    and time.time() - last[1] <= REAPPEAR_RESTORE_SECONDS:
                for key in ("scout", "reason", "risk", "locked_offset",
                            "lock_mode", "time_stop_bars", "step_lock",
                            "regime", "lock_style", "tp_dist",
                            "fav_max", "atr", "open_bar_start",
                            "open_time", "strategy_name"):
                    if last[0].get(key) is not None:
                        tracked[key] = last[0].get(key)
                tracked["sltp_order_id"] = (
                    tracked["sltp_order_id"]
                    or last[0].get("sltp_order_id"))
                tracked["agent_managed"] = True
                tracked["reconstructed"] = True
                log.warning(
                    "Position %s reappeared after declared close; "
                    "agent management restored scout=%s lock=%s "
                    "(bukan adopted-unknown)", pos_id,
                    tracked["scout"], tracked.get("lock_style"))
        if tracked["agent_managed"] and (
                str(tracked.get("lock_style") or "").startswith("ibnu")
                or tracked.get("lock_style") in TARGET300_LOCK_STYLES):
            # Excursion while the bot was down is in the bootstrap
            # bars: never resume with a lock lower than the market
            # already earned since entry.
            self._reconstruct_ibnu_lock(tracked)
        elif (not tracked["agent_managed"]
                and str(pos.get("comment") or "") == BOT_COMMENT_ADAPTIF
                and tracked["tp"] and tracked["open_price"] > 0):
            # State file lost (Railway redeploy) but the broker
            # comment proves this is our adaptif position: rebuild
            # Ibnu lock management from entry + TP distance + bar
            # high/low since entry. Scout/regime/time-stop are NOT
            # recoverable, so time stop stays off (lock + broker
            # SL/TP still protect); that is stated in the alert.
            tracked.update({
                "strategy_name": ADAPTIF_STRATEGY,
                "scout": "adaptif-adopted",
                "reason": "adopted-reconstructed",
                "step_lock": True,
                "lock_style": "ibnu",
                "agent_managed": True,
                "reconstructed": True,
            })
            self._reconstruct_ibnu_lock(tracked)
            log.warning(
                "Reconstructed adaptif position %s %s @ %s: lock "
                "Ibnu aktif lagi (fav_max=%.2f lock=%s), time stop "
                "OFF (scout tidak diketahui), broker TP=%s SL=%s",
                pos_id, tracked["side"], tracked["open_price"],
                tracked.get("fav_max") or 0.0,
                tracked.get("locked_offset"), tracked.get("tp"),
                tracked.get("sl"))
        elif (not tracked["agent_managed"]
                and str(pos.get("comment") or "").startswith(
                    BOT_COMMENT_JUARA_PREFIX)
                and tracked["tp"] and tracked["open_price"] > 0):
            # Juara comment encodes scout -> lock style recoverable;
            # time stop stays off (entry bar/scout TS not provable).
            comment = str(pos.get("comment") or "")
            scout = comment[len(BOT_COMMENT_JUARA_PREFIX):].split("-")[0]
            if scout in JUARA_LOCK_BY_SCOUT:
                tracked.update({
                    "strategy_name": JUARA_STRATEGY,
                    "scout": scout,
                    "reason": "adopted-reconstructed",
                    "step_lock": True,
                    "lock_style": JUARA_LOCK_BY_SCOUT[scout],
                    "agent_managed": True,
                    "reconstructed": True,
                })
                self._reconstruct_ibnu_lock(tracked)
                log.warning(
                    "Reconstructed juara6000 position %s %s @ %s "
                    "scout=%s lock=%s fav_max=%.2f lock_offset=%s, "
                    "time stop OFF, broker TP=%s SL=%s",
                    pos_id, tracked["side"], tracked["open_price"],
                    scout, tracked["lock_style"],
                    tracked.get("fav_max") or 0.0,
                    tracked.get("locked_offset"), tracked.get("tp"),
                    tracked.get("sl"))
        elif (not tracked["agent_managed"]
                and str(pos.get("comment") or "").startswith(
                    BOT_COMMENT_NEED_MONEY_PREFIX)
                and tracked["tp"] and tracked["open_price"] > 0):
            # Need Money For XAU comment encodes scout (tanpa hyphen)
            # -> lock style recoverable; time stop stays off (entry
            # bar/scout TS not provable), pola cabang juara persis.
            comment = str(pos.get("comment") or "")
            scout = comment[len(BOT_COMMENT_NEED_MONEY_PREFIX):] \
                .split("-")[0]
            if scout in NEED_MONEY_LOCK_BY_SCOUT:
                tracked.update({
                    "strategy_name": NEED_MONEY_STRATEGY,
                    "scout": scout,
                    "reason": "adopted-reconstructed",
                    "step_lock": True,
                    "lock_style": NEED_MONEY_LOCK_BY_SCOUT[scout],
                    "agent_managed": True,
                    "reconstructed": True,
                })
                self._reconstruct_ibnu_lock(tracked)
                log.warning(
                    "Reconstructed NEED MONEY FOR XAU position %s %s "
                    "@ %s scout=%s lock=%s fav_max=%.2f "
                    "lock_offset=%s, time stop OFF, broker TP=%s "
                    "SL=%s",
                    pos_id, tracked["side"], tracked["open_price"],
                    scout, tracked["lock_style"],
                    tracked.get("fav_max") or 0.0,
                    tracked.get("locked_offset"), tracked.get("tp"),
                    tracked.get("sl"))
        return tracked

    @staticmethod
    def _lock_risk(pos: dict) -> float | None:
        """Risk ($) untuk lock R_super: dari state; fallback dari
        tp_dist bila risk kosong (state hilang): premiumdiscount
        TP=1.5R-$0.50, snrbreakout TP=5R-$0.50."""
        risk = pos.get("risk")
        if risk and float(risk) > 0:
            return float(risk)
        tp_dist = pos.get("tp_dist")
        if not tp_dist and pos.get("tp") and pos.get("open_price"):
            tp_dist = abs(float(pos["tp"]) - float(pos["open_price"]))
        if tp_dist and float(tp_dist) > 0:
            if pos.get("scout") == "premiumdiscount":
                return (float(tp_dist) + 0.5) / 1.5
            if pos.get("scout") == "snrbreakout":
                return (float(tp_dist) + 0.5) / 5.0
        return None

    def _reconstruct_ibnu_lock(self, tracked: dict) -> None:
        """Set fav_max/locked_offset from bar high/low since entry."""
        entry = float(tracked.get("open_price") or 0)
        if entry <= 0:
            return
        side = 1 if tracked.get("side") == "buy" else -1
        tp = tracked.get("tp")
        if not tracked.get("tp_dist") and tp:
            tracked["tp_dist"] = abs(float(tp) - entry)
        fav = float(tracked.get("fav_max") or 0.0)
        open_bar = tracked.get("open_bar_start")
        for bar in getattr(self, "bars", []) or []:
            if open_bar is not None and bar.time < open_bar:
                continue
            fav = max(fav, (bar.high - entry) if side == 1
                      else (entry - bar.low))
        tracked["fav_max"] = fav
        if tracked.get("tp_dist"):
            style = str(tracked.get("lock_style") or "ibnu")
            if style in TARGET300_LOCK_STYLES and not (
                    style == "ibnu_kecil"
                    and tracked.get("strategy_name") == JUARA_STRATEGY):
                tracked["locked_offset"] = target300_lock_offset(
                    style, side, entry, float(tracked["tp_dist"]),
                    entry + fav * side, tracked.get("locked_offset"),
                    risk=self._lock_risk(tracked))
            else:
                tracked["locked_offset"] = juara_lock_offset(
                    style, side, entry, float(tracked["tp_dist"]),
                    entry + fav * side, tracked.get("locked_offset"))

    def _announce_adopted(self) -> None:
        pos = self.position
        if not pos:
            return
        if pos.get("reconstructed"):
            telegram_notify.notify(
                telegram_notify.format_adopted_reconstructed(
                    self.cfg.symbol, pos.get("side"),
                    pos.get("open_price"), pos.get("sl"), pos.get("tp"),
                    pos.get("locked_offset"), scout=pos.get("scout"),
                    strategy_name=pos.get("strategy_name")))
            return
        if pos.get("agent_managed"):
            return
        log.warning(
            "Adopted-unknown position %s %s @ %s: step-lock/time-stop "
            "OFF, broker TP=%s SL=%s dibiarkan",
            pos["position_id"], pos["side"], pos["open_price"],
            pos.get("tp"), pos.get("sl"))
        telegram_notify.notify(telegram_notify.format_adopted_unknown(
            self.cfg.symbol, pos.get("side"), pos.get("open_price"),
            pos.get("sl"), pos.get("tp")))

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
            self.position = self._tracked_position(pos, open_bar, snap)
            log.info("Adopted open position %s %s @ %s (bar %s)",
                     self.position["position_id"], self.position["side"],
                     self.position["open_price"], open_bar)
            self._announce_adopted()
            return

    def _stash_last_agent_position(self, pos: dict | None) -> None:
        if pos and pos.get("agent_managed"):
            self._last_agent_position = (dict(pos), time.time())

    def _close_deal_exists(self, pos_id) -> bool:
        """True only when a close deal matches this exact position
        id. Used to confirm a snapshot-missing position really
        closed instead of trusting one lagging snapshot."""
        try:
            now = datetime.now(timezone.utc)
            items = self.client.get_deals_history(
                now - timedelta(hours=6), now, deal_type="close",
                instrument=self.cfg.symbol)
        except Exception as e:
            log.warning("Close-deal confirm fetch failed: %s", e)
            return False
        return any(self._deal_position_id(d) == str(pos_id)
                   for d in items or [])

    def reconcile_snapshot(self) -> None:
        """Periodic check: did SL/TP close our position, or did a
        position appear that we do not track?

        A tracked position missing from ONE snapshot is NOT proof
        of close: on 2026-12-23 a snapshot ~1s after entry missed
        the just-opened position, and the old code declared an SL
        close, notified a phantom PnL, wiped the saved state, and
        re-adopted the still-open position as unknown (lock OFF).
        Now the close is believed only after
        MISSING_SNAPSHOT_LIMIT consecutive missing snapshots, or
        immediately when a close deal for this position_id exists.
        While unconfirmed the position stays tracked, so no second
        entry can open on top of it."""
        try:
            snap = self.client.get_snapshot()
        except ExnessApiError as e:
            log.warning("Snapshot reconcile failed: %s", e)
            return
        open_positions = [
            pos for pos in self._extract_positions(snap)
            if str(pos.get("instrument")) == self.cfg.symbol
            and str(pos.get("state", "open")) == "open"]
        closed_id = None
        closed_pos = None
        pending_missing_id = None
        with self._lock:
            tracked_id = (str(self.position["position_id"])
                          if self.position else None)
            mine = next(
                (p for p in open_positions
                 if str(p.get("position_id")) == tracked_id), None) \
                if tracked_id else (open_positions[0]
                                    if open_positions else None)
            if self.position and mine:
                self._missing_snapshot_count = 0
            elif self.position and not mine:
                self._missing_snapshot_count = (
                    getattr(self, "_missing_snapshot_count", 0) + 1)
                confirmed = (self._missing_snapshot_count
                             >= MISSING_SNAPSHOT_LIMIT)
                if not confirmed:
                    # Confirm via close deal OUTSIDE the lock below
                    # (network call must not stall tick step-lock).
                    pending_missing_id = tracked_id
                    log.warning(
                        "Position %s missing from snapshot (%d/%d) "
                        "tanpa close deal cocok; BELUM dianggap "
                        "close (snapshot broker bisa lag), posisi "
                        "tetap dipegang + lock tetap jalan",
                        tracked_id, self._missing_snapshot_count,
                        MISSING_SNAPSHOT_LIMIT)
                else:
                    log.info("Position %s no longer open (SL/TP hit)",
                             tracked_id)
                    closed_id = tracked_id
                    closed_pos = dict(self.position)
                    self._stash_last_agent_position(closed_pos)
                    self.position = None
                    self._missing_snapshot_count = 0
                    self._record_exit_bar()
                    self._save_position_state()
                    self._invalidate_daily_realized()
            elif mine and not self.position:
                log.info("Found untracked open position %s; adopting",
                         mine.get("position_id"))
                created = _parse_ts(mine.get("create_time"))
                open_bar = (_floor_bar(created.astimezone(self.tz),
                                       self.cfg.interval) if created else
                            _floor_bar(self._now_tz(), self.cfg.interval))
                self.position = self._tracked_position(mine, open_bar, snap)
                self._missing_snapshot_count = 0
                self._save_position_state()
                self._announce_adopted()
        if pending_missing_id is not None \
                and self._close_deal_exists(pending_missing_id):
            with self._lock:
                if self.position and str(
                        self.position["position_id"]) \
                        == pending_missing_id:
                    log.info("Position %s no longer open "
                             "(close deal cocok)", pending_missing_id)
                    closed_id = pending_missing_id
                    closed_pos = dict(self.position)
                    self._stash_last_agent_position(closed_pos)
                    self.position = None
                    self._missing_snapshot_count = 0
                    self._record_exit_bar()
                    self._save_position_state()
                    self._invalidate_daily_realized()
        if closed_id is not None:
            self._notify_close_async(
                "TP / SL kena (posisi tutup oleh server)",
                closed_id, position=closed_pos)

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
                self._maybe_step_lock(bid, ask)
            else:
                self.cur["high"] = max(self.cur["high"], bid)
                self.cur["low"] = min(self.cur["low"], bid)
                self.cur["close"] = bid
                self.cur["volume"] += 1
                self._maybe_step_lock(bid, ask)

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
        closed_pos = None
        with self._lock:
            if not self.position:
                return
            for pos in positions:
                if str(pos.get("position_id")) == self.position["position_id"] \
                        and str(pos.get("state")) == "closed":
                    log.info("Transaction event: position %s closed",
                             self.position["position_id"])
                    closed_id = self.position["position_id"]
                    closed_pos = dict(self.position)
                    self._stash_last_agent_position(closed_pos)
                    self.position = None
                    self._missing_snapshot_count = 0
                    self._record_exit_bar()
                    self._save_position_state()
                    self._invalidate_daily_realized()
        if closed_id is not None:
            self._notify_close_async(
                "TP / SL kena (posisi tutup oleh server)",
                closed_id, position=closed_pos)

    # -- bar close: per-position time stop, then signal -------------------
    def _position_time_stop_limit(self) -> int:
        pos = self.position or {}
        if pos.get("agent_managed"):
            return int(pos.get("time_stop_bars") or 0)
        if pos.get("scout") in ("wyckoff", "smc", "snr", "vwap", "ema", "fractal"):
            return int(pos.get("time_stop_bars") or 0)
        if self.cfg.strategy_name in ("agent_ws", "snr_vwap", "ema_smc",
                                      "ema_smc_fractal",
                                      "ema_smc_fractal_adaptif",
                                      "juara6000", "need_money_for_xau"):
            return 0  # adopted-unknown: never time-stop blindly
        return self.cfg.strategy.time_stop_bars

    def _on_bar_close(self, closed: Candle) -> None:
        self.last_bar_time = closed.time
        self.bars.append(closed)
        self.bars = self.bars[-1500:]
        new_bar_start = closed.time + timedelta(minutes=self.cfg.interval)
        self._maybe_roll_day(new_bar_start)
        if self.position is not None:
            elapsed = bars_since_open(self.position["open_bar_start"],
                                      new_bar_start, self.cfg.interval)
            limit = self._position_time_stop_limit()
            if limit and elapsed >= limit:
                log.info("Time stop: scout=%s position open %d bars "
                         "(limit %d), closing",
                         self.position.get("scout"), elapsed, limit)
                self._exit_bar_override = closed.time
                self._close_position(
                    f"Time stop {self.position.get('scout')} "
                    f"({limit} bar)")
            else:
                log.info("Scan %s C=%.2f - posisi terbuka scout=%s "
                         "regime=%s bar ke-%d lock=%s fav_max=%s "
                         "TS=%s (sinyal scout diabaikan, 1 posisi)",
                         closed.time.strftime("%H:%M"), closed.close,
                         self.position.get("scout"),
                         self.position.get("regime") or "-",
                         elapsed,
                         self.position.get("locked_offset"),
                         (f"{self.position['fav_max']:.2f}"
                          if self.position.get("fav_max") else "-"),
                         limit or "none")
            return
        exit_bar = getattr(self, "last_exit_bar", None)
        if exit_bar is not None and closed.time == exit_bar:
            log.info("Scan %s C=%.2f - blocker=reentry-same-bar "
                     "(posisi sebelumnya exit di bar ini; entry baru "
                     "mulai bar berikutnya, sesuai aturan chief "
                     "backtest)", closed.time.strftime("%H:%M"),
                     closed.close)
            return
        if self.last_bid is None or self.last_ask is None:
            log.info("Scan %s C=%.2f - nunggu tick harga",
                     closed.time.strftime("%H:%M"), closed.close)
            return
        spread_usd = self.last_ask - self.last_bid
        if self.cfg.strategy_name == "need_money_for_xau":
            self._scan_need_money_for_xau(closed, new_bar_start,
                                          spread_usd)
            return
        if self.cfg.strategy_name == "juara6000":
            self._scan_juara(closed, new_bar_start, spread_usd)
            return
        if self.cfg.strategy_name == "ema_smc_fractal_adaptif":
            self._scan_adaptif(closed, new_bar_start, spread_usd)
            return
        if self.cfg.strategy_name == "ema_smc_fractal":
            self._scan_ema_smc_fractal(closed, new_bar_start, spread_usd)
            return
        if self.cfg.strategy_name == "ema_smc":
            self._scan_ema_smc(closed, new_bar_start, spread_usd)
            return
        if self.cfg.strategy_name == "snr_vwap":
            self._scan_snr_vwap(closed, new_bar_start, spread_usd)
            return
        if self.cfg.strategy_name == "agent_ws":
            self._scan_agent(closed, new_bar_start, spread_usd)
            return
        day_start = self._day_start(new_bar_start)
        sig = evaluate_signal(
            self.bars, day_start, self.last_bid, self.last_ask, spread_usd,
            new_bar_start.hour, self.trades_today, self.cfg.strategy)
        if sig is not None:
            self._open_signal(sig, new_bar_start)
        else:
            self._log_alignment_scan(closed, new_bar_start, spread_usd)

    def _invalidate_daily_realized(self) -> None:
        self._daily_realized_cache = None
        self._daily_realized_fail_at = 0.0

    def _daily_realized_usc(self, signal_bar_time: datetime) -> float:
        """Realized PnL (USC) close deals pada tanggal WIB bar sinyal.

        Pola _cmd_pnl: broker close deals instrument ini, profit
        USC per deal. DEVIASI dicatat: SEMUA deals akun hari itu
        ikut (termasuk close manual / strategi lama), floating
        tidak dihitung — audit hanya menghitung trade strateginya.
        Cache per tanggal WIB; refresh startup, invalidasi setelah
        close terkonfirmasi + rollover (kunci tanggal). Fetch gagal
        tanpa cache tanggal sama -> fail-closed (targetStop) supaya
        entry tidak jalan membabi buta; ada cache -> pakai cache."""
        if signal_bar_time.tzinfo is None:
            signal_bar_time = signal_bar_time.replace(
                tzinfo=timezone.utc)
        day = signal_bar_time.astimezone(WIB).date()
        cache = getattr(self, "_daily_realized_cache", None)
        if cache is not None and cache[0] == day:
            return cache[1]
        if time.time() - getattr(self, "_daily_realized_fail_at",
                                 0.0) < 300:
            return float("inf")  # fail-closed, retry maks 5 menit
        day_start = datetime(day.year, day.month, day.day, tzinfo=WIB)
        now_wib = datetime.now(WIB)
        end = min(now_wib, day_start + timedelta(days=1))
        if end <= day_start:
            # Bar sinyal bertanggal WIB di masa depan (clock skew):
            # belum ada deal hari itu yang bisa dihitung.
            return 0.0
        try:
            deals = self.client.get_deals_history(
                day_start, end, deal_type="close",
                instrument=self.cfg.symbol)
        except Exception as e:
            if cache is not None and cache[0] == day:
                log.warning("Daily realized fetch gagal (%s); pakai "
                            "cache %.2f USC", e, cache[1])
                return cache[1]
            log.warning("Daily realized fetch gagal (%s) tanpa cache "
                        "%s; targetStop fail-closed, retry 5 menit",
                        e, day)
            self._daily_realized_fail_at = time.time()
            return float("inf")
        total = 0.0
        for deal in deals or []:
            profit = self._deal_profit(deal)
            if profit is None:
                continue
            dt = self._deal_time(deal)
            if dt is not None and dt.astimezone(WIB).date() != day:
                continue
            total += profit
        self._daily_realized_cache = (day, total)
        log.info("Daily realized %s WIB: %.2f USC (targetStop >= "
                 "%.0f; semua close deals akun incl manual, "
                 "floating tidak dihitung)",
                 day, total, TARGET300_DAILY_TARGET_USC)
        return total

    def _scan_need_money_for_xau(self, closed: Candle,
                                 new_bar_start: datetime,
                                 spread_usd: float) -> None:
        cfg = self.cfg.strategy
        daily = self._daily_realized_usc(closed.time)
        diag = target300_diagnostics(self.bars, cfg, daily)
        sig = evaluate_target300_signal(
            self.bars, self.last_bid, self.last_ask, spread_usd, cfg,
            daily_realized_usc=daily)

        def lab(scout):
            names = {1: "BUY", -1: "SELL", 0: "-"}
            txt = (f"raw:{names[diag[scout + '_raw']]}"
                   f"/filt:{names[diag[scout + '_filtered']]}"
                   f"/post:{names[diag[scout]]}")
            if diag[scout] and scout in diag["blocked"]:
                txt += "(gate-block)"
            return txt

        gate = (f"regime={diag['regime']} "
                f"boleh={'+'.join(diag['allowed']) or 'TIDAK-ADA'} "
                f"blokir={'+'.join(diag['blocked']) or '-'} "
                f"atr_r={diag.get('atr_ratio', 0):.2f} "
                f"width_r={diag.get('width_ratio', 0):.2f} "
                f"adx={diag.get('adx', 0):.1f} "
                f"slope={diag.get('slope', 0):+.2f} "
                f"daily_realized={daily:.2f}USC")
        scouts = " ".join(f"{s.upper()}={lab(s)}"
                          for s in NEED_MONEY_SCOUT_NAMES)
        if sig is not None:
            log.info("Scan %s C=%.2f - SINYAL scout=%s %s %s %s %s "
                     "ATR14=%.2f R=%.2f TPoff=$0.50 TS=%d lock=%s "
                     "spread=%.2f",
                     closed.time.strftime("%H:%M"), closed.close,
                     sig.scout, sig.side.upper(), sig.reason, gate,
                     scouts, sig.atr, sig.risk, sig.time_stop_bars,
                     sig.lock_style, spread_usd)
            self._open_signal(sig, new_bar_start)
            return
        if diag["history"] < TARGET300_MIN_HISTORY:
            blocker = (f"history {diag['history']}/"
                       f"{TARGET300_MIN_HISTORY} bar")
        elif spread_usd > cfg.max_spread_usd:
            blocker = (f"spread ${spread_usd:.2f} > "
                       f"${cfg.max_spread_usd:.2f}")
        elif daily >= TARGET300_DAILY_TARGET_USC:
            blocker = (f"targetStop daily realized {daily:.2f} >= "
                       f"{TARGET300_DAILY_TARGET_USC:.0f} USC")
        elif diag["regime"] == "COMPRESSION":
            blocker = "gate COMPRESSION block total"
        elif any(diag[s + "_raw"] and not diag[s]
                 for s in NEED_MONEY_SCOUT_NAMES):
            blocker = "sinyal kena filter/noise scout"
        else:
            blocker = "nggak ada setup scout"
        log.info("Scan %s C=%.2f - %s (%s %s spread=%.2f)",
                 closed.time.strftime("%H:%M"), closed.close, blocker,
                 gate, scouts, spread_usd)

    def _scan_juara(self, closed: Candle, new_bar_start: datetime,
                    spread_usd: float) -> None:
        cfg = self.cfg.strategy
        diag = juara_diagnostics(self.bars, cfg)
        sig = evaluate_juara_signal(self.bars, self.last_bid,
                                    self.last_ask, spread_usd, cfg)
        def lab(scout):
            raw, filt = diag[scout + "_raw"], diag[scout]
            name = {1: "BUY", -1: "SELL", 0: "-"}[filt]
            if raw and not filt:
                name += "(confluence/filter)"
            elif filt and scout in diag["blocked"]:
                name += "(gate-block)"
            return name
        gate = (f"regime={diag['regime']} "
                f"boleh={'+'.join(diag['allowed']) or 'TIDAK-ADA'} "
                f"blokir={'+'.join(diag['blocked']) or '-'} "
                f"atr_r={diag.get('atr_ratio', 0):.2f} "
                f"width_r={diag.get('width_ratio', 0):.2f} "
                f"adx={diag.get('adx', 0):.1f} "
                f"slope={diag.get('slope', 0):+.2f}")
        scouts = " ".join(f"{s.upper()}={lab(s)}"
                          for s in JUARA_SCOUT_NAMES)
        if sig is not None:
            log.info("Scan %s C=%.2f - SINYAL scout=%s %s %s %s %s "
                     "ATR14=%.2f R=%.2f TPoff=$0.50 TS=%d lock=%s "
                     "spread=%.2f",
                     closed.time.strftime("%H:%M"), closed.close,
                     sig.scout, sig.side.upper(), sig.reason, gate,
                     scouts, sig.atr, sig.risk, sig.time_stop_bars,
                     sig.lock_style, spread_usd)
            self._open_signal(sig, new_bar_start)
            return
        if diag["history"] < 261:
            blocker = f"history {diag['history']}/261 bar"
        elif spread_usd > cfg.max_spread_usd:
            blocker = (f"spread ${spread_usd:.2f} > "
                       f"${cfg.max_spread_usd:.2f}")
        elif diag["regime"] == "COMPRESSION":
            blocker = "gate COMPRESSION block total"
        elif any(diag[s] and s in diag["blocked"]
                 for s in JUARA_SCOUT_NAMES):
            blocker = f"gate {diag['regime']} blokir scout sinyal"
        elif any(diag[s + "_raw"] and not diag[s]
                 for s in JUARA_SCOUT_NAMES):
            blocker = "sinyal kena confluence3/filter EMA200"
        else:
            blocker = "nggak ada setup scout"
        log.info("Scan %s C=%.2f - %s (%s %s spread=%.2f)",
                 closed.time.strftime("%H:%M"), closed.close, blocker,
                 gate, scouts, spread_usd)

    def _scan_adaptif(self, closed: Candle, new_bar_start: datetime,
                      spread_usd: float) -> None:
        cfg = self.cfg.strategy
        diag = adaptif_diagnostics(self.bars, cfg)
        sig = evaluate_adaptif_signal(self.bars, self.last_bid,
                                      self.last_ask, spread_usd, cfg)

        def lab(scout):
            raw, filt = diag[scout + "_raw"], diag[scout]
            name = {1: "BUY", -1: "SELL", 0: "-"}[filt]
            if raw and not filt:
                name += "(filter-ema200)"
            elif filt and scout in diag["blocked"]:
                name += "(gate-block)"
            return name

        gate = (f"regime={diag['regime']} "
                f"boleh={'+'.join(diag['allowed']) or 'TIDAK-ADA'} "
                f"blokir={'+'.join(diag['blocked']) or '-'} "
                f"atr_r={diag['atr_ratio']:.2f} "
                f"width_r={diag['width_ratio']:.2f} "
                f"adx={diag['adx']:.1f} slope={diag['slope']:+.2f}")
        scouts = (f"EMA={lab('ema')} SMC={lab('smc')} "
                  f"FRACTAL={lab('fractal')} "
                  f"ema21={diag['ema_fast']:.2f} "
                  f"ema55={diag['ema_slow']:.2f} "
                  f"ema200={diag['ema200']:.2f} "
                  f"ATR14={diag['atr14']:.2f}")
        if sig is not None:
            log.info("Scan %s C=%.2f - SINYAL scout=%s %s %s %s %s "
                     "ATR%d=%.2f R=%.2f TPoff=$%.2f TS=%s lock=ibnu "
                     "spread=%.2f",
                     closed.time.strftime("%H:%M"), closed.close,
                     sig.scout, sig.side.upper(), sig.reason, gate,
                     scouts, sig.atr_period, sig.atr, sig.risk,
                     sig.tp_offset_usd, sig.time_stop_bars or "none",
                     spread_usd)
            self._open_signal(sig, new_bar_start)
            return
        if diag["history"] < cfg.adaptif_min_history_bars:
            blocker = (f"history {diag['history']}/"
                       f"{cfg.adaptif_min_history_bars} bar")
        elif spread_usd > cfg.max_spread_usd:
            blocker = (f"spread ${spread_usd:.2f} > "
                       f"${cfg.max_spread_usd:.2f}")
        elif diag["regime"] == "COMPRESSION":
            blocker = "gate COMPRESSION block total"
        elif any(diag[s] and s in diag["blocked"]
                 for s in ("ema", "smc", "fractal")):
            blocker = f"gate {diag['regime']} blokir scout sinyal"
        elif any(diag[s + "_raw"] and not diag[s]
                 for s in ("ema", "fractal")):
            blocker = "sinyal kena filter EMA200"
        else:
            blocker = "nggak ada setup scout"
        log.info("Scan %s C=%.2f - %s (%s %s spread=%.2f)",
                 closed.time.strftime("%H:%M"), closed.close, blocker,
                 gate, scouts, spread_usd)

    def _scan_ema_smc(self, closed: Candle, new_bar_start: datetime,
                      spread_usd: float) -> None:
        cfg = self.cfg.strategy
        diag = ema_smc_diagnostics(self.bars, cfg)
        sig = evaluate_ema_smc_signal(self.bars, self.last_bid,
                                      self.last_ask, spread_usd, cfg)
        ema = {1: "BUY", -1: "SELL", 0: "-"}[diag["ema_side"]]
        smc = {1: "BUY", -1: "SELL", 0: "-"}[diag["smc_side"]]
        if sig is not None:
            log.info("Scan %s C=%.2f - SINYAL scout=%s %s %s "
                     "EMA=%s SMC=%s ema10=%.2f ema20=%.2f ATR12=%.2f "
                     "R=%.2f TPoff=$%.2f TS=%s spread=%.2f",
                     closed.time.strftime("%H:%M"), closed.close,
                     sig.scout, sig.side.upper(), sig.reason, ema, smc,
                     diag["ema_fast"], diag["ema_slow"], diag["atr"],
                     sig.risk, sig.tp_offset_usd,
                     sig.time_stop_bars or "none", spread_usd)
            self._open_signal(sig, new_bar_start)
            return
        if diag["history"] < cfg.ema_smc_min_history_bars:
            blocker = (f"history {diag['history']}/"
                       f"{cfg.ema_smc_min_history_bars} bar")
        elif spread_usd > cfg.max_spread_usd:
            blocker = (f"spread ${spread_usd:.2f} > "
                       f"${cfg.max_spread_usd:.2f}")
        else:
            blocker = "nggak ada setup scout"
        log.info("Scan %s C=%.2f - %s (EMA=%s SMC=%s ema10=%.2f "
                 "ema20=%.2f ATR12=%.2f spread=%.2f)",
                 closed.time.strftime("%H:%M"), closed.close, blocker,
                 ema, smc, diag["ema_fast"], diag["ema_slow"],
                 diag["atr"], spread_usd)

    def _scan_ema_smc_fractal(self, closed: Candle,
                              new_bar_start: datetime,
                              spread_usd: float) -> None:
        cfg = self.cfg.strategy
        diag = ema_smc_fractal_diagnostics(self.bars, cfg)
        sig = evaluate_ema_smc_fractal_signal(
            self.bars, self.last_bid, self.last_ask, spread_usd, cfg)
        ema = {1: "BUY", -1: "SELL", 0: "-"}[diag["ema_side"]]
        smc = {1: "BUY", -1: "SELL", 0: "-"}[diag["smc_side"]]
        fra = {1: "BUY", -1: "SELL", 0: "-"}[diag["fractal_side"]]
        regime = {1: "BULL", -1: "BEAR", 0: "-"}[diag["fractal_regime"]]
        if sig is not None:
            log.info("Scan %s C=%.2f - SINYAL scout=%s %s %s "
                     "EMA=%s SMC=%s FRACTAL=%s regime=%s press=%.2f "
                     "thr=%.2f dim=%.2f ema10=%.2f ema20=%.2f "
                     "ATR12=%.2f R=%.2f TPoff=$%.2f TS=%s spread=%.2f",
                     closed.time.strftime("%H:%M"), closed.close,
                     sig.scout, sig.side.upper(), sig.reason, ema, smc,
                     fra, regime, diag["fractal_pressure"],
                     diag["fractal_thr"], diag["fractal_dim"],
                     diag["ema_fast"], diag["ema_slow"], diag["atr"],
                     sig.risk, sig.tp_offset_usd,
                     sig.time_stop_bars or "none", spread_usd)
            self._open_signal(sig, new_bar_start)
            return
        if diag["history"] < cfg.ema_smc_min_history_bars:
            blocker = (f"history {diag['history']}/"
                       f"{cfg.ema_smc_min_history_bars} bar")
        elif spread_usd > cfg.max_spread_usd:
            blocker = (f"spread ${spread_usd:.2f} > "
                       f"${cfg.max_spread_usd:.2f}")
        else:
            blocker = "nggak ada setup scout"
        log.info("Scan %s C=%.2f - %s (EMA=%s SMC=%s FRACTAL=%s "
                 "regime=%s press=%.2f thr=%.2f dim=%.2f ema10=%.2f "
                 "ema20=%.2f ATR12=%.2f spread=%.2f)",
                 closed.time.strftime("%H:%M"), closed.close, blocker,
                 ema, smc, fra, regime, diag["fractal_pressure"],
                 diag["fractal_thr"], diag["fractal_dim"],
                 diag["ema_fast"], diag["ema_slow"], diag["atr"],
                 spread_usd)

    def _scan_snr_vwap(self, closed: Candle, new_bar_start: datetime,
                       spread_usd: float) -> None:
        cfg = self.cfg.strategy
        diag = snr_vwap_diagnostics(self.bars, cfg)
        sig = evaluate_snr_vwap_signal(self.bars, self.last_bid,
                                       self.last_ask, spread_usd, cfg)
        snr = {1: "BUY", -1: "SELL", 0: "-"}[diag["snr_side"]]
        vw = {1: "BUY", -1: "SELL", 0: "-"}[diag["vwap_side"]]
        partial = ""
        start = diag["vwap_day_start"]
        if start is not None and (start.hour, start.minute) > (0, 5):
            partial = (f" VWAP-partial(dari {start.strftime('%H:%M')} "
                       f"WIB, {diag['vwap_bars_today']} bar)")
        if sig is not None:
            log.info("Scan %s C=%.2f - SINYAL scout=%s %s %s "
                     "SNR=%s VWAP=%s vwap=%.2f swing %.2f-%.2f "
                     "ATR=%.2f R=%.2f TS=%s spread=%.2f%s",
                     closed.time.strftime("%H:%M"), closed.close,
                     sig.scout, sig.side.upper(), sig.reason, snr, vw,
                     diag["vwap"], diag["swing_lo"], diag["swing_hi"],
                     diag["atr"], sig.risk,
                     sig.time_stop_bars or "none", spread_usd, partial)
            self._open_signal(sig, new_bar_start)
            return
        if diag["history"] < cfg.snr_vwap_min_history_bars:
            blocker = (f"history {diag['history']}/"
                       f"{cfg.snr_vwap_min_history_bars} bar")
        elif spread_usd > cfg.max_spread_usd:
            blocker = (f"spread ${spread_usd:.2f} > "
                       f"${cfg.max_spread_usd:.2f}")
        else:
            blocker = "nggak ada setup scout"
        log.info("Scan %s C=%.2f - %s (SNR=%s VWAP=%s vwap=%.2f "
                 "swing %.2f-%.2f ATR=%.2f spread=%.2f)%s",
                 closed.time.strftime("%H:%M"), closed.close, blocker,
                 snr, vw, diag["vwap"], diag["swing_lo"],
                 diag["swing_hi"], diag["atr"], spread_usd, partial)

    def _scan_agent(self, closed: Candle, new_bar_start: datetime,
                    spread_usd: float) -> None:
        cfg = self.cfg.strategy
        diag = agent_diagnostics(self.bars, cfg)
        sig = evaluate_agent_signal(self.bars, self.last_bid,
                                    self.last_ask, spread_usd, cfg)
        w = {1: "BUY", -1: "SELL", 0: "-"}[diag["wyckoff_side"]]
        if diag["wyckoff_kind"]:
            w += f"({diag['wyckoff_kind']})"
        smc = {1: "BUY", -1: "SELL", 0: "-"}[diag["smc_side"]]
        if sig is not None:
            log.info("Scan %s C=%.2f - SINYAL scout=%s %s %s "
                     "W=%s SMC=%s ATR=%.2f R=%.2f spread=%.2f",
                     closed.time.strftime("%H:%M"), closed.close,
                     sig.scout, sig.side.upper(), sig.reason, w, smc,
                     diag["atr"], sig.risk, spread_usd)
            self._open_signal(sig, new_bar_start)
            return
        if diag["history"] < cfg.agent_min_history_bars:
            blocker = (f"history {diag['history']}/"
                       f"{cfg.agent_min_history_bars} bar")
        elif spread_usd > cfg.max_spread_usd:
            blocker = (f"spread ${spread_usd:.2f} > "
                       f"${cfg.max_spread_usd:.2f}")
        else:
            blocker = "nggak ada setup scout"
        log.info("Scan %s C=%.2f - %s (W=%s SMC=%s range %.2f-%.2f "
                 "vol %.2fx ATR=%.2f spread=%.2f)",
                 closed.time.strftime("%H:%M"), closed.close, blocker,
                 w, smc, diag["range_lo"], diag["range_hi"],
                 diag["vol_ratio"], diag["atr"], spread_usd)

    def _log_alignment_scan(self, closed: Candle,
                            new_bar_start: datetime,
                            spread_usd: float) -> None:
        cfg = self.cfg.strategy
        atr = atr_wilder(self.bars, cfg.atr_period)
        avg_vol = avg_volume(self.bars, cfg.vol_lookback)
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


    # -- step-lock ----------------------------------------------------------
    def _maybe_step_lock(self, bid: float, ask: float) -> None:
        """Tick-level lock for agent-managed positions only.

        Two styles: "r" (agent_ws step-lock +1R BE / +1.5R lock
        +0.5R, scout wyckoff/smc) and "ibnu" (adaptif $-levels
        $6->$5 ... $25->$24, scout ema/smc/fractal). Trigger price
        is the exit side (bid buy / ask sell), same side the
        backtest bar high/low measures excursion from entry.

        On a new tier we try to move the broker SL via the sltp
        order; Ibnu lock is ALSO enforced virtually every tick, so
        a lagging/failed broker modify can never leave a higher
        tier unenforced. Virtual enforcement depends on the bot
        being alive and can slip/gap; broker initial SL/TP always
        remain as outer protection. Backtest bar semantics differ:
        activation from bar high/low, lock exit checked from the
        NEXT bar, SL>TP>LOCK per bar. Live tick can activate and
        exit inside one bar (locks earlier, may exit trades the
        backtest would let recover) and a tick gap through the
        lock level exits worse than the locked offset unless the
        broker SL was already moved there."""
        pos = self.position
        if not pos or not pos.get("agent_managed"):
            return
        if not pos.get("step_lock"):
            return  # native TP/SL only strategies
        style = pos.get("lock_style") or "r"
        # Need Money For XAU lock styles (R_super/P*/W*/ibnu_kecil).
        # keltnerbo+ibnu_kecil ambigu dgn juara: identitas dari
        # strategy_name/reason, bukan lock style saja.
        juara_pos = (pos.get("strategy_name") == JUARA_STRATEGY
                     or str(pos.get("reason") or "").startswith(
                         "juara6000-"))
        target_lock = (style in TARGET300_LOCK_STYLES
                       and pos.get("scout") in NEED_MONEY_SCOUT_NAMES
                       and not juara_pos)
        if target_lock:
            pass
        elif style.startswith("ibnu"):
            if pos.get("scout") not in ("ema", "smc", "fractal",
                                        "adaptif-adopted") \
                    and pos.get("scout") not in JUARA_SCOUT_NAMES:
                return
        elif pos.get("scout") not in ("wyckoff", "smc"):
            return
        dry = pos.get("position_id") == "dry-run"
        if dry and not (style.startswith("ibnu") or target_lock):
            return  # legacy dry-run: no virtual lock simulation
        side = 1 if pos.get("side") == "buy" else -1
        entry = float(pos.get("open_price") or 0)
        if entry <= 0:
            return
        exit_price = bid if side == 1 else ask
        excursion = (exit_price - entry) * side
        if excursion > float(pos.get("fav_max") or 0.0):
            pos["fav_max"] = excursion
        # Virtual exit first: enforce the active lock before
        # considering upgrades. Ibnu: always (see docstring);
        # R-lock: only when broker move could not be confirmed.
        if (style.startswith("ibnu") or target_lock
                or pos.get("lock_mode") == "virtual") \
                and lock_exit_hit(side, entry,
                                  pos.get("locked_offset"), exit_price):
            log.info("Lock exit (%s): scout=%s regime=%s %s "
                     "exit_price=%.2f lock_offset=%s fav_max=%.2f",
                     style, pos.get("scout"), pos.get("regime") or "-",
                     pos["side"], exit_price,
                     pos.get("locked_offset"),
                     float(pos.get("fav_max") or 0.0))
            self._close_position(
                f"Lock {style} exit +${pos.get('locked_offset'):.2f} "
                f"scout={pos.get('scout')} "
                f"regime={pos.get('regime') or '-'}"
                if style.startswith("ibnu") or target_lock
                else "Step-lock exit (virtual)",
                kind="lock")
            return
        if target_lock or style.startswith("ibnu"):
            tp_dist = float(pos.get("tp_dist") or 0) or (
                abs(float(pos["tp"]) - entry) if pos.get("tp") else 0)
            if tp_dist <= 0:
                return
            if target_lock:
                new_offset = target300_lock_offset(
                    style, side, entry, tp_dist, exit_price,
                    pos.get("locked_offset"),
                    risk=self._lock_risk(pos))
            else:
                new_offset = juara_lock_offset(
                    style, side, entry, tp_dist, exit_price,
                    pos.get("locked_offset"))
        else:
            risk = float(pos.get("risk") or 0)
            if risk <= 0:
                return
            new_offset = step_lock_offset(side, entry, risk, exit_price,
                                          pos.get("locked_offset"))
        if new_offset is None or new_offset == pos.get("locked_offset"):
            return
        pos["locked_offset"] = new_offset
        lock_price = round_price(entry + new_offset * side,
                                 self.point_digits)
        log.info("Lock trigger (%s): scout=%s regime=%s %s "
                 "excursion=%.2f lock offset=%.2f price=%.2f",
                 style, pos.get("scout"), pos.get("regime") or "-",
                 pos["side"], excursion, new_offset, lock_price)
        self._save_position_state()
        if dry:
            pos["lock_mode"] = "virtual"
            telegram_notify.notify(telegram_notify.format_lock(
                self.cfg.symbol, pos.get("side"), pos.get("scout"),
                new_offset, lock_price, False,
                regime=pos.get("regime")))
            return
        if getattr(self, "_lock_thread_running", False):
            # Tier advanced while a broker modify is in flight; the
            # apply thread re-applies the newest tier when done and
            # virtual enforcement above covers the gap.
            return
        self._lock_thread_running = True
        threading.Thread(target=self._apply_lock_to_broker,
                         args=(pos["position_id"], lock_price,
                               new_offset),
                         daemon=True, name="step-lock").start()

    def _apply_lock_to_broker(self, position_id: str, lock_price: float,
                              locked_offset: float) -> None:
        confirmed = False
        try:
            snap = self.client.get_snapshot()
            sltp = self._sltp_order_for(snap, position_id)
            order_id = (str(sltp.get("order_id")) if sltp else
                        (self.position or {}).get("sltp_order_id"))
            if not order_id:
                log.warning("Step-lock: no sltp order found for %s; "
                            "virtual lock", position_id)
            else:
                ack = self.client.modify_order(
                    order_id,
                    stop_loss_price=f"{lock_price:.{self.point_digits}f}")
                op_id = str(ack.get("operation_id", ""))
                result = self.client.wait_for_operation(op_id, timeout=30)
                if result.get("status") == "confirmed":
                    # Verify the broker really moved the SL.
                    snap2 = self.client.get_snapshot()
                    sltp2 = self._sltp_order_for(snap2, position_id)
                    broker_sl = _find_number(
                        sltp2 or {}, ("stop_loss_price",))
                    confirmed = (broker_sl is not None and
                                 abs(broker_sl - lock_price) < 0.01)
                    log.info("Step-lock modify op=%s confirmed=%s "
                             "broker_sl=%s target=%.2f",
                             op_id, confirmed, broker_sl, lock_price)
                    if sltp2 and self.position:
                        self.position["sltp_order_id"] = str(
                            sltp2.get("order_id"))
                        self.position["tp"] = _find_number(
                            sltp2, ("take_profit_price",)) or \
                            self.position.get("tp")
                else:
                    log.warning("Step-lock modify not confirmed: %s",
                                result.get("status"))
        except Exception as e:
            log.warning("Step-lock broker modify failed (%s); "
                        "virtual lock", e)
        finally:
            self._lock_thread_running = False
        pos = self.position
        if pos and pos.get("position_id") == position_id:
            pos["lock_mode"] = "broker" if confirmed else "virtual"
            if confirmed:
                pos["sl"] = lock_price
            self._save_position_state()
            telegram_notify.notify(telegram_notify.format_lock(
                self.cfg.symbol, pos.get("side"), pos.get("scout"),
                locked_offset, lock_price, confirmed,
                regime=pos.get("regime")))
            # A higher tier triggered while this modify was in
            # flight: push that tier to the broker too.
            current = pos.get("locked_offset")
            if current is not None and current > locked_offset:
                side = 1 if pos.get("side") == "buy" else -1
                entry = float(pos.get("open_price") or 0)
                if entry > 0:
                    self._lock_thread_running = True
                    threading.Thread(
                        target=self._apply_lock_to_broker,
                        args=(position_id,
                              round_price(entry + current * side,
                                          self.point_digits),
                              current),
                        daemon=True, name="step-lock").start()

    def _maybe_roll_day(self, now_tz: datetime) -> None:
        if self.trades_day != now_tz.date():
            log.info("New trading day, resetting trades-today counter")
            self.trades_day = now_tz.date()
            self._invalidate_daily_realized()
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
                telegram_notify.format_reject(
                    msg, cfg.symbol,
                    strategy_name=cfg.strategy_name))
            return
        sl = round_price(sig.sl, self.point_digits)
        tp = round_price(sig.tp, self.point_digits)
        vol_str = f"{lot:.2f}".rstrip("0").rstrip(".") or "0"
        log.info("SIGNAL scout=%s %s %s regime=%s entry=%.2f sl=%.2f "
                 "tp=%.2f R=%.2f lot=%s time_stop=%s lock=%s",
                 sig.scout, sig.side, sig.reason,
                 getattr(sig, "regime", "") or "-",
                 sig.entry_price, sl, tp, sig.risk, vol_str,
                 sig.time_stop_bars or "none",
                 getattr(sig, "lock_style", "") or "none")
        if cfg.dry_run:
            log.info("[DRY RUN] would open %s %s %s SL %s TP %s",
                     sig.side, vol_str, cfg.symbol, sl, tp)
            self.position = {
                "position_id": "dry-run",
                "side": sig.side,
                "open_price": sig.entry_price,
                "volume": vol_str,
                "open_bar_start": open_bar_start,
                "open_time": datetime.now(timezone.utc),
                "tp": tp, "sl": sl,
                "scout": sig.scout, "reason": sig.reason,
                "risk": sig.risk, "locked_offset": None,
                "lock_mode": None, "sltp_order_id": None,
                "time_stop_bars": sig.time_stop_bars,
                "step_lock": sig.step_lock,
                "regime": getattr(sig, "regime", ""),
                "lock_style": getattr(sig, "lock_style", ""),
                "tp_dist": abs(tp - sig.entry_price),
                "fav_max": 0.0,
                "atr": sig.atr,
                "strategy_name": cfg.strategy_name,
                "agent_managed": sig.scout in ("wyckoff", "smc", "snr",
                                               "vwap", "ema", "fractal")
                or sig.scout in JUARA_SCOUT_NAMES
                or sig.scout in NEED_MONEY_SCOUT_NAMES,
            }
            self.trades_today += 1
            telegram_notify.notify(
                telegram_notify.format_entry(sig, lot, cfg.symbol,
                                            cfg.interval))
            self._send_entry_chart_async(sig, lot)
            return
        try:
            ack = self.client.open_position(
                cfg.symbol, sig.side, vol_str,
                stop_loss_price=f"{sl:.{self.point_digits}f}",
                take_profit_price=f"{tp:.{self.point_digits}f}",
                comment=(f"{BOT_COMMENT_NEED_MONEY_PREFIX}"
                         f"{sig.scout}-v1"
                         if cfg.strategy_name == "need_money_for_xau"
                         else f"{BOT_COMMENT_JUARA_PREFIX}{sig.scout}-v1"
                         if cfg.strategy_name == "juara6000"
                         else BOT_COMMENT_ADAPTIF
                         if cfg.strategy_name == "ema_smc_fractal_adaptif"
                         else BOT_COMMENT))
        except ExnessApiError as e:
            log.error("open_position failed: %s", e)
            telegram_notify.notify(telegram_notify.format_reject(
                f"Order gagal: {e.code or e}", cfg.symbol,
                strategy_name=cfg.strategy_name, scout=sig.scout))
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
                f"Order tidak terkonfirmasi: {status}", cfg.symbol,
                strategy_name=cfg.strategy_name, scout=sig.scout))
            # It may still have opened: reconcile immediately.
            self.reconcile_snapshot()
            return
        found_id, sltp_order = self._find_our_position_and_sltp()
        self.position = {
            "position_id": found_id or op_id,
            "side": sig.side,
            "open_price": sig.entry_price,
            "volume": vol_str,
            "open_bar_start": open_bar_start,
            "open_time": datetime.now(timezone.utc),
            "tp": tp, "sl": sl,
            "scout": sig.scout, "reason": sig.reason,
            "risk": sig.risk, "locked_offset": None,
            "lock_mode": None,
            "sltp_order_id": (str(sltp_order.get("order_id"))
                              if sltp_order else None),
            "time_stop_bars": sig.time_stop_bars,
            "step_lock": sig.step_lock,
            "regime": getattr(sig, "regime", ""),
            "lock_style": getattr(sig, "lock_style", ""),
            "tp_dist": abs(tp - sig.entry_price),
            "fav_max": 0.0,
            "atr": sig.atr,
            "strategy_name": cfg.strategy_name,
            "agent_managed": sig.scout in ("wyckoff", "smc", "snr",
                                           "vwap", "ema", "fractal")
                or sig.scout in JUARA_SCOUT_NAMES
                or sig.scout in NEED_MONEY_SCOUT_NAMES,
        }
        self.trades_today += 1
        self._missing_snapshot_count = 0
        self._save_position_state()
        log.info("Position opened: %s scout=%s sltp_order=%s",
                 self.position["position_id"], sig.scout,
                 self.position["sltp_order_id"])
        if sig.step_lock and not sltp_order:
            log.warning("No sltp order in snapshot after open; "
                        "step-lock will use virtual enforcement")
        if not sig.step_lock and sig.scout != "alignment" \
                and not sltp_order:
            log.warning("No sltp order in snapshot after open; "
                        "verify broker TP/SL manually")
        telegram_notify.notify(
            telegram_notify.format_entry(sig, lot, cfg.symbol, cfg.interval))
        self._send_entry_chart_async(sig, lot)

    def _find_our_position_and_sltp(self):
        try:
            snap = self.client.get_snapshot()
        except ExnessApiError:
            return None, None
        for pos in self._extract_positions(snap):
            if str(pos.get("instrument")) == self.cfg.symbol and \
                    str(pos.get("state", "open")) == "open":
                pos_id = str(pos.get("position_id"))
                return pos_id, self._sltp_order_for(snap, pos_id)
        return None, None

    def _find_our_position_id(self) -> str | None:
        return self._find_our_position_and_sltp()[0]

    # -- close notification (TP/SL + PnL + chart + PnL card) ---------------
    def _fetch_account_numbers(self) -> dict:
        """Balance/equity/free-margin in USC. Exness may return these
        as strings and under account_state in the snapshot, so parse
        defensively and fall back to the snapshot."""
        out = {"balance": None, "equity": None, "free_margin": None}
        try:
            acct = self.client.get_account()
            out["balance"] = _find_number(
                acct, ("balance", "available_balance"))
            out["equity"] = _find_number(acct, ("equity",))
            out["free_margin"] = _find_number(
                acct, ("free_margin", "margin_free"))
        except Exception as e:
            log.warning("Account fetch failed: %s", e)
        if out["balance"] is None:
            try:
                snap = self.client.get_snapshot()
                state = snap.get("account_state") or snap
                out["balance"] = _find_number(
                    state, ("balance", "available_balance"))
                if out["equity"] is None:
                    out["equity"] = _find_number(state, ("equity",))
                if out["free_margin"] is None:
                    out["free_margin"] = _find_number(
                        state, ("free_margin", "margin_free"))
            except Exception as e:
                log.warning("Snapshot balance fetch failed: %s", e)
        return out

    def _fetch_balance_usc(self) -> float | None:
        return self._fetch_account_numbers()["balance"]

    @staticmethod
    def _unwrap_deal(item) -> dict:
        """History items are {event_time, deal: {...}} per the Exness
        API schema (DealHistoryItem); older defensive code assumed a
        flat deal, which is why close PnL never parsed live."""
        if not isinstance(item, dict):
            return {}
        inner = item.get("deal")
        return inner if isinstance(inner, dict) else item

    @classmethod
    def _deal_profit(cls, item) -> float | None:
        # Schema: deal.profit is a ProfitAmount {amount, currency},
        # amount a decimal string in account currency (USC here).
        deal = cls._unwrap_deal(item)
        profit = deal.get("profit")
        if isinstance(profit, dict):
            amount = profit.get("amount")
            try:
                return float(str(amount).replace(",", ""))
            except (TypeError, ValueError):
                return None
        return _find_number(deal, ("profit", "pnl", "realized_pnl",
                                   "net_profit", "realized_profit"))

    @classmethod
    def _deal_position_id(cls, item):
        deal = cls._unwrap_deal(item)
        for key in ("position_id", "positionId", "position"):
            val = deal.get(key)
            if isinstance(val, dict):
                val = val.get("position_id") or val.get("id")
            if val is not None:
                return str(val)
        return None

    @classmethod
    def _deal_time(cls, item) -> datetime | None:
        """Close time: item.event_time, else deal.create_time."""
        if not isinstance(item, dict):
            return None
        deal = cls._unwrap_deal(item)
        for src in (item, deal):
            for key in ("event_time", "close_time", "closed_at",
                        "close_at", "deal_time", "time", "timestamp",
                        "created_at", "create_time", "date", "open_time"):
                dt = _parse_ts(src.get(key))
                if dt is not None:
                    return dt
        for src in (item, deal):
            for val in src.values():
                if isinstance(val, str) and "T" in val:
                    dt = _parse_ts(val)
                    if dt is not None:
                        return dt
        return None

    def _daily_pnl(self, year: int, month: int):
        """Group this month's close deals by WIB calendar day.
        Returns ({day: {pnl, trades}}, unassigned_count)."""
        wib = ZoneInfo("Asia/Jakarta")
        start = max(datetime(year, month, 1, tzinfo=wib), HISTORY_START)
        end = (datetime(year + 1, 1, 1, tzinfo=wib) if month == 12
               else datetime(year, month + 1, 1, tzinfo=wib))
        now = datetime.now(wib)
        if end > now:
            end = now
        # Fetch in weekly chunks with the default page size. The first
        # live /kalender (2026-12-18) came back empty for a 17-day
        # range with limit=1000, while the bot's short-range deal
        # queries (today / last 6h, limit=200) work -- so stay inside
        # that proven envelope and stitch the month together.
        deals, seen = [], set()
        chunk_start = start
        while chunk_start < end:
            chunk_end = min(chunk_start + timedelta(days=7), end)
            try:
                items = self.client.get_deals_history(
                    chunk_start, chunk_end, deal_type="close",
                    instrument=self.cfg.symbol, limit=200)
            except Exception as e:
                log.warning("Calendar deals fetch %s..%s failed: %s",
                            chunk_start.date(), chunk_end.date(), e)
                items = []
            log.info("Calendar deals %s..%s: %d",
                     chunk_start.date(), chunk_end.date(), len(items or []))
            for deal in items or []:
                key = None
                if isinstance(deal, dict):
                    inner = self._unwrap_deal(deal)
                    key = (inner.get("deal_id") or deal.get("id")
                           or deal.get("deal_id")
                           or deal.get("dealId"))
                    if key is None:
                        stamp = self._deal_time(deal)
                        if stamp is not None:
                            key = (self._deal_position_id(deal),
                                   stamp.isoformat(),
                                   self._deal_profit(deal))
                if key is not None:
                    if key in seen:
                        continue
                    seen.add(key)
                deals.append(deal)
            chunk_start = chunk_end
        if deals and all(self._deal_profit(d) is None for d in deals):
            sample = deals[0] if isinstance(deals[0], dict) else {}
            log.warning("Calendar deals have no readable profit; "
                        "keys=%s", sorted(sample.keys()))
        daily, unassigned = {}, 0
        for deal in deals:
            profit = self._deal_profit(deal)
            if profit is None:
                continue
            dt = self._deal_time(deal)
            if dt is None:
                unassigned += 1
                continue
            day = dt.astimezone(wib)
            if day.year != year or day.month != month:
                continue
            slot = daily.setdefault(day.day, {"pnl": 0.0, "trades": 0})
            slot["pnl"] += profit
            slot["trades"] += 1
        return daily, unassigned

    def _fetch_close_info(self, pos_id, attempts: int = 5,
                          position: dict | None = None) -> dict:
        """PnL + exit price for a just-closed position.

        The close deal can lag the close event by a few seconds, and
        the tracked id can be an operation id when the snapshot lookup
        at entry failed, so: retry, match by position id, then fall
        back to a close deal for this instrument ONLY if it closed
        at/after this position opened. The old unconstrained recency
        fallback reused a previous trade's -65.5 USC deal as phantom
        PnL for a still-open position (2026-12-23).
        """
        opened = (position or {}).get("open_time") or \
            (position or {}).get("open_bar_start")
        if opened is not None and opened.tzinfo is None:
            opened = opened.replace(tzinfo=timezone.utc)
        info = {"pnl_usc": None, "exit_price": None}
        for attempt in range(max(attempts, 1)):
            try:
                now = datetime.now(timezone.utc)
                items = self.client.get_deals_history(
                    now - timedelta(hours=6), now, deal_type="close",
                    instrument=self.cfg.symbol)
            except Exception as e:
                log.warning("Close-deal fetch failed: %s", e)
                items = []
            fallback = None
            fallback_time = None
            for deal in items or []:
                profit = self._deal_profit(deal)
                if profit is None:
                    continue
                exit_price = _find_number(
                    deal, ("close_price", "exit_price", "price"))
                if self._deal_position_id(deal) == str(pos_id):
                    return {"pnl_usc": profit, "exit_price": exit_price}
                if opened is None:
                    continue
                deal_time = self._deal_time(deal)
                if deal_time is None or deal_time < opened - \
                        timedelta(seconds=60):
                    continue
                if fallback_time is None or deal_time >= fallback_time:
                    fallback = {"pnl_usc": profit,
                                "exit_price": exit_price}
                    fallback_time = deal_time
            if fallback is not None and attempt == attempts - 1:
                log.info("Close deal matched by recency fallback "
                         "(tracked id %s not in deals)", pos_id)
                return fallback
            if attempt < attempts - 1:
                time.sleep(2)
        return info

    def _fetch_close_pnl_usc(self, pos_id) -> float | None:
        return self._fetch_close_info(pos_id, attempts=1)["pnl_usc"]

    @staticmethod
    def _lot_of(position, default=0.1) -> float:
        try:
            return float((position or {}).get("volume") or default)
        except (TypeError, ValueError):
            return default

    def _estimate_pnl_usc(self, position, exit_price) -> float | None:
        """Cent account: $1 move at lot 0.1 = 10 USC, so
        pnl_usc = price_diff * lot * 100."""
        if not position or not exit_price or not position.get("open_price"):
            return None
        diff = float(exit_price) - float(position["open_price"])
        if position.get("side") == "sell":
            diff = -diff
        return diff * self._lot_of(position) * 100

    def _send_entry_chart_async(self, sig, lot) -> None:
        bars = list(self.bars)

        def job():
            try:
                png = chart_card.render_chart_png(
                    bars, symbol=self.cfg.symbol,
                    interval=self.cfg.interval,
                    title=f"ENTRY {sig.side.upper()}  |  "
                          f"{datetime.now(ZoneInfo('Asia/Jakarta')):%d %b %Y %H:%M WIB}",
                    side=sig.side, entry=sig.entry_price,
                    tp=sig.tp, sl=sig.sl, last_price=self.last_bid,
                    brand=_brand_for(sig.scout, sig.reason,
                                     self.cfg.strategy_name))
                telegram_notify.send_photo(
                    png, caption=f"📈 Chart entry {sig.side.upper()} "
                                 f"{self.cfg.symbol} @ {sig.entry_price:,.2f}",
                    filename="entry-chart.png")
            except Exception as e:
                log.warning("Entry chart failed: %s", e)

        threading.Thread(target=job, daemon=True,
                         name="tg-entry-chart").start()

    def _notify_close_async(self, reason, pos_id, kind=None,
                            position=None):
        t = threading.Thread(
            target=self._notify_close,
            args=(reason, pos_id),
            kwargs={"kind": kind, "position": position},
            daemon=True, name="tg-close-notify")
        t.start()
        return t

    def _notify_close(self, reason: str, pos_id, kind: str | None = None,
                      position: dict | None = None):
        position = position or {}
        if self.cfg.dry_run or pos_id == "dry-run":
            info = {"pnl_usc": None, "exit_price": self.last_bid}
        else:
            info = self._fetch_close_info(
                pos_id, position=position) if pos_id else \
                {"pnl_usc": None, "exit_price": None}
        pnl, exit_price = info["pnl_usc"], info["exit_price"]
        # Close deal baru kebaca sekarang; cache targetStop yang
        # sempat ke-fetch sebelum deal muncul tidak boleh basi.
        self._invalidate_daily_realized()
        estimated = False
        # Exit price fallback: last tick. Kind fallback: whichever of
        # TP/SL the exit price is closer to. PnL fallback: estimate
        # from entry->exit. The title must never be generic again.
        if exit_price is None:
            exit_price = self.last_bid
        if kind is None and pnl is not None:
            kind = "tp" if pnl > 0 else "sl" if pnl < 0 else None
        if kind is None and exit_price and position.get("tp") \
                and position.get("sl"):
            kind = ("tp" if abs(exit_price - position["tp"])
                    <= abs(exit_price - position["sl"]) else "sl")
        if pnl is None:
            pnl = self._estimate_pnl_usc(position, exit_price)
            estimated = pnl is not None
        balance = self._fetch_balance_usc()
        log.info("Close notify: kind=%s pnl_usc=%s estimated=%s "
                 "balance_usc=%s", kind, pnl, estimated, balance)
        lot = self._lot_of(position, self.cfg.strategy.fixed_lot)
        telegram_notify.notify(telegram_notify.format_close(
            reason, self.cfg.symbol, pnl_usc=pnl, balance_usc=balance,
            kind=kind, side=position.get("side"),
            entry=position.get("open_price"), exit_price=exit_price,
            lot=lot, estimated=estimated,
            scout=position.get("scout"),
            regime=position.get("regime"),
            strategy_name=position.get("strategy_name")
            or self.cfg.strategy_name,
            scout_reason=position.get("reason")))
        # Chart + PnL card (best effort; text already sent).
        try:
            png = chart_card.render_chart_png(
                list(self.bars), symbol=self.cfg.symbol,
                interval=self.cfg.interval,
                title={"tp": "KENA TP", "sl": "KENA SL",
                       "time": "TIME STOP"}.get(kind, "POSISI DITUTUP"),
                side=position.get("side"),
                entry=position.get("open_price"),
                tp=position.get("tp"), sl=position.get("sl"),
                last_price=exit_price,
                brand=_brand_for(position.get("scout"),
                                 position.get("reason"),
                                 position.get("strategy_name")
                                 or self.cfg.strategy_name))
            telegram_notify.send_photo(
                png, caption="📊 Chart saat posisi ditutup",
                filename="close-chart.png")
        except Exception as e:
            log.warning("Close chart failed: %s", e)
        try:
            opened = position.get("open_time") or \
                position.get("open_bar_start")
            duration = None
            if opened is not None:
                if opened.tzinfo is None:
                    opened = opened.replace(tzinfo=timezone.utc)
                duration = (datetime.now(timezone.utc)
                            - opened).total_seconds() / 60
            card = chart_card.render_pnl_card_png(
                pnl, kind=kind, symbol=self.cfg.symbol,
                side=position.get("side"), lot=lot,
                entry=position.get("open_price"),
                exit_price=exit_price, balance_usc=balance,
                duration_min=duration,
                wallpaper_path=WALLPAPER_PATH,
                brand=_brand_for(position.get("scout"),
                                 position.get("reason"),
                                 position.get("strategy_name")
                                 or self.cfg.strategy_name))
            telegram_notify.send_photo(
                card, caption="🧾 Card PnL", filename="pnl-card.png")
        except Exception as e:
            log.warning("PnL card failed: %s", e)

    def _close_position(self, reason: str, kind: str = "time") -> None:
        if self.position is None:
            return
        pos_id = self.position["position_id"]
        closed_pos = dict(self.position)
        # Time-stop closes happen at a bar close: the caller sets
        # _exit_bar_override to that closed bar so the NEXT bar's
        # signal is already allowed (backtest chief semantics).
        # Intrabar closes (virtual lock) record the forming bar.
        exit_bar = getattr(self, "_exit_bar_override", None)
        self._exit_bar_override = None
        if self.cfg.dry_run or pos_id == "dry-run":
            log.info("[DRY RUN] would close position (%s)", reason)
            self.position = None
            self._record_exit_bar(exit_bar)
            self._save_position_state()
            self._invalidate_daily_realized()
            self._notify_close_async(reason, pos_id, kind=kind,
                                     position=closed_pos)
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
                    f"dan coba lagi bar berikutnya", self.cfg.symbol,
                    strategy_name=closed_pos.get("strategy_name")
                    or self.cfg.strategy_name,
                    scout=closed_pos.get("scout")))
                return
        except ExnessApiError as e:
            log.error("close_position failed: %s; position kept", e)
            telegram_notify.notify(telegram_notify.format_reject(
                f"Close posisi gagal: {e}; bot tetap pegang posisi "
                f"dan coba lagi bar berikutnya", self.cfg.symbol,
                strategy_name=closed_pos.get("strategy_name")
                or self.cfg.strategy_name,
                scout=closed_pos.get("scout")))
            return
        self._stash_last_agent_position(closed_pos)
        self.position = None
        self._missing_snapshot_count = 0
        self._record_exit_bar(exit_bar)
        self._save_position_state()
        self._invalidate_daily_realized()
        self._notify_close_async(reason, pos_id, kind=kind,
                                 position=closed_pos)

    # -- Telegram commands (owner only) ---------------------------------------
    def _telegram_loop(self) -> None:
        """Long-poll getUpdates in its own thread. Only the owner's
        chat id is answered; read-only commands + wallpaper upload,
        nothing here can open/close a trade."""
        if not telegram_notify.configured():
            log.info("Telegram commands off (token/chat id empty)")
            return
        offset = None
        # Skip backlog so a restart does not replay old commands.
        try:
            backlog = telegram_notify.get_updates(timeout=0)
            if backlog:
                offset = backlog[-1]["update_id"] + 1
        except Exception:
            pass
        log.info("Telegram command loop started")
        while not self._stop.is_set():
            updates = telegram_notify.get_updates(offset=offset, timeout=25)
            if not updates:
                self._stop.wait(timeout=2)
                continue
            for upd in updates:
                offset = upd.get("update_id", offset or 0) + 1
                try:
                    self._handle_telegram_update(upd)
                except Exception as e:
                    log.warning("Telegram command failed: %s", e)

    def _handle_telegram_update(self, upd: dict) -> None:
        msg = upd.get("message") or {}
        chat_id = str((msg.get("chat") or {}).get("id", ""))
        if chat_id != str(telegram_notify.CHAT_ID):
            log.info("Ignoring Telegram message from non-owner chat")
            return
        # Photo (or image document) = new PnL-card wallpaper.
        photo = msg.get("photo") or []
        doc = msg.get("document") or {}
        if photo or str(doc.get("mime_type", "")).startswith("image/"):
            file_id = (photo[-1].get("file_id") if photo
                       else doc.get("file_id"))
            self._set_wallpaper(file_id)
            return
        text = str(msg.get("text") or "").strip()
        if not text.startswith("/"):
            return
        parts = text.split()
        cmd = parts[0].lower().split("@")[0]
        arg = parts[1].lower() if len(parts) > 1 else ""
        handler = {
            "/status": self._cmd_status,
            "/posisi": self._cmd_posisi,
            "/saldo": self._cmd_saldo,
            "/pnl": self._cmd_pnl,
            "/kalender": lambda: self._cmd_kalender(arg),
            "/calendar": lambda: self._cmd_kalender(arg),
            "/profit": lambda: self._cmd_kalender(arg),
            "/chart": self._cmd_chart,
            "/wallpaper": lambda: self._cmd_wallpaper(arg),
            "/dashboard": self._cmd_dashboard,
            "/help": lambda: telegram_notify.notify(
                telegram_notify.format_help(self.cfg.strategy_name)),
            "/start": lambda: telegram_notify.notify(
                telegram_notify.format_help(self.cfg.strategy_name)),
        }.get(cmd)
        if handler:
            handler()
        else:
            telegram_notify.notify(
                "Command nggak dikenal bro.\n\n"
                + telegram_notify.format_help(self.cfg.strategy_name))

    def _cmd_status(self) -> None:
        with self._lock:
            has_pos = self.position is not None
            bid, ask = self.last_bid, self.last_ask
            last_bar = self.last_bar_time
        telegram_notify.notify(telegram_notify.format_status(
            symbol=self.cfg.symbol, interval=self.cfg.interval,
            lot=self.cfg.strategy.fixed_lot, dry_run=self.cfg.dry_run,
            bid=bid, ask=ask, has_position=has_pos,
            trades_today=self.trades_today,
            uptime_min=(time.time() - self.started_at) / 60,
            last_bar_wib=(last_bar.astimezone(
                ZoneInfo("Asia/Jakarta")).strftime("%H:%M WIB")
                if last_bar else None)))

    def _cmd_posisi(self) -> None:
        with self._lock:
            pos = dict(self.position) if self.position else None
            bid, ask = self.last_bid, self.last_ask
        if not pos:
            telegram_notify.notify(
                "📦 *POSISI*\n━━━━━━━━━━━━━━━\n"
                "Tidak ada posisi terbuka, bot lagi menunggu sinyal "
                "scout.\n" f"🕐 {telegram_notify._now_wib()}")
            return
        price_now = bid if pos.get("side") == "buy" else ask
        floating = self._estimate_pnl_usc(pos, price_now)
        elapsed = 0
        if pos.get("open_bar_start") is not None:
            now_bar = _floor_bar(self._now_tz(), self.cfg.interval)
            elapsed = bars_since_open(pos["open_bar_start"], now_bar,
                                      self.cfg.interval)
        telegram_notify.notify(telegram_notify.format_position(
            symbol=self.cfg.symbol, side=pos.get("side"),
            entry=pos.get("open_price"),
            lot=self._lot_of(pos, self.cfg.strategy.fixed_lot),
            tp=pos.get("tp"), sl=pos.get("sl"), price_now=price_now,
            floating_usc=floating, bars_open=elapsed,
            time_stop_bars=self._position_time_stop_limit(),
            scout=pos.get("scout"),
            regime=pos.get("regime"),
            locked_offset=pos.get("locked_offset"),
            agent_managed=bool(pos.get("agent_managed", True))))

    def _cmd_saldo(self) -> None:
        nums = self._fetch_account_numbers()
        telegram_notify.notify(telegram_notify.format_balance(
            balance_usc=nums["balance"], equity_usc=nums["equity"],
            free_margin_usc=nums["free_margin"]))

    def _cmd_pnl(self) -> None:
        wib = ZoneInfo("Asia/Jakarta")
        now_wib = datetime.now(wib)
        day_start = now_wib.replace(hour=0, minute=0, second=0,
                                    microsecond=0)
        total, wins, losses = 0.0, 0, 0
        try:
            deals = self.client.get_deals_history(
                day_start, now_wib, deal_type="close",
                instrument=self.cfg.symbol)
        except Exception as e:
            log.warning("PnL-today fetch failed: %s", e)
            deals = []
        for deal in deals or []:
            profit = self._deal_profit(deal)
            if profit is None:
                continue
            total += profit
            if profit > 0:
                wins += 1
            elif profit < 0:
                losses += 1
        balance = self._fetch_balance_usc()
        telegram_notify.notify(telegram_notify.format_pnl_day(
            total_usc=total, wins=wins, losses=losses,
            balance_usc=balance))
        try:
            card = chart_card.render_pnl_card_png(
                total, kind="day", symbol=self.cfg.symbol,
                subtitle=f"Menang {wins} / Kalah {losses}",
                balance_usc=balance, wallpaper_path=WALLPAPER_PATH,
                brand=_brand_for(strategy_name=self.cfg.strategy_name))
            telegram_notify.send_photo(card, caption="🧾 Card PnL hari ini",
                                       filename="pnl-day.png")
        except Exception as e:
            log.warning("PnL day card failed: %s", e)

    def _cmd_kalender(self, arg: str = "") -> None:
        wib = ZoneInfo("Asia/Jakarta")
        now = datetime.now(wib)
        year, month = now.year, now.month
        if arg in ("lalu", "kemarin", "prev", "last"):
            month -= 1
            if month == 0:
                year, month = year - 1, 12
        elif arg:
            try:
                y, m = arg.split("-")
                year, month = int(y), int(m)
                assert 1 <= month <= 12
            except Exception:
                telegram_notify.notify(
                    "Formatnya /kalender, /kalender lalu, atau "
                    "/kalender 2026-11 ya bro.")
                return
        daily, unassigned = self._daily_pnl(year, month)
        total = sum(v["pnl"] for v in daily.values())
        win_days = sum(1 for v in daily.values() if v["pnl"] > 0)
        loss_days = sum(1 for v in daily.values() if v["pnl"] < 0)
        trades = sum(v["trades"] for v in daily.values())
        telegram_notify.notify(telegram_notify.format_calendar(
            year=year, month=month, total_usc=total,
            win_days=win_days, loss_days=loss_days, trades=trades,
            unassigned=unassigned,
            from_label="15 Desember 2026"
            if (year, month) == (2026, 12) else None))
        try:
            png = chart_card.render_profit_calendar_png(
                year, month, daily, symbol=self.cfg.symbol,
                wallpaper_path=WALLPAPER_PATH, today=now.date(),
                start_day=15 if (year, month) == (2026, 12) else 1)
            telegram_notify.send_photo(
                png, caption="🗓️ Profit calendar "
                             f"{chart_card.MONTHS_ID[month]} {year}",
                filename="profit-calendar.png")
        except Exception as e:
            log.warning("Profit calendar failed: %s", e)
            telegram_notify.notify(
                "Gambar kalender gagal dibuat barusan, coba lagi.")

    def _cmd_chart(self) -> None:
        with self._lock:
            pos = dict(self.position) if self.position else None
            bars = list(self.bars)
            bid = self.last_bid
        if not bars:
            telegram_notify.notify("Chart belum siap, candle masih kosong.")
            return
        try:
            png = chart_card.render_chart_png(
                bars, symbol=self.cfg.symbol, interval=self.cfg.interval,
                title=datetime.now(ZoneInfo("Asia/Jakarta")).strftime(
                    "%d %b %Y %H:%M WIB"),
                side=(pos or {}).get("side"),
                entry=(pos or {}).get("open_price"),
                tp=(pos or {}).get("tp"), sl=(pos or {}).get("sl"),
                last_price=bid,
                brand=_brand_for((pos or {}).get("scout"),
                                 (pos or {}).get("reason"),
                                 (pos or {}).get("strategy_name")
                                 or self.cfg.strategy_name))
            telegram_notify.send_photo(
                png, caption=f"📊 {self.cfg.symbol} M{self.cfg.interval}",
                filename="chart.png")
        except Exception as e:
            log.warning("Chart command failed: %s", e)
            telegram_notify.notify("Chart gagal dibuat barusan, coba lagi.")

    def _cmd_wallpaper(self, arg: str) -> None:
        if arg in ("reset", "hapus", "default", "off"):
            try:
                os.remove(WALLPAPER_PATH)
            except FileNotFoundError:
                pass
            telegram_notify.notify(
                "🖼️ Wallpaper card + kalender dibalikin ke bawaan.")
            return
        current = ("pakai foto kiriman lo" if os.path.exists(WALLPAPER_PATH)
                   else "masih bawaan")
        telegram_notify.notify(
            "🖼️ *WALLPAPER CARD + KALENDER*\n━━━━━━━━━━━━━━━\n"
            f"Sekarang: {current}.\n\n"
            "Ganti: kirim foto ke bot ini (boleh caption /wallpaper), "
            "langsung kepasang + gue kirim contoh card-nya.\n"
            "Balik bawaan: /wallpaper reset\n\n"
            "Catatan: foto kesimpan di container Railway, jadi kalau "
            "bot di-redeploy wallpaper balik bawaan dan tinggal kirim "
            "ulang fotonya.")

    def _cmd_dashboard(self) -> None:
        import dashboard
        url = dashboard.generate_magic_link(
            account_id=self.cfg.account_id,
            bot_token=telegram_notify.TOKEN or os.getenv("TELEGRAM_BOT_TOKEN", ""),
            dashboard_secret=getattr(self.cfg, "dashboard_secret", None) or None,
            public_url=getattr(self.cfg, "dashboard_public_url", None) or None,
        )
        if not url:
            telegram_notify.notify(
                "🌐 *DASHBOARD WEB*\n━━━━━━━━━━━━━━━\n"
                "URL publik belum tersedia (`DASHBOARD_PUBLIC_URL` atau "
                "`RAILWAY_PUBLIC_DOMAIN` kosong).\n"
                "Aktifkan Public Networking di Railway (target port 8080 / "
                "$PORT) atau set `DASHBOARD_PUBLIC_URL`.")
            return
        public_url = dashboard.resolve_public_base_url(
            public_url=getattr(self.cfg, "dashboard_public_url", None) or None)
        if dashboard.dashboard_public_enabled() and public_url:
            telegram_notify.notify(
                "⚡ *KILLUA BLITZ — DASHBOARD PUBLIC*\n━━━━━━━━━━━━━━━\n"
                "Dashboard branding (hanya-baca / read-only, ID akun tidak ditampilkan):\n"
                f"{public_url}\n\n"
                "🌐 Link ini boleh dibagikan buat branding.")
            return
        telegram_notify.notify(
            "⚡ *KILLUA BLITZ — LINK LOGIN DASHBOARD*\n━━━━━━━━━━━━━━━\n"
            "Link ini berlaku *10 menit* (hanya-baca / read-only):\n"
            f"{url}\n\n"
            "🔒 Jangan bagikan link ini ke siapa pun.")

    def _set_wallpaper(self, file_id) -> None:
        data = telegram_notify.download_file(file_id) if file_id else None
        if not data:
            telegram_notify.notify(
                "Foto gagal diunduh dari Telegram, kirim ulang ya bro.")
            return
        try:
            w, h = chart_card.save_wallpaper(data, WALLPAPER_PATH)
        except Exception as e:
            log.warning("Wallpaper save failed: %s", e)
            telegram_notify.notify(
                "File itu nggak kebaca sebagai gambar, kirim foto lain ya.")
            return
        log.info("PnL wallpaper updated (%dx%d)", w, h)
        telegram_notify.notify(
            "🖼️ Wallpaper kepasang buat card PnL + profit calendar. "
            "Ini contoh dua-duanya:")
        try:
            card = chart_card.render_pnl_card_png(
                50.0, kind="tp", symbol=self.cfg.symbol, side="sell",
                lot=self.cfg.strategy.fixed_lot,
                subtitle="Contoh card PnL",
                wallpaper_path=WALLPAPER_PATH,
                brand=_brand_for(strategy_name=self.cfg.strategy_name))
            telegram_notify.send_photo(card, caption="🧾 Contoh card PnL",
                                       filename="pnl-card-preview.png")
            now = datetime.now(ZoneInfo("Asia/Jakarta"))
            sample = {max(now.day - 2, 1): {"pnl": 50.0, "trades": 1},
                      max(now.day - 1, 1): {"pnl": -55.0, "trades": 1},
                      now.day: {"pnl": 100.0, "trades": 2}}
            cal = chart_card.render_profit_calendar_png(
                now.year, now.month, sample, symbol=self.cfg.symbol,
                wallpaper_path=WALLPAPER_PATH, today=now.date(),
                start_day=15 if (now.year, now.month) == (2026, 12)
                else 1)
            telegram_notify.send_photo(
                cal, caption="🗓️ Contoh profit calendar "
                             "(data asli: /kalender)",
                filename="profit-calendar-preview.png")
        except Exception as e:
            log.warning("Wallpaper preview failed: %s", e)

    def _start_dashboard(self) -> None:
        """Start dashboard once, before market-open waits in startup().

        Weekend/daily-break redeploys can sit in startup() for hours while
        XAUUSD is trading_disabled; the read-only dashboard and Telegram
        /dashboard link must still work then. Fail-safe: never block trading.
        """
        if getattr(self, "_dashboard_server", None) is not None:
            return
        if not getattr(self.cfg, "dashboard_enabled", True):
            return
        try:
            import dashboard
            self._dashboard_server, _ = dashboard.start_dashboard_thread(
                self, port=getattr(self.cfg, "dashboard_port", None))
        except Exception as e:
            log.warning("Dashboard startup skipped: %s", e)

    # -- main loop ---------------------------------------------------------------
    def run(self) -> None:
        # Dashboard + Telegram commands first: startup() may wait for the
        # market to reopen (weekend/daily break) before returning.
        self._start_dashboard()
        threading.Thread(target=self._telegram_loop, daemon=True,
                         name="telegram-commands").start()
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
        self._start_dashboard()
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
            if getattr(self, "_dashboard_server", None) is not None:
                try:
                    import dashboard
                    dashboard.stop_dashboard_server(self._dashboard_server)
                except Exception:
                    pass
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
