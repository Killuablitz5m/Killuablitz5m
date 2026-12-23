"""Offline tests: Telegram commands, chart/PnL card, wallpaper,
robust close notification (string numbers, deal lag, TP/SL fallback).

Run:  python test_telegram.py
"""
import io
import os
import sys
import tempfile
import threading
import time
from datetime import datetime, timedelta, timezone

sys.path.insert(0, ".")
import bot as bot_mod
import chart_card
import telegram_notify
from bot import Bot, BotConfig, _find_number
from strategy import Candle

SENT, PHOTOS = [], []
telegram_notify.notify = lambda text: SENT.append(text) or True
telegram_notify.send_photo = (
    lambda png, caption="", filename="x.png":
    PHOTOS.append((png, caption)) or True)
telegram_notify.CHAT_ID = "999"
telegram_notify.TOKEN = "test-token"


def make_bars(n=48, start=3680.0):
    bars, price = [], start
    t0 = datetime(2026, 12, 17, 13, 0, tzinfo=timezone.utc)
    for i in range(n):
        o = price
        c = o + (1.2 if i % 3 else -0.8)
        bars.append(Candle(time=t0 + timedelta(minutes=5 * i), open=o,
                           high=max(o, c) + 0.6, low=min(o, c) - 0.6,
                           close=c, volume=100))
        price = c
    return bars


def make_bot(client=None):
    b = Bot.__new__(Bot)
    b.cfg = BotConfig()
    b.cfg.dry_run = False
    b.client = client
    b.position = None
    b.bars = make_bars()
    b.last_bid, b.last_ask = 3677.0, 3677.3
    b.trades_today = 2
    b.started_at = time.time() - 600
    b.last_bar_time = b.bars[-1].time
    b._lock = threading.Lock()
    b._stop = threading.Event()
    from zoneinfo import ZoneInfo
    b.tz = ZoneInfo("UTC")
    SENT.clear()
    PHOTOS.clear()
    return b


def test_find_number_parses_strings():
    # Regression: live Exness payloads carry numbers as strings; the
    # old int/float-only parser dropped PnL + balance from close
    # notifications (2026-12-17 SELL screenshot).
    assert _find_number({"balance": "571.90"}, ("balance",)) == 571.90
    assert _find_number({"a": {"profit": "-55.00"}}, ("profit",)) == -55.0
    assert _find_number({"balance": "n/a"}, ("balance",)) is None
    print("PASS _find_number parses numeric strings")


def test_chart_and_pnl_card_png():
    png = chart_card.render_chart_png(
        make_bars(), side="sell", entry=3681.96, tp=3676.96,
        sl=3687.46, last_price=3677.0, title="KENA TP")
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 5000
    card = chart_card.render_pnl_card_png(
        50.0, kind="tp", side="sell", lot=0.1, entry=3681.96,
        exit_price=3676.96, balance_usc=621.90, duration_min=10)
    assert card[:8] == b"\x89PNG\r\n\x1a\n" and len(card) > 5000
    print("PASS chart + PnL card render to PNG")


def test_wallpaper_roundtrip():
    from PIL import Image
    src = io.BytesIO()
    Image.new("RGB", (800, 600), (30, 60, 120)).save(src, format="PNG")
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "wp.jpg")
        w, h = chart_card.save_wallpaper(src.getvalue(), path)
        assert (w, h) == (800, 600) and os.path.exists(path)
        card = chart_card.render_pnl_card_png(
            -55.0, kind="sl", side="buy", lot=0.1,
            wallpaper_path=path)
        assert card[:8] == b"\x89PNG\r\n\x1a\n"
        try:
            chart_card.save_wallpaper(b"not an image", path)
            raise AssertionError("should reject non-image")
        except Exception:
            pass
    print("PASS wallpaper save + card with wallpaper + reject junk")


def test_close_fallback_kind_and_estimate():
    """Deal history empty (lag / id mismatch): title must still be
    KENA TP from exit-vs-TP proximity, PnL estimated, balance read
    from string payload, chart + card photos sent."""
    class Client:
        def get_deals_history(self, *a, **k):
            return []

        def get_account(self):
            return {"balance": "621.90", "equity": "621.90"}

    b = make_bot(Client())
    pos = {"position_id": "op-123", "side": "sell",
           "open_price": 3681.96, "volume": "0.1",
           "open_bar_start": datetime(2026, 12, 17, 13, 35,
                                      tzinfo=timezone.utc),
           "tp": 3676.96, "sl": 3687.46}
    b.last_bid = 3676.90
    # attempts=1 via monkeypatch to keep the test fast
    orig = b._fetch_close_info
    b._fetch_close_info = lambda pid, attempts=5, position=None: orig(pid, attempts=1, position=position)
    b._notify_close("TP / SL kena (posisi tutup oleh server)",
                    "op-123", position=pos)
    assert SENT and "KENA TP" in SENT[-1], SENT
    assert "PnL: +50.60 USC" in SENT[-1] and "estimasi" in SENT[-1], SENT
    assert "Modal tersisa: 621.90 USC" in SENT[-1], SENT
    assert len(PHOTOS) == 2, PHOTOS  # chart + PnL card
    print("PASS close fallback: KENA TP + estimated PnL + balance + photos")


