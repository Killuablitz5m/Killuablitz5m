"""Crosscheck Gacor Stabil Adaptif Bebas: replay backtest datasets
through the bot's own strategy.py functions with backtest bar semantics.

Targets (lot 0.10, spread 3.5 USC/trade, entry close +- $0.175):
  combined splice Okt-Des 2026 : +7,033 / DD -260 / n178 / WR 78.1%
  TV-only 22Nov-22Des 2026     : +3,090 / DD -206 / n84  / WR 79.8%

Bar semantics mirror mega_tournament make_events_lock: exit scan from
bar i+1, per bar SL > TP > LOCK (lock active from previous bars only,
activation after the exit checks), TIME/END at close of bar i+ts.
Chief: 1 position, tie SMC > EMA > Fractal, signal_i <= last_exit_i
blocked. Signals i>=260, window judged on bar i+1 start (WIB).

Usage: python3 crosscheck_adaptif.py [dataset_dir] [--no-agree]
"""
from __future__ import annotations

import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategy import (  # noqa: E402
    ADAPTIF_PRIORITY, ADAPTIF_ROUTING, Candle, IBNU_LOCK_LEVELS,
    StrategyConfig, _adaptif_fractal_params, atr_series, ema_series,
    evaluate_adaptif_signal, fractal_drift_series, regime_series,
    smc_sides,
)

WIB = ZoneInfo("Asia/Jakarta")
HALF_SPREAD = 0.175
SPREAD_USC = 3.5
CFG = StrategyConfig()
SCOUT_CFG = {  # scout -> (atr_period, sl_mult, tp_rr, ts)
    "ema": (CFG.adaptif_ema_atr_period, CFG.adaptif_ema_sl_atr_mult,
            CFG.adaptif_ema_tp_rr, CFG.adaptif_ema_time_stop_bars),
    "smc": (CFG.adaptif_smc_atr_period, CFG.adaptif_smc_sl_atr_mult,
            CFG.adaptif_smc_tp_rr, CFG.adaptif_smc_time_stop_bars),
    "fractal": (CFG.adaptif_fractal_exit_atr_period,
                CFG.adaptif_fractal_sl_atr_mult, CFG.adaptif_fractal_tp_rr,
                CFG.adaptif_fractal_time_stop_bars),
}


def load_bars(path):
    raw = json.load(open(path))
    return [Candle(datetime.fromtimestamp(b["t"], timezone.utc),
                   b["o"], b["h"], b["l"], b["c"], b["v"]) for b in raw]


def scout_sides(bars):
    """Filtered scout side per bar, bot series functions only."""
    closes = [b.close for b in bars]
    ef = ema_series(closes, CFG.adaptif_ema_fast)
    es = ema_series(closes, CFG.adaptif_ema_slow)
    e200 = ema_series(closes, CFG.adaptif_ema_filter)
    ema = [0] * len(bars)
    for i in range(1, len(bars)):
        raw = 0
        if ef[i] > es[i] and ef[i - 1] <= es[i - 1]:
            raw = 1
        elif ef[i] < es[i] and ef[i - 1] >= es[i - 1]:
            raw = -1
        if raw == 1 and closes[i] > e200[i]:
            ema[i] = 1
        elif raw == -1 and closes[i] < e200[i]:
            ema[i] = -1
    smc = smc_sides(bars, CFG.adaptif_smc_swing)
    flips = fractal_drift_series(
        bars, CFG, _adaptif_fractal_params(CFG))["flips"]
    fractal = [0] * len(bars)
    for i, raw in enumerate(flips):
        if raw == 1 and closes[i] > e200[i]:
            fractal[i] = 1
        elif raw == -1 and closes[i] < e200[i]:
            fractal[i] = -1
    return {"ema": ema, "smc": smc, "fractal": fractal}


def make_event(bars, atr_by_period, scout, i, side):
    atr_period, sl_mult, tp_rr, ts = SCOUT_CFG[scout]
    dist = sl_mult * atr_by_period[atr_period][i]
    entry = bars[i].close + HALF_SPREAD * side
    tp_dist = tp_rr * dist - CFG.adaptif_tp_offset_usd
    levels = [(t, v) for t, v in IBNU_LOCK_LEVELS if v < tp_dist]
    n = len(bars)
    limit = min(i + 1 + ts, n) if ts else n
    xi = pnl = reason = None
    active = None
    for j in range(i + 1, limit):
        fav = (bars[j].high - entry) if side == 1 else (entry - bars[j].low)
        adv = (entry - bars[j].low) if side == 1 else (bars[j].high - entry)
        if adv >= dist:
            xi, pnl, reason = j, -dist * 10.0, "SL"
            break
        if fav >= tp_dist:
            xi, pnl, reason = j, tp_dist * 10.0, "TP"
            break
        if active is not None and adv >= -active:
            xi, pnl, reason = j, active * 10.0, "LOCK"
            break
        for trig, val in levels:
            if fav >= trig and (active is None or val > active):
                active = val
    if xi is None:
        xi = min(limit - 1, n - 1)
        pnl = (bars[xi].close - entry) * side * 10.0
        reason = "TIME/END"
    return {"signal_i": i, "exit_i": xi, "side": side, "scout": scout,
            "entry": entry, "dist": dist, "tp_dist": tp_dist,
            "pnl": pnl - SPREAD_USC, "reason": reason,
            "entry_time": bars[i].time.astimezone(WIB)}


