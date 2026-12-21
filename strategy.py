"""Pure strategy logic for the XAUUSD Round-Number Liquidity Sweep -> VWAP
Reversion Scalper.

This is a line-by-line Python mirror of
`XAUUSD-Round-Sweep-VWAP-FixedLot.mq5` (MQL5).  It has no network or
trading side effects, so it can be unit-tested offline with synthetic
candles (see test_strategy.py).

MQL5 -> Python mapping
-----------------------
* iOpen/iHigh/iLow/iClose/iVolume(_Period, 1)  -> the last CLOSED bar,
  i.e. ``bars[-1]`` in the list passed to :func:`evaluate_signal`.
* iATR(_Period, 14)                            -> :func:`atr_wilder`
  (Wilder's smoothing, same as MT5).
* SessionVWAP()                                -> :func:`session_vwap`
  (typical price weighted by tick volume, from day start, closed bars).
* AvgVol()                                     -> mean volume of the 20
  bars before the signal bar (MQL5 indexes 2..21).
* ask - bid (price units)                   -> ``spread_usd``
  computed by the caller from live bid/ask and the instrument's
  point size (10 ** -point_digits).
* TimeCurrent() hour                           -> ``hour`` passed in by
  the caller (feed/server timezone, see README).
* TradesToday() (magic-filtered deals)         -> ``trades_today``
  counted by the caller from the deals history.
* iBarShift(open_time) >= TimeStopBars         -> :func:`bars_since_open`.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime
from zoneinfo import ZoneInfo


@dataclass
class Candle:
    """One closed M5 bar. ``time`` is the bar OPEN time (UTC-aware)."""

    time: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float  # tick volume (MT5 iVolume / Exness candle volume)


@dataclass
class StrategyConfig:
    round_step: float = 5.0
    sweep_min: float = 0.30
    sweep_max: float = 2.50
    vol_mult: float = 1.6
    vol_lookback: int = 20
    wick_ratio: float = 0.5
    atr_period: int = 14
    atr_min: float = 0.80
    atr_max: float = 4.00
    min_rr: float = 1.2
    sl_buffer: float = 0.20
    tp_flat: float = 0.0  # >0: flat TP distance from entry (price units)
    sl_flat: float = 0.0  # >0: flat SL distance from entry (price units)
    require_vwap_side: bool = True  # BUY only below VWAP / SELL only above
    require_sweep: bool = True  # False: plain hammer / shooting-star entry
    use_atr_filter: bool = True  # False: ignore ATR range gate
    time_stop_bars: int = 0  # 0 = no time stop (removed 2026-12-18)
    start_hour: int = 9
    end_hour: int = 20
    fixed_lot: float = 0.5
    max_spread_usd: float = 0.60  # spread cap in price units ($)
    max_trades_day: int = 4
    min_wick_usd: float = 0.0  # long wick (red BUY / green SELL) min $
    align_tol_usd: float = 0.30  # body-edge alignment tolerance ($)
    require_first_color: bool = True  # candle 1 same color as candle 2
    doji_body_ratio: float = 0.10  # body <= ratio*range = thin doji
    min_body_usd: float = 0.8  # each of candles 1-3 body must be >= this
    # --- Agent Wyckoff+SMC (backtest agent_xau_backtest.py) ---
    agent_range_bars: int = 100       # Wyckoff range lookback (prior bars)
    agent_vol_mult: float = 1.2       # Wyckoff volume vs SMA20 (incl. bar)
    agent_swing: int = 5              # SMC pivot swing length
    agent_sl_atr_mult: float = 2.0    # SL = 2 x ATR14  (= 1R)
    agent_tp_rr: float = 2.0          # TP = 2R
    agent_smc_time_stop_bars: int = 48
    agent_min_history_bars: int = 261  # backtest signals start at bar 260
    # --- Agent SNR + VWAP stabil (backtest pair_custom_grid.py) ---
    snr_swing: int = 8                # pivot bars each side, known +8 bars
    snr_sl_atr_mult: float = 1.5      # SNR SL = 1.5 x ATR14 (= 1R)
    snr_tp_rr: float = 1.5            # SNR TP = 1.5R
    snr_time_stop_bars: int = 48
    vwap_sl_atr_mult: float = 2.0     # VWAP SL = 2 x ATR14 (= 1R)
    vwap_tp_rr: float = 3.0           # VWAP TP = 3R, no time stop
    snr_vwap_min_history_bars: int = 261  # backtest signals start bar 260
    # --- Agent EMA Cross + SMC stabil (restart_grid_2026-12-19.py) ---
    ema_fast: int = 10
    ema_slow: int = 20
    ema_smc_atr_period: int = 12      # ATR length both scouts (user 2026-12-19)
    ema_sl_atr_mult: float = 2.5      # EMA SL = 2.5 x ATR12 (= 1R)
    ema_tp_rr: float = 1.5            # EMA TP = 1.5R, no time stop
    ema_smc_swing: int = 5            # SMC pivot swing length
    ema_smc_sl_atr_mult: float = 2.0  # SMC SL = 2 x ATR12 (= 1R)
    ema_smc_tp_rr: float = 3.0        # SMC TP = 3R
    ema_smc_time_stop_bars: int = 48
    ema_smc_tp_offset_usd: float = 0.50  # TP moved $0.50 closer (=5 USC lot 0.10, user 2026-12-19)
    ema_smc_min_history_bars: int = 261  # backtest signals start bar 260
    # --- Fractal Drift scout3 gacor stabil (REBUILD, user 2026-12-19) ---
    fractal_length: int = 30
    fractal_dim_smooth: int = 5
    fractal_drift_lb: int = 5
    fractal_disp_w: float = 0.5
    fractal_press_smooth: int = 10
    fractal_base_thr: float = 0.4
    fractal_protection: float = 0.5
    fractal_impulse_atr: float = 1.25
    fractal_atr_period: int = 14  # drift/disp normalisation (rebuild)
    fractal_sl_atr_mult: float = 2.0   # Fractal SL = 2 x ATR12 (= 1R)
    fractal_tp_rr: float = 2.0         # Fractal TP = 2R - $0.50 offset
    fractal_time_stop_bars: int = 48
    # --- Gacor Stabil Adaptif Bebas (user switch 2026-12-22) ---
    # Backtest: ema_smc_fractal_adaptif_bebas_2026-12-22.py modes.gacor_stabil
    # combined +7,033/DD-260/n178, TV sebulan +3,090/DD-206/n84 (lot 0.10,
    # spread 3.5 USC/trade). Code defaults ONLY, no Railway Variables.
    adaptif_ema_fast: int = 21
    adaptif_ema_slow: int = 55
    adaptif_ema_filter: int = 200       # BUY close>EMA200, SELL close<EMA200
    adaptif_ema_atr_period: int = 14
    adaptif_ema_sl_atr_mult: float = 3.0
    adaptif_ema_tp_rr: float = 1.0
    adaptif_ema_time_stop_bars: int = 0
    adaptif_smc_swing: int = 10
    adaptif_smc_atr_period: int = 14
    adaptif_smc_sl_atr_mult: float = 2.0
    adaptif_smc_tp_rr: float = 4.0
    adaptif_smc_time_stop_bars: int = 96
    adaptif_fractal_length: int = 20
    adaptif_fractal_dim_smooth: int = 5
    adaptif_fractal_drift_lb: int = 20
    adaptif_fractal_disp_w: float = 0.5
    adaptif_fractal_press_smooth: int = 3
    adaptif_fractal_base_thr: float = 0.4
    adaptif_fractal_protection: float = 0.5
    adaptif_fractal_impulse_atr: float = 1.25
    adaptif_fractal_atr_period: int = 14  # drift/disp normalisation
    adaptif_fractal_exit_atr_period: int = 12
    adaptif_fractal_sl_atr_mult: float = 3.0
    adaptif_fractal_tp_rr: float = 4.0
    adaptif_fractal_time_stop_bars: int = 48
    adaptif_tp_offset_usd: float = 0.50
    adaptif_min_history_bars: int = 261  # backtest signals start bar 260
    # Regime gate thresholds (adaptif_regime_2026-12-22.py Feat)
    adaptif_brutal_atr_ratio: float = 1.6    # ATR14/SMA100(ATR14) >=
    adaptif_compression_width_ratio: float = 0.75  # width20/SMA50 <=
    adaptif_trend_adx_min: float = 20.0
    adaptif_trend_slope_min: float = 0.3     # |EMA200 slope20|/ATR14 >=


@dataclass
class Signal:
    side: str  # "buy" | "sell"
    entry_price: float  # ask for buy, bid for sell
    sl: float
    tp: float
    risk: float
    level: float  # round level that was swept
    sweep_depth: float
    vwap: float
    atr: float
    scout: str = "alignment"  # alignment | wyckoff | smc | snr | vwap | ema
    reason: str = ""          # spring/sos/choch detail for logs/Telegram
    time_stop_bars: int = 0   # per-position; 0 = none (Wyckoff/alignment)
    step_lock: bool = False   # agent_ws only; ema_smc/snr_vwap native TP/SL
    atr_period: int = 14      # ATR length behind sig.atr (ema_smc: 12)
    tp_offset_usd: float = 0.0  # TP shortened by this (ema_smc: 0.50)
    regime: str = ""            # adaptif gate regime at signal bar
    lock_style: str = ""        # "" none | "r" step-lock | "ibnu" $-levels


# ---------------------------------------------------------------------------
# Indicators
# ---------------------------------------------------------------------------

def _true_range(bar: Candle, prev_close: float | None) -> float:
    if prev_close is None:
        return bar.high - bar.low
    return max(
        bar.high - bar.low,
        abs(bar.high - prev_close),
        abs(bar.low - prev_close),
    )


def atr_wilder(bars: list[Candle], period: int = 14) -> float | None:
    """Wilder's ATR as of the last bar in ``bars`` (all closed bars).

    First ATR value is the simple mean of the first ``period`` true
    ranges, then smoothed: ATR = (prev_ATR * (period-1) + TR) / period.
    Returns None when there are not enough bars.
    """
    if len(bars) < period + 1:
        return None
    trs = [_true_range(bars[0], None)]
    for i in range(1, len(bars)):
        trs.append(_true_range(bars[i], bars[i - 1].close))
    atr = sum(trs[1:period + 1]) / period
    for tr in trs[period + 1:]:
        atr = (atr * (period - 1) + tr) / period
    return atr


def session_vwap(bars: list[Candle], day_start: datetime) -> float:
    """Volume-weighted typical price of closed bars since ``day_start``.

    Mirrors MQL5 SessionVWAP(): typical = (H+L+C)/3, weight = volume.
    Returns 0 when there is no volume (caller treats it as "no VWAP").
    """
    pv = 0.0
    v = 0.0
    for b in bars:
        if b.time < day_start:
            continue
        tp = (b.high + b.low + b.close) / 3.0
        pv += tp * b.volume
        v += b.volume
    return pv / v if v > 0 else 0.0


def avg_volume(bars: list[Candle], lookback: int = 20) -> float | None:
    """Mean volume of the ``lookback`` bars before the last bar.

    Mirrors MQL5 AvgVol() which averages indexes 2..21 relative to the
    signal bar (index 1). Returns None when not enough history exists.
    """
    if len(bars) < lookback + 1:
        return None
    window = bars[-(lookback + 1):-1]
    return sum(b.volume for b in window) / len(window)


# ---------------------------------------------------------------------------
# Lot / time-stop helpers
# ---------------------------------------------------------------------------

def fixed_lot(lot: float, vol_min: float, vol_max: float,
              vol_step: float) -> float:
    """Fixed lot adjusted to the broker's volume step/min/max.

    Mirrors MQL5 Lots(): floor to step, 0 when below the minimum.
    """
    if vol_step > 0:
        lot = math.floor(lot / vol_step) * vol_step
    if lot < vol_min:
        return 0.0
    return min(lot, vol_max)


def bars_since_open(open_bar_start: datetime, current_bar_start: datetime,
                    interval_minutes: int) -> int:
    """Bars elapsed since the bar that contains the position open time.

    Mirrors MQL5 ``iBarShift(open_time)``: 0 while still inside the open
    bar, 1 after the first bar close, and so on.
    """
    delta = (current_bar_start - open_bar_start).total_seconds()
    return int(delta // (interval_minutes * 60))


def in_trading_hours(hour: int, start_hour: int = 9, end_hour: int = 20) -> bool:
    return start_hour <= hour < end_hour


# ---------------------------------------------------------------------------
# Signal evaluation (the whole MQL5 OnTick signal block, pure)
# ---------------------------------------------------------------------------

_EPS = 1e-9


def _lower_wick(b: Candle) -> float:
    return min(b.open, b.close) - b.low


def _upper_wick(b: Candle) -> float:
    return b.high - max(b.open, b.close)


def _is_thin_doji(b: Candle, ratio: float) -> bool:
    rng = b.high - b.low
    return rng > 0 and abs(b.close - b.open) <= ratio * rng


def evaluate_signal(
    bars: list[Candle],
    day_start: datetime,
    bid: float,
    ask: float,
    spread_usd: float,
    hour: int,
    trades_today: int,
    cfg: StrategyConfig | None = None,
) -> Signal | None:
    """Body-alignment 4-candle sequence (user guide, locked 2026-12-14).

    bars[-3], bars[-2], bars[-1] are candles 1-3 (closed); entry is at
    the open of candle 4, i.e. the current bid/ask.

    BUY:  candle 2 red, candle 3 green (candle 1 red when required),
          body BOTTOMS of candles 2-3 aligned within align_tol_usd,
          red lower wick LONGER than green lower wick and at least
          min_wick_usd.
    SELL: candle 2 green, candle 3 red (candle 1 green when required),
          body TOPS aligned, green upper wick longer than red upper
          wick and at least min_wick_usd.
    Wick comparison reversed -> NO ENTRY (guide's bottom panels).
    """
    cfg = cfg or StrategyConfig()
    if len(bars) < 3:
        return None
    if not in_trading_hours(hour, cfg.start_hour, cfg.end_hour):
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    if cfg.max_trades_day > 0 and trades_today >= cfg.max_trades_day:
        return None

    atr = atr_wilder(bars, cfg.atr_period) or 0.0
    vwap = session_vwap(bars, day_start)
    c1, c2, c3 = bars[-3], bars[-2], bars[-1]
    # Thin-doji filter (user rule 2026-12-15): if candle 2 OR candle 3
    # is a thin doji (weak momentum), no entry even when aligned.
    if cfg.doji_body_ratio > 0 and (
            _is_thin_doji(c2, cfg.doji_body_ratio)
            or _is_thin_doji(c3, cfg.doji_body_ratio)):
        return None
    # Minimum body (user rule 2026-12-15): candles 1, 2 and 3 must each
    # have a body of at least $0.8, otherwise no entry.
    if cfg.min_body_usd > 0 and any(
            abs(c.close - c.open) < cfg.min_body_usd - 1e-9
            for c in (c1, c2, c3)):
        return None

    def flat_or_fallback(side, entry, sl_fallback):
        if cfg.tp_flat > 0 and cfg.sl_flat > 0:
            if side == "buy":
                return entry - cfg.sl_flat, entry + cfg.tp_flat, cfg.sl_flat
            return entry + cfg.sl_flat, entry - cfg.tp_flat, cfg.sl_flat
        risk = abs(entry - sl_fallback)
        tp = entry + cfg.min_rr * risk if side == "buy" \
            else entry - cfg.min_rr * risk
        return sl_fallback, tp, risk

    # --- BUY: red -> green, body bottoms aligned, red wick longer ---
    buy_ok = (c2.close < c2.open and c3.close > c3.open
              and (not cfg.require_first_color or c1.close < c1.open))
    align_buy = abs(min(c2.open, c2.close) - min(c3.open, c3.close))
    if buy_ok and align_buy <= cfg.align_tol_usd \
            and _lower_wick(c2) > _lower_wick(c3) \
            and _lower_wick(c2) >= cfg.min_wick_usd:
        sl, tp, risk = flat_or_fallback("buy", ask, c2.low - cfg.sl_buffer)
        return Signal(side="buy", entry_price=ask, sl=sl, tp=tp, risk=risk,
                      level=min(c3.open, c3.close),
                      sweep_depth=_lower_wick(c2) - _lower_wick(c3),
                      vwap=vwap, atr=atr)

    # --- SELL: green -> red, body tops aligned, green wick longer ---
    sell_ok = (c2.close > c2.open and c3.close < c3.open
               and (not cfg.require_first_color or c1.close > c1.open))
    align_sell = abs(max(c2.open, c2.close) - max(c3.open, c3.close))
    if sell_ok and align_sell <= cfg.align_tol_usd \
            and _upper_wick(c2) > _upper_wick(c3) \
            and _upper_wick(c2) >= cfg.min_wick_usd:
        sl, tp, risk = flat_or_fallback("sell", bid, c2.high + cfg.sl_buffer)
        return Signal(side="sell", entry_price=bid, sl=sl, tp=tp, risk=risk,
                      level=max(c3.open, c3.close),
                      sweep_depth=_upper_wick(c2) - _upper_wick(c3),
                      vwap=vwap, atr=atr)

    return None


# ---------------------------------------------------------------------------
# Agent Wyckoff + SMC scouts (mirror of backtest/agent_xau_backtest.py)
# ---------------------------------------------------------------------------

def volume_sma_incl(bars: list[Candle], period: int = 20) -> float | None:
    """SMA of volume over the last ``period`` bars INCLUDING the signal
    bar. Pine ta.sma(volume, 20) and the backtest VSMA both include the
    current bar; avg_volume() above deliberately excludes it."""
    if len(bars) < period:
        return None
    return sum(b.volume for b in bars[-period:]) / period


def wyckoff_signal(bars: list[Candle], cfg: StrategyConfig,
                   atr: float) -> tuple[int, str]:
    """(side, kind) on the last closed bar; side 0 = no signal.

    Spring/Upthrust: wick beyond the prior-100-bar range, close back
    inside, candle colour with the reversal. SOS: close breaks the
    range (previous close still inside) with body >= 0.8xATR. Both
    need volume >= 1.2x SMA20 (incl. current bar)."""
    rb = cfg.agent_range_bars
    if len(bars) < rb + 1 or atr <= 0:
        return 0, ""
    bar, prev = bars[-1], bars[-2]
    hi = max(b.high for b in bars[-rb - 1:-1])
    lo = min(b.low for b in bars[-rb - 1:-1])
    vsma = volume_sma_incl(bars, 20)
    if vsma and bar.volume < cfg.agent_vol_mult * vsma:
        return 0, ""
    if bar.low < lo and bar.close > lo and bar.close > bar.open:
        return 1, "spring"
    if bar.high > hi and bar.close < hi and bar.close < bar.open:
        return -1, "upthrust"
    if (bar.close > hi and prev.close <= hi
            and abs(bar.close - bar.open) >= 0.8 * atr):
        return 1, "sos"
    if (bar.close < lo and prev.close >= lo
            and abs(bar.close - bar.open) >= 0.8 * atr):
        return -1, "sos"
    return 0, ""


def smc_sides(bars: list[Candle], swing: int = 5) -> list[int]:
    """SMC CHoCH side per bar, Pine-faithful.

    A pivot at bar j is only known at bar j+swing. Trend follows close
    vs the last confirmed swing high/low. A signal needs the PREVIOUS
    bar's trend against the break plus a fresh cross of the swing
    (close beyond, previous close not beyond)."""
    n = len(bars)
    sides = [0] * n
    last_ph = last_pl = None
    trend = 0
    for i in range(n):
        j = i - swing
        if j >= swing:
            window = bars[j - swing:j + swing + 1]
            if bars[j].high == max(b.high for b in window):
                last_ph = bars[j].high
            if bars[j].low == min(b.low for b in window):
                last_pl = bars[j].low
        prev_trend = trend
        if last_ph is not None and bars[i].close > last_ph:
            trend = 1
        elif last_pl is not None and bars[i].close < last_pl:
            trend = -1
        if i > 0 and last_ph is not None and prev_trend == -1 \
                and bars[i].close > last_ph \
                and bars[i - 1].close <= last_ph:
            sides[i] = 1
        elif i > 0 and last_pl is not None and prev_trend == 1 \
                and bars[i].close < last_pl \
                and bars[i - 1].close >= last_pl:
            sides[i] = -1
    return sides


def smc_signal(bars: list[Candle], cfg: StrategyConfig) -> int:
    if not bars:
        return 0
    return smc_sides(bars, cfg.agent_swing)[-1]


def agent_diagnostics(bars: list[Candle], cfg: StrategyConfig) -> dict:
    """Values for the per-bar scan log (no side effects)."""
    atr = atr_wilder(bars, cfg.atr_period) or 0.0
    rb = cfg.agent_range_bars
    hi = max((b.high for b in bars[-rb - 1:-1]), default=0.0) \
        if len(bars) > rb else 0.0
    lo = min((b.low for b in bars[-rb - 1:-1]), default=0.0) \
        if len(bars) > rb else 0.0
    vsma = volume_sma_incl(bars, 20)
    w_side, w_kind = wyckoff_signal(bars, cfg, atr)
    return {
        "atr": atr, "range_hi": hi, "range_lo": lo,
        "vol_ratio": (bars[-1].volume / vsma) if vsma and bars else 0.0,
        "wyckoff_side": w_side, "wyckoff_kind": w_kind,
        "smc_side": smc_signal(bars, cfg),
        "history": len(bars),
    }


def evaluate_agent_signal(
    bars: list[Candle],
    bid: float,
    ask: float,
    spread_usd: float,
    cfg: StrategyConfig | None = None,
) -> Signal | None:
    """Chief: 1 position (caller enforces), first signal wins; on the
    same bar Wyckoff outranks SMC. SL 2xATR (=1R), TP 2R. SMC carries
    a 48-bar time stop, Wyckoff none. The only inherited gate kept is
    the live spread cap; alignment gates (hours/body/doji/tolerance)
    do NOT apply here."""
    cfg = cfg or StrategyConfig()
    if len(bars) < cfg.agent_min_history_bars:
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    atr = atr_wilder(bars, cfg.atr_period)
    if not atr or atr <= 0:
        return None
    w_side, w_kind = wyckoff_signal(bars, cfg, atr)
    if w_side:
        side, scout, reason, ts = w_side, "wyckoff", w_kind, 0
    else:
        s_side = smc_signal(bars, cfg)
        if not s_side:
            return None
        side, scout, reason = s_side, "smc", "choch"
        ts = cfg.agent_smc_time_stop_bars
    entry = ask if side == 1 else bid
    risk = cfg.agent_sl_atr_mult * atr
    return Signal(
        side="buy" if side == 1 else "sell",
        entry_price=entry,
        sl=entry - risk * side,
        tp=entry + cfg.agent_tp_rr * risk * side,
        risk=risk, level=bars[-1].close, sweep_depth=0.0,
        vwap=0.0, atr=atr, scout=scout, reason=reason,
        time_stop_bars=ts, step_lock=True)


# ---------------------------------------------------------------------------
# Agent SNR Breakout + VWAP Reclaim (mirror of backtest/pair_custom_grid.py)
# ---------------------------------------------------------------------------

WIB = ZoneInfo("Asia/Jakarta")


def snr_levels(bars: list[Candle], swing: int = 8):
    """Last confirmed swing high/low as of the last bar.

    Pivot at bar j (highest high / lowest low of j-swing..j+swing) is
    only known at bar j+swing, exactly like the backtest loop. Any
    trend: no trend filter (that is what separates SNR from SMC)."""
    n = len(bars)
    last_ph = last_pl = None
    for i in range(n):
        j = i - swing
        if j >= swing:
            window = bars[j - swing:j + swing + 1]
            if bars[j].high == max(b.high for b in window):
                last_ph = bars[j].high
            if bars[j].low == min(b.low for b in window):
                last_pl = bars[j].low
    return last_ph, last_pl


def snr_signal(bars: list[Candle], cfg: StrategyConfig):
    """(side, level) fresh close cross of confirmed swing on last bar."""
    if len(bars) < 2 * cfg.snr_swing + 2:
        return 0, 0.0
    last_ph, last_pl = snr_levels(bars, cfg.snr_swing)
    bar, prev = bars[-1], bars[-2]
    if last_ph is not None and bar.close > last_ph and prev.close <= last_ph:
        return 1, last_ph
    if last_pl is not None and bar.close < last_pl and prev.close >= last_pl:
        return -1, last_pl
    return 0, 0.0


def daily_vwap_series(bars: list[Candle]) -> list[float]:
    """Daily VWAP per bar, reset on WIB (Asia/Jakarta) day.

    Typical price (H+L+C)/3 weighted by bar volume, cumulative from
    the first bar of the WIB day present in ``bars``. If the bot
    starts mid-day and bootstrap only returned part of the day, the
    VWAP is partial-day (from the earliest bar held) until the next
    WIB midnight; bootstrap 300 bars (~25h) normally covers the full
    current day. Zero-volume day falls back to typical price, same
    as the backtest. Live volume is Exness tick count, backtest used
    OANDA volume: values will diverge somewhat."""
    out = []
    cum_pv = cum_v = 0.0
    cur_day = None
    for b in bars:
        day = b.time.astimezone(WIB).date()
        if day != cur_day:
            cur_day = day
            cum_pv = cum_v = 0.0
        tp = (b.high + b.low + b.close) / 3.0
        cum_pv += tp * b.volume
        cum_v += b.volume
        out.append(cum_pv / cum_v if cum_v > 0 else tp)
    return out


def vwap_reclaim_signal(bars: list[Candle]):
    """(side, vwap) close crosses daily VWAP on the last bar.

    Previous bar compared against ITS OWN day's VWAP (backtest:
    C[i-1] vs vwap[i-1]), so a first-bar-of-day cross can signal
    against yesterday's final VWAP."""
    if len(bars) < 2:
        return 0, 0.0
    vw = daily_vwap_series(bars)
    bar, prev = bars[-1], bars[-2]
    if bar.close > vw[-1] and prev.close <= vw[-2]:
        return 1, vw[-1]
    if bar.close < vw[-1] and prev.close >= vw[-2]:
        return -1, vw[-1]
    return 0, vw[-1]


