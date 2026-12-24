"""Offline wiring tests Need Money For XAU (need_money_for_xau).
Run: python3 test_need_money.py"""
import inspect
import os
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import bot as bot_mod
import chart_card
import dashboard
import telegram_notify
from bot import Bot, BotConfig
from strategy import Candle, Signal

WIB = ZoneInfo("Asia/Jakarta")
SCOUTS = ["premiumdiscount", "stochastic", "snrbreakout", "retest",
          "ifvg", "keltnerbo"]
LOCKS = {"premiumdiscount": "R_super", "stochastic": "P3_1.5_0.5",
         "snrbreakout": "R_super", "retest": "P4.5_1.5_1",
         "ifvg": "W5_3_0.5", "keltnerbo": "ibnu_kecil"}


def flat_bars(n=400, price=3600.0):
    t0 = datetime(2026, 12, 23, 12, 0, tzinfo=WIB)
    return [Candle(t0 + timedelta(minutes=5 * i), price, price + 1,
                   price - 1, price, 100.0) for i in range(n)]


def make_bot(strategy="need_money_for_xau"):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.cfg.strategy_name = strategy
    b.cfg.dry_run = True
    b.position = None
    b.bars = flat_bars()
    b.last_bid, b.last_ask = 3599.9, 3600.1
    b.trades_today = 0
    b.trades_day = datetime.now(WIB).date()
    b.point_digits = 2
    b.vol_min, b.vol_max, b.vol_step = 0.01, 200.0, 0.01
    b.tz = WIB
    b.cur = None
    b.last_bar_time = None
    b.last_exit_bar = None
    b._exit_bar_override = None
    b._lock = threading.Lock()
    b._lock_thread_running = False
    b._missing_snapshot_count = 0
    b._last_agent_position = None
    b._daily_realized_cache = None
    b._daily_realized_fail_at = 0.0
    b._load_position_state = lambda: None
    return b


def sig(scout, reason=None, lock=None):
    return Signal(side="buy", entry_price=3600.1, sl=3595.1,
                  tp=3607.1, risk=5.0, level=3600.0, sweep_depth=0.0,
                  vwap=0.0, atr=2.0, scout=scout,
                  reason=reason or f"need-money-for-xau-{scout}",
                  time_stop_bars=12, step_lock=True, atr_period=14,
                  tp_offset_usd=0.5, regime="TREND",
                  lock_style=lock or LOCKS.get(scout, "ibnu_super"))


class _Client:
    def __init__(self, deals=None):
        self.deals = deals or []
        self.deal_calls = 0
        self.opened = None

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

    def get_deals_history(self, start, end, deal_type=None,
                          instrument=None, limit=None):
        self.deal_calls += 1
        return list(self.deals)

    def open_position(self, *a, **kw):
        self.opened = (a, kw)
        return {"operation_id": "op1"}

    def wait_for_operation(self, op_id, timeout=30):
        return {"status": "confirmed"}


def _startup_bot(strategy):
    b = make_bot(strategy)
    b.cfg.strategy.fixed_lot = 0.05
    b.cfg.strategy.max_spread_usd = 1.25
    b.cfg.bootstrap_bars = 300
    b.client = _Client()
    b._bootstrap = lambda: setattr(b, "bars", flat_bars(900))
    b._count_trades_today = lambda: None
    b._adopt_snapshot_position = lambda: None
    b._fetch_balance_usc = lambda: 900.0
    sent = []
    orig = (telegram_notify.set_commands, telegram_notify.notify)
    telegram_notify.set_commands = lambda: None
    telegram_notify.notify = lambda msg: sent.append(msg)
    try:
        b.startup()
    finally:
        telegram_notify.set_commands, telegram_notify.notify = orig
    return b, sent


