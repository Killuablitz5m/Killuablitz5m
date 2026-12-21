"""Offline tests for Agent EMA10/20 Cross + SMC CHoCH (stabil).

Run:  python test_ema_smc.py
"""
import json
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
import bot as bot_mod
import telegram_notify
from bot import Bot, BotConfig
from strategy import (Candle, StrategyConfig, atr_wilder,
                      ema_cross_signal, evaluate_ema_smc_signal, smc_sides)

CFG = StrategyConfig()
WIB = ZoneInfo("Asia/Jakarta")
T0 = datetime(2026, 12, 1, 0, 0, tzinfo=WIB)
SENT = []
bot_mod.telegram_notify.notify = lambda text: SENT.append(text) or True


def closes_bars(closes, vol=100.0):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append(Candle(T0 + timedelta(minutes=5 * i), prev,
                          max(prev, c) + 0.1, min(prev, c) - 0.1, c, vol))
        prev = c
    return out


def flat_bars(n=261, price=100.0):
    return [Candle(T0 + timedelta(minutes=5 * i), price,
                   price + 1.0, price - 1.0, price, 100.0)
            for i in range(n)]


def ema_buy_bars():
    closes = [200 - i * 0.2 for i in range(260)]
    closes.append(closes[-1] + 15)
    return closes_bars(closes)


def ema_sell_bars():
    closes = [100 + i * 0.2 for i in range(260)]
    closes.append(closes[-1] - 15)
    return closes_bars(closes)


def smc_buy_bars():
    closes = ([100] * 240 + [100 + i for i in range(1, 11)]
              + [110 - i * 1.5 for i in range(1, 11)]
              + [95 + i * 2 for i in range(1, 9)])
    return closes_bars(closes)


def smc_sell_bars():
    closes = ([100] * 240 + [100 - i for i in range(1, 11)]
              + [90 + i * 1.5 for i in range(1, 11)]
              + [105 - i * 2 for i in range(1, 9)])
    return closes_bars(closes)


def tie_bars():
    # Long decline after swing high 110 (EMA10<EMA20, trend down),
    # final jump to 130: EMA cross up AND SMC CHoCH same bar.
    closes = ([100] * 220 + [100 + i for i in range(1, 11)]
              + [110 - i for i in range(1, 31)] + [130])
    return closes_bars(closes)


def test_ema_cross_buy():
    bars = ema_buy_bars()
    side, ef, es = ema_cross_signal(bars, CFG)
    assert side == 1 and ef > es, (side, ef, es)
    sig = evaluate_ema_smc_signal(bars, bars[-1].close,
                                  bars[-1].close + 0.35, 0.35, CFG)
    assert sig and sig.scout == "ema" and sig.side == "buy"
    assert sig.time_stop_bars == 0 and sig.step_lock is False
    assert abs(sig.risk - 2.5 * sig.atr) < 1e-9
    assert abs((sig.tp - sig.entry_price) - (1.5 * sig.risk - 0.50)) < 1e-9
    assert sig.tp_offset_usd == 0.50
    print("PASS EMA cross buy SL2.5ATR TP1.5R no TS")


def test_ema_cross_sell():
    bars = ema_sell_bars()
    side, ef, es = ema_cross_signal(bars, CFG)
    assert side == -1 and ef < es, (side, ef, es)
    sig = evaluate_ema_smc_signal(bars, bars[-1].close - 0.35,
                                  bars[-1].close, 0.35, CFG)
    assert sig and sig.scout == "ema" and sig.side == "sell"
    assert sig.sl > sig.entry_price > sig.tp
    print("PASS EMA cross sell")