def snr_vwap_diagnostics(bars: list[Candle], cfg: StrategyConfig) -> dict:
    atr = atr_wilder(bars, cfg.atr_period) or 0.0
    snr_side, snr_level = snr_signal(bars, cfg)
    vwap_side, vwap = vwap_reclaim_signal(bars)
    last_ph, last_pl = snr_levels(bars, cfg.snr_swing) if bars else (None, None)
    # VWAP coverage of the current WIB day (partial-day detection)
    vwap_bars_today = 0
    vwap_day_start = None
    if bars:
        today = bars[-1].time.astimezone(WIB).date()
        for b in bars:
            if b.time.astimezone(WIB).date() == today:
                if vwap_day_start is None:
                    vwap_day_start = b.time.astimezone(WIB)
                vwap_bars_today += 1
    return {
        "atr": atr, "snr_side": snr_side, "snr_level": snr_level,
        "swing_hi": last_ph or 0.0, "swing_lo": last_pl or 0.0,
        "vwap_side": vwap_side, "vwap": vwap,
        "vwap_bars_today": vwap_bars_today,
        "vwap_day_start": vwap_day_start,
        "history": len(bars),
    }


def evaluate_snr_vwap_signal(
    bars: list[Candle],
    bid: float,
    ask: float,
    spread_usd: float,
    cfg: StrategyConfig | None = None,
) -> Signal | None:
    """Chief: 1 position (caller enforces), first signal wins; on the
    same bar SNR outranks VWAP. SNR: SL 1.5xATR, TP 1.5R, time stop
    48 bars. VWAP: SL 2xATR, TP 3R, no time stop. No step-lock, no
    alignment gates; only history + spread cap gates."""
    cfg = cfg or StrategyConfig()
    if len(bars) < cfg.snr_vwap_min_history_bars:
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    atr = atr_wilder(bars, cfg.atr_period)
    if not atr or atr <= 0:
        return None
    snr_side, snr_level = snr_signal(bars, cfg)
    if snr_side:
        side, scout, reason = snr_side, "snr", "breakout"
        level, vwap = snr_level, daily_vwap_series(bars)[-1]
        risk = cfg.snr_sl_atr_mult * atr
        tp_dist = cfg.snr_tp_rr * risk
        ts = cfg.snr_time_stop_bars
    else:
        vwap_side, vwap = vwap_reclaim_signal(bars)
        if not vwap_side:
            return None
        side, scout, reason = vwap_side, "vwap", "reclaim"
        level = vwap
        risk = cfg.vwap_sl_atr_mult * atr
        tp_dist = cfg.vwap_tp_rr * risk
        ts = 0
    entry = ask if side == 1 else bid
    return Signal(
        side="buy" if side == 1 else "sell",
        entry_price=entry,
        sl=entry - risk * side,
        tp=entry + tp_dist * side,
        risk=risk, level=level, sweep_depth=0.0,
        vwap=vwap, atr=atr, scout=scout, reason=reason,
        time_stop_bars=ts, atr_period=cfg.atr_period)