def test_default_whitelist_override_fallback():
    assert BotConfig().strategy_name == "need_money_for_xau"
    b, sent = _startup_bot("need_money_for_xau")
    assert b.cfg.strategy.fixed_lot == 0.10
    assert b.cfg.strategy.max_spread_usd == 0.60
    assert b.cfg.bootstrap_bars == 900
    assert b.client.deal_calls >= 1  # cache targetStop refresh startup
    assert any("NEED MONEY FOR XAU" in m for m in sent), sent
    assert not any("JUARA6000" in m for m in sent), sent
    # unknown -> fallback juara6000 + kartu juara (revert path utuh)
    b2, sent2 = _startup_bot("strategi_ngaco")
    assert b2.cfg.strategy_name == "juara6000"
    assert any("JUARA6000" in m for m in sent2), sent2
    print("PASS default/whitelist/override/fallback juara6000")


def test_agent_managed_and_comment_tag():
    sent = []
    orig = telegram_notify.notify
    telegram_notify.notify = lambda msg: sent.append(msg)
    old_path = bot_mod.POSITION_STATE_PATH
    try:
        with tempfile.TemporaryDirectory() as d:
            bot_mod.POSITION_STATE_PATH = os.path.join(d, "state.json")
            for scout in SCOUTS:
                b = make_bot()
                b._send_entry_chart_async = lambda s, lot: None
                b._open_signal(sig(scout), datetime.now(WIB))
                assert b.position["agent_managed"] is True, scout
                assert b.position["strategy_name"] == \
                    "need_money_for_xau"
            # live comment tag persis
            b = make_bot()
            b.cfg.dry_run = False
            b.client = _Client()
            b._find_our_position_and_sltp = lambda: (
                "p1", {"order_id": "o1"})
            b._send_entry_chart_async = lambda s, lot: None
            b._open_signal(sig("keltnerbo"), datetime.now(WIB))
            assert b.client.opened[1]["comment"] == \
                "xau-need-money-for-xau-keltnerbo-v1", b.client.opened
            assert b.position["agent_managed"] is True
    finally:
        telegram_notify.notify = orig
        bot_mod.POSITION_STATE_PATH = old_path
    assert sent and all("NEED MONEY FOR XAU" in m for m in sent), sent
    print("PASS agent_managed 6 scout + comment tag")


def _broker_pos(comment, tp=106.5):
    pos = {"position_id": "p9", "side": "buy", "direction": "buy",
           "open_price": 100.0, "volume": "0.1", "comment": comment,
           "create_time": datetime.now(timezone.utc).isoformat()}
    snap = {"orders": [{"order_type": "sltp", "position_id": "p9",
                        "order_id": "o9", "state": "placed",
                        "take_profit_price": tp,
                        "stop_loss_price": 95.0}]}
    return pos, snap


def test_adoption_comment_need_and_juara_lama():
    b = make_bot()  # cfg need_money, posisi juara lama tetap adopt
    b.bars = [Candle(datetime.now(WIB), 100, 102, 99, 101, 1)]
    pos, snap = _broker_pos("xau-juara6000-awesomeosc-v1", tp=120.0)
    t = b._tracked_position(pos, datetime.now(WIB) - timedelta(minutes=5), snap)
    assert t["agent_managed"] and t["scout"] == "awesomeosc"
    assert t["lock_style"] == "ibnu_super"
    assert t["strategy_name"] == "juara6000"
    assert t["time_stop_bars"] == 0 and t["step_lock"]
    assert t["locked_offset"] == 1.0  # excursion 2 -> tier $2->$1

    pos, snap = _broker_pos(
        "xau-need-money-for-xau-premiumdiscount-v1", tp=106.5)
    t = b._tracked_position(pos, datetime.now(WIB) - timedelta(minutes=5), snap)
    assert t["agent_managed"] and t["scout"] == "premiumdiscount"
    assert t["lock_style"] == "R_super"
    assert t["strategy_name"] == "need_money_for_xau"
    assert t["time_stop_bars"] == 0
    # risk fallback (6.5+0.5)/1.5=4.667; excursion 2 >= 0.3R -> 0.1R
    assert abs(t["locked_offset"] - 0.1 * 7.0 / 1.5) < 1e-9, t

    # saved state juara (scout+TS+risk) utuh walau cfg sudah switch
    b._load_position_state = lambda: {
        "position_id": "p9", "scout": "awesomeosc",
        "reason": "juara6000-awesomeosc", "risk": 9.0,
        "locked_offset": 2.0, "time_stop_bars": 96,
        "step_lock": True, "lock_style": "ibnu_super",
        "tp_dist": 20.0, "strategy_name": "juara6000"}
    pos, snap = _broker_pos("xau-juara6000-awesomeosc-v1", tp=120.0)
    t = b._tracked_position(pos, datetime.now(WIB) - timedelta(minutes=5), snap)
    assert t["agent_managed"] and t["time_stop_bars"] == 96
    assert t["risk"] == 9.0 and t["strategy_name"] == "juara6000"
    print("PASS adoption comment need + juara lama + saved state")