def test_ema_no_signal_flat_or_stale():
    assert ema_cross_signal(flat_bars(), CFG)[0] == 0
    assert evaluate_ema_smc_signal(flat_bars(), 100, 100.35, 0.35,
                                   CFG) is None
    # One bar after the cross: fast already above slow -> no repeat
    bars = ema_buy_bars()
    bars.append(Candle(bars[-1].time + timedelta(minutes=5),
                       bars[-1].close, bars[-1].close + 1,
                       bars[-1].close - 1, bars[-1].close + 0.5, 100))
    assert ema_cross_signal(bars, CFG)[0] == 0
    print("PASS EMA no-signal: flat + stale cross")


def test_smc_choch_buy_sell_settings():
    buy = smc_buy_bars()
    assert smc_sides(buy, 5)[-1] == 1
    assert ema_cross_signal(buy, CFG)[0] == 0  # SMC alone signals
    sig = evaluate_ema_smc_signal(buy, 111.0, 111.35, 0.35, CFG)
    assert sig and sig.scout == "smc" and sig.side == "buy"
    assert sig.time_stop_bars == 48 and sig.step_lock is False
    assert abs(sig.risk - 2.0 * sig.atr) < 1e-9
    assert abs((sig.tp - sig.entry_price) - (3.0 * sig.risk - 0.50)) < 1e-9
    assert sig.tp_offset_usd == 0.50
    sell = smc_sell_bars()
    assert smc_sides(sell, 5)[-1] == -1
    sig = evaluate_ema_smc_signal(sell, 89.0, 89.35, 0.35, CFG)
    assert sig and sig.scout == "smc" and sig.side == "sell"
    print("PASS SMC CHoCH buy/sell SL2ATR TP3R TS48")


def test_chief_tie_ema_over_smc():
    bars = tie_bars()
    assert ema_cross_signal(bars, CFG)[0] == 1
    assert smc_sides(bars, 5)[-1] == 1
    sig = evaluate_ema_smc_signal(bars, 130.0, 130.35, 0.35, CFG)
    assert sig and sig.scout == "ema", sig
    print("PASS chief tie: EMA wins over SMC (restart-grid pair order)")


def test_history_and_spread_gates():
    bars = ema_buy_bars()
    assert evaluate_ema_smc_signal(bars[:100], 160, 160.35, 0.35,
                                   CFG) is None
    assert evaluate_ema_smc_signal(bars, 160, 160.70, 0.70,
                                   CFG) is None
    print("PASS history + spread $0.60 gates only")


def make_bot(position=None):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    assert b.cfg.strategy_name == "ema_smc_fractal_adaptif"  # live default
    b.cfg.strategy_name = "ema_smc_fractal"  # revert path under test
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


def ema_pos(**kw):
    pos = {"position_id": "p1", "side": "buy", "open_price": 100.0,
           "volume": "0.1", "open_bar_start": T0, "tp": 110.0,
           "sl": 95.0, "scout": "ema", "reason": "ema10/20-cross",
           "risk": 5.0, "locked_offset": None, "lock_mode": None,
           "sltp_order_id": "o1", "time_stop_bars": 0,
           "step_lock": False, "agent_managed": True}
    pos.update(kw)
    return pos


def test_default_strategy_and_fixed_lot():
    cfg = BotConfig()
    assert cfg.strategy_name == "ema_smc_fractal_adaptif"
    assert cfg.strategy.fixed_lot == 0.1
    assert cfg.strategy.max_spread_usd == 0.60
    old = os.environ.get("FIXED_LOT")
    os.environ["FIXED_LOT"] = "0.05"
    try:
        assert BotConfig().strategy.fixed_lot == 0.05
    finally:
        if old is None:
            del os.environ["FIXED_LOT"]
        else:
            os.environ["FIXED_LOT"] = old
    print("PASS default STRATEGY=ema_smc_fractal_adaptif, FIXED_LOT env read (adaptif override at startup)")


def test_one_position_blocks_new_signal():
    b = make_bot(ema_pos())
    opened = []
    b._open_signal = lambda sig, bar: opened.append(sig)
    b._close_position = lambda reason, kind="time": None
    bars = ema_buy_bars()
    b.bars = bars[:-1]
    b.last_bid, b.last_ask = bars[-1].close, bars[-1].close + 0.35
    b._on_bar_close(bars[-1])
    assert not opened
    print("PASS 1-position: EMA signal ignored while position open")