def step_lock_offset(side: int, entry: float, risk: float,
                     favourable_price: float,
                     current_offset: float | None) -> float | None:
    """Step-lock state machine. ``favourable_price`` is the exit-side
    price (bid for a buy, ask for a sell). Returns the locked offset
    from entry in price units: None = not triggered yet, 0.0 =
    breakeven (+1R reached), 0.5*risk = locked profit (+1.5R).
    The offset never moves backwards."""
    if risk <= 0 or entry <= 0:
        return current_offset
    excursion = (favourable_price - entry) * side
    target = current_offset
    if excursion >= 1.5 * risk:
        target = 0.5 * risk
    elif excursion >= 1.0 * risk and target is None:
        target = 0.0
    if current_offset is not None and target is not None:
        target = max(target, current_offset)
    return target


def lock_exit_hit(side: int, entry: float, locked_offset: float | None,
                  exit_price: float) -> bool:
    """Virtual-lock exit check: exit-side price back at/through the
    locked level. Only used when the broker SL could not be moved."""
    if locked_offset is None:
        return False
    level = entry + locked_offset * side
    return exit_price <= level if side == 1 else exit_price >= level


def round_price(value: float, digits: int) -> float:
    """Round a price to the instrument's digit precision."""
    return round(value, digits)


# ---------------------------------------------------------------------------
# Agent EMA Cross + SMC stabil (mirror of backtest/restart_grid_2026-12-19.py)
# ---------------------------------------------------------------------------

