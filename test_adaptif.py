"""Offline tests for Gacor Stabil Adaptif Bebas (2026-12-22 switch).

Run:  python test_adaptif.py
Crosscheck angka backtest ada di crosscheck_adaptif.py (dataset
backtest), file ini unit test logika bot-nya.
"""
import math
import os
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
import bot as bot_mod
import strategy as strat
import telegram_notify
from bot import Bot, BotConfig
from strategy import (ADAPTIF_ROUTING, Candle, StrategyConfig,
                      adaptif_diagnostics, adaptif_raw_sides,
                      evaluate_adaptif_signal, ibnu_lock_offset,
                      regime_series)

CFG = StrategyConfig()
T0 = datetime(2026, 12, 22, tzinfo=timezone.utc)
WIB = ZoneInfo("Asia/Jakarta")
SENT = []
telegram_notify.notify = lambda msg: SENT.append(msg)


def bars_from_closes(closes, rng=1.0):
    return [Candle(T0 + timedelta(minutes=5 * i), c, c + rng / 2,
                   c - rng / 2, c, 100.0) for i, c in enumerate(closes)]


def test_config_exact():
    c = CFG
    assert (c.adaptif_ema_fast, c.adaptif_ema_slow,
            c.adaptif_ema_filter) == (21, 55, 200)
    assert (c.adaptif_ema_sl_atr_mult, c.adaptif_ema_tp_rr,
            c.adaptif_ema_time_stop_bars,
            c.adaptif_ema_atr_period) == (3.0, 1.0, 0, 14)
    assert (c.adaptif_smc_swing, c.adaptif_smc_sl_atr_mult,
            c.adaptif_smc_tp_rr, c.adaptif_smc_time_stop_bars,
            c.adaptif_smc_atr_period) == (10, 2.0, 4.0, 96, 14)
    assert (c.adaptif_fractal_length, c.adaptif_fractal_dim_smooth,
            c.adaptif_fractal_drift_lb, c.adaptif_fractal_disp_w,
            c.adaptif_fractal_press_smooth, c.adaptif_fractal_base_thr,
            c.adaptif_fractal_protection,
            c.adaptif_fractal_impulse_atr) == (20, 5, 20, 0.5, 3, 0.4,
                                               0.5, 1.25)
    assert (c.adaptif_fractal_sl_atr_mult, c.adaptif_fractal_tp_rr,
            c.adaptif_fractal_time_stop_bars,
            c.adaptif_fractal_exit_atr_period) == (3.0, 4.0, 48, 12)
    assert c.adaptif_tp_offset_usd == 0.50
    assert BotConfig().strategy_name == "need_money_for_xau"
    assert BotConfig().bootstrap_bars == 900
    print("PASS config adaptif persis + default strategy/bootstrap")


def test_routing_table():
    assert ADAPTIF_ROUTING["BRUTAL"] == ("ema", "smc", "fractal")
    assert ADAPTIF_ROUTING["TREND_UP"] == ("ema", "fractal")
    assert ADAPTIF_ROUTING["TREND_DN"] == ("ema", "fractal")
    assert ADAPTIF_ROUTING["SIDEWAYS"] == ("ema", "smc")
    assert ADAPTIF_ROUTING["COMPRESSION"] == ()
    print("PASS routing gate per regime")


def test_regime_detector():
    # TREND_UP: steady rise
    trend = bars_from_closes([100 + 0.5 * i for i in range(300)])
    assert regime_series(trend, CFG)[-1]["regime"] == "TREND_UP"
    trend_dn = bars_from_closes([250 - 0.5 * i for i in range(300)])
    assert regime_series(trend_dn, CFG)[-1]["regime"] == "TREND_DN"
    # COMPRESSION: wide range then tiny range
    comp = bars_from_closes([100.0] * 220, rng=10.0) + \
        bars_from_closes([100.0] * 30, rng=0.1)
    for i, b in enumerate(comp):
        b.time = T0 + timedelta(minutes=5 * i)
    assert regime_series(comp, CFG)[-1]["regime"] == "COMPRESSION"
    # BRUTAL: calm then volatility explosion
    brutal = bars_from_closes([100.0] * 250, rng=1.0) + \
        bars_from_closes([100.0] * 30, rng=30.0)
    for i, b in enumerate(brutal):
        b.time = T0 + timedelta(minutes=5 * i)
    assert regime_series(brutal, CFG)[-1]["regime"] == "BRUTAL"
    # SIDEWAYS: oscillation, no trend
    side = bars_from_closes(
        [100 + 1.5 * math.sin(i / 2.0) for i in range(300)], rng=1.0)
    assert regime_series(side, CFG)[-1]["regime"] == "SIDEWAYS"
    print("PASS regime detector BRUTAL/COMPRESSION/TREND/SIDEWAYS")