def test_smc_time_stop_48_ema_none():
    for scout, ts, expect in (("smc", 48, True), ("ema", 0, False)):
        b = make_bot(ema_pos(scout=scout, time_stop_bars=ts))
        closed = []
        b._close_position = lambda reason, kind="time": closed.append(reason)
        b.bars = flat_bars(10)
        bar_time = T0 + timedelta(minutes=5 * 47)
        b._on_bar_close(Candle(bar_time, 100, 101, 99, 100, 100))
        assert bool(closed) == expect, (scout, closed)
        if expect:
            assert "smc" in closed[0]
    print("PASS SMC closes at 48 bars, EMA no time stop")


def test_no_step_lock_for_ema_smc():
    for scout in ("ema", "smc"):
        b = make_bot(ema_pos(scout=scout))
        b._maybe_step_lock(130.0, 130.35)  # +6R excursion: nothing
        assert b.position["locked_offset"] is None
    print("PASS no step-lock on EMA/SMC positions (native TP/SL)")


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


def test_resume_own_position_reject_foreign_scout():
    for scout, managed in (("ema", True), ("smc", True),
                           ("snr", False), ("wyckoff", False)):
        b = make_bot()
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            with open(path, "w") as f:
                json.dump({"position_id": "p9", "scout": scout,
                           "reason": "x", "risk": 5.0,
                           "locked_offset": None, "lock_mode": None,
                           "sltp_order_id": "o9",
                           "time_stop_bars": 48 if scout == "smc" else 0,
                           "step_lock": False,
                           "open_bar_start": T0.isoformat()}, f)
            old = bot_mod.POSITION_STATE_PATH
            bot_mod.POSITION_STATE_PATH = path
            try:
                b.position = b._tracked_position(BROKER_POS, T0, SNAP)
            finally:
                bot_mod.POSITION_STATE_PATH = old
        assert b.position["agent_managed"] is managed, scout
        if scout == "smc":
            assert b._position_time_stop_limit() == 48
    print("PASS resume own EMA/SMC state; foreign scout unknown")


def test_entry_notification_names_scout_r_rr_ts():
    bars = ema_buy_bars()
    sig = evaluate_ema_smc_signal(bars, bars[-1].close,
                                  bars[-1].close + 0.35, 0.35, CFG)
    text = telegram_notify.format_entry(sig, 0.05, "XAUUSD", 5)
    assert "EMA10/20 Cross" in text and "R = $" in text
    assert "ATR(12)" in text
    assert "TP offset: -$0.50" in text and "tanpa time stop" in text
    assert "Step-lock" not in text and "EMA+SMC" in text
    sig2 = evaluate_ema_smc_signal(smc_buy_bars(), 111.0, 111.35,
                                   0.35, CFG)
    text2 = telegram_notify.format_entry(sig2, 0.1, "XAUUSD", 5)
    assert "SMC CHoCH" in text2 and "TP offset: -$0.50" in text2
    assert "48 bar" in text2 and "Step-lock" not in text2
    print("PASS entry Telegram: scout, R, TP RR, TS, no step-lock")


def _scan_signal_bar(b):
    opened = []
    b._open_signal = lambda sig, bar: opened.append(sig)
    bars = ema_buy_bars()
    b.bars = bars[:-1]
    b.last_bid = bars[-1].close
    b.last_ask = bars[-1].close + 0.35
    b._on_bar_close(bars[-1])
    return opened, bars[-1].time


