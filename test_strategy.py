"""Offline tests for strategy.py with synthetic candles.

Run:  python -m pytest test_strategy.py -v
  or: python test_strategy.py
"""
import math
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, ".")
from strategy import (Candle, StrategyConfig, atr_wilder, avg_volume,
                      bars_since_open, evaluate_signal, fixed_lot,
                      session_vwap)

UTC = timezone.utc
BASE = datetime(2026, 12, 11, 0, 0, tzinfo=UTC)
CFG = StrategyConfig()
DAY = BASE  # day start = first bar


def bar(i, o, h, l, c, v):
    return Candle(time=BASE + timedelta(minutes=5 * i), open=o, high=h,
                  low=l, close=c, volume=v)


def flat_history(n=25, mid=2611.0, vol=100.0, rng=2.0):
    """n quiet bars around ``mid`` with range ``rng`` (ATR ~ rng)."""
    return [bar(i, mid, mid + rng / 2, mid - rng / 2, mid, vol)
            for i in range(n)]


def buy_setup():
    bars = flat_history(25, mid=2611.0)
    # Sweep bar: low 2604.70 dips 0.30 under 2605, long lower wick,
    # close back above the level, below session VWAP (~2610.6).
    bars.append(bar(25, 2605.10, 2605.40, 2604.70, 2605.30, 200.0))
    return bars


def sell_setup():
    bars = flat_history(25, mid=2600.0)
    # Red hammer, head at bottom, sweeping above 2615: high 2615.50
    # pokes 0.50 over the level, long upper wick, lower wick (0.30)
    # smaller than the body (0.80), close below the level, above VWAP.
    bars.append(bar(25, 2614.00, 2615.50, 2612.90, 2613.20, 200.0))
    return bars


def evaluate(bars, bid, ask, hour=10, trades=0, spread_usd=0.30):
    return evaluate_signal(bars, DAY, bid, ask, spread_usd, hour, trades, CFG)


def test_buy_sweep_passes():
    sig = evaluate(buy_setup(), bid=2605.30, ask=2605.35)
    assert sig is not None, "expected BUY signal"
    assert sig.side == "buy"
    assert sig.level == 2605.0
    assert math.isclose(sig.sweep_depth, 0.30, abs_tol=1e-9)
    assert math.isclose(sig.sl, 2604.50, abs_tol=1e-9)
    assert sig.entry_price == 2605.35
    assert math.isclose(sig.risk, 0.85, abs_tol=1e-9)
    assert sig.tp > 2610.0  # session VWAP
    print("PASS buy sweep")


def test_sell_sweep_passes():
    sig = evaluate(sell_setup(), bid=2613.20, ask=2613.25)
    assert sig is not None, "expected SELL signal"
    assert sig.side == "sell"
    assert sig.level == 2615.0
    assert math.isclose(sig.sweep_depth, 0.50, abs_tol=1e-9)
    assert math.isclose(sig.sl, 2615.70, abs_tol=1e-9)
    assert sig.entry_price == 2613.20
    print("PASS sell sweep")


def test_min_rr_rejects():
    # Deep sweep: risk $3.55, TP distance $4.03 < 1.2 * risk ($4.26).
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2606.00, 2606.30, 2603.20, 2606.50, 200.0))
    sig = evaluate(bars, bid=2606.50, ask=2606.55)
    assert sig is None, "MinRR filter should reject this trade"
    print("PASS MinRR reject")


def test_sweep_too_deep_rejects():
    # Sweep depth 2.60 > SweepMax 2.50 -> genuine breakout, not a sweep.
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2606.00, 2606.30, 2602.40, 2606.50, 200.0))
    sig = evaluate(bars, bid=2606.50, ask=2606.55)
    assert sig is None, "sweep deeper than SweepMax should be rejected"
    print("PASS sweep-too-deep reject")


