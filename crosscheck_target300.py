"""Crosscheck TARGET300 bot implementation vs audit tantangan300.

Replay target300_series (mode jendela audit) melalui accounting
realistis audit persis (tantangan300_harian_2026-12-25.py):
- Event scout: signal bar i di [260,N-1), start<=wib(i+1)<end,
  entry close[i]+0.175*side, dist=SL*ATR14[i].
- Event iFVG-full confirm: entry bar = bar confirm, i di
  [260,N-1), start<=wib(i)<end, entry close[i]+0.175*side,
  dist=2.5*ATR14[i] (sl_mode=1).
- Exit OHLC-path: scan bar i+1..i+TS, path O-L-H-C (hijau) /
  O-H-L-C (merah); segmen naik: TP dulu lalu aktivasi lock;
  segmen turun: lock aktif dulu lalu SL; level lock hanya
  lock<tp_dist, tp_dist=TP*dist-0.50; time exit close bar
  terakhir scan; pnl USC lot0.10 dikurangi spread 3.5.
- Chief 1 posisi: sort (signal_i, prioritas scout), mask13
  (COMPRESSION blok), skip signal_i<=exit_i terakhir (same-bar
  re-entry diblok), daily targetStop>=1000: realized per tanggal
  CLOSE WIB (exit bar), dicek realized[tanggal bar sinyal]>=1000.
- Hari penuh TV: tanggal WIB >=200 bar di jendela TV; net harian
  per tanggal close WIB.
- Validasi ext25: trade entry_time (wib bar sinyal) >=
  22Des04:00 WIB, dikelompokkan per tanggal close. Tabel harian
  ext25 22Des (+152,3/n16) beda dari validasi 22Des (+181,6/n15)
  karena tabel memasukkan 1 trade entry sebelum 04:00 yang close
  22Des (-29,3); validasi hanya entry >=04:00.

Target (toleransi rounding 0,1): combined +19.894,8/DD-479,0/
n760/WR80,9/PF2,50; TV +12.691,4/DD-370,2/n355, min harian
penuh +462,6/median +547,5/21>=300/0 merah; ext25 +20.410,8/
n812; validasi 22Des +181,6, 23Des +413,7, 24Des -111,0;
per-scout combined sesuai EXPECT di bawah. Print PASS/FAIL per
angka, exit nonzero bila ada FAIL.
"""
import json
import os
import statistics
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from strategy import Candle
from target300_strategy import (TARGET300_SCOUTS, lock_levels,
                                target300_series)

WIB = ZoneInfo("Asia/Jakarta")
BACKTEST = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        "..", "backtest")
HALF_SPREAD = 0.175
SPREAD_USC = 3.5
START = datetime(2026, 10, 18, tzinfo=WIB)
END = datetime(2026, 12, 22, 4, 0, tzinfo=WIB)
WIN_START = datetime(2026, 11, 22, tzinfo=WIB)


def load_bars(fname):
    raw = json.load(open(os.path.join(BACKTEST, fname)))
    return [Candle(time=datetime.fromtimestamp(b["t"], timezone.utc)
                   .astimezone(WIB),
                   open=b["o"], high=b["h"], low=b["l"], close=b["c"],
                   volume=b["v"]) for b in raw]


def simulate(bars, i, side, entry, dist, tp_rr, ts, lock):
    tp_dist = tp_rr * dist - 0.50
    levels = [(t, v) for t, v in lock_levels(lock, dist)
              if v < tp_dist]
    n = len(bars)
    limit = min(i + 1 + ts, n) if ts else n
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
                    hit = (tp_dist * 10.0, "TP")
                    break
                for trig, val in levels:
                    if (p1 - entry) * side >= trig and \
                            (active is None or val > active):
                        active = val
            elif move < 0:
                if active is not None and \
                        (p1 - entry) * side <= active:
                    hit = (active * 10.0, "LOCK")
                    break
                if (entry - p1) * side >= dist:
                    hit = (-dist * 10.0, "SL")
                    break
        if hit is not None:
            return j, hit[0] - SPREAD_USC, hit[1]
    xi = min(limit - 1, n - 1)
    return xi, (bars[xi].close - entry) * side * 10.0 - SPREAD_USC, \
        "TIME/END"


def run(bars, start, end):
    n = len(bars)
    series = target300_series(bars, start, end)
    events = []
    for prio, (scout, family, param, filt, sl_m, tp_rr, ts, lock,
               noise, mask) in enumerate(TARGET300_SCOUTS):
        for i in range(260, n - 1):
            side = series[i][scout]
            if not side:
                continue
            if scout == "ifvg":
                if not (start <= bars[i].time < end):
                    continue
            elif not (start <= bars[i + 1].time < end):
                continue
            entry = bars[i].close + HALF_SPREAD * side
            dist = sl_m * series[i]["atr14"]
            xi, pnl, reason = simulate(bars, i, side, entry, dist,
                                       tp_rr, ts, lock)
            events.append(dict(signal_i=i, prio=prio, exit_i=xi,
                               pnl=pnl, scout=scout, side=side,
                               reason=reason,
                               regime=series[i]["regime"],
                               entry_time=bars[i].time))
    events.sort(key=lambda e: (e["signal_i"], e["prio"]))
    trades, last = [], -1
    realized = defaultdict(float)
    for e in events:
        if e["regime"] == "COMPRESSION":  # mask13 semua scout
            continue
        if e["signal_i"] <= last:
            continue
        eday = e["entry_time"].date()
        if realized[eday] >= 1000.0:  # targetStop>=1000
            continue
        cday = bars[e["exit_i"]].time.date()
        trades.append(dict(e, close_date=cday))
        last = e["exit_i"]
        realized[cday] += e["pnl"]
    eq = peak = dd = gw = gl = 0.0
    wins = 0
    per_scout = {}
    for t in trades:
        eq += t["pnl"]
        if t["pnl"] > 0:
            wins += 1
            gw += t["pnl"]
        else:
            gl += t["pnl"]
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
        s = per_scout.setdefault(t["scout"], [0, 0.0])
        s[0] += 1
        s[1] += t["pnl"]
    return dict(net=round(eq, 1), dd=round(dd, 1), n=len(trades),
                wr=round(100 * wins / len(trades), 1) if trades else 0,
                pf=round(gw / abs(gl), 2) if gl else 0,
                per_scout={k: (v[0], round(v[1], 1))
                           for k, v in per_scout.items()},
                trades=trades)


