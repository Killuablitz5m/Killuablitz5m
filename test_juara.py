"""Offline tests juara6000. Run: python test_juara.py"""
import os
import sys
from datetime import datetime, timedelta, timezone

sys.path.insert(0, ".")
import telegram_notify
from bot import BotConfig
from strategy import Candle
from juara_strategy import (JUARA_SCOUTS, LOCK_LEVELS,
                            evaluate_juara_signal, juara_diagnostics,
                            lock_offset)

T0 = datetime(2026, 12, 23, tzinfo=timezone.utc)


def flat_bars(n=400, price=3600.0):
    return [Candle(T0 + timedelta(minutes=5 * i), price, price + 1,
                   price - 1, price, 100.0) for i in range(n)]


def test_config():
    assert BotConfig().strategy_name == "need_money_for_xau"
    assert [s[0] for s in JUARA_SCOUTS] == [
        "awesomeosc", "keltnerbo", "rangebreakout", "vpvaluearea"]
    assert LOCK_LEVELS["ibnu_super"][0] == (2.0, 1.0)
    assert LOCK_LEVELS["ibnu_kecil"][-1] == (15.0, 14.0)
    print("PASS juara config + default need_money_for_xau")


def test_lock():
    # super: excursion $6.5 -> lock $5; tp_dist filter drops >=tp tiers
    assert lock_offset("ibnu_super", 1, 100.0, 20.0, 106.5, None) == 5.0
    assert lock_offset("ibnu_super", -1, 100.0, 20.0, 93.5, None) == 5.0
    assert lock_offset("ibnu_kecil", 1, 100.0, 6.0, 120.0, None) == 4.0
    assert lock_offset("ibnu_super", 1, 100.0, 20.0, 101.0, 5.0) == 5.0
    print("PASS lock super/kecil simetris + TP filter")


def test_flat_no_signal_and_diag():
    bars = flat_bars()
    diag = juara_diagnostics(bars)
    assert diag["history"] == 400
    assert evaluate_juara_signal(bars, 3599.9, 3600.1, 0.2) is None
    assert evaluate_juara_signal(bars[:100], 3599.9, 3600.1, 0.2) is None
    assert evaluate_juara_signal(bars, 3599.0, 3600.0, 1.0) is None
    print("PASS flat/history/spread gates")


def test_telegram_start():
    msg = telegram_notify.format_start(
        "XAUUSD", 5, 0.1, False, "x", 5.0, 5.5, 0,
        balance_usc=863.50, strategy_name="juara6000")
    assert "JUARA6000" in msg and "AwesomeOsc" in msg
    print("PASS telegram start juara")


if __name__ == "__main__":
    for t in (test_config, test_lock, test_flat_no_signal_and_diag,
              test_telegram_start):
        t()
    print("\nAll juara tests passed.")
