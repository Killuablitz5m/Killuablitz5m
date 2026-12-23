"""Regression tests for the 2026-12-23 false-close incident.

RangeBreakout SELL opened 20:40:02 WIB; the 20:40:03 snapshot did
not contain it yet (broker lag), reconcile declared an SL close,
notified a phantom -65.5 USC PnL from an older deal, wiped the
saved state, then re-adopted the still-open position as unknown
with step-lock/time-stop OFF.

Run:  python test_reconcile_false_close.py
"""
import sys
import threading
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")
import bot as bot_mod
from bot import Bot, BotConfig

SENT = []
bot_mod.telegram_notify.notify = lambda text: SENT.append(text) or True
bot_mod.telegram_notify.send_photo = (
    lambda png, caption="", filename="x.png": True)

OPEN_TIME = datetime(2026, 12, 23, 13, 40, 2, tzinfo=timezone.utc)
POS = {"position_id": "4875437", "instrument": "XAUUSD",
       "state": "open", "direction": "sell", "open_price": 3593.976,
       "volume": "0.1", "create_time": OPEN_TIME.isoformat()}
# No comment field: the live snapshot apparently does not carry it,
# which is why comment-gated reconstruction never fired.
SLTP = {"order_type": "sltp", "position_id": "4875437",
        "order_id": "10178194", "state": "placed",
        "take_profit_price": 3555.205, "stop_loss_price": 3603.891}


class Client:
    def __init__(self, snapshots, deals=None):
        self.snapshots = list(snapshots)
        self.deals = deals or []

    def get_snapshot(self):
        return self.snapshots.pop(0) if len(self.snapshots) > 1 \
            else self.snapshots[0]

    def get_deals_history(self, from_dt, to_dt, deal_type="close",
                          instrument=None, limit=200):
        return list(self.deals)

    def get_account(self):
        return {"balance": 711.70}


def snap_with():
    return {"positions": [dict(POS)], "orders": [dict(SLTP)]}


def snap_empty():
    return {"positions": [], "orders": []}


def make_bot(client):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.cfg.dry_run = False
    b.cfg.strategy_name = "juara6000"
    b.client = client
    b.tz = ZoneInfo("Asia/Jakarta")
    b._lock = threading.Lock()
    b.bars = []
    b.cur = {"time": OPEN_TIME}
    b.last_bar_time = OPEN_TIME
    b.last_bid = b.last_ask = 3594.0
    b.last_exit_bar = None
    b._missing_snapshot_count = 0
    b._last_agent_position = None
    b.position = {
        "position_id": "4875437", "side": "sell",
        "open_price": 3594.05, "volume": "0.1",
        "open_bar_start": OPEN_TIME, "open_time": OPEN_TIME,
        "tp": 3555.20, "sl": 3603.89, "scout": "rangebreakout",
        "reason": "juara6000-rangebreakout", "risk": 9.84,
        "locked_offset": None, "lock_mode": None,
        "sltp_order_id": "10178194", "time_stop_bars": 48,
        "step_lock": True, "regime": "SIDEWAYS",
        "lock_style": "ibnu_super", "tp_dist": 38.85,
        "fav_max": 0.0, "atr": 3.93, "agent_managed": True}
    b._save_position_state = lambda: None
    SENT.clear()
    return b


def test_single_missing_snapshot_keeps_position_and_lock():
    # Old deal from a previous trade must not confirm the close.
    old_deal = {"position_id": "999", "profit": -65.5,
                "event_time": (OPEN_TIME - timedelta(hours=1)).isoformat()}
    b = make_bot(Client([snap_empty(), snap_with()], deals=[old_deal]))
    b.reconcile_snapshot()          # 20:40:03 lagging snapshot
    assert b.position is not None, "false close on one missing snapshot"
    assert b.position["agent_managed"] and b.position["step_lock"]
    assert not SENT, SENT
    b.reconcile_snapshot()          # position visible again
    assert b.position["position_id"] == "4875437"
    assert b._missing_snapshot_count == 0
    print("PASS 1 snapshot hilang = belum close, lock tetap jalan")


def test_three_missing_snapshots_declare_close():
    b = make_bot(Client([snap_empty()], deals=[]))
    b._notify_close_async = lambda *a, **k: SENT.append("close")
    for _ in range(bot_mod.MISSING_SNAPSHOT_LIMIT - 1):
        b.reconcile_snapshot()
        assert b.position is not None
    b.reconcile_snapshot()
    assert b.position is None and SENT == ["close"]
    print("PASS 3 snapshot hilang berturut = close diyakini")


def test_matching_close_deal_confirms_immediately():
    deal = {"position_id": "4875437", "profit": -98.4,
            "event_time": (OPEN_TIME + timedelta(minutes=3)).isoformat()}
    b = make_bot(Client([snap_empty()], deals=[deal]))
    b._notify_close_async = lambda *a, **k: SENT.append("close")
    b.reconcile_snapshot()
    assert b.position is None and SENT == ["close"]
    print("PASS close deal cocok = close langsung terkonfirmasi")


def test_reappearing_position_restores_agent_management():
    b = make_bot(Client([snap_empty()], deals=[]))
    b._notify_close_async = lambda *a, **k: None
    for _ in range(bot_mod.MISSING_SNAPSHOT_LIMIT):
        b.reconcile_snapshot()
    assert b.position is None
    b.client = Client([snap_with()])
    b.reconcile_snapshot()          # same id reappears, no comment
    assert b.position is not None
    assert b.position["agent_managed"], b.position
    assert b.position["scout"] == "rangebreakout"
    assert b.position["step_lock"]
    assert b.position["lock_style"] == "ibnu_super"
    assert b.position["time_stop_bars"] == 48
    print("PASS posisi muncul lagi = management pulih, bukan unknown")


def test_phantom_pnl_fallback_rejects_old_deal():
    old_deal = {"position_id": "999", "profit": -65.5,
                "event_time": (OPEN_TIME - timedelta(hours=2)).isoformat()}
    b = make_bot(Client([], deals=[old_deal]))
    info = b._fetch_close_info("4875437", attempts=1,
                               position=b.position)
    assert info["pnl_usc"] is None, info
    print("PASS deal lama sebelum entry tidak jadi phantom PnL")


def test_fallback_accepts_deal_after_open_for_operation_id():
    deal = {"position_id": "555", "profit": 42.0,
            "event_time": (OPEN_TIME + timedelta(minutes=9)).isoformat()}
    b = make_bot(Client([], deals=[deal]))
    info = b._fetch_close_info("operation-xyz", attempts=1,
                               position=b.position)
    assert info["pnl_usc"] == 42.0, info
    print("PASS fallback tetap jalan untuk deal sesudah entry")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} false-close regression tests passed.")