def test_sweep_too_shallow_rejects():
    # Sweep depth 0.20 < SweepMin 0.30 -> not a real sweep.
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2605.10, 2605.40, 2604.80, 2605.30, 200.0))
    sig = evaluate(bars, bid=2605.30, ask=2605.35)
    assert sig is None
    print("PASS sweep-too-shallow reject")


def test_no_close_back_rejects():
    # Dips under 2605 but closes below the level -> no reversal.
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2604.90, 2605.10, 2604.70, 2604.90, 200.0))
    sig = evaluate(bars, bid=2604.90, ask=2604.95)
    assert sig is None
    print("PASS no-close-back reject")


def test_volume_filter_rejects():
    bars = buy_setup()
    bars[-1].volume = 100.0  # below 1.6x the 100 average
    sig = evaluate(bars, bid=2605.30, ask=2605.35)
    assert sig is None, "volume spike filter should reject"
    print("PASS volume filter reject")


def test_atr_filter_rejects():
    bars = flat_history(25, mid=2611.0, rng=0.30)  # ATR ~0.30 < 0.80
    bars.append(bar(25, 2605.10, 2605.40, 2604.70, 2605.30, 200.0))
    sig = evaluate(bars, bid=2605.30, ask=2605.35)
    assert sig is None, "ATR below AtrMin should reject"
    print("PASS ATR filter reject")


def test_hour_filter_rejects():
    sig = evaluate(buy_setup(), bid=2605.30, ask=2605.35, hour=8)
    assert sig is None, "outside 09:00-20:00 should reject"
    sig = evaluate(buy_setup(), bid=2605.30, ask=2605.35, hour=20)
    assert sig is None
    sig = evaluate(buy_setup(), bid=2605.30, ask=2605.35, hour=19)
    assert sig is not None
    print("PASS hour filter reject")


def test_spread_filter_rejects():
    sig = evaluate(buy_setup(), bid=2605.30, ask=2605.35, spread_usd=0.61)
    assert sig is None, "spread above $0.60 should reject"
    sig = evaluate(buy_setup(), bid=2605.30, ask=2605.35, spread_usd=0.50)
    assert sig is not None, "spread $0.50 (typical Exness cent gold) should pass"
    print("PASS spread filter reject")


def test_max_trades_rejects():
    sig = evaluate(buy_setup(), bid=2605.30, ask=2605.35, trades=4)
    assert sig is None, "max trades/day reached should reject"
    print("PASS max-trades reject")


def test_time_stop():
    open_bar = BASE + timedelta(minutes=5 * 10)
    assert bars_since_open(open_bar, open_bar, 5) == 0
    assert bars_since_open(open_bar, open_bar + timedelta(minutes=35), 5) == 7
    assert bars_since_open(open_bar, open_bar + timedelta(minutes=40), 5) == 8
    assert bars_since_open(open_bar, open_bar + timedelta(minutes=45), 5) == 9
    print("PASS time stop (8 bars)")


def test_fixed_lot():
    assert fixed_lot(0.5, 0.01, 200.0, 0.01) == 0.5
    assert fixed_lot(0.5, 1.0, 200.0, 0.01) == 0.0  # below broker minimum
    assert fixed_lot(0.5, 0.01, 0.4, 0.01) == 0.4  # capped at max
    assert math.isclose(fixed_lot(0.53, 0.01, 200.0, 0.01), 0.53)
    print("PASS fixed lot")


def test_session_vwap():
    bars = [bar(0, 100, 100, 100, 100, 10), bar(1, 110, 110, 110, 110, 30)]
    assert math.isclose(session_vwap(bars, BASE), 107.5)
    assert session_vwap(bars, BASE + timedelta(days=1)) == 0.0
    print("PASS session VWAP")


def test_atr_wilder():
    bars = [bar(i, 100, 101, 99, 100, 10) for i in range(20)]
    assert math.isclose(atr_wilder(bars, 14), 2.0)
    assert atr_wilder(bars[:10], 14) is None  # not enough bars
    print("PASS ATR Wilder")


def test_avg_volume_window():
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2605.10, 2605.40, 2604.70, 2605.30, 200.0))
    assert math.isclose(avg_volume(bars, 20), 100.0)  # excludes signal bar
    print("PASS avg volume window")


