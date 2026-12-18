"""Offline tests for Agent SNR Breakout + VWAP Reclaim (stabil).

Run:  python test_snr_vwap.py
"""
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
import bot as bot_mod
import telegram_notify
from bot import Bot, BotConfig
from strategy import (Candle, StrategyConfig, daily_vwap_series,
                      evaluate_snr_vwap_signal, snr_signal,
                      vwap_reclaim_signal)

CFG = StrategyConfig()
WIB = ZoneInfo("Asia/Jakarta")
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=WIB)
SENT = []
bot_mod.telegram_notify.notify = lambda text: SENT.append(text) or True


def flat_bars(n=261, price=100.0, vol=100.0, start=T0):
    return [Candle(start + timedelta(minutes=5 * i), price,
                   price + 1.0, price - 1.0, price, vol)
            for i in range(n)]


def snr_buy_bars():
    # Wick highs/lows strictly decreasing so flat-bar pivot ties
    # (== window max, as in backtest) don't overwrite the spike level
    bars = [Candle(T0 + timedelta(minutes=5 * i), 100,
                   101 - i * 0.01, 99 - i * 0.01, 100, 100)
            for i in range(261)]
    # Confirmed swing high 110 at bar 240 (known at bar 248)
    b = bars[240]
    bars[240] = Candle(b.time, 100, 110, 99, 100, 100)
    # Prev close still below level, last close fresh-crosses above
    bars[-2] = Candle(bars[-2].time, 100, 109.5, 97, 98, 100)
    bars[-1] = Candle(bars[-1].time, 109, 112, 108, 111, 100)
    return bars


def snr_sell_bars():
    bars = [Candle(T0 + timedelta(minutes=5 * i), 100,
                   99 + i * 0.01, 98 + i * 0.01, 100, 100)
            for i in range(261)]
    b = bars[240]
    bars[240] = Candle(b.time, 100, 101, 90, 100, 100)
    bars[-2] = Candle(bars[-2].time, 100, 101, 90.5, 91, 100)
    bars[-1] = Candle(bars[-1].time, 91, 92, 88, 89, 100)
    return bars


def vwap_buy_bars():
    # 250 bars previous WIB day flat 100 (swing high 101 blocks SNR),
    # then today: 10 bars at 90 (VWAP ~90), last bar jumps to 95
    # with small volume so VWAP stays ~90.5 -> reclaim cross up.
    bars = flat_bars(250, 100.0, start=T0 - timedelta(days=1))
    today = [Candle(T0 + timedelta(minutes=5 * i), 90, 90.5, 89.5, 90, 100)
             for i in range(10)]
    today.append(Candle(T0 + timedelta(minutes=50), 90, 95.5, 89.5, 95, 10))
    return bars + today


def vwap_sell_bars():
    bars = flat_bars(250, 100.0, start=T0 - timedelta(days=1))
    today = [Candle(T0 + timedelta(minutes=5 * i), 110, 110.5, 109.5,
                    110, 100) for i in range(10)]
    today.append(Candle(T0 + timedelta(minutes=50), 110, 110.5, 104.5,
                        105, 10))
    return bars + today


def test_snr_buy_breakout():
    bars = snr_buy_bars()
    side, level = snr_signal(bars, CFG)
    assert side == 1 and level == 110, (side, level)
    sig = evaluate_snr_vwap_signal(bars, 111.0, 111.35, 0.35, CFG)
    assert sig and sig.scout == "snr" and sig.side == "buy"
    assert sig.time_stop_bars == 48
    assert abs(sig.risk - 1.5 * sig.atr) < 1e-9
    assert abs((sig.tp - sig.entry_price) - 1.5 * sig.risk) < 1e-9
    print("PASS SNR buy breakout SL1.5ATR TP1.5R TS48")


def test_snr_sell_breakout():
    bars = snr_sell_bars()
    side, level = snr_signal(bars, CFG)
    assert side == -1 and level == 90, (side, level)
    sig = evaluate_snr_vwap_signal(bars, 88.65, 89.0, 0.35, CFG)
    assert sig and sig.scout == "snr" and sig.side == "sell"
    assert sig.sl > sig.entry_price > sig.tp
    print("PASS SNR sell breakout")