def run_dataset(path, start_wib, end_wib, entry_filter_start=None):
    bars = load_bars(path)
    sides = scout_sides(bars)
    regimes = regime_series(bars, CFG)
    atr_by_period = {p: atr_series(bars, p) for p in (12, 14)}
    cands = []
    for i in range(260, len(bars) - 1):
        nxt = bars[i + 1].time.astimezone(WIB)
        if not (start_wib <= nxt < end_wib):
            continue
        allowed = ADAPTIF_ROUTING[regimes[i]["regime"]]
        for scout in ADAPTIF_PRIORITY:
            if scout in allowed and sides[scout][i]:
                ev = make_event(bars, atr_by_period, scout, i,
                                sides[scout][i])
                ev["regime"] = regimes[i]["regime"]
                cands.append(ev)
    prio = {s: k for k, s in enumerate(ADAPTIF_PRIORITY)}
    cands.sort(key=lambda e: (e["signal_i"], prio[e["scout"]]))
    trades, last_exit = [], -1
    for ev in cands:
        if ev["signal_i"] <= last_exit:
            continue
        trades.append(ev)
        last_exit = ev["exit_i"]
    if entry_filter_start is not None:
        trades = [t for t in trades
                  if entry_filter_start <= t["entry_time"] < end_wib]
    return bars, trades


def stats(trades):
    net = sum(t["pnl"] for t in trades)
    peak = dd = cum = 0.0
    for t in trades:
        cum += t["pnl"]
        peak = max(peak, cum)
        dd = min(dd, cum - peak)
    wins = [t["pnl"] for t in trades if t["pnl"] > 0]
    losses = [t["pnl"] for t in trades if t["pnl"] <= 0]
    pf = sum(wins) / abs(sum(losses)) if losses else float("inf")
    return {"net": net, "dd": dd, "n": len(trades),
            "wr": 100.0 * len(wins) / len(trades) if trades else 0.0,
            "pf": pf}


def report(name, bars, trades, target, agree=True):
    s = stats(trades)
    per_scout = {}
    for scout in ("ema", "smc", "fractal"):
        sub = [t for t in trades if t["scout"] == scout]
        per_scout[scout] = (len(sub), sum(t["pnl"] for t in sub))
    exits = Counter(t["reason"] for t in trades)
    print(f"{name}: net {s['net']:+,.1f} DD {s['dd']:,.1f} n{s['n']} "
          f"WR {s['wr']:.1f}% PF {s['pf']:.2f} exits {dict(exits)}")
    print("  per scout:", {k: (v[0], round(v[1], 1))
                           for k, v in per_scout.items()})
    ok = (abs(s["net"] - target[0]) < 0.6 and abs(s["dd"] - target[1]) < 0.6
          and s["n"] == target[2] and abs(s["wr"] - target[3]) < 0.06)
    print(f"  target {target} -> {'MATCH' if ok else 'MISMATCH'}")
    if agree:
        bad = 0
        for t in trades:
            i = t["signal_i"]
            close = bars[i].close
            sig = evaluate_adaptif_signal(
                bars[:i + 1], close - HALF_SPREAD, close + HALF_SPREAD,
                2 * HALF_SPREAD, CFG)
            if (sig is None or sig.scout != t["scout"]
                    or sig.regime != t["regime"]
                    or (sig.side == "buy") != (t["side"] == 1)
                    or abs(sig.risk - t["dist"]) > 1e-9
                    or abs(abs(sig.tp - sig.entry_price)
                           - t["tp_dist"]) > 1e-9):
                bad += 1
                print("  AGREE FAIL", i, t["scout"], t["regime"],
                      None if sig is None else (sig.scout, sig.regime))
        print(f"  evaluate_adaptif_signal agreement: "
              f"{len(trades) - bad}/{len(trades)} entry bars")
        ok = ok and bad == 0
    return ok


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    data_dir = sys.argv[1] if len(sys.argv) > 1 and \
        not sys.argv[1].startswith("--") else os.path.join(
            here, "..", "backtest")
    agree = "--no-agree" not in sys.argv
    ok = True
    bars, trades = run_dataset(
        os.path.join(data_dir, "combined_xauusd_5m_20261222.json"),
        datetime(2026, 10, 18, tzinfo=WIB),
        datetime(2026, 12, 22, 4, 0, tzinfo=WIB))
    b1 = datetime(2026, 11, 18, tzinfo=WIB)
    b2 = datetime(2026, 12, 17, tzinfo=WIB)
    segs = defaultdict(float)
    for t in trades:
        segs[0 if t["entry_time"] < b1 else 1 if t["entry_time"] < b2
             else 2] += t["pnl"]
    print("combined segments S1/S2/S3:",
          [round(segs[k], 1) for k in range(3)],
          "(target [2736.4, 4074.8, 221.8])")
    ok &= report("combined", bars, trades, (7033.1, -260.0, 178, 78.1),
                 agree)
    tv_path = os.path.join(data_dir, "oanda_xauusd_5m_tv_20261222_0500.json")
    tv_bars = load_bars(tv_path)
    win_start = datetime(2026, 11, 22, tzinfo=WIB)
    win_end = tv_bars[-1].time.astimezone(WIB) + timedelta(minutes=5)
    bars, trades = run_dataset(tv_path, win_start, win_end,
                               entry_filter_start=win_start)
    ok &= report("tv-sebulan", bars, trades, (3089.5, -206.4, 84, 79.8),
                 agree)
    print("CROSSCHECK", "PASS" if ok else "FAIL")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
