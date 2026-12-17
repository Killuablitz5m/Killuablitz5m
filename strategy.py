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


def round_price(value: float, digits: int) -> float:
    """Round a price to the instrument's digit precision."""
    return round(value, digits)