def ema_series(values: list[float], period: int) -> list[float]:
    """EMA seeded with the first value, k=2/(p+1) — exactly the
    restart-grid ema() (not SMA-seeded Pine ta.ema)."""
    if not values:
        return []
    k = 2 / (period + 1)
    out = [values[0]]
    for v in values[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def ema_cross_signal(bars: list[Candle], cfg: StrategyConfig):
    """(side, ema_fast, ema_slow) fresh EMA10/20 cross on last bar.

    BUY: fast > slow now, fast <= slow previous bar. SELL mirrored.
    Same inequalities as restart grid EMACross."""
    if len(bars) < 2:
        return 0, 0.0, 0.0
    closes = [b.close for b in bars]
    ef = ema_series(closes, cfg.ema_fast)
    es = ema_series(closes, cfg.ema_slow)
    if ef[-1] > es[-1] and ef[-2] <= es[-2]:
        return 1, ef[-1], es[-1]
    if ef[-1] < es[-1] and ef[-2] >= es[-2]:
        return -1, ef[-1], es[-1]
    return 0, ef[-1], es[-1]


def ema_smc_diagnostics(bars: list[Candle], cfg: StrategyConfig) -> dict:
    atr = atr_wilder(bars, cfg.ema_smc_atr_period) or 0.0
    ema_side, ef, es = ema_cross_signal(bars, cfg)
    return {
        "atr": atr, "ema_side": ema_side, "ema_fast": ef, "ema_slow": es,
        "smc_side": smc_sides(bars, cfg.ema_smc_swing)[-1] if bars else 0,
        "history": len(bars),
    }


def evaluate_ema_smc_signal(
    bars: list[Candle],
    bid: float,
    ask: float,
    spread_usd: float,
    cfg: StrategyConfig | None = None,
) -> Signal | None:
    """Chief: 1 position (caller enforces), first signal wins; on the
    same bar EMA outranks SMC (restart grid pair order: EMACross is
    scout A, SMC scout B; chief tie -> scout A). EMA10/20 cross:
    SL 2.5xATR12, TP 1.5R-$0.50, no time stop. SMC CHoCH swing5
    (Pine-faithful smc_sides): SL 2xATR12, TP 3R-$0.50, TS48.
    TP offset $0.50 = 5 USC at lot 0.10 (user 2026-12-19).
    No step-lock, no alignment gates; only history + spread cap."""
    cfg = cfg or StrategyConfig()
    if len(bars) < cfg.ema_smc_min_history_bars:
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    atr = atr_wilder(bars, cfg.ema_smc_atr_period)
    if not atr or atr <= 0:
        return None
    ema_side, ef, es = ema_cross_signal(bars, cfg)
    if ema_side:
        side, scout, reason = ema_side, "ema", "ema10/20-cross"
        level = ef
        risk = cfg.ema_sl_atr_mult * atr
        tp_dist = max(cfg.ema_tp_rr * risk - cfg.ema_smc_tp_offset_usd, 0.01)
        ts = 0
    else:
        smc_side = smc_sides(bars, cfg.ema_smc_swing)[-1]
        if not smc_side:
            return None
        side, scout, reason = smc_side, "smc", "choch"
        level = bars[-1].close
        risk = cfg.ema_smc_sl_atr_mult * atr
        tp_dist = max(cfg.ema_smc_tp_rr * risk - cfg.ema_smc_tp_offset_usd, 0.01)
        ts = cfg.ema_smc_time_stop_bars
    entry = ask if side == 1 else bid
    return Signal(
        side="buy" if side == 1 else "sell",
        entry_price=entry,
        sl=entry - risk * side,
        tp=entry + tp_dist * side,
        risk=risk, level=level, sweep_depth=0.0,
        vwap=0.0, atr=atr, scout=scout, reason=reason,
        time_stop_bars=ts, atr_period=cfg.ema_smc_atr_period,
        tp_offset_usd=cfg.ema_smc_tp_offset_usd)


# ---------------------------------------------------------------------------
# Fractal Drift Continuity Trend scout (REBUILD from public description;
# SchizoQuant source protected/not exposed) — gacor stabil 2026-12-19
# Mirror of backtest/fractal_drift_ema_smc_2026-12-19.py exactly.
# ---------------------------------------------------------------------------

def atr_series(bars: list[Candle], period: int = 14) -> list[float]:
    """Wilder ATR per bar, restart-grid seeding: out[period] = mean of
    TR[1..period], 0 before that."""
    n = len(bars)
    out = [0.0] * n
    if n <= period:
        return out
    tr = [0.0] * n
    for i in range(1, n):
        tr[i] = _true_range(bars[i], bars[i - 1].close)
    s = sum(tr[1:period + 1]) / period
    out[period] = s
    for i in range(period + 1, n):
        s = (s * (period - 1) + tr[i]) / period
        out[i] = s
    return out


def fractal_drift_series(bars: list[Candle], cfg: StrategyConfig,
                         params: dict | None = None) -> dict:
    """Dimension/trendline/pressure/regime/flip-side per bar (rebuild).

    D = log2((r1+r2)/full)+1 clamped 1..2 (halves vs full range),
    seeded 1.5 before length; Ds = EMA(D, dim_smooth) seeded first;
    trendline alpha = clamp(exp(-4.6*(Ds-1)), .01, 1) seeded close[0];
    pressure = EMA(drift + disp_w*cap(disp,+-2), press_smooth),
    drift/disp ATR14-normalised; regime flips when pressure crosses
    adaptive thr = base*(1+protection*(Ds-1)) with price on the right
    side of trendline, or impulse close beyond trendline +-impulse*ATR
    breaking prev high/low. Initial regime from pressure sign, no flip."""
    n = len(bars)
    if params:  # adaptif scout reuses the same rebuild with own params
        from dataclasses import replace as _replace
        cfg = _replace(cfg, **params)
    length, half = cfg.fractal_length, cfg.fractal_length // 2
    dim = [1.5] * n
    for i in range(length - 1, n):
        full = (max(b.high for b in bars[i - length + 1:i + 1])
                - min(b.low for b in bars[i - length + 1:i + 1]))
        r2 = (max(b.high for b in bars[i - half + 1:i + 1])
              - min(b.low for b in bars[i - half + 1:i + 1]))
        r1 = (max(b.high for b in bars[i - 2 * half + 1:i - half + 1])
              - min(b.low for b in bars[i - 2 * half + 1:i - half + 1]))
        if full > 0 and r1 + r2 > 0:
            dim[i] = min(2.0, max(1.0, math.log((r1 + r2) / full)
                                  / math.log(2) + 1))
    ds = ema_series(dim, cfg.fractal_dim_smooth) if n else []
    tl = [bars[0].close] * n if n else []
    for i in range(1, n):
        alpha = min(1.0, max(0.01, math.exp(-4.6 * (ds[i] - 1))))
        tl[i] = alpha * bars[i].close + (1 - alpha) * tl[i - 1]
    atr = atr_series(bars, cfg.fractal_atr_period)
    raw = [0.0] * n
    for i in range(n):
        if i >= cfg.fractal_drift_lb and atr[i] > 0:
            drift = (tl[i] - tl[i - cfg.fractal_drift_lb]) / atr[i]
            disp = max(-2.0, min(2.0, (bars[i].close - tl[i]) / atr[i]))
            raw[i] = drift + cfg.fractal_disp_w * disp
    press = ema_series(raw, cfg.fractal_press_smooth) if n else []
    regime = [0] * n
    flips = [0] * n
    state = 0
    for i in range(n):
        thr = cfg.fractal_base_thr * (1 + cfg.fractal_protection
                                      * max(0.0, ds[i] - 1))
        c = bars[i].close
        if state == 0:
            state = 1 if press[i] >= 0 else -1
        elif state == -1:
            if (press[i] > thr and c > tl[i]) or (
                    cfg.fractal_impulse_atr < 9 and atr[i] > 0
                    and c > tl[i] + cfg.fractal_impulse_atr * atr[i]
                    and i > 0 and c > bars[i - 1].high):
                state = 1
                flips[i] = 1
        elif state == 1:
            if (press[i] < -thr and c < tl[i]) or (
                    cfg.fractal_impulse_atr < 9 and atr[i] > 0
                    and c < tl[i] - cfg.fractal_impulse_atr * atr[i]
                    and i > 0 and c < bars[i - 1].low):
                state = -1
                flips[i] = -1
        regime[i] = state
    return {"dim": ds, "trendline": tl, "pressure": press,
            "regime": regime, "flips": flips, "atr14": atr}


def fractal_signal(bars: list[Candle], cfg: StrategyConfig,
                   params: dict | None = None):
    """(flip_side, regime, pressure, thr, dim, trendline) last bar."""
    if not bars:
        return 0, 0, 0.0, 0.0, 0.0, 0.0
    if params:
        from dataclasses import replace as _replace
        cfg = _replace(cfg, **params)
    f = fractal_drift_series(bars, cfg)
    thr = cfg.fractal_base_thr * (1 + cfg.fractal_protection
                                  * max(0.0, f["dim"][-1] - 1))
    return (f["flips"][-1], f["regime"][-1], f["pressure"][-1], thr,
            f["dim"][-1], f["trendline"][-1])


def ema_smc_fractal_diagnostics(bars: list[Candle],
                                cfg: StrategyConfig) -> dict:
    diag = ema_smc_diagnostics(bars, cfg)
    side, regime, press, thr, dim, tl = fractal_signal(bars, cfg)
    diag.update({"fractal_side": side, "fractal_regime": regime,
                 "fractal_pressure": press, "fractal_thr": thr,
                 "fractal_dim": dim, "fractal_trendline": tl})
    return diag


def evaluate_ema_smc_fractal_signal(
    bars: list[Candle],
    bid: float,
    ask: float,
    spread_usd: float,
    cfg: StrategyConfig | None = None,
) -> Signal | None:
    """Chief 1 position, tie EMA > SMC > Fractal (backtest list order).
    EMA/SMC exits exactly as evaluate_ema_smc_signal; Fractal regime
    flip: SL 2xATR12, TP 2R-$0.50, time stop 48. Fractal rebuild."""
    cfg = cfg or StrategyConfig()
    if len(bars) < cfg.ema_smc_min_history_bars:
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    atr = atr_wilder(bars, cfg.ema_smc_atr_period)
    if not atr or atr <= 0:
        return None
    ema_side, ef, es = ema_cross_signal(bars, cfg)
    if ema_side:
        side, scout, reason, level = ema_side, "ema", "ema10/20-cross", ef
        risk = cfg.ema_sl_atr_mult * atr
        tp_dist = max(cfg.ema_tp_rr * risk - cfg.ema_smc_tp_offset_usd, 0.01)
        ts = 0
    else:
        smc_side = smc_sides(bars, cfg.ema_smc_swing)[-1]
        if smc_side:
            side, scout, reason = smc_side, "smc", "choch"
            level = bars[-1].close
            risk = cfg.ema_smc_sl_atr_mult * atr
            tp_dist = max(cfg.ema_smc_tp_rr * risk
                          - cfg.ema_smc_tp_offset_usd, 0.01)
            ts = cfg.ema_smc_time_stop_bars
        else:
            f_side, regime, press, thr, dim, tl = fractal_signal(bars, cfg)
            if not f_side:
                return None
            side, scout = f_side, "fractal"
            reason = "fractal-regime-flip"
            level = tl
            risk = cfg.fractal_sl_atr_mult * atr
            tp_dist = max(cfg.fractal_tp_rr * risk
                          - cfg.ema_smc_tp_offset_usd, 0.01)
            ts = cfg.fractal_time_stop_bars
    entry = ask if side == 1 else bid
    return Signal(
        side="buy" if side == 1 else "sell",
        entry_price=entry,
        sl=entry - risk * side,
        tp=entry + tp_dist * side,
        risk=risk, level=level, sweep_depth=0.0,
        vwap=0.0, atr=atr, scout=scout, reason=reason,
        time_stop_bars=ts, atr_period=cfg.ema_smc_atr_period,
        tp_offset_usd=cfg.ema_smc_tp_offset_usd)


# ---------------------------------------------------------------------------
# Gacor Stabil Adaptif Bebas (user switch 2026-12-22)
# Mirror of backtest/ema_smc_fractal_adaptif_bebas_2026-12-22.py
# (modes.gacor_stabil) + adaptif_regime_2026-12-22.py Feat + gate routing
# + mega_tournament make_events_lock Ibnu levels. Fractal = rebuild.
# Scouts: EMA21/55+EMA200 filter SL3xATR14 TP1R TS0; SMC swing10
# SL2xATR14 TP4R TS96; Fractal L20/dim5/drift20/disp0.5/press3/thr0.4/
# prot0.5/imp1.25 +EMA200 filter SL3xATR12 TP4R TS48. All: Ibnu lock,
# TP offset $0.50. Gate: BRUTAL all, TREND EMA+Fractal, SIDEWAYS
# EMA+SMC, COMPRESSION none. Chief tie SMC > EMA > Fractal.
# ---------------------------------------------------------------------------

IBNU_LOCK_LEVELS = ((6.0, 5.0), (10.0, 9.0), (15.0, 14.0),
                    (20.0, 19.0), (25.0, 24.0))


def ibnu_lock_offset(side: int, entry: float, tp_dist: float,
                     favourable_price: float,
                     current_offset: float | None) -> float | None:
    """Ibnu $-lock state machine (make_events_lock levels).

    ``favourable_price`` is the exit-side price (bid buy / ask sell).
    A level (trigger, lock) is only active when lock < tp_dist, same
    filter as the backtest. Returns highest locked offset reached;
    never moves backwards."""
    if entry <= 0 or tp_dist <= 0:
        return current_offset
    excursion = (favourable_price - entry) * side
    target = current_offset
    for trigger, lock in IBNU_LOCK_LEVELS:
        if lock < tp_dist and excursion >= trigger:
            if target is None or lock > target:
                target = lock
    return target


def adx_series(bars: list[Candle], period: int = 14) -> list[float]:
    """ADX exactly as backtest style_grid adx_series: Wilder-smoothed
    TR/+DM/-DM seeded with plain sums of the first ``period`` values,
    DX averaged over the warmup then Wilder-smoothed."""
    n = len(bars)
    out = [0.0] * n
    if n < 2:
        return out
    tr = [0.0] * n
    pdm = [0.0] * n
    mdm = [0.0] * n
    for i in range(1, n):
        up = bars[i].high - bars[i - 1].high
        dn = bars[i - 1].low - bars[i].low
        pdm[i] = up if up > dn and up > 0 else 0.0
        mdm[i] = dn if dn > up and dn > 0 else 0.0
        tr[i] = _true_range(bars[i], bars[i - 1].close)
    p = period
    str_ = sum(tr[1:p + 1])
    sp = sum(pdm[1:p + 1])
    sm = sum(mdm[1:p + 1])
    dxs = []
    adx = 0.0
    for i in range(p + 1, n):
        str_ = str_ - str_ / p + tr[i]
        sp = sp - sp / p + pdm[i]
        sm = sm - sm / p + mdm[i]
        if str_ <= 0:
            continue
        pdi = 100 * sp / str_
        mdi = 100 * sm / str_
        dx = 100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) > 0 else 0.0
        dxs.append(dx)
        if len(dxs) <= p:
            adx = sum(dxs) / len(dxs)
        else:
            adx = (adx * (p - 1) + dx) / p
        out[i] = adx
    return out


