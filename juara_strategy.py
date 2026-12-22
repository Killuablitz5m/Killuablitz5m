"""Juara tantangan 6.000 realistis (user switch order 2026-12-23).

Mirror of backtest/tantangan_6000_realistis_2026-12-22.md champion:
  AwesomeOsc AO zero confluence3 SL2.0ATR14 TP4R TS96 lock ibnu_super,
    gate TREND+BRUTAL
  KeltnerBO KC20x2.0 confluence3 SL2.5 TP2R TS48 lock ibnu_kecil,
    gate all except COMPRESSION
  RangeBreakout N30 confluence3 SL2.5 TP4R TS48 lock ibnu_super,
    gate SIDEWAYS+BRUTAL
  VPValueArea POC200 cross ema200-filter SL2.5 TP3R TS96 ibnu_super,
    gate SIDEWAYS+BRUTAL
Chief 1 position, tie order as listed. confluence3 = any OTHER of the
61 backtest families signalled same side on this bar or previous 3
(juara_families_a/b). Regime detector identical to adaptif
(BRUTAL atr_ratio>=1.6, COMPRESSION width_ratio<=0.75, TREND
ADX>=20 & |EMA200 slope20|/ATR14>=0.3, else SIDEWAYS).
Backtest realistis: combined +11.759/DD-339/n607/WR86.5,
TV sebulan +7.891/DD-328/n298 (lot 0.10, spread 3.5, TP offset $0.50).
"""
from __future__ import annotations

from strategy import (Candle, Signal, StrategyConfig, atr_series,
                      ema_series, regime_series)
from juara_families_a import family_sides_a
from juara_families_b import family_sides_b

LOCK_LEVELS = {
    "ibnu": ((6.0, 5.0), (10.0, 9.0), (15.0, 14.0),
             (20.0, 19.0), (25.0, 24.0)),
    "ibnu_kecil": ((3.0, 2.0), (5.0, 4.0), (7.0, 6.0),
                   (10.0, 9.0), (15.0, 14.0)),
    "ibnu_super": ((2.0, 1.0), (3.0, 2.0), (4.0, 3.0), (6.0, 5.0),
                   (8.0, 7.0), (12.0, 10.0), (18.0, 15.0)),
}

# scout -> (family, sl_mult, tp_rr, time_stop, lock_style, regimes)
JUARA_SCOUTS = (
    ("awesomeosc", "AwesomeOsc", 2.0, 4.0, 96, "ibnu_super",
     ("TREND", "BRUTAL")),
    ("keltnerbo", "KeltnerBO", 2.5, 2.0, 48, "ibnu_kecil",
     ("TREND", "BRUTAL", "SIDEWAYS")),
    ("rangebreakout", "RangeBreakout", 2.5, 4.0, 48, "ibnu_super",
     ("SIDEWAYS", "BRUTAL")),
    ("vpvaluearea", "VPValueArea", 2.5, 3.0, 96, "ibnu_super",
     ("SIDEWAYS", "BRUTAL")),
)
JUARA_MIN_HISTORY = 261


def lock_offset(style: str, side: int, entry: float, tp_dist: float,
                favourable_price: float,
                current_offset: float | None) -> float | None:
    """Step-lock state machine for any $-level style; level active
    only when lock < tp_dist (backtest filter), never backwards."""
    if entry <= 0 or tp_dist <= 0:
        return current_offset
    excursion = (favourable_price - entry) * side
    target = current_offset
    for trigger, lock in LOCK_LEVELS[style]:
        if lock < tp_dist and excursion >= trigger:
            if target is None or lock > target:
                target = lock
    return target


def _sma_partial(values, period):
    out, total = [], 0.0
    for i, v in enumerate(values):
        total += v
        if i >= period:
            total -= values[i - period]
        out.append(total / min(i + 1, period))
    return out


