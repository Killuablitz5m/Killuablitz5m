"""Offline tests for the body-alignment 4-candle strategy.

Run:  python test_strategy.py

BUY:  candle1 red, candle2 red (long lower wick), candle3 green,
      body bottoms of 2-3 aligned, red lower wick > green lower wick.
SELL: candle1 green, candle2 green (long upper wick), candle3 red,
      body tops aligned, green upper wick > red upper wick.
Wick comparison reversed -> NO ENTRY.
"""
import math
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, ".")
from strategy import (Candle, StrategyConfig, atr_wilder, avg_volume,
                      bars_since_open, evaluate_signal, fixed_lot,
                      session_vwap)

BASE = datetime(2026, 12, 14, tzinfo=timezone.utc)
DAY = BASE


def bar(i, o, h, l, c, v=100.0):
    return Candle(time=BASE + timedelta(minutes=5 * i), open=o, high=h,
                  low=l, close=c, volume=v)


def history(n=25, mid=3711.0):
    return [bar(i, mid, mid + 1.0, mid - 1.0, mid + 0.2) for i in range(n)]


def cfg(**kw):
    base = dict(tp_flat=2.9, sl_flat=5.0, start_hour=0, end_hour=24,
                max_trades_day=0, min_wick_usd=0.0, align_tol_usd=0.30,
                require_first_color=True)
    base.update(kw)
    return StrategyConfig(**base)


def buy_setup():
    bars = history()
    bars.append(bar(25, 3710.4, 3710.6, 3709.2, 3709.4))   # c1 red, body 1.0
    bars.append(bar(26, 3709.4, 3709.6, 3707.4, 3708.6))   # c2 red, body 0.8, lw 1.2
    bars.append(bar(27, 3708.6, 3709.7, 3708.3, 3709.5))   # c3 green, body 0.9, lw 0.3
    return bars


def sell_setup():
    bars = history()
    bars.append(bar(25, 3707.8, 3709.0, 3707.6, 3708.8))   # c1 green, body 1.0
    bars.append(bar(26, 3708.8, 3710.8, 3708.6, 3709.6))   # c2 green, body 0.8, uw 1.2
    bars.append(bar(27, 3709.6, 3709.9, 3708.5, 3708.7))   # c3 red, body 0.9, uw 0.3
    return bars


def ev(bars, bid, ask, config=None, hour=10, trades=0, spread=0.35):
    return evaluate_signal(bars, DAY, bid, ask, spread, hour, trades,
                           config or cfg())


def test_buy_alignment_passes():
    sig = ev(buy_setup(), bid=3709.30, ask=3709.65)
    assert sig is not None and sig.side == "buy"
    assert sig.entry_price == 3709.65
    assert math.isclose(sig.tp, 3709.65 + 2.9)
    assert math.isclose(sig.sl, 3709.65 - 5.0)
    print("PASS buy alignment (flat TP/SL)")


def test_sell_alignment_passes():
    sig = ev(sell_setup(), bid=3708.70, ask=3709.05)
    assert sig is not None and sig.side == "sell"
    assert sig.entry_price == 3708.70
    assert math.isclose(sig.tp, 3708.70 - 2.9)
    assert math.isclose(sig.sl, 3708.70 + 5.0)
    print("PASS sell alignment (flat TP/SL)")


def test_buy_wick_reversed_no_entry():
    bars = history()
    bars.append(bar(25, 3710.0, 3710.2, 3709.7, 3709.2))
    bars.append(bar(26, 3709.2, 3709.4, 3708.3, 3708.6))   # red lw 0.3
    bars.append(bar(27, 3708.6, 3709.5, 3707.4, 3709.3))   # green lw 1.2
    assert ev(bars, 3709.30, 3709.65) is None
    print("PASS buy wick reversed -> no entry")


def test_sell_wick_reversed_no_entry():
    bars = history()
    bars.append(bar(25, 3708.0, 3709.1, 3707.8, 3708.8))
    bars.append(bar(26, 3708.8, 3709.7, 3708.6, 3709.4))   # green uw 0.3
    bars.append(bar(27, 3709.4, 3710.6, 3708.5, 3708.7))   # red uw 1.2
    assert ev(bars, 3708.70, 3709.05) is None
    print("PASS sell wick reversed -> no entry")


def test_not_aligned_no_entry():
    bars = buy_setup()
    bars[-1] = bar(27, 3709.4, 3710.3, 3709.1, 3710.1)  # bottom off by 0.8
    assert ev(bars, 3710.10, 3710.45) is None
    print("PASS body bottoms not aligned -> no entry")


def test_align_within_tolerance_passes():
    bars = buy_setup()
    bars[-1] = bar(27, 3708.85, 3709.95, 3708.55, 3709.75)  # off by 0.25, body 0.9
    sig = ev(bars, 3709.50, 3709.85)
    assert sig is not None and sig.side == "buy"
    print("PASS alignment within $0.30 tolerance")


