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
    # Fast levels for the LIMIT entry (user choice, 2026-12-07):
    # the newest swing wick, confirmed after only
    # level_swing_size bars (default 3 = ~15 min on 5m),
    # instead of waiting swing_size bars (25 = ~125 min).
    # The BOS/CHoCH *signal* logic below still uses the
    # confirmed swing_size-25 pivots; only the pending
    # limit levels are fast. A wick top of 1478.46 that
    # formed at ~10:05 WIB becomes the Buy level at ~10:20,
    # not ~12:10 — the old code was still sitting at the
    # previous confirmed prevHigh 1462.20 at 10:35 and
    # filled the Long there, below the new wick top.
    level_swing_size: int = 3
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
        level_swing_size bars. Scans newest-first over the
        last 60 bars, so the level is the *latest* wick, not
        an older confirmed pivot. A one-bar spike still
        needs level_swing_size bars after it to count, so a
        wick that immediately reverses is not chased tick
        by tick — but it is used ~15 min after it forms
        (level_swing_size=3 on 5m), not ~125 min later.

        A level is ACTIVE only until price CLOSES beyond it
        — that is the indicator's "no buy twice" rule: one
        signal per level. The 1462.20 level was broken by
        the 09:01 WIB close above it (the losing Long), so
        the bot must NOT buy there again at 10:35, even
        though price came back below it. When a fast level
        is (re)found, its active flag is recomputed from
        every close after the pivot bar, so a level broken
        in history comes out inactive — and stays that way
        until a NEW wick replaces it."""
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
        (newest-wick) level when it exists and is still
        unbroken, else the confirmed pivot level when it is
        still unbroken, else None (level already consumed —
        the indicator does not buy twice at one level)."""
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

        NOTE (corrected 2026-12-07, after the 10:35 re-buy):
        a level is used ONLY while it is still unbroken —
        the indicator does not buy twice at one level. The
        1462.20 level was broken by the 09:01 close above
        it, so it must not get a Buy limit again at 10:35
        even though price came back below it. An earlier
        version of this function ignored the active flags
        entirely (that is what caused the 10:35 re-buy of
        the already-consumed 1462.20 level). The 10:02
        "nothing placed" case is different: at that moment
        the fresh fast low 1415.29 had not been confirmed
        yet under the old 25-bar rule, so there genuinely
        was no fresh level — the fast (3-bar) levels now
        fix that without re-buying consumed levels.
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
