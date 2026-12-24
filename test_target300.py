"""Offline tests TARGET300. Run: python3 test_target300.py
(atau python3 -m pytest test_target300.py)"""
import os
import sys
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import target300_strategy as t3
from strategy import Candle
from target300_strategy import (R_SUPER_LEVELS, TARGET300_LOCK_LEVELS,
                               TARGET300_SCOUTS, evaluate_target300_signal,
                               lock_levels, lock_offset,
                               target300_diagnostics)

WIB = ZoneInfo("Asia/Jakarta")
T0 = datetime(2026, 12, 23, 12, 0, tzinfo=WIB)


def flat_bars(n=400, price=3600.0):
    return [Candle(T0 + timedelta(minutes=5 * i), price, price + 1,
                   price - 1, price, 100.0) for i in range(n)]


def test_config():
    assert [s[0] for s in TARGET300_SCOUTS] == [
        "premiumdiscount", "stochastic", "snrbreakout", "retest",
        "ifvg", "keltnerbo"]
    assert [s[7] for s in TARGET300_SCOUTS] == [
        "R_super", "P3_1.5_0.5", "R_super", "P4.5_1.5_1",
        "W5_3_0.5", "ibnu_kecil"]
    assert all(s[9] == 13 for s in TARGET300_SCOUTS)  # mask13
    assert [(s[4], s[5], s[6]) for s in TARGET300_SCOUTS] == [
        (2.5, 1.5, 24), (1.75, 3.0, 6), (1.0, 5.0, 6),
        (3.0, 4.0, 96), (2.5, 4.0, 24), (2.5, 2.0, 12)]
    assert t3.TARGET300_DAILY_TARGET_USC == 1000.0
    print("PASS target300 config/urutan chief/mask13")


def test_lock_tiers():
    # tiers(first, spacing, offset) 8 tier persis racik/pf3
    assert TARGET300_LOCK_LEVELS["P3_1.5_0.5"] == (
        (3.0, 2.5), (4.5, 4.0), (6.0, 5.5), (7.5, 7.0),
        (9.0, 8.5), (10.5, 10.0), (12.0, 11.5), (13.5, 13.0))
    assert TARGET300_LOCK_LEVELS["P4.5_1.5_1"] == (
        (4.5, 3.5), (6.0, 5.0), (7.5, 6.5), (9.0, 8.0),
        (10.5, 9.5), (12.0, 11.0), (13.5, 12.5), (15.0, 14.0))
    assert TARGET300_LOCK_LEVELS["W5_3_0.5"] == (
        (5.0, 4.5), (8.0, 7.5), (11.0, 10.5), (14.0, 13.5),
        (17.0, 16.5), (20.0, 19.5), (23.0, 22.5), (26.0, 25.5))
    assert TARGET300_LOCK_LEVELS["ibnu_kecil"][0] == (3.0, 2.0)
    assert R_SUPER_LEVELS == ((0.3, 0.1), (0.5, 0.3), (0.8, 0.6),
                              (1.2, 1.0), (1.8, 1.6), (2.5, 2.3))
    # $ lock: excursion 6.5 -> tier P3 lock 5.5; simetris SELL
    assert lock_offset("P3_1.5_0.5", 1, 100.0, 20.0, 106.5,
                       None) == 5.5
    assert lock_offset("P3_1.5_0.5", -1, 100.0, 20.0, 93.5,
                       None) == 5.5
    assert lock_offset("W5_3_0.5", 1, 100.0, 30.0, 112.0,
                       None) == 10.5
    assert lock_offset("P4.5_1.5_1", 1, 100.0, 30.0, 104.4,
                       None) is None
    # tp_dist filter: lock >= tp_dist tidak aktif
    assert lock_offset("ibnu_kecil", 1, 100.0, 6.0, 120.0,
                       None) == 4.0
    # tidak mundur
    assert lock_offset("P3_1.5_0.5", 1, 100.0, 20.0, 101.0,
                       5.5) == 5.5
    # R_super relatif risk: risk 10, excursion 13 -> 1.2R lock 1.0R
    assert lock_offset("R_super", 1, 100.0, 49.5, 113.0, None,
                       risk=10.0) == 10.0
    assert lock_offset("R_super", -1, 100.0, 49.5, 87.0, None,
                       risk=10.0) == 10.0
    assert lock_offset("R_super", 1, 100.0, 49.5, 102.9, None,
                       risk=10.0) is None
    # R_super tanpa risk: tidak berubah (parent wajib pass risk)
    assert lock_offset("R_super", 1, 100.0, 49.5, 113.0,
                       None) is None
    assert lock_levels("R_super", 10.0)[0] == (3.0, 1.0)
    assert lock_levels("R_super") == ()
    print("PASS lock tiers P/W/ibnu_kecil/R_super + TP filter")