def test_snr_no_signal_unconfirmed_or_stale():
    # Pivot only 4 bars ago: not yet confirmed (needs 8) -> no signal
    bars = snr_buy_bars()
    bars[240] = Candle(bars[240].time, 100, 98.6, 96.6, 100, 100)
    b = bars[-5]
    bars[-5] = Candle(b.time, 100, 110, 99, 100, 100)
    bars[-2] = Candle(bars[-2].time, 100, 109.5, 99, 109, 100)
    bars[-1] = Candle(bars[-1].time, 109, 112, 108, 111, 100)
    side, _ = snr_signal(bars, CFG)
    assert side == 0, side
    # Stale: prev close already above confirmed level -> not fresh
    bars = snr_buy_bars()
    bars[-2] = Candle(bars[-2].time, 110, 112, 109, 111, 100)
    side, _ = snr_signal(bars, CFG)
    assert side == 0, side
    print("PASS SNR no-signal: unconfirmed pivot / stale cross")


def test_vwap_reclaim_buy():
    bars = vwap_buy_bars()
    side, vwap = vwap_reclaim_signal(bars)
    assert side == 1 and 90 < vwap < 91, (side, vwap)
    sig = evaluate_snr_vwap_signal(bars, 95.0, 95.35, 0.35, CFG)
    assert sig and sig.scout == "vwap" and sig.side == "buy"
    assert sig.time_stop_bars == 0
    assert abs(sig.risk - 2.0 * sig.atr) < 1e-9
    assert abs((sig.tp - sig.entry_price) - 3.0 * sig.risk) < 1e-9
    print("PASS VWAP reclaim buy SL2ATR TP3R no TS")


def test_vwap_reclaim_sell():
    bars = vwap_sell_bars()
    side, vwap = vwap_reclaim_signal(bars)
    assert side == -1 and 109 < vwap < 110, (side, vwap)
    sig = evaluate_snr_vwap_signal(bars, 104.65, 105.0, 0.35, CFG)
    assert sig and sig.scout == "vwap" and sig.side == "sell"
    print("PASS VWAP reclaim sell")


def test_vwap_day_reset_wib():
    bars = flat_bars(10, 100.0, start=T0 - timedelta(minutes=50))
    bars += flat_bars(5, 50.0, start=T0)
    vw = daily_vwap_series(bars)
    assert abs(vw[9] - 100.0) < 1e-9
    assert abs(vw[10] - 50.0) < 1e-9, vw[10]  # reset, not blended
    assert abs(vw[-1] - 50.0) < 1e-9
    print("PASS VWAP resets on WIB day")


def test_chief_priority_snr_over_vwap():
    # SNR buy bars: last close 111 also crosses today's VWAP up
    bars = snr_buy_bars()
    v_side, _ = vwap_reclaim_signal(bars)
    sig = evaluate_snr_vwap_signal(bars, 111.0, 111.35, 0.35, CFG)
    assert v_side == 1 and sig and sig.scout == "snr", (v_side, sig)
    print(f"PASS chief priority SNR over VWAP (vwap_side={v_side})")


def test_history_and_spread_gates():
    bars = snr_buy_bars()
    assert evaluate_snr_vwap_signal(bars[:100], 111, 111.35, 0.35,
                                    CFG) is None
    assert evaluate_snr_vwap_signal(bars, 111, 111.7, 0.70,
                                    CFG) is None
    print("PASS history + spread gates only")


def make_bot(position=None):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.cfg.strategy_name = "snr_vwap"  # prep default is now ema_smc
    b.cfg.dry_run = False
    b.position = position
    b.bars = flat_bars()
    b.last_bid, b.last_ask = 100.0, 100.35
    b.trades_today = 0
    b.trades_day = T0.date()
    b.point_digits = 2
    b._lock_thread_running = False
    b.tz = WIB
    b.cur = None
    b.last_bar_time = None
    b.last_exit_bar = None
    b._exit_bar_override = None
    b._lock = threading.Lock()
    SENT.clear()
    return b


def snr_pos(**kw):
    pos = {"position_id": "p1", "side": "buy", "open_price": 100.0,
           "volume": "0.1", "open_bar_start": T0, "tp": 110.0,
           "sl": 95.0, "scout": "snr", "reason": "breakout",
           "risk": 5.0, "locked_offset": None, "lock_mode": None,
           "sltp_order_id": "o1", "time_stop_bars": 48,
           "agent_managed": True}
    pos.update(kw)
    return pos