def test_reentry_same_bar_blocked_next_bar_allowed():
    sig_time = ema_buy_bars()[-1].time
    b = make_bot()
    b.last_exit_bar = sig_time
    opened, _ = _scan_signal_bar(b)
    assert not opened
    b = make_bot()
    b.last_exit_bar = sig_time - timedelta(minutes=5)
    opened, _ = _scan_signal_bar(b)
    assert opened and opened[0].scout == "ema", opened
    print("PASS re-entry blocked on exit bar, allowed next bar")


def test_no_prior_exit_entry_allowed():
    b = make_bot()
    assert b.last_exit_bar is None
    opened, _ = _scan_signal_bar(b)
    assert opened and opened[0].scout == "ema", opened
    print("PASS no prior exit: entry allowed")


def test_exit_observed_persists_and_blocks_after_restart():
    sig_time = ema_buy_bars()[-1].time
    for pos in (ema_pos(),
                ema_pos(scout="unknown", agent_managed=False)):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "state.json")
            old = bot_mod.POSITION_STATE_PATH
            bot_mod.POSITION_STATE_PATH = path
            try:
                b = make_bot(pos)
                b.cur = {"time": sig_time}
                b.client = type("C", (), {
                    "get_snapshot": lambda self: {"positions": []}})()
                b._notify_close_async = lambda *a, **k: None
                b.reconcile_snapshot()
                assert b.position is None
                assert b.last_exit_bar == sig_time, b.last_exit_bar
                with open(path) as f:
                    state = json.load(f)
                assert state["last_exit_bar"] == sig_time.isoformat()
                real_client = bot_mod.ExnessClient
                bot_mod.ExnessClient = lambda *a, **k: object()
                try:
                    b2 = Bot(BotConfig())
                finally:
                    bot_mod.ExnessClient = real_client
                assert b2.last_exit_bar == sig_time, b2.last_exit_bar
                assert b2.cfg.strategy_name == "ema_smc_fractal_adaptif"
                b2.cfg.strategy_name = "ema_smc_fractal"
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
    print("PASS exit observed (incl. adopted-unknown) persists; "
          "restart still blocks same bar")


def test_time_stop_close_blocks_same_bar():
    sig_time = ema_buy_bars()[-1].time
    with tempfile.TemporaryDirectory() as d:
        old = bot_mod.POSITION_STATE_PATH
        bot_mod.POSITION_STATE_PATH = os.path.join(d, "state.json")
        try:
            pos = ema_pos(scout="smc", time_stop_bars=48,
                          open_bar_start=sig_time
                          - timedelta(minutes=5 * 47))
            b = make_bot(pos)
            b.cfg.dry_run = True
            b._notify_close_async = lambda *a, **k: None
            b.bars = flat_bars(10)
            b._on_bar_close(Candle(sig_time, 100, 101, 99, 100, 100))
            assert b.position is None
            assert b.last_exit_bar == sig_time, b.last_exit_bar
            opened, _ = _scan_signal_bar(b)
            assert not opened
        finally:
            bot_mod.POSITION_STATE_PATH = old
    print("PASS SMC time-stop close records exit bar, blocks same bar")


def test_atr_length_12_both_scouts():
    assert CFG.ema_smc_atr_period == 12
    assert BotConfig().strategy.ema_smc_atr_period == 12  # ATR_LEN default
    for bars, mult in ((ema_buy_bars(), 2.5), (smc_buy_bars(), 2.0)):
        sig = evaluate_ema_smc_signal(bars, bars[-1].close,
                                      bars[-1].close + 0.35, 0.35, CFG)
        assert sig and sig.atr_period == 12, sig
        assert abs(sig.atr - atr_wilder(bars, 12)) < 1e-9
        assert abs(sig.risk - mult * atr_wilder(bars, 12)) < 1e-9
    start = telegram_notify.format_start(
        "XAUUSD", 5, 0.1, False, "1", 5.0, 5.5, 0, 1500.0, "ema_smc")
    assert "2.5xATR12" in start and "2xATR12" in start, start
    print("PASS ATR length 12 both scouts (config/env/Telegram)")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} EMA+SMC tests passed.")