def test_lock_gates_styles_and_r_super_risk():
    sent = []
    orig = telegram_notify.notify
    telegram_notify.notify = lambda msg: sent.append(msg)
    old_path = bot_mod.POSITION_STATE_PATH
    cases = [  # scout, style, strategy, tp, excursion, locked
        ("premiumdiscount", "R_super", "need_money_for_xau",
         150.0, 13.0, 10.0),   # risk 10: 1.2R trigger -> 1.0R
        ("stochastic", "P3_1.5_0.5", "need_money_for_xau",
         120.0, 6.5, 5.5),
        ("retest", "P4.5_1.5_1", "need_money_for_xau",
         130.0, 6.5, 5.0),
        ("ifvg", "W5_3_0.5", "need_money_for_xau",
         130.0, 12.0, 10.5),
        ("keltnerbo", "ibnu_kecil", "need_money_for_xau",
         120.0, 6.0, 4.0),
        ("keltnerbo", "ibnu_kecil", "juara6000",
         120.0, 6.0, 4.0),     # juara lama tetap jalan
    ]
    try:
        with tempfile.TemporaryDirectory() as d:
            bot_mod.POSITION_STATE_PATH = os.path.join(d, "state.json")
            for scout, style, strat, tp, exc, locked in cases:
                b = make_bot(strat)
                b.position = {
                    "position_id": "dry-run", "side": "buy",
                    "open_price": 100.0, "volume": "0.1", "tp": tp,
                    "sl": 90.0, "scout": scout,
                    "reason": f"{strat}-{scout}", "risk": 10.0,
                    "locked_offset": None, "lock_mode": None,
                    "time_stop_bars": 12, "step_lock": True,
                    "agent_managed": True, "regime": "TREND",
                    "lock_style": style, "tp_dist": tp - 100.0,
                    "fav_max": 0.0, "strategy_name": strat}
                b._maybe_step_lock(100.0 + exc, 100.0 + exc + 0.2)
                assert b.position["locked_offset"] == locked, (
                    scout, style, b.position["locked_offset"])
            # virtual exit style baru
            b = make_bot()
            closed = []
            b._close_position = lambda reason, kind="time": \
                closed.append((reason, kind))
            b.position = {
                "position_id": "dry-run", "side": "buy",
                "open_price": 100.0, "volume": "0.1", "tp": 130.0,
                "sl": 90.0, "scout": "ifvg",
                "reason": "need-money-for-xau-ifvg", "risk": 5.0,
                "locked_offset": 4.5, "lock_mode": "virtual",
                "time_stop_bars": 24, "step_lock": True,
                "agent_managed": True, "regime": "TREND",
                "lock_style": "W5_3_0.5", "tp_dist": 30.0,
                "fav_max": 6.0, "strategy_name": "need_money_for_xau"}
            b._maybe_step_lock(104.4, 104.6)
            assert closed and closed[0][1] == "lock", closed
    finally:
        telegram_notify.notify = orig
        bot_mod.POSITION_STATE_PATH = old_path
    print("PASS lock gates R_super/P/W/ibnu_kecil + virtual exit")


def _deal(amount, when):
    return {"event_time": when.isoformat(),
            "deal": {"profit": {"amount": str(amount)},
                     "position_id": "x"}}