def test_flat_tp_sl():
    cfg = StrategyConfig(tp_flat=2.9, sl_flat=5.0)
    sig = evaluate_signal(buy_setup(), DAY, 2605.30, 2605.35, 0.30, 10, 0, cfg)
    assert sig is not None and sig.side == "buy"
    assert math.isclose(sig.tp, 2605.35 + 2.9, abs_tol=1e-9)
    assert math.isclose(sig.sl, 2605.35 - 5.0, abs_tol=1e-9)
    assert math.isclose(sig.risk, 5.0, abs_tol=1e-9)
    sig = evaluate_signal(sell_setup(), DAY, 2613.50, 2613.55, 0.30, 10, 0, cfg)
    assert sig is not None and sig.side == "sell"
    assert math.isclose(sig.tp, 2613.50 - 2.9, abs_tol=1e-9)
    assert math.isclose(sig.sl, 2613.50 + 5.0, abs_tol=1e-9)
    print("PASS flat TP 2.9 / SL 5.0 both sides")


def test_vwap_side_optional():
    # Sweep-buy closing ABOVE session VWAP: blocked when the VWAP-side
    # filter is on, allowed when it is off.
    bars = flat_history(25, mid=2600.0)
    bars.append(bar(25, 2605.10, 2605.40, 2604.70, 2605.30, 200.0))
    strict = StrategyConfig(tp_flat=2.9, sl_flat=5.0)
    loose = StrategyConfig(tp_flat=2.9, sl_flat=5.0, require_vwap_side=False)
    assert evaluate_signal(bars, DAY, 2605.30, 2605.35, 0.30, 10, 0,
                           strict) is None
    sig = evaluate_signal(bars, DAY, 2605.30, 2605.35, 0.30, 10, 0, loose)
    assert sig is not None and sig.side == "buy"
    print("PASS VWAP-side filter optional")


def test_hammer_without_sweep():
    # Green hammer whose low is 2.80 under the round level (outside the
    # sweep depth window): rejected with sweep required, BUY without it.
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2608.60, 2608.90, 2607.20, 2608.80, 200.0))
    strict = StrategyConfig(tp_flat=2.9, sl_flat=5.0)
    loose = StrategyConfig(tp_flat=2.9, sl_flat=5.0, require_sweep=False)
    assert evaluate_signal(bars, DAY, 2608.80, 2608.85, 0.30, 10, 0,
                           strict) is None
    sig = evaluate_signal(bars, DAY, 2608.80, 2608.85, 0.30, 10, 0, loose)
    assert sig is not None and sig.side == "buy"
    # Red hammer, head at bottom, high far over the round level so the
    # sweep depth window rejects it when sweep is required.
    bars = flat_history(25, mid=2600.0)
    bars.append(bar(25, 2613.40, 2618.40, 2612.30, 2612.60, 200.0))
    assert evaluate_signal(bars, DAY, 2612.60, 2612.65, 0.30, 10, 0,
                           strict) is None
    sig = evaluate_signal(bars, DAY, 2612.60, 2612.65, 0.30, 10, 0, loose)
    assert sig is not None and sig.side == "sell"
    print("PASS hammer entry without sweep (green BUY / red SELL)")


