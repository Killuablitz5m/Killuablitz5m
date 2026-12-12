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
    time_stop_bars: int = 8
    start_hour: int = 9
    end_hour: int = 20
    fixed_lot: float = 0.5
    max_spread_usd: float = 0.60  # spread cap in price units ($)
    max_trades_day: int = 4
    min_wick_usd: float = 0.0  # main wick (lower BUY / upper SELL) min $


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
    """Evaluate the last closed bar (``bars[-1]``) for a sweep setup.

    Returns a :class:`Signal` when every MQL5 condition passes, else
    None.  The BUY block is checked first exactly like the MQL5 code:
    when the BUY *pattern* matches, the function returns after the
    MinRR check (it does not fall through to the SELL check).
    """
    cfg = cfg or StrategyConfig()
    if len(bars) < cfg.vol_lookback + 2:
        return None
    if not in_trading_hours(hour, cfg.start_hour, cfg.end_hour):
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    if cfg.max_trades_day > 0 and trades_today >= cfg.max_trades_day:
        return None

    atr = atr_wilder(bars, cfg.atr_period)
    if cfg.use_atr_filter and (atr is None or atr < cfg.atr_min
                               or atr > cfg.atr_max):
        return None
    atr = atr or 0.0

    sig = bars[-1]
    rng = sig.high - sig.low
    if rng <= 0:
        return None

    avg_vol = avg_volume(bars, cfg.vol_lookback)
    if avg_vol is None or sig.volume < cfg.vol_mult * avg_vol:
        return None

    vwap = session_vwap(bars, day_start)
    if vwap <= 0:
        return None

    o, h, l, c = sig.open, sig.high, sig.low, sig.close

    # Hammer shapes, locked with the user 2026-12-12:
    #   BUY  = green, head/body on TOP, long lower wick, and any wick
    #          above the head smaller than the body.
    #   SELL = red, head/body at BOTTOM, long upper wick, and any wick
    #          below the head smaller than the body.
    # Never enter: red head-on-top, green head-at-bottom, or a doji
    # (tiny body, opposite wick longer than the body).
    body = abs(c - o)
    lower_wick = min(o, c) - l
    upper_wick = h - max(o, c)
    buy_hammer = (lower_wick >= cfg.wick_ratio * rng
                  and lower_wick >= cfg.min_wick_usd
                  and upper_wick < body)
    sell_hammer = (upper_wick >= cfg.wick_ratio * rng
                   and upper_wick >= cfg.min_wick_usd
                   and lower_wick < body)

    # --- BUY: green hammer, head on top ---
    level_buy = math.ceil(l / cfg.round_step - _EPS) * cfg.round_step
    depth_buy = level_buy - l
    buy_ok = buy_hammer and c > o
    if cfg.require_vwap_side:
        buy_ok = buy_ok and c < vwap
    if cfg.require_sweep:
        buy_ok = (buy_ok and cfg.sweep_min <= depth_buy <= cfg.sweep_max
                  and c > level_buy)
    if buy_ok:
        if cfg.tp_flat > 0 and cfg.sl_flat > 0:
            return Signal(side="buy", entry_price=ask, sl=ask - cfg.sl_flat,
                          tp=ask + cfg.tp_flat, risk=cfg.sl_flat,
                          level=level_buy, sweep_depth=depth_buy,
                          vwap=vwap, atr=atr)
        sl = l - cfg.sl_buffer
        risk = ask - sl
        tp = vwap
        if risk > 0 and (tp - ask) >= cfg.min_rr * risk:
            return Signal(side="buy", entry_price=ask, sl=sl, tp=tp,
                          risk=risk, level=level_buy, sweep_depth=depth_buy,
                          vwap=vwap, atr=atr)
        return None  # pattern matched but MinRR failed -> no SELL check

    # --- SELL: red hammer, head at bottom ---
    level_sell = math.floor(h / cfg.round_step + _EPS) * cfg.round_step
    depth_sell = h - level_sell
    sell_ok = sell_hammer and c < o
    if cfg.require_vwap_side:
        sell_ok = sell_ok and c > vwap
    if cfg.require_sweep:
        sell_ok = (sell_ok and cfg.sweep_min <= depth_sell <= cfg.sweep_max
                   and c < level_sell)
    if sell_ok:
        if cfg.tp_flat > 0 and cfg.sl_flat > 0:
            return Signal(side="sell", entry_price=bid, sl=bid + cfg.sl_flat,
                          tp=bid - cfg.tp_flat, risk=cfg.sl_flat,
                          level=level_sell, sweep_depth=depth_sell,
                          vwap=vwap, atr=atr)
        sl = h + cfg.sl_buffer
        risk = sl - bid
        tp = vwap
        if risk > 0 and (bid - tp) >= cfg.min_rr * risk:
            return Signal(side="sell", entry_price=bid, sl=sl, tp=tp,
                          risk=risk, level=level_sell,
                          sweep_depth=depth_sell, vwap=vwap, atr=atr)
        return None

    return None


def round_price(value: float, digits: int) -> float:
    """Round a price to the instrument's digit precision."""
    return round(value, digits)
