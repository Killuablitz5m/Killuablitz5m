"""Offline tests for the read-only KILLUA BLITZ web dashboard.

Run:  python test_dashboard.py
"""
from __future__ import annotations

import json
import os
import sys
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

sys.path.insert(0, ".")

import bot as bot_mod
import dashboard
import telegram_notify
from bot import BOT_COMMENT, Bot, BotConfig
from strategy import Candle, StrategyConfig

WIB = ZoneInfo("Asia/Jakarta")

SECRET_API_KEY = "super-secret-exness-api-key-12345"
SECRET_PRIV_KEY = "deadbeef" * 16
SECRET_TG_TOKEN = "123456:ABC-DEF-secret-telegram-token"
SECRET_DASH_KEY = "my-ultra-secret-dashboard-hmac-key"
FULL_ACCOUNT_ID = "987654321"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _http(url: str, method: str = "GET", headers: dict[str, str] | None = None):
    opener = urllib.request.build_opener(_NoRedirect())
    req = urllib.request.Request(url, method=method, headers=headers or {})
    try:
        with opener.open(req, timeout=5) as resp:
            return resp.status, resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        return e.code, e.headers, e.read()


def _make_bars(n: int = 270, start_price: float = 3680.0, now_utc: datetime | None = None) -> list[Candle]:
    now_utc = now_utc or datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
    t0 = now_utc - timedelta(minutes=5 * n)
    bars = []
    p = start_price
    for i in range(n):
        c = round(p + (0.6 if i % 2 == 0 else -0.35), 2)
        bars.append(
            Candle(
                time=t0 + timedelta(minutes=5 * i),
                open=round(p, 2),
                high=round(max(p, c) + 0.5, 2),
                low=round(min(p, c) - 0.5, 2),
                close=c,
                volume=100 + (i % 5) * 10,
            )
        )
        p = c
    return bars


def _make_bot(client, *, bars: list[Candle] | None = None, dry_run: bool = False) -> Bot:
    b = Bot.__new__(Bot)
    b.cfg = BotConfig(
        api_key=SECRET_API_KEY,
        private_key=SECRET_PRIV_KEY,
        account_id=FULL_ACCOUNT_ID,
        symbol="XAUUSD",
        interval=5,
        dry_run=dry_run,
        strategy_name="ema_smc_fractal",
        strategy=StrategyConfig(fixed_lot=0.1, max_spread_usd=0.60, ema_smc_tp_offset_usd=0.50),
    )
    b.tz = ZoneInfo("UTC")
    b.client = client
    b.bars = bars if bars is not None else _make_bars()
    b.cur = None
    b.last_bid = 3710.00
    b.last_ask = 3710.35
    b.last_tick_at = time.time() - 2.0
    b.last_bar_time = b.bars[-1].time if b.bars else None
    b.position = None
    b.trades_today = 2
    b.started_at = time.time() - 3600
    b.point_digits = 2
    b.vol_min = 0.01
    b.vol_max = 200.0
    b.vol_step = 0.01
    b._lock = threading.Lock()
    b._stop = threading.Event()
    return b


