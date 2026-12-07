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
    TP = FLAT $3 from entry (user choice, 2026-12-07):
      long: entry + 3, short: entry - 3
      e.g. Long @1415 -> TP 1418, Short @1415 -> TP 1412.
    SL = entry -/+ $6 flat (long: entry-6, short: entry+6).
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
    sl_price: float      # entry -/+ $6 flat
    level: float         # prevHigh (long) / prevLow (short)
    dist: float
    length: int


@dataclass
class BreakoutStrategy:
    swing_size: int = 25
    sl_offset: float = 6.0  # flat SL, in ETH price points
    tp_offset: float = 3.0  # flat TP, in ETH price points
    # Fast levels for the LIMIT entry (user choice, 2026-12-07):
    # the newest swing wick, confirmed after only
    # level_swing_size bars (default 10 = ~50 min on 5m).
    # Whole bot is on swing 10 now (user choice 2026-12-07):
    # swing_size=10 AND level_swing_size=10, so the
    # BOS/CHoCH signal pivots are the same newest wicks.
    # Swing 3 was too noisy and swing 25 too slow: the
    # 1478.46 wick of ~10:05 only became a level at ~12:10
    # under swing 25, by which time price was already at
    # ~1485. Under swing 10 the level is ready at ~10:55
    # and the noon break through 1478.46 fills it.
    level_swing_size: int = 10
    candles: list = field(default_factory=list)  # closed candles
    prev_high: float | None = None
    prev_low: float | None = None
    prev_high_index: int | None = None
    prev_low_index: int | None = None
    fast_high: float | None = None  # newest swing-high wick
    fast_low: float | None = None   # newest swing-low wick
    fast_high_index: int | None = None
    fast_low_index: int | None = None
    fast_high_active: bool = False  # fast level not yet broken
    fast_low_active: bool = False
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

    def _update_fast_levels(self):
        """Newest swing wick (high/low), confirmed after only
        level_swing_size bars (default 10 = ~50 min on 5m).
        Scans newest-first over the last 60 bars, so the
        level is the *latest* wick, not an older confirmed
        pivot.

        A level is ACTIVE only until price CLOSES beyond it
        — the indicator's "one signal per level" rule. When
        a fast level is (re)found, its active flag is
        recomputed from every close after the pivot bar, so
        a level broken in history comes out inactive — and
        stays that way until a NEW wick replaces it."""
        s = self.level_swing_size
        n = len(self.candles)
        for j in range(n - 1 - s, max(-1, n - 61), -1):
            if j - s < 0:
                break
            h = self.candles[j]["high"]
            if all(h >= self.candles[k]["high"]
                   for k in range(j - s, j + s + 1)):
                self.fast_high = h
                self.fast_high_index = j
                self.fast_high_active = not any(
                    c["close"] > h for c in self.candles[j + 1:])
                break
        for j in range(n - 1 - s, max(-1, n - 61), -1):
            if j - s < 0:
                break
            lo = self.candles[j]["low"]
            if all(lo <= self.candles[k]["low"]
                   for k in range(j - s, j + s + 1)):
                self.fast_low = lo
                self.fast_low_index = j
                self.fast_low_active = not any(
                    c["close"] < lo for c in self.candles[j + 1:])
                break

    def limit_level(self, side: str):
        """Level used for the pending limit order: the fast
        (newest-wick, level_swing_size=10) level when it
        exists and is still unbroken, else the confirmed
        pivot level when it is still unbroken, else None
        (level already consumed — one signal per level)."""
        if side == "Buy":
            if self.fast_high is not None and self.fast_high_active:
                return self.fast_high
            if self.prev_high is not None and self.high_active:
                return self.prev_high
            return None
        if self.fast_low is not None and self.fast_low_active:
            return self.fast_low
        if self.prev_low is not None and self.low_active:
            return self.prev_low
        return None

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
            sl = trigger_price - self.sl_offset
        else:
            tp = trigger_price - self.tp_offset
            sl = trigger_price + self.sl_offset
        return Signal(side=side, label=label, entry_price=trigger_price,
                      tp_price=tp, sl_price=sl, level=level,
                      dist=dist, length=length)

    def pending_tp_sl(self, side: str):
        """TP1/SL for a LIMIT entry placed exactly at the swing
        level, before the break happens (entry = level).

        Returns (tp, sl, dist, length, label) or None if no
        level exists yet. TP is FLAT: level +/- tp_offset
        ($3) and SL is FLAT: level -/+ sl_offset ($6), so
        TP is always ahead of the entry price.

        NOTE (user choice 2026-12-07): whole bot on swing
        10 — levels use the fast newest wick
        (level_swing_size=10, ~50 min), signals use the
        swing-10 pivots, one signal per level. A level is
        used ONLY while it is still
        unbroken: once a candle closes beyond it, it is
        consumed and never bought/sold again until a NEW
        wick replaces it. The 1462.20 level was broken by
        the 09:01 close above it, so it must not get a Buy
        limit again at 10:35 even though price came back
        below it.
        """
        if side == "Buy":
            level = self.limit_level("Buy")
            if level is None:
                return None
            anchor = (self.fast_high_index
                      if (self.fast_high is not None
                          and self.fast_high_active)
                      else self.prev_high_index)
            direction = 1
        else:
            level = self.limit_level("Sell")
            if level is None:
                return None
            anchor = (self.fast_low_index
                      if (self.fast_low is not None
                          and self.fast_low_active)
                      else self.prev_low_index)
            direction = -1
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
            return (level + self.tp_offset, level - self.sl_offset,
                    dist, length, label)
        return (level - self.tp_offset, level + self.sl_offset,
                dist, length, label)

    def check_closed_candle(self, candle: dict) -> Signal | None:
        """Feed one newly CLOSED candle. Returns a signal if its
        close breaks the last confirmed swing level (the
        indicator's default 'Candle Close' confirmation)."""
        self.candles.append(candle)
        self._update_pivots()
        self._update_fast_levels()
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
