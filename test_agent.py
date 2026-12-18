"""Offline tests for the Agent Wyckoff+SMC step-lock strategy.

Run:  python test_agent.py
"""
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone

sys.path.insert(0, ".")
import bot as bot_mod
import telegram_notify
from bot import Bot, BotConfig
from exness_client import ExnessClient
from strategy import (Candle, StrategyConfig, evaluate_agent_signal,
                      lock_exit_hit, smc_sides, step_lock_offset,
                      wyckoff_signal)

CFG = StrategyConfig()
T0 = datetime(2026, 12, 1, tzinfo=timezone.utc)
SENT = []
bot_mod.telegram_notify.notify = lambda text: SENT.append(text) or True


def flat_bars(n=261, price=100.0, vol=100.0):
    out = []
    for i in range(n):
        out.append(Candle(T0 + timedelta(minutes=5 * i), price,
                          price + 1.0, price - 1.0, price, vol))
    return out


def with_last(bars, o, h, l, c, vol=300.0):
    bars = list(bars)
    bars[-1] = Candle(bars[-1].time, o, h, l, c, vol)
    return bars


def closes_bars(closes, vol=100.0, last_vol=None):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        v = last_vol if (last_vol and i == len(closes) - 1) else vol
        out.append(Candle(T0 + timedelta(minutes=5 * i), prev,
                          max(prev, c) + 0.1, min(prev, c) - 0.1, c, v))
        prev = c
    return out


def smc_buy_bars(last_vol=None):
    closes = ([100] * 240 + [100 + i for i in range(1, 11)]
              + [110 - i * 1.5 for i in range(1, 11)]
              + [95 + i * 2 for i in range(1, 9)])
    return closes_bars(closes, last_vol=last_vol)


def smc_sell_bars():
    closes = ([100] * 240 + [100 - i for i in range(1, 11)]
              + [90 + i * 1.5 for i in range(1, 11)]
              + [105 - i * 2 for i in range(1, 9)])
    return closes_bars(closes)


# -- Wyckoff -----------------------------------------------------------------

def test_wyckoff_spring_buy():
    bars = with_last(flat_bars(), 99.5, 100.2, 98.5, 100.0)
    assert wyckoff_signal(bars, CFG, atr=1.0) == (1, "spring")
    sig = evaluate_agent_signal(bars, 100.0, 100.35, 0.35, CFG)
    assert sig and sig.scout == "wyckoff" and sig.side == "buy"
    assert sig.time_stop_bars == 0
    assert abs(sig.tp - sig.entry_price - 2 * sig.risk) < 1e-9
    assert abs(sig.entry_price - sig.sl - sig.risk) < 1e-9
    print("PASS wyckoff spring buy, SL 1R TP 2R, no time stop")


def test_wyckoff_upthrust_sell():
    bars = with_last(flat_bars(), 100.5, 101.5, 99.8, 100.0)
    assert wyckoff_signal(bars, CFG, atr=1.0) == (-1, "upthrust")
    sig = evaluate_agent_signal(bars, 100.0, 100.35, 0.35, CFG)
    assert sig and sig.scout == "wyckoff" and sig.side == "sell"
    assert sig.entry_price == 100.0  # sell at bid
    print("PASS wyckoff upthrust sell")


def test_wyckoff_sos_buy_and_sell():
    buy = with_last(flat_bars(), 100.0, 102.2, 99.9, 102.0)
    assert wyckoff_signal(buy, CFG, atr=1.0) == (1, "sos")
    sell = with_last(flat_bars(), 100.0, 100.1, 97.8, 98.0)
    assert wyckoff_signal(sell, CFG, atr=1.0) == (-1, "sos")
    print("PASS wyckoff SOS buy/sell")


