"""Offline tests Fractal Drift scout3 gacor stabil (rebuild)."""
import os, sys, threading
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
sys.path.insert(0, ".")
import bot as bot_mod, telegram_notify
from bot import Bot, BotConfig
from strategy import (Candle, StrategyConfig, atr_wilder,
                      evaluate_ema_smc_fractal_signal, fractal_signal,
                      fractal_drift_series, ema_smc_fractal_diagnostics)
CFG = StrategyConfig(); WIB = ZoneInfo("Asia/Jakarta")
T0 = datetime(2026, 12, 1, tzinfo=WIB)
bot_mod.telegram_notify.notify = lambda text: True

def closes_bars(closes):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append(Candle(T0 + timedelta(minutes=5*i), prev,
                          max(prev,c)+0.1, min(prev,c)-0.1, c, 100.0))
        prev = c
    return out

def fractal_buy_bars():
    closes = [200 - i*0.2 for i in range(260)]
    closes += [closes[-1] + 0.5*(i+1) for i in range(5)]
    return closes_bars(closes)

def test_config_gacor_stabil():
    assert (CFG.fractal_length, CFG.fractal_dim_smooth,
            CFG.fractal_drift_lb, CFG.fractal_disp_w,
            CFG.fractal_press_smooth, CFG.fractal_base_thr,
            CFG.fractal_protection, CFG.fractal_impulse_atr) == \
           (30, 5, 5, 0.5, 10, 0.4, 0.5, 1.25)
    assert CFG.fractal_sl_atr_mult == 2.0 and CFG.fractal_tp_rr == 2.0
    assert CFG.fractal_time_stop_bars == 48
    assert BotConfig().strategy_name == "ema_smc_fractal_adaptif"
    assert BotConfig().strategy.fixed_lot == 0.1
    assert BotConfig().strategy.max_spread_usd == 0.60
    print("PASS gacor stabil config + default strategy/lot/spread")

def test_fractal_flip_signal_exits():
    bars = fractal_buy_bars()
    side, regime, press, thr, dim, tl = fractal_signal(bars, CFG)
    assert side == 1 and regime == 1 and press > thr, (side, press, thr)
    sig = evaluate_ema_smc_fractal_signal(
        bars, bars[-1].close, bars[-1].close + 0.35, 0.35, CFG)
    assert sig and sig.scout == "fractal" and sig.side == "buy", sig
    atr = atr_wilder(bars, 12)
    assert abs(sig.risk - 2.0 * atr) < 1e-9
    assert abs((sig.tp - sig.entry_price) - (2.0*sig.risk - 0.50)) < 1e-9
    assert sig.time_stop_bars == 48 and sig.tp_offset_usd == 0.50
    assert not sig.step_lock
    print("PASS fractal flip BUY, SL2xATR12 TP2R-$0.50 TS48")

def test_series_invariants_and_diagnostics():
    bars = fractal_buy_bars()
    f = fractal_drift_series(bars, CFG)
    assert all(1.0 <= d <= 2.0 for d in f["dim"])
    assert f["flips"][-1] == 1 and f["regime"][-1] == 1
    diag = ema_smc_fractal_diagnostics(bars, CFG)
    assert diag["fractal_side"] == 1 and diag["fractal_regime"] == 1
    flat = [Candle(T0+timedelta(minutes=5*i),100,101,99,100,100)
            for i in range(261)]
    assert evaluate_ema_smc_fractal_signal(flat,100,100.35,0.35,CFG) is None
    assert evaluate_ema_smc_fractal_signal(bars[:100],150,150.35,0.35,CFG) is None
    assert evaluate_ema_smc_fractal_signal(bars,150,150.70,0.70,CFG) is None
    print("PASS dim clamp, diagnostics, flat/history/spread gates")

def test_telegram_fractal():
    bars = fractal_buy_bars()
    sig = evaluate_ema_smc_fractal_signal(
        bars, bars[-1].close, bars[-1].close+0.35, 0.35, CFG)
    text = telegram_notify.format_entry(sig, 0.1, "XAUUSD", 5)
    assert "FRACTAL" in text and "Fractal Drift" in text
    assert "TP offset: -$0.50" in text and "48 bar" in text
    start = telegram_notify.format_start(
        "XAUUSD",5,0.1,False,"1",5.0,5.5,0,1500.0,"ema_smc_fractal")
    assert "EMA+SMC+FRACTAL" in start and "FRACTAL: TP 2R-$0.50" in start
    print("PASS Telegram start/entry name FRACTAL scout")

def test_bot_scan_opens_fractal_and_ts():
    b = Bot.__new__(Bot); b.cfg = BotConfig(); b.cfg.dry_run = False
    b.cfg.strategy_name = "ema_smc_fractal"  # revert path under test
    b.position = None; b.trades_today = 0; b.trades_day = T0.date()
    b.point_digits = 2; b.tz = WIB; b.cur = None
    b.last_bar_time = None; b.last_exit_bar = None
    b._exit_bar_override = None; b._lock = threading.Lock()
    bars = fractal_buy_bars(); b.bars = bars[:-1]
    b.last_bid = bars[-1].close; b.last_ask = bars[-1].close + 0.35
    opened = []; b._open_signal = lambda sig, bar: opened.append(sig)
    b._on_bar_close(bars[-1])
    assert opened and opened[0].scout == "fractal", opened
    b.position = {"position_id":"p1","side":"buy","open_price":100.0,
        "volume":"0.1","open_bar_start":T0,"tp":110.0,"sl":95.0,
        "scout":"fractal","reason":"fractal-regime-flip","risk":5.0,
        "locked_offset":None,"lock_mode":None,"sltp_order_id":"o1",
        "time_stop_bars":48,"step_lock":False,"agent_managed":True}
    closed = []; b._close_position = lambda r, kind="time": closed.append(r)
    b.bars = bars[:10]
    b._on_bar_close(Candle(T0+timedelta(minutes=5*47),100,101,99,100,100))
    assert closed and "fractal" in closed[0], closed
    print("PASS bot scan opens fractal; TS48 closes fractal")

TESTS=[v for k,v in sorted(globals().items()) if k.startswith("test_")]
if __name__=="__main__":
    for t in TESTS: t()
    print(f"\nAll {len(TESTS)} Fractal tests passed.")