class FakeExnessClient:
    def __init__(self, *, now_utc: datetime | None = None):
        self.now_utc = now_utc or datetime.now(timezone.utc)
        self.account_calls = 0
        self.snapshot_calls = 0
        self.deals_calls: list[tuple] = []

    def get_account(self):
        self.account_calls += 1
        return {
            "settings": {"currency": "USC", "leverage": 2000, "trading_status": "enabled"},
            "state": {"balance": "500.00"},
        }

    def get_snapshot(self):
        self.snapshot_calls += 1
        return {
            "account_state": {
                "balance": "500.00",
                "equity": "520.00",
                "free_margin": "505.00",
                "credit": "0.00",
            },
            "positions": [
                {
                    "position_id": "pos-101",
                    "instrument": "XAUUSD",
                    "direction": "buy",
                    "volume": "0.10",
                    "open_price": "3708.00",
                    "create_time": (self.now_utc - timedelta(minutes=25)).isoformat(),
                    "state": "open",
                }
            ],
            "orders": [
                {
                    "order_id": "ord-sltp-1",
                    "position_id": "pos-101",
                    "order_type": "sltp",
                    "state": "placed",
                    "take_profit_price": "3715.00",
                    "stop_loss_price": "3704.00",
                }
            ],
        }

    def get_deals_history(self, from_dt, to_dt, deal_type="close", instrument=None, limit=200):
        self.deals_calls.append((from_dt, to_dt, deal_type, instrument, limit))
        base = self.now_utc.replace(hour=10, minute=0, second=0, microsecond=0)
        if deal_type == "open":
            return [
                {
                    "event_time": (base - timedelta(days=1, minutes=30)).isoformat(),
                    "deal": {
                        "deal_id": "o1",
                        "position_id": "p-win1",
                        "type": "open",
                        "direction": "sell",
                        "instrument": "XAUUSD",
                        "volume": "0.10",
                        "price": "3700.00",
                        "comment": BOT_COMMENT,
                    },
                },
                {
                    "event_time": (base - timedelta(hours=3)).isoformat(),
                    "deal": {
                        "deal_id": "o2",
                        "position_id": "p-loss1",
                        "type": "open",
                        "direction": "buy",
                        "instrument": "XAUUSD",
                        "volume": "0.10",
                        "price": "3705.00",
                        "scout": "smc",
                        "reason": "choch",
                    },
                },
                {
                    "event_time": (base - timedelta(hours=1)).isoformat(),
                    "deal": {
                        "deal_id": "o3",
                        "position_id": "p-win2",
                        "type": "open",
                        "direction": "buy",
                        "instrument": "XAUUSD",
                        "volume": "0.10",
                        "price": "3702.00",
                        "scout": "ema",
                        "reason": "ema10/20-cross",
                    },
                },
            ]
        return [
            {
                "event_time": (base - timedelta(days=1)).isoformat(),
                "deal": {
                    "deal_id": "c1",
                    "position_id": "p-win1",
                    "type": "close",
                    "direction": "buy",  # close execution side of a SELL position
                    "instrument": "XAUUSD",
                    "volume": "0.10",
                    "price": "3695.00",
                    "profit": {"amount": "50.00", "currency": "USC"},
                    "comment": BOT_COMMENT,
                },
            },
            # Duplicate of c1 across chunk boundary -> must dedupe
            {
                "event_time": (base - timedelta(days=1)).isoformat(),
                "deal": {
                    "deal_id": "c1",
                    "position_id": "p-win1",
                    "type": "close",
                    "direction": "buy",
                    "instrument": "XAUUSD",
                    "volume": "0.10",
                    "price": "3695.00",
                    "profit": {"amount": "50.00", "currency": "USC"},
                    "comment": BOT_COMMENT,
                },
            },
            {
                "event_time": (base - timedelta(hours=2)).isoformat(),
                "deal": {
                    "deal_id": "c2",
                    "position_id": "p-loss1",
                    "type": "close",
                    "direction": "sell",
                    "instrument": "XAUUSD",
                    "volume": "0.10",
                    "price": "3701.00",
                    "profit": {"amount": "-40.00", "currency": "USC"},
                },
            },
            {
                "event_time": (base - timedelta(minutes=20)).isoformat(),
                "deal": {
                    "deal_id": "c3",
                    "position_id": "p-win2",
                    "type": "close",
                    "direction": "sell",
                    "instrument": "XAUUSD",
                    "volume": "0.10",
                    "price": "3708.00",
                    "profit": {"amount": "60.00", "currency": "USC"},
                },
            },
            # Deposit deal that must be excluded from trading PnL
            {
                "event_time": (base - timedelta(days=1)).isoformat(),
                "deal": {
                    "deal_id": "dep-1",
                    "type": "deposit",
                    "profit": {"amount": "1000.00", "currency": "USC"},
                },
            },
        ]


