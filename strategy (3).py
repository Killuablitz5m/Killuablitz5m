"""
Killua Blitz — Smart Money Breakout strategy logic.

Pure-Python replica of the AlgoAlpha Pine Script
"Smart Money Breakout Signals [AlgoAlpha]" (Pine v6).

Key rules taken from the indicator (see
Smart-Money-Breakout-Signals-AlgoAlpha.txt):
- swingSize (default 25): ta.pivothigh / ta.pivotlow with
  left=right=swingSize. A pivot is only confirmed swingSize
  bars after the swing bar.
- prevHigh / prevLow are the last confirmed swing high/low.
- highBroken: trigger price > prevHigh and highActive.
  lowBroken:  trigger price < prevLow  and lowActive.
  One signal per level: the active flag is switched off
  after a break, until a new pivot replaces the level.
- BOS vs CHoCH: CHoCH when the break direction is opposite
  to the previous breakout direction, BOS when it is the same.
- dist = v / 3, where v = highest - lowest over `length`
  bars (swing bar -> breakout bar), length = bar_index -
  prevHighIndex (or prevLowIndex).
- Indicator TP levels (bullish, anchored on prevHigh):
    near   = prevHigh + dist/3   (named TP2 in the Pine code,
                                  shown as "TP1 Win Rate" in
                                  the indicator's stats table)
    middle = prevHigh + dist*2/3 (named TP1 in the Pine code)
    far    = prevHigh + dist     (named TP in the Pine code)
    SL(indicator) = prevHigh - dist
  Bearish is mirrored on prevLow.
- Killua Blitz (futures) OVERRIDES the indicator TP and SL:
    TP = FLAT $4 from entry (user choice, 2026-12-07):
      long: entry + 4, short: entry - 4
      e.g. Long @1415 -> TP 1419, Short @1415 -> TP 1411.
    SL = entry +/- 0.5% (long: entry*0.995, short: entry*1.005).
    dist is still computed (for info / the Telegram alert),
    but it no longer sets the TP.

This module has no network / exchange dependency, so it
can be unit-tested offline. Candle = dict with keys
open/high/low/close (floats).
"""

from dataclasses import dataclass, field


@dataclass
class Signal:
    side: str            # "Buy" (long) or "Sell" (short)
    label: str           # "BOS" or "CHoCH"
    entry_price: float
    tp_price: float      # TP1 = nearest target only
    sl_price: float      # entry +/- 0.5%
    level: float         # prevHigh (long) / prevLow (short)
    dist: float
    length: int