def _fake_row(regime="TREND", atr=2.0, **sides):
    row = {"regime": regime, "atr14": atr, "ema200": 3590.0,
           "adx": 30.0, "atr_ratio": 1.0, "width_ratio": 1.0,
           "slope": 0.5, "atr_ratio288": 1.0, "ifvg_cand": None}
    for scout in t3.TARGET300_SCOUT_NAMES:
        row[scout] = sides.get(scout, 0)
        row[scout + "_raw"] = row[scout]
        row[scout + "_filtered"] = row[scout]
    return row


def _with_fake_series(row, fn):
    orig = t3.target300_series
    t3.target300_series = lambda bars, start=None, end=None: [row]
    try:
        return fn()
    finally:
        t3.target300_series = orig


def test_chief_priority_and_signal_shape():
    bars = flat_bars()
    # stochastic + keltnerbo sinyal: stochastic menang (urutan chief)
    row = _fake_row(stochastic=1, keltnerbo=1, ifvg=-1)
    sig = _with_fake_series(row, lambda: evaluate_target300_signal(
        bars, 3599.9, 3600.1, 0.2))
    assert sig is not None and sig.scout == "stochastic"
    assert sig.side == "buy" and sig.entry_price == 3600.1
    assert sig.reason == "need-money-for-xau-stochastic"
    assert sig.lock_style == "P3_1.5_0.5" and sig.time_stop_bars == 6
    assert sig.step_lock and sig.tp_offset_usd == 0.50
    assert abs(sig.risk - 1.75 * 2.0) < 1e-9
    assert abs(sig.sl - (3600.1 - 3.5)) < 1e-9
    assert abs(sig.tp - (3600.1 + 3.0 * 3.5 - 0.50)) < 1e-9
    assert sig.regime == "TREND" and sig.atr == 2.0
    # premiumdiscount prioritas pertama, SELL pakai bid
    row = _fake_row(premiumdiscount=-1, stochastic=1)
    sig = _with_fake_series(row, lambda: evaluate_target300_signal(
        bars, 3599.9, 3600.1, 0.2))
    assert sig.scout == "premiumdiscount" and sig.side == "sell"
    assert sig.entry_price == 3599.9 and sig.lock_style == "R_super"
    assert sig.time_stop_bars == 24
    assert abs(sig.tp - (3599.9 - (1.5 * 5.0 - 0.50))) < 1e-9
    print("PASS prioritas chief + signal shape")


def test_target_stop_mask_spread_history():
    bars = flat_bars()
    row = _fake_row(retest=1)
    # targetStop: realized >= 1000 blok, 999.9 lolos
    sig = _with_fake_series(row, lambda: evaluate_target300_signal(
        bars, 3599.9, 3600.1, 0.2, daily_realized_usc=1000.0))
    assert sig is None
    sig = _with_fake_series(row, lambda: evaluate_target300_signal(
        bars, 3599.9, 3600.1, 0.2, daily_realized_usc=1500.0))
    assert sig is None
    sig = _with_fake_series(row, lambda: evaluate_target300_signal(
        bars, 3599.9, 3600.1, 0.2, daily_realized_usc=999.9))
    assert sig is not None and sig.scout == "retest"
    # mask13: COMPRESSION blok semua, regime lain lolos
    row_c = _fake_row(regime="COMPRESSION", retest=1, ifvg=1)
    sig = _with_fake_series(row_c, lambda: evaluate_target300_signal(
        bars, 3599.9, 3600.1, 0.2))
    assert sig is None
    for regime in ("BRUTAL", "TREND", "SIDEWAYS"):
        r = _fake_row(regime=regime, keltnerbo=-1)
        sig = _with_fake_series(r, lambda: evaluate_target300_signal(
            bars, 3599.9, 3600.1, 0.2))
        assert sig is not None and sig.regime == regime
    # spread cap $0.60 + history minimum
    sig = _with_fake_series(row, lambda: evaluate_target300_signal(
        bars, 3599.7, 3600.31, 0.61))
    assert sig is None
    sig = _with_fake_series(row, lambda: evaluate_target300_signal(
        bars[:100], 3599.9, 3600.1, 0.2))
    assert sig is None
    print("PASS targetStop>=1000/mask COMPRESSION/spread/history")