def test_wyckoff_volume_gate_and_small_body_sos():
    low_vol = with_last(flat_bars(), 99.5, 100.2, 98.5, 100.0, vol=100.0)
    assert wyckoff_signal(low_vol, CFG, atr=1.0) == (0, "")
    small = with_last(flat_bars(), 101.2, 101.6, 101.1, 101.5)
    # close breaks range high but body 0.3 < 0.8*ATR -> no SOS
    assert wyckoff_signal(small, CFG, atr=1.0) == (0, "")
    print("PASS wyckoff volume gate + SOS body gate")


# -- SMC -----------------------------------------------------------------------

def test_smc_choch_buy_and_sell():
    buy = smc_buy_bars()
    assert smc_sides(buy)[-1] == 1
    sig = evaluate_agent_signal(buy, 111.0, 111.35, 0.35, CFG)
    assert sig and sig.scout == "smc" and sig.side == "buy"
    assert sig.time_stop_bars == 48
    sell = smc_sell_bars()
    assert smc_sides(sell)[-1] == -1
    sig = evaluate_agent_signal(sell, 89.0, 89.35, 0.35, CFG)
    assert sig and sig.scout == "smc" and sig.side == "sell"
    print("PASS SMC CHoCH buy/sell, 48-bar time stop")


def test_smc_no_signal_flat_and_continuation():
    assert smc_sides(flat_bars())[-1] == 0
    assert evaluate_agent_signal(flat_bars(), 100, 100.35, 0.35,
                                 CFG) is None
    # One bar AFTER the CHoCH break: no fresh cross -> no repeat signal
    bars = smc_buy_bars()
    bars.append(Candle(bars[-1].time + timedelta(minutes=5), 111,
                       112.1, 110.9, 112, 100))
    assert smc_sides(bars)[-1] == 0
    print("PASS SMC no-signal: flat + no repeat after break")


def test_chief_priority_wyckoff_over_smc():
    bars = smc_buy_bars(last_vol=1000.0)  # volume passes Wyckoff SOS too
    sig = evaluate_agent_signal(bars, 111.0, 111.35, 0.35, CFG)
    assert sig and sig.scout == "wyckoff", sig
    print("PASS chief priority Wyckoff > SMC same bar")


def test_history_and_spread_gates():
    bars = with_last(flat_bars(200), 99.5, 100.2, 98.5, 100.0)
    assert evaluate_agent_signal(bars, 100, 100.35, 0.35, CFG) is None
    bars = with_last(flat_bars(), 99.5, 100.2, 98.5, 100.0)
    assert evaluate_agent_signal(bars, 100, 100.9, 0.9, CFG) is None
    print("PASS history>=261 and spread cap gates")


# -- step-lock -----------------------------------------------------------------

def test_step_lock_offsets_both_sides():
    # buy entry 100 R 10
    assert step_lock_offset(1, 100, 10, 109.9, None) is None
    assert step_lock_offset(1, 100, 10, 110.0, None) == 0.0
    assert step_lock_offset(1, 100, 10, 114.9, 0.0) == 0.0
    assert step_lock_offset(1, 100, 10, 115.0, 0.0) == 5.0
    assert step_lock_offset(1, 100, 10, 101.0, 5.0) == 5.0  # no retreat
    # sell entry 100 R 10
    assert step_lock_offset(-1, 100, 10, 90.1, None) is None
    assert step_lock_offset(-1, 100, 10, 90.0, None) == 0.0
    assert step_lock_offset(-1, 100, 10, 85.0, 0.0) == 5.0
    assert lock_exit_hit(1, 100, 5.0, 105.0)
    assert not lock_exit_hit(1, 100, 5.0, 105.1)
    assert lock_exit_hit(-1, 100, 5.0, 95.0)
    assert not lock_exit_hit(-1, 100, None, 80.0)
    print("PASS step-lock offsets + virtual exit both sides")