def test_one_position_blocks_new_signal():
    b = make_bot(snr_pos())
    opened = []
    b._open_signal = lambda sig, bar: opened.append(sig)
    b._close_position = lambda reason, kind="time": None
    b.bars = snr_buy_bars()[:-1]
    b._on_bar_close(snr_buy_bars()[-1])
    assert not opened
    print("PASS 1-position: SNR signal ignored while position open")


def test_snr_time_stop_48_vwap_none():
    for scout, ts, expect in (("snr", 48, True), ("vwap", 0, False)):
        b = make_bot(snr_pos(scout=scout, time_stop_bars=ts))
        closed = []
        b._close_position = lambda reason, kind="time": closed.append(reason)
        b.bars = flat_bars(10)
        bar_time = T0 + timedelta(minutes=5 * 47)
        b._on_bar_close(Candle(bar_time, 100, 101, 99, 100, 100))
        assert bool(closed) == expect, (scout, closed)
        if expect:
            assert "snr" in closed[0]
    print("PASS SNR closes at 48 bars, VWAP no time stop")


def test_no_step_lock_for_snr_vwap():
    for scout in ("snr", "vwap"):
        b = make_bot(snr_pos(scout=scout))
        b._maybe_step_lock(130.0, 130.35)  # +6R excursion: nothing
        assert b.position["locked_offset"] is None
    print("PASS no step-lock on SNR/VWAP positions")


SNAP = {"positions": [], "orders": [
    {"order_id": "o9", "order_type": "sltp", "position_id": "p9",
     "state": "placed", "stop_loss_price": "94.50",
     "take_profit_price": "105.00"}]}
BROKER_POS = {"position_id": "p9", "direction": "buy",
              "open_price": "100.00", "volume": "0.1",
              "instrument": "XAUUSD", "state": "open"}


def test_adopted_unknown_safety():
    b = make_bot()
    with tempfile.TemporaryDirectory() as d:
        old = bot_mod.POSITION_STATE_PATH
        bot_mod.POSITION_STATE_PATH = os.path.join(d, "missing.json")
        try:
            b.position = b._tracked_position(BROKER_POS, T0, SNAP)
        finally:
            bot_mod.POSITION_STATE_PATH = old
    pos = b.position
    assert pos["agent_managed"] is False and pos["scout"] == "unknown"
    assert pos["sl"] == 94.50 and pos["tp"] == 105.0
    assert b._position_time_stop_limit() == 0
    b._maybe_step_lock(130.0, 130.35)
    assert pos["locked_offset"] is None
    print("PASS adopted-unknown: broker TP/SL kept, no TS/lock")


def test_resume_own_snr_position_and_reject_foreign_scout():
    for scout, managed in (("snr", True), ("wyckoff", False)):
        b = make_bot()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            with open(path, "w") as f:
                json.dump({"position_id": "p9", "scout": scout,
                           "reason": "breakout", "risk": 5.0,
                           "locked_offset": None, "lock_mode": None,
                           "sltp_order_id": "o9", "time_stop_bars": 48,
                           "open_bar_start": T0.isoformat()}, f)
            old = bot_mod.POSITION_STATE_PATH
            bot_mod.POSITION_STATE_PATH = path
            try:
                b.position = b._tracked_position(BROKER_POS, T0, SNAP)
            finally:
                bot_mod.POSITION_STATE_PATH = old
        assert b.position["agent_managed"] is managed, scout
        if managed:
            assert b._position_time_stop_limit() == 48
    print("PASS resume own SNR state; foreign scout stays unknown")


def test_entry_notification_names_scout_r_ts():
    sig = evaluate_snr_vwap_signal(snr_buy_bars(), 111.0, 111.35,
                                   0.35, CFG)
    text = telegram_notify.format_entry(sig, 0.1, "XAUUSD", 5)
    assert "SNR Breakout" in text and "R = $" in text
    assert "48 bar" in text and "Step-lock" not in text
    sig2 = evaluate_snr_vwap_signal(vwap_buy_bars(), 95.0, 95.35,
                                    0.35, CFG)
    text2 = telegram_notify.format_entry(sig2, 0.1, "XAUUSD", 5)
    assert "VWAP Reclaim" in text2 and "tanpa time stop" in text2
    print("PASS entry Telegram: scout, R, TS, no step-lock line")


