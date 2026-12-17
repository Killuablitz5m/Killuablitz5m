"""Offline tests for _close_position failure handling.

Run:  python test_close.py

A failed or unconfirmed time-stop close must NOT clear the tracked
position or send a "position closed" Telegram: the position is still
open at the broker, so the bot keeps it, retries next bar, and cannot
open a second entry on top of it.
"""
import sys
from datetime import datetime, timezone

sys.path.insert(0, ".")
import bot as bot_mod
from bot import Bot, BotConfig
from exness_client import ExnessApiError

SENT, PHOTOS = [], []
bot_mod.telegram_notify.notify = lambda text: SENT.append(text) or True
bot_mod.telegram_notify.send_photo = (
    lambda png, caption="", filename="x.png": PHOTOS.append(png) or True)


def make_bot(client):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.cfg.dry_run = False
    b.client = client
    b.position = {"position_id": "123", "side": "buy",
                  "open_price": 3700.0, "volume": "0.2",
                  "open_bar_start": datetime(2026, 12, 14, tzinfo=timezone.utc),
                  "tp": 3705.0, "sl": 3694.5}
    b.bars = []
    b.last_bid = b.last_ask = 3698.0
    SENT.clear()
    PHOTOS.clear()
    return b


def test_close_api_error_keeps_position():
    class Failing:
        def close_position(self, pos_id):
            raise ExnessApiError(500, "ERR", "boom")

    b = make_bot(Failing())
    b._close_position("Time stop")
    assert b.position is not None and b.position["position_id"] == "123"
    assert SENT and "POSISI DITUTUP" not in SENT[-1], SENT
    print("PASS close API error keeps position, no false closed notif")


def test_close_unconfirmed_keeps_position():
    class Unconfirmed:
        def close_position(self, pos_id):
            return {"operation_id": "op1"}

        def wait_for_operation(self, op_id, timeout=30):
            return {"status": "rejected"}

    b = make_bot(Unconfirmed())
    b._close_position("Time stop")
    assert b.position is not None
    assert SENT and "POSISI DITUTUP" not in SENT[-1], SENT
    print("PASS unconfirmed close keeps position")


def test_close_confirmed_clears_position():
    class Confirmed:
        def close_position(self, pos_id):
            return {"operation_id": "op1"}

        def wait_for_operation(self, op_id, timeout=30):
            return {"status": "confirmed"}

        def get_deals_history(self, from_dt, to_dt, deal_type="open",
                              instrument=None, limit=200):
            return [{"position_id": "123", "profit": -12.0}]

        def get_account(self):
            return {"balance": 485.30}

    b = make_bot(Confirmed())
    b._close_position("Time stop")
    assert b.position is None
    import time as _time
    for _ in range(100):
        if SENT:
            break
        _time.sleep(0.05)
    assert SENT and "TIME STOP" in SENT[-1], SENT
    assert "PnL: -12.00 USC" in SENT[-1], SENT
    assert "Modal tersisa: 485.30 USC" in SENT[-1], SENT
    print("PASS confirmed close clears position, notifies PnL + balance")


def test_notify_close_tp_sl_titles():
    class Acct:
        def __init__(self, profit):
            self.profit = profit

        def get_deals_history(self, from_dt, to_dt, deal_type="open",
                              instrument=None, limit=200):
            return [{"position_id": "123", "profit": self.profit}]

        def get_account(self):
            return {"settings": {"currency": "USC"}, "balance": 555.30}

    b = make_bot(Acct(58.0))
    b._notify_close("TP / SL kena", "123")
    assert "KENA TP" in SENT[-1] and "+58.00 USC" in SENT[-1], SENT
    assert "Modal tersisa: 555.30 USC" in SENT[-1], SENT

    b = make_bot(Acct(-100.0))
    b._notify_close("TP / SL kena", "123")
    assert "KENA SL" in SENT[-1] and "-100.00 USC" in SENT[-1], SENT
    print("PASS TP/SL close titles with PnL + remaining balance")


TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} close tests passed.")