def make_bot(position=None):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.cfg.strategy_name = "agent_ws"  # prep default is now ema_smc
    b.cfg.dry_run = False
    b.position = position
    b.bars = flat_bars()
    b.last_bid, b.last_ask = 100.0, 100.35
    b.trades_today = 0
    b.trades_day = T0.date()
    b.point_digits = 2
    b._lock_thread_running = False
    SENT.clear()
    return b


def agent_pos(**kw):
    pos = {"position_id": "p1", "side": "buy", "open_price": 100.0,
           "volume": "0.1", "open_bar_start": T0, "tp": 120.0,
           "sl": 90.0, "scout": "smc", "reason": "choch", "risk": 10.0,
           "locked_offset": None, "lock_mode": None,
           "sltp_order_id": "o1", "time_stop_bars": 48,
           "agent_managed": True, "step_lock": True}
    pos.update(kw)
    return pos


def test_bot_virtual_lock_exit():
    b = make_bot(agent_pos(locked_offset=5.0, lock_mode="virtual"))
    closed = []
    b._close_position = lambda reason, kind="time": closed.append(
        (reason, kind))
    b._maybe_step_lock(105.2, 105.55)
    assert not closed
    b._maybe_step_lock(104.9, 105.25)
    assert closed and closed[0][1] == "lock", closed
    print("PASS bot virtual step-lock exit on tick")


def test_bot_modify_sltp_order_confirmed():
    calls = []

    class Client:
        def get_snapshot(self):
            sl = "100.00" if not calls else "100.00"
            return {"orders": [{"order_id": "o1", "order_type": "sltp",
                                "position_id": "p1", "state": "placed",
                                "stop_loss_price": sl,
                                "take_profit_price": "120.00"}],
                    "positions": []}

        def modify_order(self, order_id, stop_loss_price=None, **kw):
            calls.append((order_id, stop_loss_price))
            return {"operation_id": "op9"}

        def wait_for_operation(self, op_id, timeout=30):
            return {"status": "confirmed"}

    b = make_bot(agent_pos())
    b.client = Client()
    with tempfile.TemporaryDirectory() as d:
        old = bot_mod.POSITION_STATE_PATH
        bot_mod.POSITION_STATE_PATH = os.path.join(d, "state.json")
        try:
            b._apply_lock_to_broker("p1", 100.0, 0.0)
        finally:
            bot_mod.POSITION_STATE_PATH = old
    assert calls == [("o1", "100.00")], calls
    assert b.position["lock_mode"] == "broker"
    assert b.position["sl"] == 100.0
    assert SENT and "STEP-LOCK" in SENT[-1]
    print("PASS broker SL moved via sltp order modify + verified")


def test_bot_modify_failure_falls_back_virtual():
    class Client:
        def get_snapshot(self):
            return {"orders": [], "positions": []}

    b = make_bot(agent_pos(sltp_order_id=None))
    b.client = Client()
    with tempfile.TemporaryDirectory() as d:
        old = bot_mod.POSITION_STATE_PATH
        bot_mod.POSITION_STATE_PATH = os.path.join(d, "state.json")
        try:
            b._apply_lock_to_broker("p1", 100.0, 0.0)
        finally:
            bot_mod.POSITION_STATE_PATH = old
    assert b.position["lock_mode"] == "virtual"
    assert SENT and "virtual" in SENT[-1]
    print("PASS no sltp order -> virtual lock fallback + notify")


def test_modify_order_client_request_shape():
    client = ExnessClient.__new__(ExnessClient)
    client.account_id = "12345"
    seen = {}
    client._request = lambda method, path, body=None, **kw: seen.update(
        method=method, path=path, body=body) or {"operation_id": "x"}
    client.modify_order("ord7", stop_loss_price="100.00")
    assert seen["method"] == "PATCH"
    assert seen["path"] == "/v1/trading/accounts/12345/orders/ord7"
    assert seen["body"] == {"stop_loss_price": "100.00"}
    try:
        client.modify_order("ord7")
        raise AssertionError("empty modify must raise")
    except ValueError:
        pass
    print("PASS modify_order PATCH shape, empty body rejected")