def _sma_partial(values: list[float], period: int) -> list[float]:
    """SMA with partial window at the start (backtest sma_np)."""
    out = []
    total = 0.0
    for i, v in enumerate(values):
        total += v
        if i >= period:
            total -= values[i - period]
        out.append(total / min(i + 1, period))
    return out


def regime_series(bars: list[Candle],
                  cfg: StrategyConfig | None = None) -> list[dict]:
    """Per-bar regime features, mirror of adaptif Feat.

    BRUTAL: ATR14/SMA100(ATR14) >= 1.6. COMPRESSION: width20 (prior
    20 bars hi-lo, excl. current) / SMA50(width20) <= 0.75. TREND:
    ADX14 >= 20 and |EMA200 slope 20 bar|/ATR14 >= 0.3 (sign = dir).
    Else SIDEWAYS. Priority BRUTAL > COMPRESSION > TREND > SIDEWAYS.
    EMA200 seeded with first close, like the backtest."""
    cfg = cfg or StrategyConfig()
    n = len(bars)
    if not n:
        return []
    closes = [b.close for b in bars]
    atr14 = atr_series(bars, 14)
    atr_sma = _sma_partial(atr14, 100)
    ema200 = ema_series(closes, cfg.adaptif_ema_filter)
    adx = adx_series(bars, 14)
    width = [0.0] * n
    for i in range(20, n):
        window = bars[i - 20:i]
        width[i] = max(b.high for b in window) - min(b.low for b in window)
    width_sma = _sma_partial(width, 50)
    out = []
    for i in range(n):
        atr_r = atr14[i] / atr_sma[i] if atr_sma[i] > 0 else 0.0
        width_r = width[i] / width_sma[i] if width_sma[i] > 0 else 0.0
        slope = ((ema200[i] - ema200[i - 20]) / atr14[i]
                 if i >= 20 and atr14[i] > 0 else 0.0)
        if atr_r >= cfg.adaptif_brutal_atr_ratio:
            regime = "BRUTAL"
        elif width_r <= cfg.adaptif_compression_width_ratio:
            regime = "COMPRESSION"
        elif adx[i] >= cfg.adaptif_trend_adx_min \
                and abs(slope) >= cfg.adaptif_trend_slope_min:
            regime = "TREND_UP" if slope > 0 else "TREND_DN"
        else:
            regime = "SIDEWAYS"
        out.append({"regime": regime, "atr14": atr14[i], "atr_ratio": atr_r,
                    "width_ratio": width_r, "adx": adx[i], "slope": slope,
                    "ema200": ema200[i]})
    return out