def test_daily_realized_cache_and_target_stop():
    now = datetime.now(WIB)
    deals = [_deal(600, now), _deal(500, now),
             _deal(9999, now - timedelta(days=1))]
    b = make_bot()
    b.client = _Client(deals)
    assert b._daily_realized_usc(now) == 1100.0
    assert b._daily_realized_usc(now) == 1100.0
    assert b.client.deal_calls == 1  # cache, bukan fetch tiap bar
    b._invalidate_daily_realized()
    assert b._daily_realized_usc(now) == 1100.0
    assert b.client.deal_calls == 2
    # scan: daily diteruskan ke evaluate -> targetStop blok entry
    captured = {}
    orig_eval = bot_mod.evaluate_target300_signal
    orig_diag = bot_mod.target300_diagnostics
    diag = {"history": 400, "regime": "TREND",
            "allowed": tuple(SCOUTS), "blocked": (),
            "atr_ratio": 1.0, "width_ratio": 1.0, "adx": 30.0,
            "slope": 0.5}
    for s in SCOUTS:
        diag[s] = diag[s + "_raw"] = diag[s + "_filtered"] = 0
    bot_mod.target300_diagnostics = lambda bars, cfg, daily: diag
    bot_mod.evaluate_target300_signal = (
        lambda bars, bid, ask, spread, cfg, daily_realized_usc=0.0:
        captured.update(daily=daily_realized_usc) or None)
    opened = []
    b._open_signal = lambda s, bar: opened.append(s)
    try:
        b._scan_need_money_for_xau(
            Candle(now, 3600, 3601, 3599, 3600, 100.0), now, 0.2)
    finally:
        bot_mod.evaluate_target300_signal = orig_eval
        bot_mod.target300_diagnostics = orig_diag
    assert captured["daily"] == 1100.0 and not opened
    # fetch gagal tanpa cache -> fail-closed inf
    b2 = make_bot()

    class Boom:
        def get_deals_history(self, *a, **kw):
            raise RuntimeError("api down")
    b2.client = Boom()
    assert b2._daily_realized_usc(now) == float("inf")
    print("PASS daily realized WIB/cache/invalidasi/targetStop")


def test_dispatch_and_time_stop_adopted():
    b = make_bot()
    b.bars = flat_bars(399)
    closed = b.bars[-1]
    b.trades_day = (closed.time + timedelta(minutes=5)).date()
    scanned = []
    b._scan_need_money_for_xau = lambda c, n, s: scanned.append(c)
    b._on_bar_close(closed)
    assert scanned == [closed]
    b.position = {"scout": "unknown", "agent_managed": False,
                  "time_stop_bars": 48}
    assert b._position_time_stop_limit() == 0
    print("PASS dispatch need_money + adopted-unknown no time-stop")


def test_telegram_labels():
    start = telegram_notify.format_start(
        "XAUUSD", 5, 0.1, False, "x", 5.0, 5.5, 0,
        strategy_name="need_money_for_xau")
    for txt in ("NEED MONEY FOR XAU", "PremiumDiscount range100",
                "Stochastic 14,3", "SNRBreakout swing8", "Retest N20",
                "iFVG-full confirm", "KeltnerBO KC20x2",
                "COMPRESSION diblok", "targetStop", "1000 USC",
                "Spread cap $0.60"):
        assert txt in start, txt
    for bad in ("JUARA6000", "ALIGNMENT", "TARGET300", "TERDEKAT"):
        assert bad not in start
    labels = {"premiumdiscount": "PremiumDiscount range100",
              "stochastic": "Stochastic 14,3",
              "snrbreakout": "SNRBreakout swing8",
              "retest": "Retest N20", "ifvg": "iFVG-full confirm",
              "keltnerbo": "KeltnerBO KC20x2"}
    for scout in SCOUTS:
        msg = telegram_notify.format_entry(sig(scout), 0.1,
                                           "XAUUSD", 5)
        assert "NEED MONEY FOR XAU" in msg, scout
        assert labels[scout] in msg, scout
        assert "JUARA6000" not in msg and "TARGET300" not in msg
    # keltnerbo juara lama tidak mislabel
    msg = telegram_notify.format_entry(
        sig("keltnerbo", reason="juara6000-keltnerbo",
            lock="ibnu_kecil"), 0.1, "XAUUSD", 5)
    assert "XAU JUARA6000" in msg and "NEED MONEY" not in msg
    close = telegram_notify.format_close(
        "tutup", "XAUUSD", scout="keltnerbo",
        strategy_name="need_money_for_xau")
    assert "NEED MONEY FOR XAU" in close and "JUARA6000" not in close
    close_j = telegram_notify.format_close(
        "tutup", "XAUUSD", scout="keltnerbo",
        strategy_name="juara6000")
    assert "JUARA6000" in close_j
    for msg in (telegram_notify.format_help("need_money_for_xau"),
                telegram_notify.format_reject(
                    "x", "XAUUSD", strategy_name="need_money_for_xau")):
        assert "NEED MONEY FOR XAU" in msg and "JUARA6000" not in msg
    adopted = telegram_notify.format_adopted_reconstructed(
        "XAUUSD", "buy", 100, 95, 110, 2.0, scout="ifvg",
        strategy_name="need_money_for_xau")
    assert "NEED MONEY FOR XAU" in adopted and "adaptif" not in adopted
    adopted_j = telegram_notify.format_adopted_reconstructed(
        "XAUUSD", "buy", 100, 95, 110, 2.0, scout="awesomeosc",
        strategy_name="juara6000")
    assert "JUARA6000" in adopted_j and "adaptif" not in adopted_j
    print("PASS telegram start/entry/close/help/reject/adopted label")