def test_close_deal_string_profit():
    class Client:
        def get_deals_history(self, *a, **k):
            return [{"position_id": "123", "profit": "-55.00",
                     "close_price": "3687.46"}]

        def get_account(self):
            return {"balance": "516.90"}

    b = make_bot(Client())
    pos = {"position_id": "123", "side": "sell", "open_price": 3681.96,
           "volume": "0.1", "tp": 3676.96, "sl": 3687.46,
           "open_bar_start": datetime(2026, 12, 17, 13, 35,
                                      tzinfo=timezone.utc)}
    b._notify_close("TP / SL kena", "123", position=pos)
    assert "KENA SL" in SENT[-1] and "-55.00 USC" in SENT[-1], SENT
    assert "estimasi" not in SENT[-1], SENT
    print("PASS close deal with string profit -> KENA SL, real PnL")


def test_commands_owner_only_and_status():
    b = make_bot()
    # non-owner ignored
    b._handle_telegram_update({"message": {
        "chat": {"id": 12345}, "text": "/status"}})
    assert not SENT
    # owner /status, /posisi (flat), /help
    for cmd in ("/status", "/posisi", "/help"):
        b._handle_telegram_update({"message": {
            "chat": {"id": 999}, "text": cmd}})
    assert "STATUS BOT" in SENT[0] and "Spread $0.30" in SENT[0], SENT
    assert "Tidak ada posisi" in SENT[1], SENT
    assert "/wallpaper" in SENT[2], SENT
    print("PASS commands owner-only, /status /posisi /help")


def test_command_posisi_and_saldo_and_pnl():
    class Client:
        def get_account(self):
            return {"balance": "571.90", "equity": "581.90",
                    "free_margin": "560.00"}

        def get_deals_history(self, *a, **k):
            return [{"profit": "50.00"}, {"profit": "-55.00"},
                    {"profit": "50.00"}]

    b = make_bot(Client())
    b.position = {"position_id": "1", "side": "sell",
                  "open_price": 3681.96, "volume": "0.1",
                  "tp": 3676.96, "sl": 3687.46,
                  "open_bar_start": b.bars[-3].time}
    b.last_bid, b.last_ask = 3677.0, 3677.3
    for cmd in ("/posisi", "/saldo", "/pnl"):
        b._handle_telegram_update({"message": {
            "chat": {"id": 999}, "text": cmd}})
    assert "SELL XAUUSD" in SENT[0] and "Floating PnL: +46.60" in SENT[0], SENT
    assert "Balance: 571.90 USC" in SENT[1], SENT
    assert "Total: +45.00 USC" in SENT[2], SENT
    assert PHOTOS, "pnl card photo expected"
    print("PASS /posisi floating, /saldo, /pnl + card")


def test_photo_sets_wallpaper():
    from PIL import Image
    src = io.BytesIO()
    Image.new("RGB", (600, 900), (90, 30, 30)).save(src, format="JPEG")
    telegram_notify.download_file = lambda fid: src.getvalue()
    with tempfile.TemporaryDirectory() as td:
        path = os.path.join(td, "pnl_wallpaper.jpg")
        old = bot_mod.WALLPAPER_PATH
        bot_mod.WALLPAPER_PATH = path
        try:
            b = make_bot()
            b._handle_telegram_update({"message": {
                "chat": {"id": 999}, "caption": "/wallpaper",
                "photo": [{"file_id": "small"}, {"file_id": "big"}]}})
            assert os.path.exists(path)
            assert any("kepasang" in s for s in SENT), SENT
            assert PHOTOS, "preview card expected"
            # reset
            b._handle_telegram_update({"message": {
                "chat": {"id": 999}, "text": "/wallpaper reset"}})
            assert not os.path.exists(path)
        finally:
            bot_mod.WALLPAPER_PATH = old
    print("PASS photo -> wallpaper + preview, /wallpaper reset")