def test_no_min_wick():
    # Min-wick $1 was a hammer-era rule, removed 2026-12-14: a $0.5 long
    # wick that is still longer than the opposite wick must enter.
    bars = history()
    bars.append(bar(25, 3710.4, 3710.6, 3709.2, 3709.4))
    bars.append(bar(26, 3709.4, 3709.6, 3708.1, 3708.6))   # red lw 0.5
    bars.append(bar(27, 3708.6, 3709.7, 3708.3, 3709.5))   # green lw 0.3
    sig = ev(bars, 3709.50, 3709.85)
    assert sig is not None and sig.side == "buy"
    print("PASS no minimum wick (hammer-era rule removed)")


def test_first_candle_color_required():
    bars = buy_setup()
    bars[-3] = bar(25, 3708.4, 3710.2, 3708.2, 3709.2)  # c1 green
    assert ev(bars, 3709.30, 3709.65) is None
    sig = ev(bars, 3709.30, 3709.65, config=cfg(require_first_color=False))
    assert sig is not None and sig.side == "buy"
    print("PASS candle-1 color required (configurable)")


def test_spread_filter_rejects():
    assert ev(buy_setup(), 3709.30, 3710.10, spread=0.80) is None
    print("PASS spread cap")


def test_max_trades_optional():
    assert ev(buy_setup(), 3709.30, 3709.65, trades=99) is not None
    assert ev(buy_setup(), 3709.30, 3709.65,
              config=cfg(max_trades_day=4), trades=4) is None
    print("PASS max-trades cap optional (0 = unlimited)")


def test_time_stop():
    open_bar = BASE
    assert bars_since_open(open_bar, BASE + timedelta(minutes=35), 5) == 7
    assert bars_since_open(open_bar, BASE + timedelta(minutes=40), 5) == 8
    print("PASS time stop bar counting")


def test_fixed_lot():
    assert fixed_lot(0.2, 0.01, 100.0, 0.01) == 0.2
    assert fixed_lot(0.001, 0.01, 100.0, 0.01) == 0.0
    print("PASS fixed lot")


def test_helpers():
    bars = history(30)
    assert atr_wilder(bars, 14) is not None
    assert session_vwap(bars, DAY) > 0
    assert avg_volume(bars, 20) == 100.0
    print("PASS atr/vwap/avg-volume helpers")


def test_thin_doji_filter():
    # Both candle 2 & 3 thin doji, bottoms aligned -> no BUY.
    bars = history()
    bars.append(bar(25, 3710.0, 3710.2, 3709.7, 3709.2))
    bars.append(bar(26, 3708.68, 3709.3, 3707.4, 3708.60))  # body 0.08/1.9
    bars.append(bar(27, 3708.60, 3709.4, 3708.3, 3708.68))  # body 0.08/1.1
    assert ev(bars, 3708.68, 3709.03) is None
    # Only candle 2 doji -> still no BUY.
    bars = buy_setup()
    bars[-2] = bar(26, 3708.68, 3709.4, 3707.4, 3708.60)
    assert ev(bars, 3709.30, 3709.65) is None
    # Only candle 3 doji -> still no BUY.
    bars = buy_setup()
    bars[-1] = bar(27, 3708.60, 3709.4, 3708.3, 3708.68)
    assert ev(bars, 3708.68, 3709.03) is None
    # Sell side: candle 2 thin doji -> no SELL.
    bars = sell_setup()
    bars[-2] = bar(26, 3709.32, 3710.6, 3708.6, 3709.40)
    assert ev(bars, 3708.70, 3709.05) is None
    # Body above 10% of range and >= $0.8 -> passes.
    bars = buy_setup()
    bars[-2] = bar(26, 3709.45, 3709.45, 3707.45, 3708.60)  # body 0.85/2.0
    sig = ev(bars, 3709.30, 3709.65)
    assert sig is not None and sig.side == "buy"
    print("PASS thin-doji filter (either candle 2 or 3 blocks)")


def test_min_body_filter():
    # Candle 1 body $0.5 < $0.8 -> no BUY even though setup is valid.
    bars = buy_setup()
    bars[-3] = bar(25, 3709.9, 3710.1, 3709.2, 3709.4)
    assert ev(bars, 3709.50, 3709.85) is None
    # Candle 2 body $0.79 < $0.8 -> no BUY.
    bars = buy_setup()
    bars[-2] = bar(26, 3709.39, 3709.6, 3707.4, 3708.60)
    assert ev(bars, 3709.50, 3709.85) is None
    # Candle 3 body $0.5 < $0.8 -> no BUY.
    bars = buy_setup()
    bars[-1] = bar(27, 3708.6, 3709.3, 3708.3, 3709.1)
    assert ev(bars, 3709.10, 3709.45) is None
    # Sell side: candle 1 body $0.5 -> no SELL.
    bars = sell_setup()
    bars[-3] = bar(25, 3708.3, 3709.0, 3708.1, 3708.8)
    assert ev(bars, 3708.70, 3709.05) is None
    print("PASS min body $0.8 on candles 1, 2, 3")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} strategy tests passed.")