def test_dashboard_summary_keywords_diag():
    summary = dashboard._strategy_summary(
        "need_money_for_xau", BotConfig().strategy)
    for txt in ("Need Money For XAU", "PremiumDiscount", "iFVG",
                "COMPRESSION diblok", "targetStop 1000"):
        assert txt in summary, txt
    assert "TARGET300" not in summary and "JUARA6000" not in summary
    ident = dashboard._identify_scout_and_reason
    assert ident({}, {"comment":
                      "xau-need-money-for-xau-snrbreakout-v1"})[0] == \
        "snrbreakout"
    assert ident({}, {"comment":
                      "xau-need-money-for-xau-ifvg-v1"})[0] == "ifvg"
    assert ident({"reason": "need-money-for-xau-premiumdiscount"},
                 None)[0] == "premiumdiscount"
    # fixture lama tidak geser
    assert ident({}, {"comment": "xau-agent-ema-smc-fractal-v1"})[0] \
        == "unknown"
    assert ident({"reason": "ema21/55-cross+ema200"}, None)[0] == "ema"
    state = {"strategy_name": "need_money_for_xau",
             "strategy_cfg": BotConfig().strategy,
             "bars": flat_bars(400), "interval": 5,
             "last_bid": 3599.9, "last_ask": 3600.1}
    _, diag = dashboard.build_candles_and_diagnostics(state, [])
    assert diag["available"] and diag["min_history_bars"] == 400
    assert diag["regime"] and diag["gate_allowed"] is not None
    for scout in SCOUTS:
        assert diag[scout + "_side"] == 0, scout
    # fallback state kosong -> default need_money
    _, diag2 = dashboard.build_candles_and_diagnostics(
        {"bars": [], "strategy_cfg": BotConfig().strategy}, [])
    assert diag2["strategy_name"] == "need_money_for_xau"
    print("PASS dashboard summary/keywords/diag/fallback")


def test_chart_brand():
    assert inspect.signature(
        chart_card.render_chart_png).parameters["brand"].default == \
        "NEED MONEY FOR XAU"
    assert bot_mod._brand_for(
        "keltnerbo", "juara6000-keltnerbo", "juara6000") == \
        "XAU JUARA6000"
    assert bot_mod._brand_for(
        "keltnerbo", "need-money-for-xau-keltnerbo",
        "need_money_for_xau") == "NEED MONEY FOR XAU"
    print("PASS chart brand default + juara lama")


if __name__ == "__main__":
    for t in (test_default_whitelist_override_fallback,
              test_agent_managed_and_comment_tag,
              test_adoption_comment_need_and_juara_lama,
              test_lock_gates_styles_and_r_super_risk,
              test_daily_realized_cache_and_target_stop,
              test_dispatch_and_time_stop_adopted,
              test_telegram_labels,
              test_dashboard_summary_keywords_diag,
              test_chart_brand):
        t()
    print("\nAll need-money wiring tests passed.")