# Gate routing: regime -> scouts allowed to enter (gacor stabil cfg:
# brutal normal, trend ema_fractal, sideways ema_smc, compression block)
ADAPTIF_ROUTING = {
    "BRUTAL": ("ema", "smc", "fractal"),
    "TREND_UP": ("ema", "fractal"),
    "TREND_DN": ("ema", "fractal"),
    "SIDEWAYS": ("ema", "smc"),
    "COMPRESSION": (),
}
ADAPTIF_PRIORITY = ("smc", "ema", "fractal")  # chief tie order


def _adaptif_fractal_params(cfg: StrategyConfig) -> dict:
    return {
        "fractal_length": cfg.adaptif_fractal_length,
        "fractal_dim_smooth": cfg.adaptif_fractal_dim_smooth,
        "fractal_drift_lb": cfg.adaptif_fractal_drift_lb,
        "fractal_disp_w": cfg.adaptif_fractal_disp_w,
        "fractal_press_smooth": cfg.adaptif_fractal_press_smooth,
        "fractal_base_thr": cfg.adaptif_fractal_base_thr,
        "fractal_protection": cfg.adaptif_fractal_protection,
        "fractal_impulse_atr": cfg.adaptif_fractal_impulse_atr,
        "fractal_atr_period": cfg.adaptif_fractal_atr_period,
    }