def _fake_diag(regime, ema=0, smc=0, fractal=0):
    return {"regime": regime, "allowed": ADAPTIF_ROUTING[regime],
            "blocked": tuple(s for s in ("smc", "ema", "fractal")
                             if s not in ADAPTIF_ROUTING[regime]),
            "ema": ema, "smc": smc, "fractal": fractal,
            "ema_fast": 100.0, "fractal_trendline": 100.0,
            "history": 300}


def test_chief_priority_and_gate():
    bars = bars_from_closes([100 + 0.1 * math.sin(i) for i in range(300)],
                            rng=2.0)
    orig = strat.adaptif_diagnostics
    try:
        # BRUTAL all signal: SMC wins
        strat.adaptif_diagnostics = lambda b, c=None: _fake_diag(
            "BRUTAL", ema=1, smc=1, fractal=1)
        sig = evaluate_adaptif_signal(bars, 100, 100.35, 0.35, CFG)
        assert sig.scout == "smc" and sig.time_stop_bars == 96
        assert sig.lock_style == "ibnu" and sig.regime == "BRUTAL"
        assert sig.atr_period == 14
        # TREND: SMC blocked even though it signals; EMA next
        strat.adaptif_diagnostics = lambda b, c=None: _fake_diag(
            "TREND_UP", ema=1, smc=1, fractal=1)
        sig = evaluate_adaptif_signal(bars, 100, 100.35, 0.35, CFG)
        assert sig.scout == "ema" and sig.time_stop_bars == 0
        # SIDEWAYS: Fractal blocked; SMC wins over EMA
        strat.adaptif_diagnostics = lambda b, c=None: _fake_diag(
            "SIDEWAYS", ema=-1, smc=-1, fractal=-1)
        sig = evaluate_adaptif_signal(bars, 100, 100.35, 0.35, CFG)
        assert sig.scout == "smc" and sig.side == "sell"
        # SIDEWAYS fractal-only signal: gate blocks, no entry
        strat.adaptif_diagnostics = lambda b, c=None: _fake_diag(
            "SIDEWAYS", fractal=1)
        assert evaluate_adaptif_signal(bars, 100, 100.35, 0.35,
                                       CFG) is None
        # COMPRESSION: block total even with all scouts signalling
        strat.adaptif_diagnostics = lambda b, c=None: _fake_diag(
            "COMPRESSION", ema=1, smc=1, fractal=1)
        assert evaluate_adaptif_signal(bars, 100, 100.35, 0.35,
                                       CFG) is None
        # Fractal exit params: ATR12, TS48
        strat.adaptif_diagnostics = lambda b, c=None: _fake_diag(
            "TREND_DN", fractal=-1)
        sig = evaluate_adaptif_signal(bars, 100, 100.35, 0.35, CFG)
        assert sig.scout == "fractal" and sig.time_stop_bars == 48
        assert sig.atr_period == 12
        # TP distance = RR*risk - 0.50 for every scout
        assert abs(abs(sig.tp - sig.entry_price)
                   - (4.0 * sig.risk - 0.50)) < 1e-9
    finally:
        strat.adaptif_diagnostics = orig
    print("PASS chief SMC>EMA>Fractal, gate routing, compression block")


def test_ema200_filter():
    # Long decline then sharp bounce: EMA21/55 cross up while close
    # still below EMA200 -> raw buy filtered out somewhere.
    closes = [200 - 0.35 * i for i in range(280)] + \
        [102 + 1.2 * i for i in range(40)]
    bars = bars_from_closes(closes, rng=1.5)
    found = False
    for i in range(261, len(bars)):
        d = adaptif_raw_sides(bars[:i + 1], CFG)
        if d["ema_raw"] == 1 and d["ema"] == 0:
            assert bars[i].close <= d["ema200"]
            found = True
            break
    assert found, "no filtered EMA cross found in construction"
    # Mirror: long rise then sharp drop, cross down above EMA200.
    closes = [100 + 0.35 * i for i in range(280)] + \
        [198 - 1.2 * i for i in range(40)]
    bars = bars_from_closes(closes, rng=1.5)
    found = False
    for i in range(261, len(bars)):
        d = adaptif_raw_sides(bars[:i + 1], CFG)
        if d["ema_raw"] == -1 and d["ema"] == 0:
            assert bars[i].close >= d["ema200"]
            found = True
            break
    assert found
    print("PASS filter EMA200 BUY/SELL")