# -- adoption safety -------------------------------------------------------------

SNAP = {"positions": [], "orders": [
    {"order_id": "o9", "order_type": "sltp", "position_id": "p9",
     "state": "placed", "stop_loss_price": "94.50",
     "take_profit_price": "105.00"}]}
BROKER_POS = {"position_id": "p9", "direction": "buy",
              "open_price": "100.00", "volume": "0.1",
              "instrument": "XAUUSD", "state": "open"}


def test_adopted_unknown_no_lock_no_time_stop():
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
    assert pos["sl"] == 94.50 and pos["tp"] == 105.0  # from sltp order
    assert pos["sltp_order_id"] == "o9"
    assert b._position_time_stop_limit() == 0
    b._maybe_step_lock(130.0, 130.35)  # huge excursion: still nothing
    assert pos["locked_offset"] is None
    b._announce_adopted()
    assert SENT and "ADOPSI" in SENT[-1]
    print("PASS adopted-unknown: broker TP/SL kept, lock/time-stop off")


def test_resume_own_position_from_state():
    b = make_bot()
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "state.json")
        with open(path, "w") as f:
            json.dump({"position_id": "p9", "scout": "smc",
                       "reason": "choch", "risk": 5.5,
                       "locked_offset": 0.0, "lock_mode": "broker",
                       "sltp_order_id": "o9", "time_stop_bars": 48, "step_lock": True,
                       "open_bar_start": T0.isoformat()}, f)
        old = bot_mod.POSITION_STATE_PATH
        bot_mod.POSITION_STATE_PATH = path
        try:
            b.position = b._tracked_position(BROKER_POS, T0, SNAP)
        finally:
            bot_mod.POSITION_STATE_PATH = old
    assert b.position["agent_managed"] is True
    assert b.position["risk"] == 5.5
    assert b._position_time_stop_limit() == 48
    print("PASS own agent position resumes from persisted state")


# -- chief 1-position + time stop at bot level -----------------------------------

def test_one_position_blocks_new_signal():
    b = make_bot(agent_pos())
    opened = []
    b._open_signal = lambda sig, bar: opened.append(sig)
    b._close_position = lambda reason, kind="time": None
    b.bars = with_last(flat_bars(), 99.5, 100.2, 98.5, 100.0)[:-1]
    closed = Candle(T0 + timedelta(minutes=5 * 260), 99.5, 100.2,
                    98.5, 100.0, 300)
    b._on_bar_close(closed)
    assert not opened
    print("PASS 1-position rule: signal ignored while position open")


def test_smc_time_stop_48_wyckoff_none():
    for scout, ts, expect_close in (("smc", 48, True),
                                    ("wyckoff", 0, False)):
        b = make_bot(agent_pos(scout=scout, time_stop_bars=ts))
        closed = []
        b._close_position = lambda reason, kind="time": closed.append(
            reason)
        b.bars = flat_bars(10)
        bar_time = T0 + timedelta(minutes=5 * 47)
        b._on_bar_close(Candle(bar_time, 100, 101, 99, 100, 100))
        assert bool(closed) == expect_close, (scout, closed)
    print("PASS SMC closes at 48 bars, Wyckoff no time stop")


def test_entry_notification_names_scout_and_r():
    bars = with_last(flat_bars(), 99.5, 100.2, 98.5, 100.0)
    sig = evaluate_agent_signal(bars, 100.0, 100.35, 0.35, CFG)
    text = telegram_notify.format_entry(sig, 0.1, "XAUUSD", 5)
    assert "Wyckoff" in text and "R = $" in text
    assert "STEP-LOCK" in telegram_notify.format_close(
        "x", "XAUUSD", kind="lock")
    print("PASS entry Telegram names scout + R; lock close title")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} agent tests passed.")