def juara_raw_sides(bars: list[Candle]) -> dict:
    """Raw scout sides on last bar + confluence flags.

    Scout signal definitions mirror mega510/restart_grid exactly;
    confluence uses every family variant from juara_families_a/b."""
    n = len(bars)
    out = {s[0]: 0 for s in JUARA_SCOUTS}
    out.update({s[0] + "_raw": 0 for s in JUARA_SCOUTS})
    out["confluence"] = {}
    if n < 2:
        return out
    O = [b.open for b in bars]; H = [b.high for b in bars]
    L = [b.low for b in bars]; C = [b.close for b in bars]
    V = [b.volume for b in bars]
    times = [b.time for b in bars]
    atr = atr_series(bars, 14)
    i = n - 1
    # AwesomeOsc: SMA5(hl2)-SMA34(hl2) cross zero
    hl2 = [(H[k] + L[k]) / 2 for k in range(n)]
    ao5, ao34 = _sma_partial(hl2, 5), _sma_partial(hl2, 34)
    ao = [ao5[k] - ao34[k] for k in range(n)]
    if ao[i] > 0 and ao[i - 1] <= 0:
        out["awesomeosc_raw"] = 1
    elif ao[i] < 0 and ao[i - 1] >= 0:
        out["awesomeosc_raw"] = -1
    # KeltnerBO: close cross EMA20 +- 2*ATR14
    mid = ema_series(C, 20)
    if C[i] > mid[i] + 2.0 * atr[i] and C[i - 1] <= mid[i - 1] + 2.0 * atr[i - 1]:
        out["keltnerbo_raw"] = 1
    elif C[i] < mid[i] - 2.0 * atr[i] and C[i - 1] >= mid[i - 1] - 2.0 * atr[i - 1]:
        out["keltnerbo_raw"] = -1
    # RangeBreakout N30: fresh close beyond prior-30 hi/lo
    if i >= 31:
        hi = max(H[i - 30:i]); lo = min(L[i - 30:i])
        if C[i] > hi and C[i - 1] <= hi:
            out["rangebreakout_raw"] = 1
        elif C[i] < lo and C[i - 1] >= lo:
            out["rangebreakout_raw"] = -1
    # VPValueArea POC200 cross + EMA200 filter
    if i >= 200:
        seg = range(i - 200, i)
        lo_, hi_ = min(L[k] for k in seg), max(H[k] for k in seg)
        if hi_ > lo_:
            width = (hi_ - lo_) / 20.0
            vol = [0.0] * 20
            for k in seg:
                tp = (H[k] + L[k] + C[k]) / 3.0
                idx = int((tp - lo_) / width)
                idx = min(19, max(0, idx))
                vol[idx] += V[k]
            best = max(range(20), key=lambda b: vol[b])
            poc = lo_ + (best + 0.5) * width
            raw = 0
            if C[i - 1] < poc and C[i] > poc:
                raw = 1
            elif C[i - 1] > poc and C[i] < poc:
                raw = -1
            out["vpvaluearea_raw"] = raw
            e200 = ema_series(C, 200)[i]
            if raw == 1 and C[i] > e200:
                out["vpvaluearea"] = 1
            elif raw == -1 and C[i] < e200:
                out["vpvaluearea"] = -1
    # confluence3 for the three confluence scouts
    fams = {}
    fams.update(family_sides_a(O, H, L, C, V, times))
    fams.update(family_sides_b(O, H, L, C, V, times))
    for scout, family, *_ in JUARA_SCOUTS[:3]:
        side = out[scout + "_raw"]
        conf = False
        if side:
            for fam, variants in fams.items():
                if fam == family:
                    continue
                for sides in variants:
                    if any(sides[j] == side
                           for j in range(max(0, i - 3), i + 1)):
                        conf = True
                        break
                if conf:
                    break
        out["confluence"][scout] = conf
        if side and conf:
            out[scout] = side
    out["atr14"] = atr[i]
    return out


def juara_diagnostics(bars: list[Candle],
                      cfg: StrategyConfig | None = None) -> dict:
    cfg = cfg or StrategyConfig()
    diag = {"history": len(bars), "regime": "SIDEWAYS", "allowed": (),
            "blocked": tuple(s[0] for s in JUARA_SCOUTS)}
    if bars:
        last = regime_series(bars, cfg)[-1]
        regime = "TREND" if last["regime"].startswith("TREND") \
            else last["regime"]
        diag.update(last)
        diag["regime"] = regime
        diag["allowed"] = tuple(s[0] for s in JUARA_SCOUTS
                                if regime in s[6])
        diag["blocked"] = tuple(s[0] for s in JUARA_SCOUTS
                                if regime not in s[6])
    diag.update(juara_raw_sides(bars))
    return diag


def evaluate_juara_signal(bars: list[Candle], bid: float, ask: float,
                          spread_usd: float,
                          cfg: StrategyConfig | None = None,
                          ) -> Signal | None:
    cfg = cfg or StrategyConfig()
    if len(bars) < JUARA_MIN_HISTORY:
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    diag = juara_diagnostics(bars, cfg)
    chosen = None
    for scout, family, sl_m, tp_rr, ts, lock, regimes in JUARA_SCOUTS:
        if scout in diag["allowed"] and diag[scout]:
            chosen = (scout, sl_m, tp_rr, ts, lock)
            break
    if chosen is None:
        return None
    scout, sl_m, tp_rr, ts, lock = chosen
    side = diag[scout]
    atr = diag["atr14"]
    if not atr or atr <= 0:
        return None
    risk = sl_m * atr
    tp_dist = max(tp_rr * risk - 0.50, 0.01)
    entry = ask if side == 1 else bid
    return Signal(
        side="buy" if side == 1 else "sell",
        entry_price=entry, sl=entry - risk * side,
        tp=entry + tp_dist * side, risk=risk, level=bars[-1].close,
        sweep_depth=0.0, vwap=0.0, atr=atr, scout=scout,
        reason=f"juara6000-{scout}", time_stop_bars=ts,
        step_lock=True, atr_period=14, tp_offset_usd=0.50,
        regime=diag["regime"], lock_style=lock)