def adaptif_raw_sides(bars: list[Candle],
                      cfg: StrategyConfig | None = None) -> dict:
    """Raw + EMA200-filtered scout sides on the last bar.

    EMA21/55 cross and Fractal flip carry the EMA200 filter (BUY only
    close>EMA200, SELL only close<EMA200); SMC swing10 unfiltered.
    Mirrors Engine.raw_signals in the bebas backtest."""
    cfg = cfg or StrategyConfig()
    out = {"ema_raw": 0, "ema": 0, "smc_raw": 0, "smc": 0,
           "fractal_raw": 0, "fractal": 0,
           "ema_fast": 0.0, "ema_slow": 0.0, "ema200": 0.0}
    if len(bars) < 2:
        return out
    closes = [b.close for b in bars]
    ef = ema_series(closes, cfg.adaptif_ema_fast)
    es = ema_series(closes, cfg.adaptif_ema_slow)
    e200 = ema_series(closes, cfg.adaptif_ema_filter)
    out["ema_fast"], out["ema_slow"], out["ema200"] = ef[-1], es[-1], e200[-1]
    if ef[-1] > es[-1] and ef[-2] <= es[-2]:
        out["ema_raw"] = 1
    elif ef[-1] < es[-1] and ef[-2] >= es[-2]:
        out["ema_raw"] = -1
    out["smc_raw"] = smc_sides(bars, cfg.adaptif_smc_swing)[-1]
    out["smc"] = out["smc_raw"]
    f_side, f_regime, press, thr, dim, tl = fractal_signal(
        bars, cfg, _adaptif_fractal_params(cfg))
    out["fractal_raw"] = f_side
    out.update({"fractal_regime": f_regime, "fractal_pressure": press,
                "fractal_thr": thr, "fractal_dim": dim,
                "fractal_trendline": tl})
    close = closes[-1]
    for scout in ("ema", "fractal"):
        raw = out[scout + "_raw"]
        if raw == 1 and close > e200[-1]:
            out[scout] = 1
        elif raw == -1 and close < e200[-1]:
            out[scout] = -1
    return out