def test_doji_and_wrong_head_rejected():
    cfg = StrategyConfig(tp_flat=2.9, sl_flat=5.0, require_sweep=False,
                         require_vwap_side=False, use_atr_filter=False,
                         vol_mult=0.0, wick_ratio=0.4)
    # D: red doji, tiny body, wicks longer than the body -> no entry.
    bars = flat_history(25, mid=2600.0)
    bars.append(bar(25, 2613.40, 2615.40, 2611.40, 2613.20, 200.0))
    assert evaluate_signal(bars, DAY, 2613.20, 2613.25, 0.30, 10, 0,
                           cfg) is None
    # B: red hammer, head on TOP -> never SELL (and red, so no BUY).
    bars = flat_history(25, mid=2600.0)
    bars.append(bar(25, 2613.40, 2613.70, 2609.40, 2612.60, 200.0))
    assert evaluate_signal(bars, DAY, 2612.60, 2612.65, 0.30, 10, 0,
                           cfg) is None
    # Green hammer, head at BOTTOM -> never BUY (and green, so no SELL).
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2608.60, 2612.60, 2608.30, 2609.40, 200.0))
    assert evaluate_signal(bars, DAY, 2609.40, 2609.45, 0.30, 10, 0,
                           cfg) is None
    # Green, head on top but head wick longer than body -> no BUY.
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2608.60, 2610.60, 2606.60, 2608.80, 200.0))
    assert evaluate_signal(bars, DAY, 2608.80, 2608.85, 0.30, 10, 0,
                           cfg) is None
    print("PASS doji / wrong-head shapes rejected (B, D, green-bottom)")


def test_atr_filter_optional():
    # Huge-range history -> ATR far above atr_max. Blocked with the ATR
    # filter on, allowed with it off.
    bars = flat_history(25, mid=2611.0, rng=12.0)
    bars.append(bar(25, 2608.60, 2608.90, 2607.20, 2608.80, 200.0))
    strict = StrategyConfig(tp_flat=2.9, sl_flat=5.0, require_sweep=False,
                            require_vwap_side=False)
    loose = StrategyConfig(tp_flat=2.9, sl_flat=5.0, require_sweep=False,
                           require_vwap_side=False, use_atr_filter=False)
    assert evaluate_signal(bars, DAY, 2608.80, 2608.85, 0.30, 10, 0,
                           strict) is None
    sig = evaluate_signal(bars, DAY, 2608.80, 2608.85, 0.30, 10, 0, loose)
    assert sig is not None and sig.side == "buy"
    print("PASS ATR filter optional")


def test_max_trades_optional():
    cfg = StrategyConfig(tp_flat=2.9, sl_flat=5.0, require_sweep=False,
                         require_vwap_side=False, use_atr_filter=False,
                         vol_mult=0.0, wick_ratio=0.4, max_trades_day=0)
    sig = evaluate_signal(buy_setup(), DAY, 2605.30, 2605.35, 0.30, 10,
                          99, cfg)
    assert sig is not None and sig.side == "buy"
    cfg.max_trades_day = 4
    assert evaluate_signal(buy_setup(), DAY, 2605.30, 2605.35, 0.30, 10,
                           4, cfg) is None
    print("PASS max-trades cap optional (0 = unlimited)")


def test_min_wick_usd():
    cfg = StrategyConfig(tp_flat=2.9, sl_flat=5.0, require_sweep=False,
                         require_vwap_side=False, use_atr_filter=False,
                         vol_mult=0.0, wick_ratio=0.4, min_wick_usd=1.0)
    # Tiny green hammer, range $0.26, lower wick $0.12 -> rejected.
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2608.12, 2608.26, 2608.00, 2608.22, 200.0))
    assert evaluate_signal(bars, DAY, 2608.22, 2608.57, 0.35, 10, 0,
                           cfg) is None
    # Normal green hammer, lower wick $1.20 -> BUY.
    bars = flat_history(25, mid=2611.0)
    bars.append(bar(25, 2609.20, 2609.85, 2608.00, 2609.70, 200.0))
    sig = evaluate_signal(bars, DAY, 2609.70, 2610.05, 0.35, 10, 0, cfg)
    assert sig is not None and sig.side == "buy"
    # Tiny red hammer head-at-bottom, upper wick $0.12 -> rejected.
    bars = flat_history(25, mid=2600.0)
    bars.append(bar(25, 2613.14, 2613.26, 2613.00, 2613.04, 200.0))
    assert evaluate_signal(bars, DAY, 2613.04, 2613.39, 0.35, 10, 0,
                           cfg) is None
    print("PASS min main wick $1 (tiny candle rejected, normal passes)")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} strategy tests passed.")