def _scan_signal_bar(b):
    """Feed the SNR-buy signal bar as a bar close; return opened."""
    opened = []
    b._open_signal = lambda sig, bar: opened.append(sig)
    bars = snr_buy_bars()
    b.bars = bars[:-1]
    b.last_bid, b.last_ask = 111.0, 111.35
    b._on_bar_close(bars[-1])
    return opened, bars[-1].time


def test_reentry_same_bar_blocked_next_bar_allowed():
    sig_time = snr_buy_bars()[-1].time
    b = make_bot()
    b.last_exit_bar = sig_time  # exited on the signal bar itself
    opened, _ = _scan_signal_bar(b)
    assert not opened
    b = make_bot()
    b.last_exit_bar = sig_time - timedelta(minutes=5)  # previous bar
    opened, _ = _scan_signal_bar(b)
    assert opened and opened[0].scout == "snr", opened
    print("PASS re-entry blocked on exit bar, allowed next bar")


def test_no_prior_exit_entry_allowed():
    b = make_bot()
    assert b.last_exit_bar is None
    opened, _ = _scan_signal_bar(b)
    assert opened and opened[0].scout == "snr", opened
    print("PASS no prior exit: entry allowed")


def test_exit_observed_records_persists_and_blocks_after_restart():
    sig_time = snr_buy_bars()[-1].time
    for pos in (snr_pos(),
                snr_pos(scout="unknown", agent_managed=False)):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            old = bot_mod.POSITION_STATE_PATH
            bot_mod.POSITION_STATE_PATH = path
            try:
                b = make_bot(pos)
                b.cur = {"time": sig_time}  # exit seen during this bar
                b.client = type("C", (), {
                    "get_snapshot": lambda self: {"positions": []}})()
                b._notify_close_async = lambda *a, **k: None
                b.reconcile_snapshot()
                assert b.position is None
                assert b.last_exit_bar == sig_time, b.last_exit_bar
                with open(path) as f:
                    state = json.load(f)
                assert state["last_exit_bar"] == sig_time.isoformat()
                # Simulated restart: fresh Bot loads persisted block
                real_client = bot_mod.ExnessClient
                bot_mod.ExnessClient = lambda *a, **k: object()
                try:
                    b2 = Bot(BotConfig())
                finally:
                    bot_mod.ExnessClient = real_client
                assert b2.last_exit_bar == sig_time, b2.last_exit_bar
                b2.tz = WIB
                b2.cur = None
                b2.last_bar_time = None
                b2._exit_bar_override = None
                b2.position = None
                b2.trades_today = 0
                b2.trades_day = T0.date()
                opened, _ = _scan_signal_bar(b2)
                assert not opened
            finally:
                bot_mod.POSITION_STATE_PATH = old
    print("PASS exit observed (incl. adopted-unknown) records + "
          "persists exit bar; restart still blocks same bar")


def test_time_stop_close_blocks_same_bar():
    sig_time = snr_buy_bars()[-1].time
    with tempfile.TemporaryDirectory() as d:
        old = bot_mod.POSITION_STATE_PATH
        bot_mod.POSITION_STATE_PATH = os.path.join(d, "state.json")
        try:
            pos = snr_pos(open_bar_start=sig_time
                          - timedelta(minutes=5 * 47))
            b = make_bot(pos)
            b.cfg.dry_run = True
            b._notify_close_async = lambda *a, **k: None
            b.bars = flat_bars(10)
            # Bar close where elapsed hits 48 -> time-stop close
            b._on_bar_close(Candle(sig_time, 100, 101, 99, 100, 100))
            assert b.position is None
            assert b.last_exit_bar == sig_time, b.last_exit_bar
            # A signal on that same bar is blocked...
            opened, _ = _scan_signal_bar(b)
            assert not opened
            # ...but the next bar's signal is allowed again
            b.last_exit_bar = sig_time
            opened, _ = _scan_signal_bar(b)
            assert not opened  # still same signal bar: sanity
            b2 = make_bot()
            b2.last_exit_bar = sig_time - timedelta(minutes=5)
            opened, _ = _scan_signal_bar(b2)
            assert opened
        finally:
            bot_mod.POSITION_STATE_PATH = old
    print("PASS time-stop close records exit bar and blocks same bar")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} SNR+VWAP tests passed.")