class DashboardTests(unittest.TestCase):
    def _start_server(self, bot_obj, *, preview=False, signing_key=None, cache=None):
        srv = dashboard.DashboardServer(
            ("127.0.0.1", 0),
            bot_obj,
            preview=preview,
            signing_key=signing_key,
            cache=cache,
        )
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        port = srv.server_address[1]
        return srv, f"http://127.0.0.1:{port}"

    def test_auth_magic_link_valid_expired_tampered_and_cookie(self):
        key = dashboard.derive_signing_key(
            dashboard_secret=SECRET_DASH_KEY,
            bot_token=SECRET_TG_TOKEN,
            account_id=FULL_ACCOUNT_ID,
        )
        # Derived key via telegram token + account id differs and never exposes secrets
        derived = dashboard.derive_signing_key(
            dashboard_secret="",
            bot_token=SECRET_TG_TOKEN,
            account_id=FULL_ACCOUNT_ID,
        )
        self.assertNotEqual(key, derived)
        self.assertEqual(len(derived), 32)

        url = dashboard.generate_magic_link(
            account_id=FULL_ACCOUNT_ID,
            bot_token=SECRET_TG_TOKEN,
            dashboard_secret=SECRET_DASH_KEY,
            railway_domain="killuablitz.up.railway.app",
        )
        self.assertIsNotNone(url)
        self.assertTrue(url.startswith("https://killuablitz.up.railway.app/auth/login?token="))
        # Telegram Markdown safety: URL must contain zero underscores
        self.assertNotIn("_", url)
        self.assertNotIn(FULL_ACCOUNT_ID, url)
        self.assertNotIn(SECRET_TG_TOKEN, url)
        self.assertNotIn(SECRET_DASH_KEY, url)

        bot_obj = _make_bot(FakeExnessClient())
        srv, base = self._start_server(bot_obj, signing_key=key)
        try:
            # Public branding mode: unauthenticated / and API are readable,
            # but the account ID must never appear anywhere.
            st, hdrs, body = _http(f"{base}/")
            self.assertEqual(st, 200)
            self.assertIn("KILLUA BLITZ", body.decode("utf-8"))
            self.assertNotIn("ID Akun", body.decode("utf-8"))
            self.assertNotIn(FULL_ACCOUNT_ID, body.decode("utf-8"))
            self.assertNotIn("****4321", body.decode("utf-8"))
            self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")

            st, hdrs, body = _http(f"{base}/api/dashboard")
            self.assertEqual(st, 200)
            self.assertIn("no-store", hdrs.get("Cache-Control", ""))
            public_payload = json.loads(body)
            self.assertNotIn("masked_id", public_payload["account"])
            self.assertNotIn(FULL_ACCOUNT_ID, body.decode("utf-8"))
            self.assertNotIn("****4321", body.decode("utf-8"))

            st, _, body = _http(f"{base}/healthz")
            self.assertEqual(st, 200)
            self.assertEqual(json.loads(body), {"ok": True, "status": "ok"})
            self.assertNotIn(FULL_ACCOUNT_ID, body.decode("utf-8"))

            # Tampered token rejected
            tok = url.split("token=", 1)[1]
            tampered = tok[:-2] + ("aa" if not tok.endswith("aa") else "bb")
            st, _, _ = _http(f"{base}/auth/login?token={tampered}")
            self.assertEqual(st, 401)

            # Expired token rejected
            expired_tok = dashboard.sign_token(
                key, "magic", ttl_seconds=60, account_id=FULL_ACCOUNT_ID, now=time.time() - 120
            )
            st, _, _ = _http(f"{base}/auth/login?token={expired_tok}")
            self.assertEqual(st, 401)

            # Session token cannot be used on /auth/login
            sess_tok = dashboard.sign_token(key, "session", ttl_seconds=3600, account_id=FULL_ACCOUNT_ID)
            st, _, _ = _http(f"{base}/auth/login?token={sess_tok}")
            self.assertEqual(st, 401)

            # Valid login sets HttpOnly SameSite=Lax cookie (+ Secure via X-Forwarded-Proto: https)
            st, hdrs, _ = _http(f"{base}/auth/login?token={tok}", headers={"X-Forwarded-Proto": "https"})
            self.assertEqual(st, 302)
            self.assertEqual(hdrs.get("Location"), "/")
            set_cookie = hdrs.get("Set-Cookie", "")
            self.assertIn(f"{dashboard.COOKIE_NAME}=", set_cookie)
            self.assertIn("HttpOnly", set_cookie)
            self.assertIn("SameSite=Lax", set_cookie)
            self.assertIn("Max-Age=2592000", set_cookie)
            self.assertIn("Secure", set_cookie)

            cookie_pair = set_cookie.split(";", 1)[0]
            st, _, body = _http(f"{base}/", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 200)
            html = body.decode("utf-8")
            self.assertIn("KILLUA BLITZ", html)
            self.assertIn("/assets/app.js", html)

            st, hdrs, body = _http(f"{base}/api/dashboard?range=30", headers={"Cookie": cookie_pair})
            self.assertEqual(st, 200)
            self.assertIn("no-store", hdrs.get("Cache-Control", ""))
            payload = json.loads(body)
            self.assertNotIn("masked_id", payload["account"])
            raw_json = body.decode("utf-8")
            for secret in (FULL_ACCOUNT_ID, SECRET_API_KEY, SECRET_PRIV_KEY, SECRET_TG_TOKEN, SECRET_DASH_KEY):
                self.assertNotIn(secret, raw_json)
                self.assertNotIn(secret, html)
        finally:
            dashboard.stop_dashboard_server(srv)

    def test_write_methods_return_405(self):
        bot_obj = _make_bot(FakeExnessClient())
        srv, base = self._start_server(bot_obj, preview=True)
        try:
            for method in ("POST", "PUT", "PATCH", "DELETE"):
                for path in ("/", "/api/dashboard", "/auth/login", "/healthz"):
                    st, hdrs, body = _http(f"{base}{path}", method=method)
                    self.assertEqual(st, 405, f"{method} {path} expected 405 got {st}")
                    self.assertEqual(hdrs.get("Allow"), "GET, HEAD")
                    self.assertEqual(json.loads(body)["error"], "method_not_allowed")
            # HEAD works
            st, _, body = _http(f"{base}/healthz", method="HEAD")
            self.assertEqual(st, 200)
            self.assertEqual(body, b"")
        finally:
            dashboard.stop_dashboard_server(srv)

    def test_account_masking_derived_values_and_no_fake_zeros(self):
        self.assertEqual(dashboard.mask_account_id("123456789"), "****6789")
        self.assertEqual(dashboard.mask_account_id("42"), "****")
        self.assertEqual(dashboard.mask_account_id(""), "—")

        # Valid derivation
        acct = dashboard.parse_account_info(
            {"settings": {"currency": "USC", "leverage": 2000}},
            {"account_state": {"balance": "500.00", "equity": "525.00", "free_margin": "505.00"}},
            FULL_ACCOUNT_ID,
        )
        self.assertEqual(acct["balance"], 500.0)
        self.assertEqual(acct["used_margin"], 20.0)
        self.assertTrue(acct["used_margin_derived"])
        self.assertAlmostEqual(acct["margin_level"], (525.0 / 20.0) * 100.0, places=4)
        self.assertTrue(acct["margin_level_derived"])
        self.assertEqual(acct["floating_pnl"], 25.0)
        self.assertTrue(acct["floating_pnl_derived"])

        # Missing fields must remain None (never fabricated 0)
        partial = dashboard.parse_account_info(None, {"account_state": {"balance": "400.00"}}, FULL_ACCOUNT_ID)
        self.assertEqual(partial["balance"], 400.0)
        self.assertIsNone(partial["equity"])
        self.assertIsNone(partial["free_margin"])
        self.assertIsNone(partial["used_margin"])
        self.assertIsNone(partial["margin_level"])
        self.assertIsNone(partial["floating_pnl"])

    def test_snapshot_sltp_parsing_bot_enrichment_and_floating_estimate(self):
        now_utc = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
        client = FakeExnessClient(now_utc=now_utc)
        bot_obj = _make_bot(client)
        bot_obj.position = {
            "position_id": "pos-101",
            "side": "buy",
            "open_price": 3708.00,
            "volume": "0.10",
            "open_bar_start": bot_obj.bars[-5].time,
            "open_time": now_utc - timedelta(minutes=25),
            "tp": 3715.00,
            "sl": 3704.00,
            "scout": "ema",
            "reason": "ema10/20-cross",
            "risk": 4.00,
            "time_stop_bars": 0,
            "agent_managed": True,
        }
        state = bot_obj.dashboard_state()
        snap = {
            "open_positions": [
                {
                    "position": {
                        "position_id": "pos-101",
                        "instrument": "XAUUSD",
                        "direction": "buy",
                        "volume": "0.10",
                        "open_price": "3708.00",
                        "create_time": (now_utc - timedelta(minutes=25)).isoformat(),
                        "state": "open",
                    }
                }
            ],
            "orders": [
                {
                    "order_id": "sltp-1",
                    "position_id": "pos-101",
                    "order_type": "sltp",
                    "state": "placed",
                    "take_profit_price": "3715.00",
                    "stop_loss_price": "3704.00",
                }
            ],
        }
        positions = dashboard.parse_open_positions(snap, state, now_utc)
        self.assertEqual(len(positions), 1)
        p = positions[0]
        self.assertEqual(p["tp"], 3715.00)
        self.assertEqual(p["sl"], 3704.00)
        self.assertEqual(p["scout"], "ema")
        self.assertEqual(p["reason"], "ema10/20-cross")
        # Bid=3710.00 vs entry=3708.00 -> +2.00 * 0.10 * 100 = +20.00 USC
        self.assertAlmostEqual(p["floating_pnl"], 20.0, places=4)
        self.assertTrue(p["floating_pnl_estimated"])
        self.assertAlmostEqual(p["dist_to_tp_price"], 5.0, places=4)
        self.assertAlmostEqual(p["dist_to_tp_usc"], 50.0, places=4)
        self.assertAlmostEqual(p["dist_to_sl_price"], 6.0, places=4)
        self.assertAlmostEqual(p["dist_to_sl_usc"], 60.0, places=4)
        self.assertAlmostEqual(p["remaining_rr"], 5.0 / 6.0, places=4)

        # Flat state
        self.assertEqual(dashboard.parse_open_positions({"positions": []}, state, now_utc), [])

    def test_deal_pairing_dedupe_metrics_drawdown_streak_and_wib_calendar(self):
        # 2026-12-20 12:00 UTC = 2026-12-20 19:00 WIB
        now_utc = datetime(2026, 12, 20, 12, 0, tzinfo=timezone.utc)
        client = FakeExnessClient(now_utc=now_utc)
        bot_obj = _make_bot(client)
        cache = dashboard.ExnessDataCache(account_ttl=10.0, deals_ttl=60.0)
        payload = dashboard.build_dashboard_payload(bot_obj, cache, range_days=30, now_utc=now_utc)

        # Verify weekly chunking & limit=200
        self.assertTrue(len(client.deals_calls) >= 4)
        for frm, to, dtype, instr, lim in client.deals_calls:
            self.assertLessEqual((to - frm).days, 7)
            self.assertEqual(lim, 200)

        perf = payload["performance"]
        # Closed trades after dedupe & excluding deposit: +50.0, -40.0, +60.0
        self.assertEqual(perf["trades"], 3)
        self.assertEqual(perf["wins"], 2)
        self.assertEqual(perf["losses"], 1)
        self.assertEqual(perf["breakeven"], 0)
        self.assertAlmostEqual(perf["net_pnl"], 70.0, places=4)
        self.assertAlmostEqual(perf["gross_profit"], 110.0, places=4)
        self.assertAlmostEqual(perf["gross_loss"], 40.0, places=4)
        self.assertAlmostEqual(perf["profit_factor"], 110.0 / 40.0, places=4)
        self.assertAlmostEqual(perf["win_rate"], 200.0 / 3.0, places=4)
        self.assertAlmostEqual(perf["avg_win"], 55.0, places=4)
        self.assertAlmostEqual(perf["avg_loss"], -40.0, places=4)
        self.assertAlmostEqual(perf["expectancy"], 70.0 / 3.0, places=4)
        self.assertAlmostEqual(perf["best_trade"], 60.0, places=4)
        self.assertAlmostEqual(perf["worst_trade"], -40.0, places=4)
        # Equity curve: 0 -> 50 -> 10 (dd=40) -> 70
        self.assertAlmostEqual(perf["max_drawdown"], 40.0, places=4)
        self.assertEqual(perf["current_streak"]["label"], "1W")
        self.assertTrue(payload["equity_curve"]["is_realized_pnl_only"])

        # Breakdowns: BOT_COMMENT must NEVER guess scout -> unknown
        scouts = {x["key"]: x for x in payload["breakdowns"]["by_scout"]}
        self.assertIn("unknown", scouts)
        self.assertEqual(scouts["unknown"]["trades"], 1)
        self.assertEqual(scouts["ema"]["trades"], 1)
        self.assertEqual(scouts["smc"]["trades"], 1)

        sides = {x["key"]: x for x in payload["breakdowns"]["by_side"]}
        self.assertEqual(sides["sell"]["trades"], 1)
        self.assertEqual(sides["buy"]["trades"], 2)

        # Recent trades newest first + paired open/close
        recent = payload["recent_trades"]["items"]
        self.assertEqual(len(recent), 3)
        self.assertEqual(recent[0]["position_id"], "p-win2")
        self.assertEqual(recent[0]["entry_price"], 3702.0)
        self.assertEqual(recent[0]["exit_price"], 3708.0)
        self.assertIsNotNone(recent[0]["open_time_wib"])
        self.assertEqual(recent[2]["scout"], "unknown")

        # WIB day boundary test: 2026-12-19 18:00 UTC == 2026-12-20 01:00 WIB
        wib_trades = dashboard.pair_and_normalize_trades(
            [
                {
                    "event_time": "2026-12-19T18:00:00Z",
                    "deal": {
                        "deal_id": "w1",
                        "position_id": "pw1",
                        "type": "close",
                        "direction": "sell",
                        "instrument": "XAUUSD",
                        "volume": "0.1",
                        "price": "3700.00",
                        "profit": {"amount": "25.00", "currency": "USC"},
                    },
                }
            ],
            [],
        )
        cal = dashboard.build_month_calendar(wib_trades, datetime(2026, 12, 20, 10, 0, tzinfo=WIB))
        day20 = next(d for d in cal["days"] if d["day"] == 20)
        self.assertEqual(day20["trades"], 1)
        self.assertAlmostEqual(day20["pnl"], 25.0, places=4)

    def test_range_validation_caching_and_partial_api_failure(self):
        class FlakyClient(FakeExnessClient):
            def __init__(self):
                super().__init__()
                self.fail_account = True

            def get_account(self):
                self.account_calls += 1
                if self.fail_account:
                    raise RuntimeError("Exness timeout")
                return super().get_account()

        client = FlakyClient()
        bot_obj = _make_bot(client)
        # Force diagnostics failure too via broken bars list entry to prove fail-safe
        bot_obj.bars = _make_bars(270)
        key = dashboard.derive_signing_key(account_id=FULL_ACCOUNT_ID)
        srv, base = self._start_server(
            bot_obj,
            signing_key=key,
            cache=dashboard.ExnessDataCache(account_ttl=10.0, deals_ttl=60.0),
        )
        sess = dashboard.sign_token(key, "session", 3600, account_id=FULL_ACCOUNT_ID)
        hdrs = {"Cookie": f"{dashboard.COOKIE_NAME}={sess}"}
        try:
            # Invalid range -> 400
            for bad in ("0", "-1", "14", "999", "abc"):
                st, _, body = _http(f"{base}/api/dashboard?range={bad}", headers=hdrs)
                self.assertEqual(st, 400, f"range={bad} expected 400")
                self.assertEqual(json.loads(body)["error"], "invalid_range")

            # Partial failure: get_account failed, snapshot & deals succeeded
            st, _, body = _http(f"{base}/api/dashboard?range=7", headers=hdrs)
            self.assertEqual(st, 200)
            p = json.loads(body)
            self.assertTrue(p["source"]["has_errors"])
            self.assertEqual(p["errors"][0]["source"], "account")
            # Balance still recovered from snapshot account_state; snapshot_calls == 1
            self.assertEqual(p["account"]["balance"], 500.0)
            self.assertEqual(client.snapshot_calls, 1)

            # Second request within 10s hits snapshot & deals cache
            deals_before = len(client.deals_calls)
            st, _, _ = _http(f"{base}/api/dashboard?range=7", headers=hdrs)
            self.assertEqual(st, 200)
            self.assertEqual(client.snapshot_calls, 1)
            self.assertEqual(len(client.deals_calls), deals_before)
        finally:
            dashboard.stop_dashboard_server(srv)

    def test_deals_failure_returns_null_not_zero_and_diag_failure_isolated(self):
        class DealsFailClient(FakeExnessClient):
            def get_deals_history(self, *a, **k):
                raise RuntimeError("deals 503")

        bot_obj = _make_bot(DealsFailClient())
        # Corrupt strategy_name/bars diagnostics by monkeypatching temporarily
        orig_diag = dashboard.ema_smc_fractal_diagnostics
        dashboard.ema_smc_fractal_diagnostics = lambda *a, **k: (_ for _ in ()).throw(ValueError("diag boom"))
        try:
            payload = dashboard.build_dashboard_payload(
                bot_obj,
                dashboard.ExnessDataCache(account_ttl=0, deals_ttl=0),
                range_days=30,
            )
            self.assertIsNone(payload["performance"]["net_pnl"])
            self.assertIsNone(payload["performance"]["trades"])
            self.assertTrue(payload["performance"]["unavailable"])
            self.assertFalse(payload["bot"]["diagnostics"]["available"])
            self.assertIn("diag boom", payload["bot"]["diagnostics"]["error"])
            sources = {e["source"] for e in payload["errors"]}
            self.assertIn("deals", sources)
            self.assertIn("diagnostics", sources)
        finally:
            dashboard.ema_smc_fractal_diagnostics = orig_diag

    def test_assets_background_no_external_urls_and_preview_mode(self):
        srv, base = self._start_server(None, preview=True)
        try:
            st, hdrs, body = _http(f"{base}/")
            self.assertEqual(st, 200)
            html = body.decode("utf-8")
            self.assertIn("KILLUA BLITZ", html)
            self.assertNotIn("https://", html)
            self.assertNotIn("http://", html)

            st, hdrs, css = _http(f"{base}/assets/styles.css")
            self.assertEqual(st, 200)
            css_txt = css.decode("utf-8")
            self.assertIn("/assets/killua-dashboard.jpg", css_txt)
            self.assertNotIn("https://", css_txt)
            self.assertNotIn("http://", css_txt)

            st, hdrs, js = _http(f"{base}/assets/app.js")
            self.assertEqual(st, 200)
            js_txt = js.decode("utf-8")
            self.assertNotIn("https://", js_txt)
            self.assertNotIn("http://", js_txt)

            for asset in ("motion.js", "vendor/gsap.min.js", "vendor/ScrollTrigger.min.js", "vendor/lenis.min.js"):
                st, hdrs, body = _http(f"{base}/assets/{asset}")
                self.assertEqual(st, 200, asset)
                self.assertGreater(len(body), 1000, asset)

            st, hdrs, img = _http(f"{base}/assets/killua-dashboard.jpg")
            self.assertEqual(st, 200)
            self.assertEqual(hdrs.get("Content-Type"), "image/jpeg")
            self.assertTrue(img.startswith(b"\xff\xd8\xff"))

            st, _, body = _http(f"{base}/api/dashboard?range=30")
            self.assertEqual(st, 200)
            preview = json.loads(body)
            self.assertTrue(preview["is_preview"])
            self.assertEqual(preview["preview_banner"], "PREVIEW — DATA CONTOH")
            self.assertGreater(len(preview["candles"]["items"]), 50)
        finally:
            dashboard.stop_dashboard_server(srv)

    def test_auth_hardening_one_time_magic_account_match_and_no_predictable_key(self):
        fallback = dashboard.derive_signing_key(
            dashboard_secret="", bot_token="", account_id=FULL_ACCOUNT_ID
        )
        predictable = dashboard.hashlib.sha256(
            f"kb-dash-acct-fallback:{FULL_ACCOUNT_ID}".encode("utf-8")
        ).digest()
        self.assertNotEqual(fallback, predictable)

        key = dashboard.derive_signing_key(dashboard_secret=SECRET_DASH_KEY)
        bot_obj = _make_bot(FakeExnessClient())
        srv, base = self._start_server(bot_obj, signing_key=key)
        try:
            magic = dashboard.sign_token(key, "magic", 600, account_id=FULL_ACCOUNT_ID)
            # HEAD (link scanners) must not consume the one-time link.
            st, _, _ = _http(f"{base}/auth/login?token={magic}", method="HEAD")
            self.assertEqual(st, 200)
            st, hdrs, _ = _http(f"{base}/auth/login?token={magic}")
            self.assertEqual(st, 302)
            self.assertIn(dashboard.COOKIE_NAME, hdrs.get("Set-Cookie", ""))
            # Replaying the same magic link is rejected.
            st, _, _ = _http(f"{base}/auth/login?token={magic}")
            self.assertEqual(st, 401)

            # A validly signed token for another account is rejected.
            other_magic = dashboard.sign_token(key, "magic", 600, account_id="111122223333")
            st, _, _ = _http(f"{base}/auth/login?token={other_magic}")
            self.assertEqual(st, 401)
            other_session = dashboard.sign_token(key, "session", 3600, account_id="111122223333")
            old_public = os.environ.get("DASHBOARD_PUBLIC")
            os.environ["DASHBOARD_PUBLIC"] = "false"
            try:
                st, _, _ = _http(
                    f"{base}/api/dashboard",
                    headers={"Cookie": f"{dashboard.COOKIE_NAME}={other_session}"},
                )
                self.assertEqual(st, 401)
                st, _, body = _http(f"{base}/")
                self.assertIn("Dashboard Terkunci", body.decode("utf-8"))
            finally:
                if old_public is None:
                    os.environ.pop("DASHBOARD_PUBLIC", None)
                else:
                    os.environ["DASHBOARD_PUBLIC"] = old_public
        finally:
            dashboard.stop_dashboard_server(srv)

    def test_deals_full_page_splits_window_and_cache_single_flight(self):
        start = datetime(2026, 12, 13, tzinfo=timezone.utc)
        end = start + timedelta(days=7)
        all_deals = []
        for i in range(250):
            ts = start + timedelta(minutes=11 * i)
            all_deals.append({
                "event_time": ts.isoformat(),
                "deal": {
                    "deal_id": f"d{i}",
                    "position_id": f"p{i}",
                    "type": "close",
                    "profit": {"amount": "1.00", "currency": "USC"},
                },
            })

        class DenseClient:
            def __init__(self):
                self.calls = 0

            def get_deals_history(self, from_dt, to_dt, deal_type="close", instrument=None, limit=200):
                self.calls += 1
                rows = [
                    d for d in all_deals
                    if from_dt <= datetime.fromisoformat(d["event_time"]) < to_dt
                ]
                return rows[:limit]

        dense = DenseClient()
        deals, errors, ok = dashboard._fetch_deals_chunked(dense, start, end, "close")
        self.assertTrue(ok)
        self.assertEqual(errors, [])
        self.assertEqual(len(deals), 250)
        self.assertGreater(dense.calls, 1)

        class SlowClient(FakeExnessClient):
            def get_account(self):
                time.sleep(0.15)
                return super().get_account()

            def get_snapshot(self):
                time.sleep(0.15)
                return super().get_snapshot()

        slow = SlowClient()
        cache = dashboard.ExnessDataCache(account_ttl=10.0, deals_ttl=60.0)
        threads = [
            threading.Thread(target=cache.get_account_and_snapshot, args=(slow,))
            for _ in range(8)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=5)
        self.assertEqual(slow.account_calls, 1)
        self.assertEqual(slow.snapshot_calls, 1)

    def test_weekend_chart_fallback_invalid_deals_split_and_free_margin(self):
        now = datetime(2026, 12, 20, 5, 18, tzinfo=WIB).astimezone(timezone.utc)

        class WeekendClient(FakeExnessClient):
            def get_snapshot(self):
                return {
                    "account_state": {"balance": "1202.80", "equity": "1202.80", "used_margin": "0.00"},
                    "positions": [], "orders": [],
                }

            def get_candles(self, instrument, timeframe, from_dt, to_dt=None, price_type="both"):
                # Friday close ~24h ago; only wider windows contain bars.
                if (to_dt - from_dt) < timedelta(hours=40):
                    return []
                bars = _make_bars(300, now_utc=now - timedelta(hours=24))
                return [
                    {
                        "time": b.time.isoformat(),
                        "bid": {"open": b.open, "high": b.high, "low": b.low, "close": b.close},
                        "ask": {"open": b.open + 0.35, "high": b.high + 0.35, "low": b.low + 0.35, "close": b.close + 0.35},
                        "volume": b.volume,
                    }
                    for b in bars if from_dt <= b.time <= to_dt
                ]

            def get_deals_history(self, from_dt, to_dt, deal_type="close", instrument=None, limit=200):
                if (to_dt - from_dt) >= timedelta(days=7):
                    raise RuntimeError("Exness API error HTTP 400 code=3004: REQUEST_INVALID_TIME_RANGE")
                return super().get_deals_history(from_dt, to_dt, deal_type, instrument, limit)

        client = WeekendClient(now_utc=now)
        b = _make_bot(client, bars=[])
        b.last_bid = None
        b.last_ask = None
        b.last_tick_at = 0.0
        b.last_bar_time = None
        payload = dashboard.build_dashboard_payload(b, dashboard.ExnessDataCache(), range_days=30, now_utc=now)
        self.assertEqual(payload["candles"]["count"], 120)
        self.assertEqual(payload["market"]["freshness"], "closed")
        self.assertIsNotNone(payload["market"]["bid"])
        self.assertIsNotNone(payload["market"]["ask"])
        self.assertEqual(payload["errors"], [])
        self.assertEqual(payload["account"]["free_margin"], 1202.80)
        self.assertTrue(payload["account"]["free_margin_derived"])

    def test_telegram_dashboard_command_owner_only(self):
        sent = []
        orig_notify = telegram_notify.notify
        orig_chat = telegram_notify.CHAT_ID
        orig_tok = telegram_notify.TOKEN
        orig_domain = os.environ.get("RAILWAY_PUBLIC_DOMAIN")
        orig_pub = os.environ.get("DASHBOARD_PUBLIC_URL")
        try:
            telegram_notify.notify = lambda text: sent.append(text) or True
            telegram_notify.CHAT_ID = "777"
            telegram_notify.TOKEN = SECRET_TG_TOKEN
            os.environ["RAILWAY_PUBLIC_DOMAIN"] = "bot-demo.up.railway.app"
            os.environ.pop("DASHBOARD_PUBLIC_URL", None)

            b = _make_bot(FakeExnessClient())
            b.cfg.dashboard_public_url = ""
            # Non-owner ignored
            b._handle_telegram_update({"message": {"chat": {"id": 888}, "text": "/dashboard"}})
            self.assertEqual(sent, [])

            # Owner receives public branding link
            b._handle_telegram_update({"message": {"chat": {"id": 777}, "text": "/dashboard"}})
            self.assertEqual(len(sent), 1)
            self.assertIn("https://bot-demo.up.railway.app", sent[0])
            self.assertIn("DASHBOARD PUBLIC", sent[0])
            self.assertIn("boleh dibagikan", sent[0])
            self.assertNotIn(FULL_ACCOUNT_ID, sent[0])
            self.assertNotIn(SECRET_TG_TOKEN, sent[0])
        finally:
            telegram_notify.notify = orig_notify
            telegram_notify.CHAT_ID = orig_chat
            telegram_notify.TOKEN = orig_tok
            if orig_domain is None:
                os.environ.pop("RAILWAY_PUBLIC_DOMAIN", None)
            else:
                os.environ["RAILWAY_PUBLIC_DOMAIN"] = orig_domain
            if orig_pub is None:
                os.environ.pop("DASHBOARD_PUBLIC_URL", None)
            else:
                os.environ["DASHBOARD_PUBLIC_URL"] = orig_pub


if __name__ == "__main__":
    unittest.main(verbosity=2)