@dataclass
class BreakoutStrategy:
    swing_size: int = 25
    sl_pct: float = 0.005  # 0.5%
    tp_offset: float = 4.0  # flat TP, in ETH price points
    candles: list = field(default_factory=list)  # closed candles
    prev_high: float | None = None
    prev_low: float | None = None
    prev_high_index: int | None = None
    prev_low_index: int | None = None
    high_active: bool = False
    low_active: bool = False
    prev_breakout_dir: int = 0  # 1 = last was bullish, -1 = bearish
    _pivot_checked_upto: int = -1  # last bar index whose pivot was evaluated

    # ---- pivots (Pine ta.pivothigh / ta.pivotlow) ----
    def _is_pivot_high(self, idx: int) -> bool:
        s = self.swing_size
        if idx - s < 0 or idx + s >= len(self.candles):
            return False
        h = self.candles[idx]["high"]
        return all(h >= self.candles[j]["high"]
                   for j in range(idx - s, idx + s + 1))

    def _is_pivot_low(self, idx: int) -> bool:
        s = self.swing_size
        if idx - s < 0 or idx + s >= len(self.candles):
            return False
        low = self.candles[idx]["low"]
        return all(low <= self.candles[j]["low"]
                   for j in range(idx - s, idx + s + 1))

    def _update_pivots(self):
        """Evaluate pivots that have just become confirmed.

        A pivot at bar j is confirmed only once bar j+swing_size
        has closed, i.e. when len(candles) > j + swing_size.
        Pivots are applied in chronological order, exactly as
        the Pine function MS() sees them bar by bar.
        """
        while True:
            j = self._pivot_checked_upto + 1
            if j + self.swing_size >= len(self.candles):
                break
            self._pivot_checked_upto = j
            if self._is_pivot_high(j):
                self.prev_high = self.candles[j]["high"]
                self.prev_high_index = j
                self.high_active = True
            if self._is_pivot_low(j):
                self.prev_low = self.candles[j]["low"]
                self.prev_low_index = j
                self.low_active = True

    # ---- signal detection ----
    def _make_signal(self, side: str, trigger_price: float,
                     bar_index: int) -> Signal:
        if side == "Buy":
            level = self.prev_high
            anchor_index = self.prev_high_index
            direction = 1
        else:
            level = self.prev_low
            anchor_index = self.prev_low_index
            direction = -1
        label = "CHoCH" if (self.prev_breakout_dir != 0
                            and self.prev_breakout_dir != direction) else "BOS"
        length = max(1, bar_index - anchor_index)
        window = self.candles[anchor_index:bar_index + 1] or [self.candles[-1]]
        v = max(c["high"] for c in window) - min(c["low"] for c in window)
        dist = v / 3.0
        if side == "Buy":
            tp = trigger_price + self.tp_offset
            sl = trigger_price * (1 - self.sl_pct)
        else:
            tp = trigger_price - self.tp_offset
            sl = trigger_price * (1 + self.sl_pct)
        return Signal(side=side, label=label, entry_price=trigger_price,
                      tp_price=tp, sl_price=sl, level=level,
                      dist=dist, length=length)

    def pending_tp_sl(self, side: str):
        """TP1/SL for a LIMIT entry placed exactly at the swing
        level, before the break happens (entry = level).

        Returns (tp, sl, dist, length, label) or None if no
        level exists yet. TP is FLAT: level +/- tp_offset
        ($4), so it is always ahead of the entry price.

        NOTE (bug fix, 2026-12-07): this deliberately does
        NOT check high_active / low_active. Those flags are
        for signal dedup — load_history() replays 200 closed
        candles through _check_trigger(), so a level that was
        already broken somewhere in that history comes out
        inactive, and pending_tp_sl() used to return None for
        it. Result on the 10:02 WIB deploy: prevHigh 1462.2
        and prevLow 1420.0 existed, but NO limit order was
        placed at all — no "LIMIT PLACED" log, no Bybit open
        order, no Telegram "LIMIT SIAP". The user wants a
        pending order at the level regardless of the label /
        of a past break; whether the level is still usable
        is decided by the live price check in bot.py
        (skip if price is already past the level).
        """
        if side == "Buy":
            if self.prev_high is None:
                return None
            level, anchor, direction = (self.prev_high,
                                        self.prev_high_index, 1)
        else:
            if self.prev_low is None:
                return None
            level, anchor, direction = (self.prev_low,
                                        self.prev_low_index, -1)
        if not self.candles:
            return None
        bar_index = len(self.candles) - 1
        label = ("CHoCH" if (self.prev_breakout_dir != 0
                             and self.prev_breakout_dir != direction)
                 else "BOS")
        length = max(1, bar_index - anchor)
        window = self.candles[anchor:bar_index + 1] or [self.candles[-1]]
        v = max(c["high"] for c in window) - min(c["low"] for c in window)
        dist = v / 3.0
        if side == "Buy":
            return (level + self.tp_offset, level * (1 - self.sl_pct),
                    dist, length, label)
        return (level - self.tp_offset, level * (1 + self.sl_pct),
                dist, length, label)

    def check_closed_candle(self, candle: dict) -> Signal | None:
        """Feed one newly CLOSED candle. Returns a signal if its
        close breaks the last confirmed swing level (the
        indicator's default 'Candle Close' confirmation)."""
        self.candles.append(candle)
        self._update_pivots()
        bar_index = len(self.candles) - 1
        return self._check_trigger(candle["close"], bar_index)

    def check_live_price(self, price: float) -> Signal | None:
        """Feed a live tick / forming-candle price. Returns a
        signal the moment price crosses the last confirmed
        swing level (the indicator's 'Wicks' mode — fastest,
        but a wick break can disappear again before the
        candle closes). Call only after at least one closed
        candle has been fed."""
        if not self.candles:
            return None
        self._update_pivots()
        return self._check_trigger(price, len(self.candles) - 1)

    def _check_trigger(self, price: float, bar_index: int) -> Signal | None:
        if (self.high_active and self.prev_high is not None
                and price > self.prev_high):
            sig = self._make_signal("Buy", price, bar_index)
            self.high_active = False
            self.prev_breakout_dir = 1
            return sig
        if (self.low_active and self.prev_low is not None
                and price < self.prev_low):
            sig = self._make_signal("Sell", price, bar_index)
            self.low_active = False
            self.prev_breakout_dir = -1
            return sig
        return None