def test_profit_calendar_render_and_grouping():
    daily = {1: {"pnl": 100.0, "trades": 2}, 2: {"pnl": -55.0, "trades": 1},
             17: {"pnl": 50.0, "trades": 1}}
    png = chart_card.render_profit_calendar_png(2026, 12, daily)
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and len(png) > 8000

    class Client:
        def __init__(self):
            self.calls = 0

        def get_deals_history(self, *a, **k):
            self.calls += 1
            if self.calls > 1:  # weekly chunks after the first: empty
                return []
            return [
                # 2026-12-17 20:45 WIB = 13:45 UTC, string profit
                {"profit": "50.00", "close_time": "2026-12-17T13:45:00Z"},
                {"profit": -55.0, "close_time": "2026-12-17T15:00:00Z"},
                # 2026-12-18 01:00 WIB = 2026-12-17 18:00 UTC -> day 18 WIB
                {"profit": "100.00", "timestamp": 1797526800},
                {"profit": "10.00"},  # no date -> unassigned
            ]

    b = make_bot(Client())
    daily2, unassigned = b._daily_pnl(2026, 12)
    assert daily2[17] == {"pnl": -5.0, "trades": 2}, daily2
    assert daily2[18] == {"pnl": 100.0, "trades": 1}, daily2
    assert unassigned == 1
    print("PASS profit calendar render + WIB day grouping")


def test_kalender_command():
    class Client:
        def get_deals_history(self, *a, **k):
            return [{"profit": "50.00",
                     "close_time": "2026-12-17T13:45:00Z"}]

    b = make_bot(Client())
    b._handle_telegram_update({"message": {
        "chat": {"id": 999}, "text": "/kalender 2026-12"}})
    assert SENT and "PROFIT CALENDAR" in SENT[-1], SENT
    assert "+50.00 USC" in SENT[-1], SENT
    assert PHOTOS, "calendar photo expected"
    b._handle_telegram_update({"message": {
        "chat": {"id": 999}, "text": "/kalender ngawur"}})
    assert "Formatnya" in SENT[-1], SENT
    print("PASS /kalender command + bad-arg message")


def test_calendar_fetch_chunks_long_range():
    # Regression 2026-12-18: live /kalender was empty for a 17-day
    # range with limit=1000. The fetch must chunk weekly, limit=200.
    calls = []

    class Client:
        def get_deals_history(self, frm, to, deal_type="open",
                              instrument=None, limit=200):
            calls.append((frm, to, limit))
            if (to - frm).days > 7 or limit != 200:
                return []
            if frm.day <= 17 <= to.day or (frm.month == 12 and to.day >= 17
                                           and frm.day <= 17):
                return [{"id": "d1", "profit": "50.00",
                         "close_time": "2026-12-17T13:45:00Z"}]
            return []

    b = make_bot(Client())
    daily, unassigned = b._daily_pnl(2026, 12)
    # history floor: first fetch starts 15 Dec 2026 (user request)
    assert calls[0][0].day == 15 and calls[0][0].month == 12, calls
    assert all((to - frm).days <= 7 and lim == 200
               for frm, to, lim in calls), calls
    assert daily == {17: {"pnl": 50.0, "trades": 1}}, daily
    assert unassigned == 0
    # with an earlier floor the month stitches weekly chunks
    from zoneinfo import ZoneInfo
    old = bot_mod.HISTORY_START
    bot_mod.HISTORY_START = datetime(2026, 12, 1,
                                     tzinfo=ZoneInfo("Asia/Jakarta"))
    try:
        calls.clear()
        daily, _ = b._daily_pnl(2026, 12)
        assert len(calls) >= 3, calls
        assert daily == {17: {"pnl": 50.0, "trades": 1}}, daily
    finally:
        bot_mod.HISTORY_START = old
    print("PASS calendar fetch chunks weekly + dedupes + 15 Dec floor")


def test_real_exness_deal_schema():
    # Regression 2026-12-18: live /kalender empty because history
    # items are {event_time, deal:{profit:{amount,currency}}} and the
    # parser expected a flat numeric profit.
    item = {"event_time": "2026-12-17T13:45:31Z",
            "deal": {"deal_id": "9001", "position_id": "7001",
                     "type": "close", "direction": "buy",
                     "instrument": "XAUUSD", "volume": "0.1",
                     "price": "3676.96",
                     "profit": {"amount": "50.00", "currency": "USC"},
                     "create_time": "2026-12-17T13:45:31Z",
                     "commission": "0"}}
    assert Bot._deal_profit(item) == 50.0
    assert Bot._deal_position_id(item) == "7001"
    dt = Bot._deal_time(item)
    assert dt is not None and dt.hour == 13 and dt.day == 17, dt

    class Client:
        def get_deals_history(self, *a, **k):
            return [item]

    b = make_bot(Client())
    daily, unassigned = b._daily_pnl(2026, 12)
    assert daily == {17: {"pnl": 50.0, "trades": 1}}, daily
    assert unassigned == 0
    print("PASS real Exness deal schema {event_time, deal.profit.amount}")

TESTS = [v for k, v in sorted(globals().items())
         if k.startswith("test_") and callable(v)]

if __name__ == "__main__":
    for t in TESTS:
        t()
    print(f"\nAll {len(TESTS)} telegram tests passed.")

