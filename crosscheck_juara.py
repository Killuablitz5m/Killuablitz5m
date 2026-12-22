"""Crosscheck juara6000 bot implementation vs backtest champion.

Replays juara_series signals through the audit OHLC-path exit model
(lock active+exit same bar) on the backtest datasets and asserts the
published numbers: combined +11.759/DD-339/n607, TV +7.891/DD-328/n298.
Signal window mirrors backtest base(): bar i in [260, N-1) and entry
bar i+1 inside [start, end).
"""
import json
import os
import sys
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategy import Candle
from juara_strategy import JUARA_SCOUTS, LOCK_LEVELS, juara_series

WIB = ZoneInfo("Asia/Jakarta")
BACKTEST = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "..", "backtest")
HALF_SPREAD = 0.175  # R.HALF_SPREAD: entry = close + half spread*side
SPREAD_USC = 3.5


def load_bars(fname):
    raw = json.load(open(os.path.join(BACKTEST, fname)))
    bars = [Candle(time=datetime.fromtimestamp(b["t"], timezone.utc)
                   .astimezone(WIB),
                   open=b["o"], high=b["h"], low=b["l"], close=b["c"],
                   volume=b["v"]) for b in raw]
    return bars


def run(fname, start, end):
    bars = load_bars(fname)
    n = len(bars)
    series = juara_series(bars)
    events = []  # (signal_i, prio, exit_i, pnl)
    for prio, (scout, family, sl_m, tp_rr, ts, lock, regimes) in \
            enumerate(JUARA_SCOUTS):
        for i in range(260, n - 1):
            side = series[i][scout]
            if not side or series[i]["regime"] not in regimes:
                continue
            if not (start <= bars[i + 1].time < end):
                continue
            dist = sl_m * series[i]["atr14"]
            entry = bars[i].close + HALF_SPREAD * side
            tp_dist = tp_rr * dist - 0.50
            levels = [(t, v) for t, v in LOCK_LEVELS[lock]
                      if v < tp_dist]
            limit = min(i + 1 + ts, n) if ts else n
            xi = pnl = None
            active = None
            for j in range(i + 1, limit):
                b = bars[j]
                pts = [b.open, b.low, b.high, b.close] \
                    if b.close >= b.open else \
                    [b.open, b.high, b.low, b.close]
                hit = None
                for p0, p1 in zip(pts, pts[1:]):
                    move = (p1 - p0) * side
                    if move > 0:
                        if (p1 - entry) * side >= tp_dist:
                            hit = tp_dist * 10.0
                            break
                        for trig, val in levels:
                            if (p1 - entry) * side >= trig and \
                                    (active is None or val > active):
                                active = val
                    elif move < 0:
                        if active is not None and \
                                (p1 - entry) * side <= active:
                            hit = active * 10.0
                            break
                        if (entry - p1) * side >= dist:
                            hit = -dist * 10.0
                            break
                if hit is not None:
                    xi, pnl = j, hit
                    break
            if xi is None:
                xi = min(limit - 1, n - 1)
                pnl = (bars[xi].close - entry) * side * 10.0
            events.append((i, prio, xi, pnl - SPREAD_USC, scout))
    events.sort(key=lambda e: (e[0], e[1]))
    trades, last = [], -1
    for e in events:
        if e[0] <= last:
            continue
        trades.append(e)
        last = e[2]
    eq = peak = dd = 0.0
    wins = 0
    for _, _, _, pnl, _ in trades:
        eq += pnl
        wins += pnl > 0
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    return dict(net=round(eq, 1), dd=round(dd, 1), n=len(trades),
                wr=round(100 * wins / len(trades), 1) if trades else 0)


def main():
    # windows from tantangan_6000_realistis_v2 (B.START/B.END, WIN)
    combined = run("combined_xauusd_5m_20261222.json",
                   datetime(2026, 10, 18, tzinfo=WIB),
                   datetime(2026, 12, 22, 4, 0, tzinfo=WIB))
    print("combined", combined, "expect +11759/DD-339/n607/WR86.5")
    tv = run("oanda_xauusd_5m_tv_20261222_0500.json",
             datetime(2026, 11, 22, tzinfo=WIB),
             datetime(2026, 12, 22, 5, 5, tzinfo=WIB))
    print("tv", tv, "expect +7891/DD-328/n298/WR88.9")
    assert (round(combined["net"]), round(combined["dd"]),
            combined["n"]) == (11759, -339, 607), combined
    assert (round(tv["net"]), round(tv["dd"]), tv["n"]) == \
        (7891, -328, 298), tv
    print("CROSSCHECK JUARA EXACT")


if __name__ == "__main__":
    main()