def daily_full(bars, trades, start, end):
    cnt = Counter()
    for b in bars:
        if start <= b.time < end:
            cnt[b.time.date()] += 1
    full = sorted(d for d, c in cnt.items() if c >= 200)
    by = defaultdict(float)
    for t in trades:
        by[t["close_date"]] += t["pnl"]
    vals = [round(by[d], 1) for d in full]
    return dict(days=len(full), min=min(vals),
                median=round(statistics.median(vals), 1),
                mean=round(statistics.mean(vals), 1),
                ge300=sum(1 for v in vals if v >= 300),
                red=sum(1 for v in vals if v < 0))


CHECKS = []


def check(name, got, expect, tol=0.1):
    ok = abs(got - expect) <= tol if isinstance(expect, float) \
        else got == expect
    CHECKS.append(ok)
    print(f"{'PASS' if ok else 'FAIL'} {name}: got {got} "
          f"expect {expect}")


def main():
    bars_c = load_bars("combined_xauusd_5m_20261222.json")
    comb = run(bars_c, START, END)
    print("combined", {k: comb[k] for k in
                       ("net", "dd", "n", "wr", "pf", "per_scout")})
    check("combined.net", comb["net"], 19894.8)
    check("combined.dd", comb["dd"], -479.0)
    check("combined.n", comb["n"], 760)
    check("combined.wr", comb["wr"], 80.9)
    check("combined.pf", comb["pf"], 2.50, tol=0.005)
    expect_scout = {
        "premiumdiscount": (38, 1362.1),
        "stochastic": (192, 2529.2),
        "snrbreakout": (74, 1740.9),
        "retest": (139, 4899.0),
        "ifvg": (184, 6132.5),
        "keltnerbo": (133, 3231.1),
    }
    for scout, (en, enet) in expect_scout.items():
        gn, gnet = comb["per_scout"].get(scout, (0, 0.0))
        check(f"combined.{scout}.n", gn, en)
        check(f"combined.{scout}.net", gnet, enet)

    bars_tv = load_bars("oanda_xauusd_5m_tv_20261222_0500.json")
    tv_end = bars_tv[-1].time + timedelta(minutes=5)
    tv = run(bars_tv, WIN_START, tv_end)
    print("tv", {k: tv[k] for k in ("net", "dd", "n", "wr", "pf")})
    check("tv.net", tv["net"], 12691.4)
    check("tv.dd", tv["dd"], -370.2)
    check("tv.n", tv["n"], 355)
    day = daily_full(bars_tv, tv["trades"], WIN_START, tv_end)
    print("tv daily full", day)
    check("tv.daily.days", day["days"], 21)
    check("tv.daily.min", day["min"], 462.6)
    check("tv.daily.median", day["median"], 547.5)
    check("tv.daily.ge300", day["ge300"], 21)
    check("tv.daily.red", day["red"], 0)

    bars_x = load_bars("combined_xauusd_5m_20261225_extended.json")
    ext_end = bars_x[-1].time + timedelta(minutes=5)
    ext = run(bars_x, START, ext_end)
    print("ext25", {k: ext[k] for k in ("net", "dd", "n", "wr", "pf")})
    check("ext25.net", ext["net"], 20410.8)
    check("ext25.n", ext["n"], 812)
    # validasi: entry_time >= 22Des04:00, grup per tanggal close
    by = defaultdict(lambda: [0.0, 0])
    for t in ext["trades"]:
        if t["entry_time"] >= END:
            b = by[t["close_date"]]
            b[0] += t["pnl"]
            b[1] += 1
    for date, expect, en in (("2026-12-22", 181.6, 15),
                             ("2026-12-23", 413.7, 13),
                             ("2026-12-24", -111.0, 22)):
        from datetime import date as _date
        d = _date.fromisoformat(date)
        check(f"validasi.{date}.net", round(by[d][0], 1), expect)
        check(f"validasi.{date}.n", by[d][1], en)
    # tabel harian ext25 22Des (semua trade close 22Des, termasuk
    # entry sebelum 04:00) untuk penjelasan selisih jendela entry
    tab22 = [t for t in ext["trades"]
             if str(t["close_date"]) == "2026-12-22"]
    print("ext25 tabel 22Des net/n",
          round(sum(t["pnl"] for t in tab22), 1), len(tab22),
          "expect 152.3/16")
    check("ext25.tabel22.net",
          round(sum(t["pnl"] for t in tab22), 1), 152.3)
    check("ext25.tabel22.n", len(tab22), 16)

    if all(CHECKS):
        print(f"CROSSCHECK TARGET300 EXACT ({len(CHECKS)} checks)")
        return 0
    print(f"CROSSCHECK TARGET300 FAIL "
          f"({CHECKS.count(False)}/{len(CHECKS)} checks gagal)")
    return 1


if __name__ == "__main__":
    sys.exit(main())