def juara_series(bars: list[Candle]) -> list[dict]:
    """Per-bar scout sides (post confluence/filter) + regime.

    Same definitions as juara_raw_sides but computed once over the
    whole series (crosscheck / backtest parity)."""
    n = len(bars)
    if n < 2:
        return []
    O = [b.open for b in bars]; H = [b.high for b in bars]
    L = [b.low for b in bars]; C = [b.close for b in bars]
    V = [b.volume for b in bars]; times = [b.time for b in bars]
    atr = atr_series(bars, 14)
    hl2 = [(H[k] + L[k]) / 2 for k in range(n)]
    ao5, ao34 = _sma_partial(hl2, 5), _sma_partial(hl2, 34)
    ao = [ao5[k] - ao34[k] for k in range(n)]
    mid = ema_series(C, 20)
    e200 = ema_series(C, 200)
    raw = {s[0]: [0] * n for s in JUARA_SCOUTS}
    for i in range(1, n):
        if ao[i] > 0 and ao[i - 1] <= 0:
            raw["awesomeosc"][i] = 1
        elif ao[i] < 0 and ao[i - 1] >= 0:
            raw["awesomeosc"][i] = -1
        if C[i] > mid[i] + 2.0 * atr[i] and \
                C[i - 1] <= mid[i - 1] + 2.0 * atr[i - 1]:
            raw["keltnerbo"][i] = 1
        elif C[i] < mid[i] - 2.0 * atr[i] and \
                C[i - 1] >= mid[i - 1] - 2.0 * atr[i - 1]:
            raw["keltnerbo"][i] = -1
        if i >= 31:
            hi = max(H[i - 30:i]); lo = min(L[i - 30:i])
            if C[i] > hi and C[i - 1] <= hi:
                raw["rangebreakout"][i] = 1
            elif C[i] < lo and C[i - 1] >= lo:
                raw["rangebreakout"][i] = -1
    for i in range(200, n):
        seg = range(i - 200, i)
        lo_, hi_ = min(L[k] for k in seg), max(H[k] for k in seg)
        if hi_ <= lo_:
            continue
        width = (hi_ - lo_) / 20.0
        vol = [0.0] * 20
        for k in seg:
            tp = (H[k] + L[k] + C[k]) / 3.0
            idx = min(19, max(0, int((tp - lo_) / width)))
            vol[idx] += V[k]
        best = max(range(20), key=lambda b: vol[b])
        poc = lo_ + (best + 0.5) * width
        r = 0
        if C[i - 1] < poc and C[i] > poc:
            r = 1
        elif C[i - 1] > poc and C[i] < poc:
            r = -1
        if r == 1 and C[i] > e200[i]:
            raw["vpvaluearea"][i] = 1
        elif r == -1 and C[i] < e200[i]:
            raw["vpvaluearea"][i] = -1
    fams = {}
    fams.update(family_sides_a(O, H, L, C, V, times))
    fams.update(family_sides_b(O, H, L, C, V, times))
    # per side, families present in window i-3..i
    sides = {s[0]: [0] * n for s in JUARA_SCOUTS}
    sides["vpvaluearea"] = raw["vpvaluearea"]
    for scout, family, *_ in JUARA_SCOUTS[:3]:
        others = [v for fam, vs in fams.items() if fam != family
                  for v in vs]
        for i in range(n):
            side = raw[scout][i]
            if not side:
                continue
            for variant in others:
                if any(variant[j] == side
                       for j in range(max(0, i - 3), i + 1)):
                    sides[scout][i] = side
                    break
    regimes = regime_series(bars)
    out = []
    for i in range(n):
        regime = regimes[i]["regime"]
        if regime.startswith("TREND"):
            regime = "TREND"
        row = {"regime": regime, "atr14": atr[i]}
        for scout, *_ in JUARA_SCOUTS:
            row[scout] = sides[scout][i]
            row[scout + "_raw"] = raw[scout][i]
        out.append(row)
    return out