def test_noise_filters():
    # bars sintetis: candle hijau body 0.9 range 2.0, ATR 2.0
    bars = [Candle(T0 + timedelta(minutes=5 * i), 100.0, 101.0,
                   99.0, 100.9, 100.0) for i in range(40)]
    atr = [2.0] * 40
    ratio = [1.0] * 40
    elig = lambda i: True
    sides = [0] * 40
    sides[5] = 1
    # atrband lolos di ratio 1.0, blok di 0.5 dan 2.0
    assert t3._apply_noise(sides, bars, atr, ratio, "atrband",
                           elig)[5] == 1
    assert t3._apply_noise(sides, bars, atr, [0.5] * 40,
                           "atrband", elig)[5] == 0
    assert t3._apply_noise(sides, bars, atr, [2.0] * 40,
                           "atrband", elig)[5] == 0
    assert t3._apply_noise(sides, bars, atr, [0.7] * 40,
                           "atrband", elig)[5] == 1
    assert t3._apply_noise(sides, bars, atr, [1.8] * 40,
                           "atrband", elig)[5] == 1
    # candle: body 0.9 >= 0.4*2.0 searah BUY lolos, SELL blok
    assert t3._apply_noise(sides, bars, atr, ratio, "candle",
                           elig)[5] == 1
    sides_sell = [0] * 40
    sides_sell[5] = -1
    assert t3._apply_noise(sides_sell, bars, atr, ratio, "candle",
                           elig)[5] == 0
    # disp0.3: (100.9-100)/2=0.45 >= 0.3 BUY lolos, SELL blok
    assert t3._apply_noise(sides, bars, atr, ratio, "disp0.3",
                           elig)[5] == 1
    assert t3._apply_noise(sides_sell, bars, atr, ratio, "disp0.3",
                           elig)[5] == 0
    # cool12: lolos di 5, blok 10 & 16 (11<12), lolos 17 (12>=12);
    # sinyal terblok tidak update last (17-10=7 tetap lolos krn
    # last=5), persis apply_noise audit
    s = [0] * 40
    for i in (5, 10, 16, 17, 28, 29):
        s[i] = 1
    out = t3._apply_noise(s, bars, atr, ratio, "cool12", elig)
    assert [i for i, v in enumerate(out) if v] == [5, 17, 29], out
    # non-eligible tidak masuk chain dan hasilnya 0
    out = t3._apply_noise(s, bars, atr, ratio, "cool12",
                          lambda i: i >= 10)
    assert [i for i, v in enumerate(out) if v] == [10, 28], out
    print("PASS noise atrband/candle/disp0.3/cool12")


def test_ifvg_full_confirm():
    # Bearish FVG zona [106,112] di bar 262 (L[260]=112 > H[262]=106),
    # inversi full close>112, sweep (low 12 bar < low 20 sblmnya),
    # retest sentuh zona lalu confirm close>hi candle hijau.
    pad = [Candle(T0 + timedelta(minutes=5 * i), 100.0, 101.0,
                  99.0, 100.0, 100.0) for i in range(260)]
    seq = [
        (113, 114, 112, 113),      # 260 L=112
        (113, 113.5, 106, 107),    # 261
        (107, 106, 105, 105.5),    # 262 H=106 -> zona [106,112] BUY
        (105.5, 107, 98, 106),     # 263 sweep low 98
        (106, 109, 105, 108.5),    # 264
        (108.5, 113.5, 108, 113),  # 265 inversi full C>112, body+
        (113, 114, 110.8, 111.5),  # 266 sentuh zona, C<hi belum ok
        (111.5, 116, 111, 115.5),  # 267 confirm C>112 hijau
        (115.5, 118, 115, 117.5),  # 268
    ]
    bars = pad + [Candle(T0 + timedelta(minutes=5 * (260 + k)),
                         o, h, l, c, 100.0)
                  for k, (o, h, l, c) in enumerate(seq)]
    atr = [2.0] * len(bars)
    cand = t3.ifvg_full_candidates(bars, atr)
    assert 267 in cand and cand[267]["side"] == 1, cand
    assert cand[267]["fvg_i"] == 262 and cand[267]["inv_i"] == 265
    assert cand[267]["zone_lo"] == 106 and cand[267]["zone_hi"] == 112
    # tanpa sweep (low tidak jebol) -> tidak ada kandidat
    seq2 = list(seq)
    seq2[3] = (105.5, 107, 99.5, 106)
    bars2 = pad + [Candle(T0 + timedelta(minutes=5 * (260 + k)),
                          o, h, l, c, 100.0)
                   for k, (o, h, l, c) in enumerate(seq2)]
    assert t3.ifvg_full_candidates(bars2, atr) == {}
    print("PASS iFVG-full confirm + sweep wajib")


def test_flat_no_signal_and_diag():
    bars = flat_bars()
    diag = target300_diagnostics(bars, daily_realized_usc=1200.0)
    assert diag["history"] == 400 and diag["target_stop"] is True
    assert diag["regime"] == "SIDEWAYS"  # width/atr konstan, adx 0
    assert diag["allowed"] == t3.TARGET300_SCOUT_NAMES
    assert evaluate_target300_signal(bars, 3599.9, 3600.1, 0.2) is None
    assert evaluate_target300_signal(bars[:100], 3599.9, 3600.1,
                                     0.2) is None
    print("PASS flat/history/diag target_stop")


if __name__ == "__main__":
    for t in (test_config, test_lock_tiers,
              test_chief_priority_and_signal_shape,
              test_target_stop_mask_spread_history,
              test_noise_filters, test_ifvg_full_confirm,
              test_flat_no_signal_and_diag):
        t()
    print("\nAll target300 tests passed.")