def adaptif_diagnostics(bars: list[Candle],
                        cfg: StrategyConfig | None = None) -> dict:
    """Regime + gate + scout values for scan log / dashboard."""
    cfg = cfg or StrategyConfig()
    diag = {"history": len(bars), "regime": "SIDEWAYS", "atr14": 0.0,
            "atr_ratio": 0.0, "width_ratio": 0.0, "adx": 0.0,
            "slope": 0.0, "allowed": (), "blocked": ADAPTIF_PRIORITY}
    if bars:
        feats = regime_series(bars, cfg)
        last = feats[-1]
        diag.update(last)
        allowed = ADAPTIF_ROUTING[last["regime"]]
        diag["allowed"] = allowed
        diag["blocked"] = tuple(s for s in ADAPTIF_PRIORITY
                                if s not in allowed)
    diag.update(adaptif_raw_sides(bars, cfg))
    diag["atr"] = diag["atr14"]
    diag["ema_side"] = diag["ema"]
    diag["smc_side"] = diag["smc"]
    diag["fractal_side"] = diag["fractal"]
    return diag


def evaluate_adaptif_signal(
    bars: list[Candle],
    bid: float,
    ask: float,
    spread_usd: float,
    cfg: StrategyConfig | None = None,
) -> Signal | None:
    """Chief 1 position (caller enforces), tie SMC > EMA > Fractal,
    regime gate routing, Ibnu lock on every scout, TP offset $0.50."""
    cfg = cfg or StrategyConfig()
    if len(bars) < cfg.adaptif_min_history_bars:
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    diag = adaptif_diagnostics(bars, cfg)
    allowed = diag["allowed"]
    chosen = None
    for scout in ADAPTIF_PRIORITY:
        if scout in allowed and diag[scout]:
            chosen = scout
            break
    if chosen is None:
        return None
    side = diag[chosen]
    if chosen == "ema":
        atr = atr_wilder(bars, cfg.adaptif_ema_atr_period)
        atr_period = cfg.adaptif_ema_atr_period
        risk_mult, tp_rr = cfg.adaptif_ema_sl_atr_mult, cfg.adaptif_ema_tp_rr
        ts, reason, level = (cfg.adaptif_ema_time_stop_bars,
                             "ema21/55-cross+ema200", diag["ema_fast"])
    elif chosen == "smc":
        atr = atr_wilder(bars, cfg.adaptif_smc_atr_period)
        atr_period = cfg.adaptif_smc_atr_period
        risk_mult, tp_rr = cfg.adaptif_smc_sl_atr_mult, cfg.adaptif_smc_tp_rr
        ts, reason, level = (cfg.adaptif_smc_time_stop_bars,
                             "choch-swing10", bars[-1].close)
    else:
        atr = atr_wilder(bars, cfg.adaptif_fractal_exit_atr_period)
        atr_period = cfg.adaptif_fractal_exit_atr_period
        risk_mult = cfg.adaptif_fractal_sl_atr_mult
        tp_rr = cfg.adaptif_fractal_tp_rr
        ts, reason, level = (cfg.adaptif_fractal_time_stop_bars,
                             "fractal-regime-flip+ema200",
                             diag["fractal_trendline"])
    if not atr or atr <= 0:
        return None
    risk = risk_mult * atr
    tp_dist = max(tp_rr * risk - cfg.adaptif_tp_offset_usd, 0.01)
    entry = ask if side == 1 else bid
    return Signal(
        side="buy" if side == 1 else "sell",
        entry_price=entry,
        sl=entry - risk * side,
        tp=entry + tp_dist * side,
        risk=risk, level=level, sweep_depth=0.0,
        vwap=0.0, atr=atr, scout=chosen, reason=reason,
        time_stop_bars=ts, step_lock=True, atr_period=atr_period,
        tp_offset_usd=cfg.adaptif_tp_offset_usd,
        regime=diag["regime"], lock_style="ibnu")