def test_ibnu_lock_levels_symmetric():
    for side, entry in ((1, 100.0), (-1, 100.0)):
        assert ibnu_lock_offset(side, entry, 30.0,
                                entry + 5.9 * side, None) is None
        assert ibnu_lock_offset(side, entry, 30.0,
                                entry + 6.0 * side, None) == 5.0
        assert ibnu_lock_offset(side, entry, 30.0,
                                entry + 16.0 * side, 5.0) == 14.0
        assert ibnu_lock_offset(side, entry, 30.0,
                                entry + 40.0 * side, 14.0) == 24.0
        # never backwards
        assert ibnu_lock_offset(side, entry, 30.0,
                                entry + 7.0 * side, 14.0) == 14.0
        # tp_dist filter: only levels with lock < tp_dist active
        assert ibnu_lock_offset(side, entry, 8.0,
                                entry + 40.0 * side, None) == 5.0
        assert ibnu_lock_offset(side, entry, 5.0,
                                entry + 40.0 * side, None) is None
        assert ibnu_lock_offset(side, entry, 2.5,
                                entry + 40.0 * side, None) is None
    print("PASS lock Ibnu BUY/SELL simetris + filter TP distance")


def make_bot(position=None):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.cfg.dry_run = True
    b.position = position
    b.bars = []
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
    b._save_position_state = lambda: None
    SENT.clear()
    return b


def adaptif_pos(**kw):
    pos = {"position_id": "dry-run", "side": "buy", "open_price": 100.0,
           "volume": "0.1", "open_bar_start": T0, "tp": 130.0,
           "sl": 94.0, "scout": "ema", "reason": "ema21/55-cross+ema200",
           "risk": 6.0, "locked_offset": None, "lock_mode": None,
           "sltp_order_id": None, "time_stop_bars": 0,
           "step_lock": True, "regime": "SIDEWAYS",
           "lock_style": "ibnu", "tp_dist": 30.0, "fav_max": 0.0,
           "agent_managed": True}
    pos.update(kw)
    return pos


def test_lock_tick_buy_sell():
    b = make_bot(adaptif_pos())
    closed = []
    b._close_position = lambda r, kind="time": closed.append((r, kind))
    b._maybe_step_lock(105.9, 106.25)   # excursion 5.9: belum lock
    assert b.position["locked_offset"] is None and not closed
    b._maybe_step_lock(106.2, 106.55)   # excursion 6.2: lock +5
    assert b.position["locked_offset"] == 5.0
    assert abs(b.position["fav_max"] - 6.2) < 1e-9
    b._maybe_step_lock(110.5, 110.85)   # lock +9
    assert b.position["locked_offset"] == 9.0
    b._maybe_step_lock(109.0, 109.35)   # retrace ke level lock: exit
    assert closed and closed[0][1] == "lock", closed
    # SELL mirror
    b = make_bot(adaptif_pos(side="sell", tp=70.0, sl=106.0,
                             scout="smc", regime="BRUTAL"))
    closed = []
    b._close_position = lambda r, kind="time": closed.append((r, kind))
    b._maybe_step_lock(93.8, 94.15)     # ask excursion 5.85: belum
    assert b.position["locked_offset"] is None
    b._maybe_step_lock(93.5, 93.85)     # ask excursion 6.15: lock +5
    assert b.position["locked_offset"] == 5.0
    b._maybe_step_lock(94.9, 95.25)     # ask balik ke 95: exit
    assert closed and closed[0][1] == "lock", closed
    print("PASS lock tick BUY/SELL + virtual exit (dry-run)")


def test_lock_broker_reapply_newer_tier():
    b = make_bot(adaptif_pos(position_id="p1", locked_offset=5.0))
    b.cfg.dry_run = False
    modifies = []

    class Client:
        def get_snapshot(self):
            return {"orders": [{"order_type": "sltp",
                                "position_id": "p1", "order_id": "o1",
                                "state": "placed",
                                "stop_loss_price": modifies[-1]
                                if modifies else "94.00",
                                "take_profit_price": "130.00"}]}

        def modify_order(self, order_id, stop_loss_price=None):
            modifies.append(stop_loss_price)
            if len(modifies) == 1:
                # tier naik saat modify pertama masih jalan
                b.position["locked_offset"] = 9.0
            return {"operation_id": "op1"}

        def wait_for_operation(self, op_id, timeout=30):
            return {"status": "confirmed"}

    b.client = Client()
    b._apply_lock_to_broker("p1", 105.0, 5.0)
    for _ in range(100):
        if len(modifies) >= 2 and not b._lock_thread_running:
            break
        time.sleep(0.05)
    assert modifies == ["105.00", "109.00"], modifies
    assert b.position["lock_mode"] == "broker"
    assert b.position["sl"] == 109.0
    print("PASS broker SL lock + re-apply tier lebih tinggi")


def test_adopt_reconstruction():
    b = make_bot()
    b.bars = bars_from_closes([100.0] * 10, rng=1.0)
    b.bars[5].high = 112.0  # fav excursion $12 sejak entry
    pos = {"position_id": "p9", "direction": "buy",
           "open_price": 100.0, "volume": "0.1",
           "comment": bot_mod.BOT_COMMENT_ADAPTIF,
           "create_time": T0.isoformat()}
    snap = {"orders": [{"order_type": "sltp", "position_id": "p9",
                        "order_id": "o9", "state": "placed",
                        "stop_loss_price": "94.00",
                        "take_profit_price": "130.00"}]}
    tracked = b._tracked_position(pos, T0, snap)
    assert tracked["agent_managed"] and tracked["reconstructed"]
    assert tracked["scout"] == "adaptif-adopted"
    assert tracked["locked_offset"] == 9.0, tracked
    assert tracked["time_stop_bars"] == 0  # scout tidak diketahui
    # Tanpa comment adaptif: tidak nebak, adopted-unknown.
    pos2 = dict(pos, comment="manual")
    tracked2 = b._tracked_position(pos2, T0, snap)
    assert not tracked2["agent_managed"]
    assert tracked2["scout"] == "unknown"
    print("PASS adopt rekonstruksi lock (comment-gated), unknown aman")


def test_bootstrap_chunked_cap():
    def candles(end, count):
        return [{"time": (end - timedelta(minutes=5 * (count - i)))
                 .isoformat(),
                 "bid": {"open": 2600, "high": 2601, "low": 2599,
                         "close": 2600.5},
                 "volume": 10} for i in range(count)]

    class Capped:
        calls = 0

        def get_candles(self, sym, tf, start, to_dt=None,
                        price_type=None):
            Capped.calls += 1
            slots = int((to_dt - start).total_seconds() // 300)
            return candles(to_dt, min(300, slots))

    b = make_bot()
    b.client = Capped()
    b.tz = ZoneInfo("UTC")
    b._max_candles = 300
    b._bootstrap()
    assert len(b.bars) >= 900, len(b.bars)
    assert Capped.calls >= 3, Capped.calls
    times = [x.time for x in b.bars]
    assert times == sorted(set(times))
    print(f"PASS bootstrap chunked cap300 -> {len(b.bars)} bar "
          f"({Capped.calls} request)")


def test_time_stops():
    for scout, ts in (("smc", 96), ("fractal", 48)):
        b = make_bot(adaptif_pos(scout=scout, time_stop_bars=ts,
                                 position_id="dry-run"))
        closed = []
        b._close_position = lambda r, kind="time": closed.append(r)
        b.bars = bars_from_closes([100.0] * 5)
        bar_time = T0 + timedelta(minutes=5 * (ts - 1))
        b._on_bar_close(Candle(bar_time, 100, 101, 99, 100, 100))
        assert closed and scout in closed[0], (scout, closed)
    print("PASS time stop SMC96 + Fractal48 jalan")


def test_startup_overrides_and_market_closed_order():
    # run(): dashboard + telegram thread start BEFORE startup()
    # (market-open wait), regresi lama tidak boleh kambuh.
    import inspect
    src = inspect.getsource(Bot.run)
    assert src.index("_start_dashboard") < src.index("self.startup()")
    assert src.index("_telegram_loop") < src.index("self.startup()")
    # startup(): stale vars diabaikan untuk adaptif.
    b = make_bot()
    b.cfg.dry_run = True
    b.cfg.strategy.fixed_lot = 0.05
    b.cfg.strategy.max_spread_usd = 1.25
    b.cfg.bootstrap_bars = 300

    class Client:
        def discover_access_point(self):
            return "ap"

        def get_account(self):
            return {"settings": {"currency": "USC", "leverage": 2000}}

        def get_limits(self):
            raise bot_mod.ExnessApiError(400, "X", "no limits")

        def get_instruments(self):
            return {"XAUUSD": {}}

        def get_instrument_condition(self, sym):
            return {"point_digits": 2, "volume_min": 0.01,
                    "volume_max": 200, "volume_step": 0.01,
                    "trade_mode": "full"}

    b.client = Client()
    b._bootstrap = lambda: setattr(b, "bars",
                                   bars_from_closes([100.0] * 900))
    b._count_trades_today = lambda: None
    b._adopt_snapshot_position = lambda: None
    b._fetch_balance_usc = lambda: 958.50
    orig_set, orig_notify = (telegram_notify.set_commands,
                             telegram_notify.notify)
    telegram_notify.set_commands = lambda: None
    telegram_notify.notify = lambda msg: SENT.append(msg)
    try:
        b.startup()
    finally:
        telegram_notify.set_commands, telegram_notify.notify = \
            orig_set, orig_notify
    assert b.cfg.strategy.fixed_lot == 0.10
    assert b.cfg.strategy.max_spread_usd == 0.60
    assert b.cfg.bootstrap_bars == 900
    assert any("NEED MONEY FOR XAU" in m for m in SENT), SENT
    assert not any("JUARA6000" in m for m in SENT), SENT
    print("PASS startup override stale vars + dashboard/telegram "
          "sebelum market wait")


def test_dashboard_diagnostics():
    import dashboard
    bars = bars_from_closes(
        [100 + 1.5 * math.sin(i / 2.0) for i in range(300)], rng=1.0)
    state = {"strategy_name": "ema_smc_fractal_adaptif",
             "strategy_cfg": CFG, "bars": bars, "interval": 5,
             "last_bid": 100.0, "last_ask": 100.35}
    candles, diag = dashboard.build_candles_and_diagnostics(state, [])
    assert diag["available"] and diag["regime"] == "SIDEWAYS"
    assert diag["gate_allowed"] == ["ema", "smc"]
    assert diag["ema_fast_period"] == 21
    assert diag["ema_slow_period"] == 55
    assert diag["ema200"] is not None
    summary = dashboard._strategy_summary(
        "ema_smc_fractal_adaptif", CFG)
    assert "EMA21/55" in summary and "SMC>EMA>Fractal" in summary
    assert "account" not in str(diag).lower()
    print("PASS dashboard diagnostik adaptif (regime/gate/EMA21/55)")


def test_telegram_adaptif_formats():
    from strategy import Signal
    sig = Signal(side="buy", entry_price=3610.0, sl=3604.0, tp=3615.5,
                 risk=6.0, level=3609.0, sweep_depth=0.0, vwap=0.0,
                 atr=2.0, scout="ema", reason="ema21/55-cross+ema200",
                 time_stop_bars=0, step_lock=True, atr_period=14,
                 tp_offset_usd=0.5, regime="TREND_UP",
                 lock_style="ibnu")
    msg = telegram_notify.format_entry(sig, 0.1, "XAUUSD", 5)
    assert "ADAPTIF BEBAS" in msg and "EMA21/55" in msg
    assert "Regime: TREND_UP" in msg and "Lock Ibnu" in msg
    start = telegram_notify.format_start(
        "XAUUSD", 5, 0.1, False, "1", 5.0, 5.5, 0, 958.50,
        "ema_smc_fractal_adaptif")
    assert "ADAPTIF BEBAS" in start and "swing10" in start
    close = telegram_notify.format_close(
        "Lock Ibnu exit", "XAUUSD", pnl_usc=46.5, kind="lock",
        side="buy", scout="ema", regime="TREND_UP")
    assert "Scout: ema" in close and "TREND_UP" in close
    print("PASS telegram entry/start/close scout+regime adaptif")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} adaptif tests passed.")
