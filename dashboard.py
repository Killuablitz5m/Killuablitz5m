"""Read-only web dashboard for the Exness XAUUSD trading bot.

Stdlib-only HTTP server, public read-only branding dashboard (account ID
never exposed), optional Telegram magic-link auth, Exness read cache,
defensive parsing, Indonesian analytics, and local preview mode.
"""
from __future__ import annotations

import argparse
import base64
import binascii
import calendar as py_calendar
import hashlib
import hmac
import http.cookies
import json
import logging
import math
import os
import secrets
import sys
import threading
import time
import urllib.parse
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from strategy import (
    Candle,
    StrategyConfig,
    adaptif_diagnostics,
    agent_diagnostics,
    atr_wilder,
    bars_since_open,
    ema_series,
    ema_smc_diagnostics,
    ema_smc_fractal_diagnostics,
    snr_vwap_diagnostics,
)
from juara_strategy import juara_diagnostics
from target300_strategy import (TARGET300_MIN_HISTORY,
                                TARGET300_SCOUT_NAMES,
                                target300_diagnostics)

_JUARA_DIAG_CACHE = {}
_NEED_DIAG_CACHE = {}

log = logging.getLogger("xau-sweep.dashboard")

WIB = ZoneInfo("Asia/Jakarta")
BASE_DIR = Path(__file__).resolve().parent
ASSETS_DIR = BASE_DIR / "assets"
DASHBOARD_ASSETS_DIR = BASE_DIR / "dashboard_assets"

COOKIE_NAME = "kb_dash_session"
MAGIC_TTL_SECONDS = 600          # 10 minutes
SESSION_TTL_SECONDS = 30 * 86400 # 30 days
ACCOUNT_CACHE_TTL = 10.0         # ~10s account + snapshot cache
DEALS_CACHE_TTL = 60.0           # ~60s deals history cache
CANDLES_CACHE_TTL = 60.0         # ~60s candle-history fallback cache
ALLOWED_RANGES = {1, 7, 30, 90}

MONTHS_ID = [
    "", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
    "Juli", "Agustus", "September", "Oktober", "November", "Desember",
]
MONTHS_SHORT_ID = [
    "", "Jan", "Feb", "Mar", "Apr", "Mei", "Jun",
    "Jul", "Agu", "Sep", "Okt", "Nov", "Des",
]

NON_TRADE_TYPES = {
    "deposit", "withdrawal", "withdraw", "balance", "credit",
    "transfer", "correction", "charge", "rebate", "bonus",
}

SCOUT_KEYWORDS = (
    ("premiumdiscount", "premiumdiscount"),
    ("stochastic", "stochastic"),
    ("snrbreakout", "snrbreakout"),
    ("retest", "retest"),
    ("ifvg", "ifvg"),
    ("awesomeosc", "awesomeosc"),
    ("keltnerbo", "keltnerbo"),
    ("rangebreakout", "rangebreakout"),
    ("vpvaluearea", "vpvaluearea"),
    ("ema21/55", "ema"),
    ("ema10/20", "ema"),
    ("ema_cross", "ema"),
    ("choch", "smc"),
    ("fractal-regime-flip", "fractal"),
    ("fractal_drift", "fractal"),
    ("wyckoff", "wyckoff"),
    ("spring", "wyckoff"),
    ("upthrust", "wyckoff"),
    ("sos", "wyckoff"),
    ("snr", "snr"),
    ("breakout", "snr"),
    ("vwap", "vwap"),
    ("reclaim", "vwap"),
)


# ---------------------------------------------------------------------------
# Helpers: formatting, masking, parsing
# ---------------------------------------------------------------------------

def mask_account_id(account_id: Any) -> str:
    """Legacy helper kept for tests; account IDs are never shown publicly."""
    s = str(account_id or "").strip()
    if not s:
        return "—"
    if len(s) <= 4:
        return "****"
    return f"****{s[-4:]}"


def account_fingerprint(account_id: Any) -> str:
    """Non-reversible account binding for auth tokens (no ID digits)."""
    s = str(account_id or "").strip()
    if not s:
        return ""
    return hashlib.sha256(f"kb-dash-account-v1:{s}".encode("utf-8")).hexdigest()[:24]


def dashboard_public_enabled() -> bool:
    """Public branding mode; set DASHBOARD_PUBLIC=false to lock it again."""
    return os.getenv("DASHBOARD_PUBLIC", "true").strip().lower() not in (
        "0", "false", "no", "off")


def _parse_ts(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=timezone.utc)
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        if not math.isfinite(value):
            return None
        if value > 1e12:
            value = value / 1000.0
        try:
            return datetime.fromtimestamp(value, tz=timezone.utc)
        except (OSError, OverflowError, ValueError):
            return None
    try:
        dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _fmt_wib(dt: datetime | None, include_date: bool = True) -> str | None:
    if dt is None:
        return None
    w = dt.astimezone(WIB)
    if include_date:
        return f"{w.day:02d} {MONTHS_SHORT_ID[w.month]} {w.year}, {w:%H:%M:%S} WIB"
    return f"{w:%H:%M:%S} WIB"


def _fmt_duration(seconds: float | int | None) -> str | None:
    if seconds is None or seconds < 0:
        return None
    sec = int(round(seconds))
    if sec < 60:
        return f"{sec}d"
    mins, rem_s = divmod(sec, 60)
    hours, rem_m = divmod(mins, 60)
    days, rem_h = divmod(hours, 24)
    if days > 0:
        return f"{days}h {rem_h}j" if rem_h else f"{days}h"
    if hours > 0:
        return f"{hours}j {rem_m}m" if rem_m else f"{hours}j"
    return f"{mins}m"


def _to_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if math.isfinite(v) else None
    if isinstance(value, dict):
        for k in ("amount", "value", "val"):
            if k in value:
                return _to_float(value[k])
        return None
    if isinstance(value, str):
        s = value.strip().replace(",", "")
        if not s:
            return None
        try:
            v = float(s)
            return v if math.isfinite(v) else None
        except ValueError:
            return None
    return None


def _extract_num(obj: Any, keys: tuple[str, ...]) -> float | None:
    """Find first valid number matching any key (top-level first, then recursive)."""
    wanted = {k.lower() for k in keys}
    if isinstance(obj, dict):
        for k in keys:
            for actual_k, v in obj.items():
                if str(actual_k).lower() == k.lower():
                    num = _to_float(v)
                    if num is not None:
                        return num
        for v in obj.values():
            if isinstance(v, (dict, list)):
                found = _extract_num(v, keys)
                if found is not None:
                    return found
    elif isinstance(obj, list):
        for item in obj:
            found = _extract_num(item, keys)
            if found is not None:
                return found
    return None


def _extract_num_shallow(sources: list[Any], keys: tuple[str, ...]) -> float | None:
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in keys:
            for actual_k, v in src.items():
                if str(actual_k).lower() == key.lower():
                    num = _to_float(v)
                    if num is not None:
                        return num
    return None


def _extract_str_shallow(sources: list[Any], keys: tuple[str, ...]) -> str | None:
    for src in sources:
        if not isinstance(src, dict):
            continue
        for key in keys:
            for actual_k, v in src.items():
                if str(actual_k).lower() == key.lower():
                    if isinstance(v, bool):
                        return "Aktif" if v else "Nonaktif"
                    if v is not None and str(v).strip():
                        return str(v).strip()
    return None


# ---------------------------------------------------------------------------
# Auth: HMAC key derivation, signed magic links & 30-day session cookies
# ---------------------------------------------------------------------------

def _b32_encode(data: bytes) -> str:
    return base64.b32encode(data).decode("ascii").rstrip("=").lower()


def _b32_decode(text: str) -> bytes:
    if not text or not all(c in "abcdefghijklmnopqrstuvwxyz234567" for c in text.lower()):
        raise ValueError("Invalid base32 characters")
    upper = text.upper()
    pad = (-len(upper)) % 8
    return base64.b32decode(upper + ("=" * pad), casefold=False)


_EPHEMERAL_FALLBACK_KEY = secrets.token_bytes(32)


def derive_signing_key(
    dashboard_secret: str | None = None,
    bot_token: str | None = None,
    account_id: str | None = None,
) -> bytes:
    """Derive signing key from DASHBOARD_SECRET or HMAC(bot_token, account_id).

    Never exposes the underlying secret, bot token, or account id.
    """
    secret = (dashboard_secret if dashboard_secret is not None
              else os.getenv("DASHBOARD_SECRET", "")).strip()
    if secret:
        return hashlib.sha256(f"kb-dash-secret-v1:{secret}".encode("utf-8")).digest()

    if bot_token is not None:
        token = bot_token.strip()
    else:
        token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
        if not token:
            tg = sys.modules.get("telegram_notify")
            token = str(getattr(tg, "TOKEN", "") or "").strip()
    acct = (account_id if account_id is not None
            else os.getenv("EXNESS_ACCOUNT_ID", "")).strip()
    if token:
        return hmac.new(
            token.encode("utf-8"),
            f"kb-dash-hmac-v1:{acct}".encode("utf-8"),
            hashlib.sha256,
        ).digest()
    # Never derive an auth key from the account id alone: account ids are
    # identifiers, not secrets. Without DASHBOARD_SECRET or the Telegram
    # bot token, use a process-local random key so tokens cannot be forged;
    # magic links simply cannot be issued until a real secret is configured.
    return _EPHEMERAL_FALLBACK_KEY


def sign_token(
    key: bytes,
    token_type: str,
    ttl_seconds: int,
    account_id: str = "",
    now: float | None = None,
) -> str:
    issued = int(time.time() if now is None else now)
    payload = {
        "t": token_type,
        "iat": issued,
        "exp": issued + int(ttl_seconds),
        "n": secrets.token_hex(6),
        "a": account_fingerprint(account_id),
    }
    raw = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")
    body = _b32_encode(raw)
    sig = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
    return f"{body}.{_b32_encode(sig)}"


def verify_token(
    token: str | None,
    key: bytes,
    expected_type: str,
    now: float | None = None,
) -> dict[str, Any] | None:
    if not token or not isinstance(token, str) or "." not in token:
        return None
    parts = token.strip().split(".")
    if len(parts) != 2:
        return None
    body, sig_b32 = parts
    try:
        actual_sig = _b32_decode(sig_b32)
        expected_sig = hmac.new(key, body.encode("ascii"), hashlib.sha256).digest()
        if not hmac.compare_digest(actual_sig, expected_sig):
            return None
        payload = json.loads(_b32_decode(body).decode("utf-8"))
    except (ValueError, binascii.Error, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict):
        return None
    if payload.get("t") != expected_type:
        return None
    exp = payload.get("exp")
    if not isinstance(exp, (int, float)):
        return None
    cur_now = time.time() if now is None else float(now)
    if cur_now > float(exp):
        return None
    return payload


def resolve_public_base_url(
    public_url: str | None = None,
    railway_domain: str | None = None,
) -> str | None:
    raw = (public_url if public_url is not None
           else os.getenv("DASHBOARD_PUBLIC_URL", "")).strip()
    if raw:
        if "://" not in raw:
            raw = f"https://{raw}"
        return raw.rstrip("/")
    domain = (railway_domain if railway_domain is not None
              else os.getenv("RAILWAY_PUBLIC_DOMAIN", "")).strip()
    if domain:
        if "://" in domain:
            return domain.rstrip("/")
        return f"https://{domain.rstrip('/')}"
    return None


def generate_magic_link(
    *,
    account_id: str = "",
    bot_token: str | None = None,
    dashboard_secret: str | None = None,
    public_url: str | None = None,
    railway_domain: str | None = None,
    ttl_seconds: int = MAGIC_TTL_SECONDS,
    now: float | None = None,
) -> str | None:
    base = resolve_public_base_url(public_url=public_url, railway_domain=railway_domain)
    if not base:
        return None
    key = derive_signing_key(
        dashboard_secret=dashboard_secret,
        bot_token=bot_token,
        account_id=account_id,
    )
    tok = sign_token(key, "magic", ttl_seconds, account_id=account_id, now=now)
    return f"{base}/auth/login?token={tok}"


# ---------------------------------------------------------------------------
# Exness Caching & Data Assembly
# ---------------------------------------------------------------------------

def _parse_history_candle(item: Any) -> tuple[Candle, float | None, float | None] | None:
    if not isinstance(item, dict):
        return None
    t = _parse_ts(item.get("time"))
    if t is None:
        return None
    try:
        bid_side = item.get("bid") if isinstance(item.get("bid"), dict) else None
        ask_side = item.get("ask") if isinstance(item.get("ask"), dict) else None
        side = bid_side or item
        bar = Candle(
            time=t,
            open=float(side["open"]),
            high=float(side["high"]),
            low=float(side["low"]),
            close=float(side["close"]),
            volume=float(item.get("volume", 0) or 0),
        )
        last_bid = float(bid_side["close"]) if bid_side else bar.close
        last_ask = float(ask_side["close"]) if ask_side else None
        return bar, last_bid, last_ask
    except (KeyError, TypeError, ValueError):
        return None


class ExnessDataCache:
    """Thread-safe TTL cache for Exness read-only API calls."""

    def __init__(
        self,
        account_ttl: float = ACCOUNT_CACHE_TTL,
        deals_ttl: float = DEALS_CACHE_TTL,
    ):
        self.account_ttl = account_ttl
        self.deals_ttl = deals_ttl
        self._lock = threading.Lock()
        self._account: dict[str, Any] | None = None
        self._account_at: float = 0.0
        self._account_error: str | None = None
        self._snapshot: dict[str, Any] | None = None
        self._snapshot_at: float = 0.0
        self._snapshot_error: str | None = None
        self._deals: dict[str, dict[str, Any]] = {}
        self._candles: dict[str, dict[str, Any]] = {}
        self._candles_fetch_lock = threading.Lock()
        # Single-flight locks: concurrent dashboard requests must not stampede
        # the Exness API (or compete with the trading loop) on cache expiry.
        self._account_fetch_lock = threading.Lock()
        self._deals_fetch_locks: dict[str, threading.Lock] = {}
        self._deals_fetch_locks_guard = threading.Lock()

    def get_account_and_snapshot(self, client: Any, now: float | None = None) -> dict[str, Any]:
        with self._account_fetch_lock:
            return self._get_account_and_snapshot_locked(client, now=now)

    def _get_account_and_snapshot_locked(self, client: Any, now: float | None = None) -> dict[str, Any]:
        t = time.time() if now is None else now
        with self._lock:
            acct_fresh = self._account is not None and (t - self._account_at) < self.account_ttl
            snap_fresh = self._snapshot is not None and (t - self._snapshot_at) < self.account_ttl
            if acct_fresh and snap_fresh:
                return {
                    "account": self._account,
                    "account_at": self._account_at,
                    "account_stale": False,
                    "account_error": self._account_error,
                    "snapshot": self._snapshot,
                    "snapshot_at": self._snapshot_at,
                    "snapshot_stale": False,
                    "snapshot_error": self._snapshot_error,
                }

        acct_data = None
        acct_err = None
        acct_ok = False
        if not acct_fresh and client is not None:
            try:
                res = client.get_account()
                if isinstance(res, dict):
                    acct_data = res
                    acct_ok = True
                else:
                    acct_err = "Format respons get_account() tidak valid"
            except Exception as e:
                acct_err = f"get_account gagal: {e}"

        snap_data = None
        snap_err = None
        snap_ok = False
        if not snap_fresh and client is not None:
            try:
                res = client.get_snapshot()
                if isinstance(res, dict):
                    snap_data = res
                    snap_ok = True
                else:
                    snap_err = "Format respons get_snapshot() tidak valid"
            except Exception as e:
                snap_err = f"get_snapshot gagal: {e}"

        with self._lock:
            if not acct_fresh:
                if acct_ok:
                    self._account = acct_data
                    self._account_at = t
                    self._account_error = None
                else:
                    self._account_error = acct_err or "Exness client tidak tersedia"
            if not snap_fresh:
                if snap_ok:
                    self._snapshot = snap_data
                    self._snapshot_at = t
                    self._snapshot_error = None
                else:
                    self._snapshot_error = snap_err or "Exness client tidak tersedia"

            return {
                "account": self._account,
                "account_at": self._account_at or None,
                "account_stale": bool(self._account is not None and self._account_error),
                "account_error": self._account_error,
                "snapshot": self._snapshot,
                "snapshot_at": self._snapshot_at or None,
                "snapshot_stale": bool(self._snapshot is not None and self._snapshot_error),
                "snapshot_error": self._snapshot_error,
            }

    def get_candles(
        self,
        client: Any,
        symbol: str,
        interval: int,
        now_utc: datetime,
    ) -> dict[str, Any]:
        """Read-only candle-history fallback for weekend/pre-bootstrap.

        The trading bot waits for the market to reopen before its own
        bootstrap, so on a weekend redeploy its in-memory bars are empty
        and the dashboard chart would sit on "waiting" until Monday.
        Fetch the last closed M5 bars straight from Exness instead,
        widening the window across the weekend gap like the bot does.
        """
        key = f"{symbol}:M{interval}"
        t = time.time()
        with self._lock:
            entry = self._candles.get(key)
            if entry and (t - entry["fetched_at"]) < CANDLES_CACHE_TTL:
                return entry
        with self._candles_fetch_lock:
            with self._lock:
                entry = self._candles.get(key)
                if entry and (time.time() - entry["fetched_at"]) < CANDLES_CACHE_TTL:
                    return entry
            bars: list[Candle] = []
            last_bid = None
            last_ask = None
            error = None
            if client is None or not hasattr(client, "get_candles"):
                error = "Candle history Exness tidak tersedia"
            else:
                for window_min in (30 * 60, 54 * 60, 78 * 60, 82 * 60):
                    if len(bars) >= 300:
                        break
                    start = now_utc - timedelta(minutes=window_min)
                    try:
                        raw = client.get_candles(
                            symbol, f"M{interval}", start,
                            to_dt=now_utc, price_type="both",
                        )
                    except Exception as e:
                        error = f"Candle history gagal: {e}"
                        break
                    fetched: list[Candle] = []
                    bid = ask = None
                    for item in raw or []:
                        parsed = _parse_history_candle(item)
                        if parsed is None:
                            continue
                        bar, b, a = parsed
                        # Only closed bars, matching the bot bootstrap.
                        if bar.time + timedelta(minutes=interval) <= now_utc:
                            fetched.append(bar)
                            bid, ask = b, a
                    fetched.sort(key=lambda b: b.time)
                    if len(fetched) > len(bars) and (
                        not bars or fetched[-1].time >= bars[-1].time
                    ):
                        bars = fetched[-500:]
                        last_bid, last_ask = bid, ask
                        error = None
            result = {
                "bars": bars,
                "last_bid": last_bid,
                "last_ask": last_ask,
                "fetched_at": time.time(),
                "error": error if not bars else None,
            }
            with self._lock:
                self._candles[key] = result
            return result

    def get_deals(
        self,
        client: Any,
        cache_key: str,
        start_dt: datetime,
        end_dt: datetime,
        open_lookback_days: int = 7,
        now: float | None = None,
    ) -> dict[str, Any]:
        with self._deals_fetch_locks_guard:
            fetch_lock = self._deals_fetch_locks.setdefault(cache_key, threading.Lock())
        with fetch_lock:
            return self._get_deals_locked(
                client,
                cache_key,
                start_dt,
                end_dt,
                open_lookback_days=open_lookback_days,
                now=now,
            )

    def _get_deals_locked(
        self,
        client: Any,
        cache_key: str,
        start_dt: datetime,
        end_dt: datetime,
        open_lookback_days: int = 7,
        now: float | None = None,
    ) -> dict[str, Any]:
        t = time.time() if now is None else now
        with self._lock:
            entry = self._deals.get(cache_key)
            if entry and (t - entry["fetched_at"]) < self.deals_ttl:
                return {
                    "close_deals": entry["close_deals"],
                    "open_deals": entry["open_deals"],
                    "fetched_at": entry["fetched_at"],
                    "stale": False,
                    "error": entry.get("error"),
                }

        close_deals: list[dict] = []
        open_deals: list[dict] = []
        errors: list[str] = []
        close_ok = False
        open_ok = False

        if client is None:
            errors.append("Exness client tidak tersedia")
        else:
            if (end_dt - start_dt).total_seconds() >= 60:
                close_deals, close_errs, close_ok = _fetch_deals_chunked(
                    client, start_dt, end_dt, deal_type="close"
                )
                errors.extend(close_errs)
                # Exness rejects open-deal windows older than ~30 days
                # with 3004; clamp instead of banner-spamming. Open deals
                # only enrich pairing, close-deal performance is unaffected.
                open_start = max(
                    start_dt - timedelta(days=open_lookback_days),
                    end_dt - timedelta(days=30),
                )
                if open_start < end_dt:
                    open_deals, open_errs, open_ok = _fetch_deals_chunked(
                        client, open_start, end_dt, deal_type="open"
                    )
                    if open_errs:
                        log.warning("Open-deal pairing history partial: %s", "; ".join(open_errs))
                else:
                    open_ok = True
            else:
                close_ok = True
                open_ok = True

        err_msg = "; ".join(errors) if errors else None
        with self._lock:
            prev = self._deals.get(cache_key)
            if close_ok:
                final_close = close_deals
                final_open = open_deals if open_ok else (prev["open_deals"] if prev else [])
                self._deals[cache_key] = {
                    "close_deals": final_close,
                    "open_deals": final_open,
                    "fetched_at": t,
                    "error": err_msg,
                }
                return {
                    "close_deals": final_close,
                    "open_deals": final_open,
                    "fetched_at": t,
                    "stale": bool(err_msg),
                    "error": err_msg,
                }
            if prev is not None:
                return {
                    "close_deals": prev["close_deals"],
                    "open_deals": prev["open_deals"],
                    "fetched_at": prev["fetched_at"],
                    "stale": True,
                    "error": err_msg or "Gagal memperbarui riwayat deal",
                }
            return {
                "close_deals": [],
                "open_deals": [],
                "fetched_at": None,
                "stale": False,
                "error": err_msg or "Riwayat deal tidak tersedia",
            }


def _fetch_deals_chunked(
    client: Any,
    start_dt: datetime,
    end_dt: datetime,
    deal_type: str,
) -> tuple[list[dict], list[str], bool]:
    """Fetch deals in <= 7-day chunks with limit=200 and dedupe.

    If a window returns a full page (200 items), it may have been truncated
    by the API limit, so split the window in half and fetch both halves
    instead of silently under-counting performance. Splitting stops at
    15-minute windows; a still-full page there is reported as an error so
    the UI can warn that the history may be incomplete.
    """
    deals: list[dict] = []
    seen: set[Any] = set()
    errors: list[str] = []
    any_success = False

    def fetch_window(win_start: datetime, win_end: datetime) -> None:
        nonlocal any_success
        if (win_end - win_start).total_seconds() < 1:
            return
        try:
            items = client.get_deals_history(
                win_start,
                win_end,
                deal_type=deal_type,
                instrument=None,
                limit=200,
            )
        except Exception as e:
            # Exness rejects some older/exact windows with 3004
            # REQUEST_INVALID_TIME_RANGE; split and retry instead of
            # surfacing a scary banner for a recoverable window.
            if (
                ("REQUEST_INVALID_TIME_RANGE" in str(e) or "3004" in str(e))
                and (win_end - win_start) > timedelta(days=1)
            ):
                midpoint = win_start + (win_end - win_start) / 2
                fetch_window(win_start, midpoint)
                fetch_window(midpoint, win_end)
                return
            errors.append(
                f"deals({deal_type} {win_start.strftime('%Y-%m-%d %H:%M')}.."
                f"{win_end.strftime('%Y-%m-%d %H:%M')}) gagal: {e}"
            )
            return
        any_success = True
        raw_items = [raw for raw in (items or []) if isinstance(raw, dict)]
        if len(raw_items) >= 200 and (win_end - win_start) > timedelta(minutes=15):
            midpoint = win_start + (win_end - win_start) / 2
            fetch_window(win_start, midpoint)
            fetch_window(midpoint, win_end)
            return
        if len(raw_items) >= 200:
            errors.append(
                f"deals({deal_type} {win_start.strftime('%Y-%m-%d %H:%M')}.."
                f"{win_end.strftime('%Y-%m-%d %H:%M')}) mencapai limit 200; "
                "riwayat mungkin tidak lengkap"
            )
        for raw in raw_items:
            key = _deal_dedupe_key(raw, deal_type)
            if key is not None:
                if key in seen:
                    continue
                seen.add(key)
            deals.append(raw)

    chunk_start = start_dt
    while chunk_start < end_dt:
        chunk_end = min(chunk_start + timedelta(days=7), end_dt)
        fetch_window(chunk_start, chunk_end)
        chunk_start = chunk_end

    return deals, errors, any_success


def _unwrap_deal(item: dict) -> dict:
    inner = item.get("deal")
    return inner if isinstance(inner, dict) else item


def _deal_id(item: dict) -> str | None:
    inner = _unwrap_deal(item)
    for src in (inner, item):
        for k in ("deal_id", "dealId", "id"):
            val = src.get(k)
            if val is not None and str(val).strip():
                return str(val).strip()
    return None


def _deal_position_id(item: dict) -> str | None:
    inner = _unwrap_deal(item)
    for src in (inner, item):
        for k in ("position_id", "positionId", "position"):
            val = src.get(k)
            if isinstance(val, dict):
                val = val.get("position_id") or val.get("id")
            if val is not None and str(val).strip():
                return str(val).strip()
    return None


def _deal_time(item: dict) -> datetime | None:
    inner = _unwrap_deal(item)
    for src in (item, inner):
        for k in (
            "event_time", "close_time", "closed_at", "close_at",
            "deal_time", "time", "timestamp", "created_at", "create_time",
            "date", "open_time",
        ):
            dt = _parse_ts(src.get(k))
            if dt is not None:
                return dt
    return None


def _deal_profit(item: dict) -> float | None:
    inner = _unwrap_deal(item)
    profit = inner.get("profit")
    if isinstance(profit, dict):
        return _to_float(profit.get("amount"))
    return _extract_num_shallow(
        [inner, item],
        ("profit", "pnl", "realized_pnl", "net_profit", "realized_profit"),
    )


def _deal_dedupe_key(item: dict, deal_type: str) -> Any:
    did = _deal_id(item)
    if did:
        return (deal_type, did)
    dt = _deal_time(item)
    pos_id = _deal_position_id(item)
    prof = _deal_profit(item)
    if dt is not None:
        return (deal_type, pos_id, dt.isoformat(), prof)
    return None


def _is_non_trade_deal(item: dict) -> bool:
    inner = _unwrap_deal(item)
    for src in (inner, item):
        t = str(src.get("type") or src.get("deal_type") or "").strip().lower()
        if t in NON_TRADE_TYPES:
            return True
    return False


# ---------------------------------------------------------------------------
# Snapshot & Account Parsing
# ---------------------------------------------------------------------------

def extract_positions(snapshot: dict | None) -> list[dict]:
    if not isinstance(snapshot, dict):
        return []
    for key in ("positions", "open_positions", "items"):
        val = snapshot.get(key)
        if isinstance(val, list):
            out = []
            for item in val:
                if isinstance(item, dict) and isinstance(item.get("position"), dict):
                    item = item["position"]
                if isinstance(item, dict):
                    out.append(item)
            return out
    return []


def find_sltp_order(snapshot: dict | None, position_id: str) -> dict | None:
    if not isinstance(snapshot, dict):
        return None
    orders = snapshot.get("orders")
    if not isinstance(orders, list):
        return None
    for order in orders:
        if not isinstance(order, dict):
            continue
        if str(order.get("order_type", "")).lower() != "sltp":
            continue
        if str(order.get("position_id")) != str(position_id):
            continue
        state = str(order.get("state", "placed")).lower()
        if state in ("placed", "pending_new", "active", "open", ""):
            return order
    return None


def parse_account_info(
    account_raw: dict | None,
    snapshot_raw: dict | None,
    account_id: str,
) -> dict[str, Any]:
    acct = account_raw if isinstance(account_raw, dict) else {}
    snap = snapshot_raw if isinstance(snapshot_raw, dict) else {}
    settings = acct.get("settings") if isinstance(acct.get("settings"), dict) else {}
    acct_state = acct.get("state") if isinstance(acct.get("state"), dict) else {}
    snap_state = snap.get("account_state") if isinstance(snap.get("account_state"), dict) else {}

    # Prefer live snapshot state for rapidly changing equity/margins, fallback to account state.
    dyn_sources = [snap_state, acct_state, acct, snap]
    cfg_sources = [settings, acct_state, acct, snap_state]

    currency = _extract_str_shallow(cfg_sources, ("currency", "account_currency")) or "USC"
    raw_lev = _extract_str_shallow(cfg_sources, ("leverage",))
    if raw_lev is None:
        lev_num = _extract_num_shallow(cfg_sources, ("leverage",))
        raw_lev = str(int(lev_num)) if lev_num is not None else None
    if raw_lev:
        lev_value = _to_float(raw_lev.replace("1:", "").strip())
        if lev_value is not None:
            raw_lev = str(int(lev_value)) if lev_value.is_integer() else str(lev_value)
    if raw_lev and ":" not in raw_lev:
        leverage_label = f"1:{raw_lev}"
    else:
        leverage_label = raw_lev

    acct_status = _extract_str_shallow(
        [acct_state, settings, acct, snap_state],
        ("trading_status", "trade_mode", "account_status", "status", "trade_allowed"),
    )
    if acct_status:
        acct_status = {
            "enabled": "Aktif",
            "active": "Aktif",
            "open": "Aktif",
            "disabled": "Nonaktif",
            "trading_disabled": "Trading nonaktif",
            "close_only": "Close only",
            "closed": "Tertutup",
        }.get(acct_status.strip().lower(), acct_status)

    balance = _extract_num_shallow(dyn_sources, ("balance", "available_balance"))
    equity = _extract_num_shallow(dyn_sources, ("equity",))
    free_margin = _extract_num_shallow(dyn_sources, ("free_margin", "margin_free"))
    credit = _extract_num_shallow(dyn_sources, ("credit", "bonus", "credit_amount"))

    used_margin = _extract_num_shallow(dyn_sources, ("used_margin", "margin_used", "margin"))
    used_margin_derived = False
    if used_margin is None and equity is not None and free_margin is not None:
        diff = equity - free_margin
        if diff >= -1e-6:
            used_margin = max(0.0, diff)
            used_margin_derived = True

    free_margin_derived = False
    if free_margin is None and equity is not None and used_margin is not None:
        free_margin = equity - used_margin
        free_margin_derived = True

    margin_level = _extract_num_shallow(dyn_sources, ("margin_level",))
    margin_level_derived = False
    if margin_level is None and equity is not None and used_margin is not None and used_margin > 0:
        margin_level = (equity / used_margin) * 100.0
        margin_level_derived = True

    floating_pnl = _extract_num_shallow(
        dyn_sources, ("floating_pnl", "unrealized_pnl", "floating_profit", "profit")
    )
    floating_pnl_derived = False
    if floating_pnl is None and equity is not None and balance is not None:
        floating_pnl = equity - balance - (credit or 0.0)
        floating_pnl_derived = True

    usd_divisor = 100.0 if currency.upper() == "USC" else 1.0

    return {
        "account_type": "Standard Cent" if currency.upper() == "USC" else "Exness Platform",
        "currency": currency.upper(),
        "usd_divisor": usd_divisor,
        "leverage": leverage_label,
        "status": acct_status,
        "balance": balance,
        "equity": equity,
        "free_margin": free_margin,
        "free_margin_derived": free_margin_derived,
        "used_margin": used_margin,
        "used_margin_derived": used_margin_derived,
        "margin_level": margin_level,
        "margin_level_derived": margin_level_derived,
        "floating_pnl": floating_pnl,
        "floating_pnl_derived": floating_pnl_derived,
        "credit": credit,
    }


def parse_open_positions(
    snapshot_raw: dict | None,
    bot_state: dict[str, Any],
    now_utc: datetime,
) -> list[dict[str, Any]]:
    raw_positions = extract_positions(snapshot_raw)
    bot_pos = bot_state.get("position")
    bot_symbol = bot_state.get("symbol", "XAUUSD")
    bid = bot_state.get("last_bid")
    ask = bot_state.get("last_ask")
    interval = int(bot_state.get("interval") or 5)

    items_to_process: list[tuple[dict, bool]] = []
    for p in raw_positions:
        if str(p.get("state", "open")).lower() not in ("open", "active", ""):
            continue
        items_to_process.append((p, False))

    if not items_to_process and bot_state.get("dry_run") and isinstance(bot_pos, dict):
        items_to_process.append((
            {
                "position_id": bot_pos.get("position_id") or "dry-run",
                "instrument": bot_symbol,
                "direction": bot_pos.get("side"),
                "open_price": bot_pos.get("open_price"),
                "volume": bot_pos.get("volume"),
                "create_time": bot_pos.get("open_time"),
                "take_profit_price": bot_pos.get("tp"),
                "stop_loss_price": bot_pos.get("sl"),
            },
            True,
        ))

    result: list[dict[str, Any]] = []
    for pos, is_virtual in items_to_process:
        pos_id = str(pos.get("position_id") or pos.get("id") or "")
        symbol = str(pos.get("instrument") or pos.get("symbol") or bot_symbol)
        side = str(pos.get("direction") or pos.get("side") or "").lower()
        lot = _to_float(pos.get("volume") or pos.get("lot"))
        entry = _to_float(pos.get("open_price") or pos.get("entry_price"))
        open_time = _parse_ts(pos.get("create_time") or pos.get("open_time"))

        sltp = find_sltp_order(snapshot_raw, pos_id)
        tp = _extract_num(sltp or {}, ("take_profit_price", "take_profit", "tp"))
        if tp is None:
            tp = _extract_num(pos, ("take_profit_price", "take_profit", "tp"))
        sl = _extract_num(sltp or {}, ("stop_loss_price", "stop_loss", "sl"))
        if sl is None:
            sl = _extract_num(pos, ("stop_loss_price", "stop_loss", "sl"))

        matched_bot = isinstance(bot_pos, dict) and str(bot_pos.get("position_id")) == pos_id
        scout = None
        reason = None
        risk = None
        time_stop_bars = None
        locked_offset = None
        lock_mode = None
        agent_managed = None
        bars_open = None

        if matched_bot:
            scout = bot_pos.get("scout")
            reason = bot_pos.get("reason")
            risk = _to_float(bot_pos.get("risk"))
            time_stop_bars = bot_pos.get("time_stop_bars")
            locked_offset = _to_float(bot_pos.get("locked_offset"))
            lock_mode = bot_pos.get("lock_mode")
            agent_managed = bool(bot_pos.get("agent_managed"))
            if tp is None:
                tp = _to_float(bot_pos.get("tp"))
            if sl is None:
                sl = _to_float(bot_pos.get("sl"))
            if open_time is None:
                open_time = _parse_ts(bot_pos.get("open_time"))
            open_bar_start = _parse_ts(bot_pos.get("open_bar_start"))
            last_bar = _parse_ts(bot_state.get("last_bar_time"))
            if open_bar_start is not None:
                ref_bar = (last_bar + timedelta(minutes=interval)) if last_bar else now_utc
                bars_open = max(0, bars_since_open(open_bar_start, ref_bar, interval))

        # Exit-side current price: bid for buy, ask for sell
        current_price = None
        if symbol == bot_symbol:
            if side == "buy" and bid is not None:
                current_price = bid
            elif side == "sell" and ask is not None:
                current_price = ask
        if current_price is None:
            current_price = _extract_num_shallow(
                [pos], ("current_price", "market_price", "close_price")
            )

        broker_pnl = _extract_num_shallow(
            [pos], ("profit", "floating_pnl", "unrealized_pnl", "pnl")
        )
        floating_pnl = broker_pnl
        floating_estimated = False
        if floating_pnl is None and current_price is not None and entry is not None and lot is not None:
            diff = (current_price - entry) if side == "buy" else (entry - current_price)
            floating_pnl = diff * lot * 100.0
            floating_estimated = True

        duration_sec = None
        if open_time is not None:
            duration_sec = max(0, int((now_utc - open_time).total_seconds()))

        ref_price = current_price if current_price is not None else entry
        dist_tp_price = None
        dist_sl_price = None
        if ref_price is not None:
            if tp is not None:
                dist_tp_price = (tp - ref_price) if side == "buy" else (ref_price - tp)
            if sl is not None:
                dist_sl_price = (ref_price - sl) if side == "buy" else (sl - ref_price)

        dist_tp_usc = (dist_tp_price * lot * 100.0) if (dist_tp_price is not None and lot is not None) else None
        dist_sl_usc = (dist_sl_price * lot * 100.0) if (dist_sl_price is not None and lot is not None) else None
        remaining_rr = (
            dist_tp_price / dist_sl_price
            if (dist_tp_price is not None and dist_sl_price is not None and dist_sl_price > 0)
            else None
        )

        result.append({
            "position_id": pos_id or None,
            "symbol": symbol,
            "side": side or None,
            "lot": lot,
            "entry_price": entry,
            "current_price": current_price,
            "tp": tp,
            "sl": sl,
            "floating_pnl": floating_pnl,
            "floating_pnl_estimated": floating_estimated,
            "open_time": open_time.isoformat() if open_time else None,
            "open_time_wib": _fmt_wib(open_time),
            "duration_seconds": duration_sec,
            "duration_label": _fmt_duration(duration_sec),
            "dist_to_tp_price": dist_tp_price,
            "dist_to_tp_usc": dist_tp_usc,
            "dist_to_sl_price": dist_sl_price,
            "dist_to_sl_usc": dist_sl_usc,
            "remaining_rr": remaining_rr,
            "scout": scout,
            "reason": reason,
            "risk": risk,
            "time_stop_bars": time_stop_bars,
            "bars_open": bars_open,
            "locked_offset": locked_offset,
            "lock_mode": lock_mode,
            "agent_managed": agent_managed,
            "virtual": is_virtual,
        })
    return result


# ---------------------------------------------------------------------------
# Deals Pairing, Metrics, Curves, Calendar, Breakdowns
# ---------------------------------------------------------------------------

def _identify_scout_and_reason(close_inner: dict, open_inner: dict | None) -> tuple[str, str | None]:
    sources = [close_inner]
    if open_inner:
        sources.append(open_inner)
    for src in sources:
        sc = str(src.get("scout") or "").strip().lower()
        if sc and sc != "unknown":
            rs = str(src.get("reason") or "").strip() or None
            return sc, rs
    for src in sources:
        rs = str(src.get("reason") or "").strip()
        if rs and rs.lower() != "adopted":
            rs_low = rs.lower()
            for kw, scout_name in SCOUT_KEYWORDS:
                if kw in rs_low:
                    return scout_name, rs
            return "unknown", rs
    for src in sources:
        comment = str(src.get("comment") or "").strip()
        if not comment:
            continue
        c_low = comment.lower()
        # Do not guess from BOT_COMMENT ("xau-agent-ema-smc-fractal-v1") which names all scouts
        if c_low.startswith("xau-agent-ema-smc"):
            continue
        for kw, scout_name in SCOUT_KEYWORDS:
            if kw in c_low:
                return scout_name, comment
        if "scout=" in c_low:
            after = c_low.split("scout=", 1)[1].split()[0].strip(",;")
            if after:
                return after, comment
    return "unknown", None


def _resolve_trade_side(
    close_raw: dict,
    close_inner: dict,
    open_inner: dict | None,
    entry_price: float | None,
    exit_price: float | None,
    profit: float | None,
) -> str | None:
    if open_inner:
        d = str(open_inner.get("direction") or open_inner.get("side") or "").strip().lower()
        if d in ("buy", "sell"):
            return d
    for src in (close_inner, close_raw):
        ps = str(src.get("position_side") or src.get("position_direction") or "").strip().lower()
        if ps in ("buy", "sell"):
            return ps
    if entry_price is not None and exit_price is not None and profit is not None and profit != 0:
        diff = exit_price - entry_price
        if abs(diff) > 1e-9:
            return "buy" if (diff * profit) > 0 else "sell"
    d = str(close_inner.get("direction") or close_raw.get("direction") or close_inner.get("side") or close_raw.get("side") or "").strip().lower()
    t = str(close_inner.get("type") or close_raw.get("type") or "").strip().lower()
    if d in ("buy", "sell"):
        if t == "close":
            return "sell" if d == "buy" else "buy"
        return d
    return None


def pair_and_normalize_trades(
    close_deals: list[dict],
    open_deals: list[dict],
    range_start_utc: datetime | None = None,
    range_end_utc: datetime | None = None,
) -> list[dict[str, Any]]:
    open_by_pos: dict[str, dict] = {}
    for raw in open_deals:
        if not isinstance(raw, dict) or _is_non_trade_deal(raw):
            continue
        pos_id = _deal_position_id(raw)
        if not pos_id:
            continue
        inner = _unwrap_deal(raw)
        # Keep earliest open deal per position_id
        existing = open_by_pos.get(pos_id)
        if existing is None:
            open_by_pos[pos_id] = raw
        else:
            t_new = _deal_time(raw)
            t_old = _deal_time(existing)
            if t_new and t_old and t_new < t_old:
                open_by_pos[pos_id] = raw

    trades: list[dict[str, Any]] = []
    seen_ids: set[Any] = set()

    for raw in close_deals:
        if not isinstance(raw, dict) or _is_non_trade_deal(raw):
            continue
        profit = _deal_profit(raw)
        if profit is None:
            continue
        close_dt = _deal_time(raw)
        if close_dt is not None:
            if range_start_utc is not None and close_dt < range_start_utc:
                continue
            if range_end_utc is not None and close_dt > range_end_utc:
                continue

        dedupe_k = _deal_dedupe_key(raw, "close")
        if dedupe_k is not None:
            if dedupe_k in seen_ids:
                continue
            seen_ids.add(dedupe_k)

        inner = _unwrap_deal(raw)
        pos_id = _deal_position_id(raw)
        open_raw = open_by_pos.get(pos_id) if pos_id else None
        open_inner = _unwrap_deal(open_raw) if open_raw else None

        open_dt = _deal_time(open_raw) if open_raw else _parse_ts(inner.get("open_time"))
        entry_price = None
        if open_inner:
            entry_price = _extract_num_shallow([open_inner, open_raw], ("open_price", "entry_price", "price"))
        if entry_price is None:
            entry_price = _extract_num_shallow([inner, raw], ("open_price", "entry_price"))

        exit_price = _extract_num_shallow([inner, raw], ("close_price", "exit_price", "price"))
        lot = _extract_num_shallow([inner, raw], ("volume", "lot"))
        if lot is None and open_inner:
            lot = _extract_num_shallow([open_inner, open_raw], ("volume", "lot"))

        symbol = _extract_str_shallow([inner, raw, open_inner, open_raw], ("instrument", "symbol"))
        side = _resolve_trade_side(raw, inner, open_inner, entry_price, exit_price, profit)
        scout, reason = _identify_scout_and_reason(inner, open_inner)

        duration_sec = None
        if open_dt is not None and close_dt is not None and close_dt >= open_dt:
            duration_sec = int((close_dt - open_dt).total_seconds())

        trades.append({
            "deal_id": _deal_id(raw),
            "position_id": pos_id,
            "close_time": close_dt.isoformat() if close_dt else None,
            "close_time_wib": _fmt_wib(close_dt),
            "_close_dt": close_dt,
            "open_time": open_dt.isoformat() if open_dt else None,
            "open_time_wib": _fmt_wib(open_dt),
            "symbol": symbol,
            "side": side,
            "lot": lot,
            "entry_price": entry_price,
            "exit_price": exit_price,
            "pnl": profit,
            "duration_seconds": duration_sec,
            "duration_label": _fmt_duration(duration_sec),
            "scout": scout,
            "reason": reason,
        })

    # Sort chronologically ascending for curves/drawdowns
    trades.sort(key=lambda x: (x["_close_dt"] or datetime.min.replace(tzinfo=timezone.utc)))
    return trades


def compute_performance(
    trades_asc: list[dict[str, Any]],
    now_wib: datetime,
    range_start_wib: datetime,
    month_trades_asc: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    n = len(trades_asc)
    wins_list = [t["pnl"] for t in trades_asc if t["pnl"] > 0]
    losses_list = [t["pnl"] for t in trades_asc if t["pnl"] < 0]
    be_count = sum(1 for t in trades_asc if t["pnl"] == 0)

    net_pnl = sum(t["pnl"] for t in trades_asc)
    gross_profit = sum(wins_list)
    gross_loss = abs(sum(losses_list))
    profit_factor = (gross_profit / gross_loss) if gross_loss > 0 else None
    win_rate = (len(wins_list) / n * 100.0) if n > 0 else None
    avg_win = (gross_profit / len(wins_list)) if wins_list else None
    avg_loss = (-gross_loss / len(losses_list)) if losses_list else None
    expectancy = (net_pnl / n) if n > 0 else None
    best_trade = max((t["pnl"] for t in trades_asc), default=None)
    worst_trade = min((t["pnl"] for t in trades_asc), default=None)

    # Max closed-trade drawdown & realized PnL equity curve
    cum = 0.0
    peak = 0.0
    max_dd = 0.0
    equity_curve: list[dict[str, Any]] = []
    for t in trades_asc:
        cum += t["pnl"]
        if cum > peak:
            peak = cum
        dd = peak - cum
        if dd > max_dd:
            max_dd = dd
        dt = t["_close_dt"]
        equity_curve.append({
            "time": t["close_time"],
            "time_wib": t["close_time_wib"],
            "short_label": dt.astimezone(WIB).strftime("%d/%m %H:%M") if dt else "—",
            "trade_pnl": t["pnl"],
            "cumulative_pnl": cum,
            "symbol": t["symbol"],
            "side": t["side"],
        })

    # Current streak (from newest trade backwards)
    streak = {"type": "none", "count": 0, "label": "—"}
    if trades_asc:
        last_p = trades_asc[-1]["pnl"]
        if last_p > 0:
            cnt = 0
            for t in reversed(trades_asc):
                if t["pnl"] > 0:
                    cnt += 1
                else:
                    break
            streak = {"type": "win", "count": cnt, "label": f"{cnt}W"}
        elif last_p < 0:
            cnt = 0
            for t in reversed(trades_asc):
                if t["pnl"] < 0:
                    cnt += 1
                else:
                    break
            streak = {"type": "loss", "count": cnt, "label": f"{cnt}L"}
        else:
            cnt = 0
            for t in reversed(trades_asc):
                if t["pnl"] == 0:
                    cnt += 1
                else:
                    break
            streak = {"type": "breakeven", "count": cnt, "label": f"{cnt}BE"}

    # Today / Week / Month PnL where derivable
    today_start = now_wib.replace(hour=0, minute=0, second=0, microsecond=0)
    week_start = (now_wib - timedelta(days=now_wib.weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0
    )
    month_start = now_wib.replace(day=1, hour=0, minute=0, second=0, microsecond=0)

    today_pnl = sum(
        t["pnl"] for t in trades_asc
        if t["_close_dt"] is not None and t["_close_dt"].astimezone(WIB) >= today_start
    )
    trades_today_count = sum(
        1 for t in trades_asc
        if t["_close_dt"] is not None and t["_close_dt"].astimezone(WIB) >= today_start
    )

    week_pnl: float | None = None
    if range_start_wib <= week_start:
        week_pnl = sum(
            t["pnl"] for t in trades_asc
            if t["_close_dt"] is not None and t["_close_dt"].astimezone(WIB) >= week_start
        )
    elif month_trades_asc is not None and month_start <= week_start:
        week_pnl = sum(
            t["pnl"] for t in month_trades_asc
            if t["_close_dt"] is not None and t["_close_dt"].astimezone(WIB) >= week_start
        )

    month_pnl: float | None = None
    if month_trades_asc is not None:
        month_pnl = sum(t["pnl"] for t in month_trades_asc)
    elif range_start_wib <= month_start:
        month_pnl = sum(
            t["pnl"] for t in trades_asc
            if t["_close_dt"] is not None and t["_close_dt"].astimezone(WIB) >= month_start
        )

    # Daily PnL bars grouped by WIB date
    daily_map: dict[str, dict[str, Any]] = {}
    for t in trades_asc:
        dt = t["_close_dt"]
        if dt is None:
            continue
        dw = dt.astimezone(WIB)
        key = dw.strftime("%Y-%m-%d")
        slot = daily_map.setdefault(
            key,
            {
                "date": key,
                "label": f"{dw.day} {MONTHS_SHORT_ID[dw.month]}",
                "pnl": 0.0,
                "trades": 0,
                "wins": 0,
                "losses": 0,
            },
        )
        slot["pnl"] += t["pnl"]
        slot["trades"] += 1
        if t["pnl"] > 0:
            slot["wins"] += 1
        elif t["pnl"] < 0:
            slot["losses"] += 1
    daily_pnl = [daily_map[k] for k in sorted(daily_map.keys())]

    # Breakdowns: side, symbol, scout
    breakdowns = {
        "by_side": _group_breakdown(trades_asc, lambda t: t["side"] or "unknown"),
        "by_symbol": _group_breakdown(trades_asc, lambda t: t["symbol"] or "unknown"),
        "by_scout": _group_breakdown(trades_asc, lambda t: t["scout"] or "unknown"),
    }

    return {
        "metrics": {
            "net_pnl": net_pnl,
            "gross_profit": gross_profit,
            "gross_loss": gross_loss,
            "profit_factor": profit_factor,
            "profit_factor_infinite": bool(gross_profit > 0 and gross_loss == 0),
            "win_rate": win_rate,
            "trades": n,
            "wins": len(wins_list),
            "losses": len(losses_list),
            "breakeven": be_count,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "expectancy": expectancy,
            "best_trade": best_trade,
            "worst_trade": worst_trade,
            "max_drawdown": max_dd,
            "current_streak": streak,
            "today_pnl": today_pnl,
            "trades_today": trades_today_count,
            "week_pnl": week_pnl,
            "month_pnl": month_pnl,
        },
        "equity_curve": {
            "label": "Kurva PnL Terealisasi (deposit/penarikan dikecualikan)",
            "is_realized_pnl_only": True,
            "points": equity_curve,
        },
        "daily_pnl": daily_pnl,
        "breakdowns": breakdowns,
    }


def _group_breakdown(trades: list[dict[str, Any]], key_fn) -> list[dict[str, Any]]:
    groups: dict[str, dict[str, Any]] = {}
    for t in trades:
        k = str(key_fn(t))
        g = groups.setdefault(
            k,
            {"key": k, "trades": 0, "wins": 0, "losses": 0, "breakeven": 0, "net_pnl": 0.0},
        )
        g["trades"] += 1
        g["net_pnl"] += t["pnl"]
        if t["pnl"] > 0:
            g["wins"] += 1
        elif t["pnl"] < 0:
            g["losses"] += 1
        else:
            g["breakeven"] += 1
    out = []
    for g in groups.values():
        g["win_rate"] = (g["wins"] / g["trades"] * 100.0) if g["trades"] > 0 else None
        out.append(g)
    out.sort(key=lambda x: (-x["trades"], -abs(x["net_pnl"]), x["key"]))
    return out


def build_month_calendar(
    trades_asc: list[dict[str, Any]],
    now_wib: datetime,
) -> dict[str, Any]:
    year, month = now_wib.year, now_wib.month
    first_wd, num_days = py_calendar.monthrange(year, month)
    day_map: dict[int, dict[str, Any]] = {}
    unassigned = 0

    for t in trades_asc:
        dt = t["_close_dt"]
        if dt is None:
            unassigned += 1
            continue
        dw = dt.astimezone(WIB)
        if dw.year != year or dw.month != month:
            continue
        slot = day_map.setdefault(
            dw.day, {"day": dw.day, "pnl": 0.0, "trades": 0, "wins": 0, "losses": 0}
        )
        slot["pnl"] += t["pnl"]
        slot["trades"] += 1
        if t["pnl"] > 0:
            slot["wins"] += 1
        elif t["pnl"] < 0:
            slot["losses"] += 1

    days_list = []
    for d in range(1, num_days + 1):
        slot = day_map.get(d)
        if slot:
            days_list.append(slot)
        else:
            days_list.append({"day": d, "pnl": None, "trades": 0, "wins": 0, "losses": 0})

    total_pnl = sum(v["pnl"] for v in day_map.values())
    win_days = sum(1 for v in day_map.values() if v["pnl"] > 0)
    loss_days = sum(1 for v in day_map.values() if v["pnl"] < 0)
    total_trades = sum(v["trades"] for v in day_map.values())

    return {
        "year": year,
        "month": month,
        "month_name": MONTHS_ID[month],
        "first_weekday": first_wd,  # 0=Monday .. 6=Sunday
        "days_in_month": num_days,
        "today_day": now_wib.day,
        "total_pnl": total_pnl,
        "win_days": win_days,
        "loss_days": loss_days,
        "total_trades": total_trades,
        "unassigned_count": unassigned,
        "days": days_list,
    }


def build_candles_and_diagnostics(
    bot_state: dict[str, Any],
    positions: list[dict[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    bars: list[Candle] = list(bot_state.get("bars") or [])
    strat_name: str = str(bot_state.get("strategy_name")
                          or "need_money_for_xau")
    scfg: StrategyConfig = bot_state.get("strategy_cfg") or StrategyConfig()
    bid = bot_state.get("last_bid")
    ask = bot_state.get("last_ask")

    # Candles + EMA lines (computed across full history so EMAs are
    # warmed up). Adaptif chart shows EMA21/55, legacy EMA10/20; the
    # payload keys stay ema10/ema20 for the existing renderer, with
    # the real periods in diagnostics.ema_fast_period/slow_period.
    adaptif = strat_name == "ema_smc_fractal_adaptif"
    fast_p = scfg.adaptif_ema_fast if adaptif else scfg.ema_fast
    slow_p = scfg.adaptif_ema_slow if adaptif else scfg.ema_slow
    closes = [b.close for b in bars]
    ef = ema_series(closes, fast_p) if closes else []
    es = ema_series(closes, slow_p) if closes else []
    slice_start = max(0, len(bars) - 120)
    candle_items = []
    for i in range(slice_start, len(bars)):
        b = bars[i]
        candle_items.append({
            "time": b.time.isoformat(),
            "time_wib": b.time.astimezone(WIB).strftime("%H:%M"),
            "date_wib": b.time.astimezone(WIB).strftime("%d %b %H:%M WIB"),
            "open": b.open,
            "high": b.high,
            "low": b.low,
            "close": b.close,
            "volume": b.volume,
            "ema10": ef[i] if i < len(ef) else None,
            "ema20": es[i] if i < len(es) else None,
        })

    markers = None
    if positions:
        p = positions[0]
        markers = {
            "side": p.get("side"),
            "entry": p.get("entry_price"),
            "tp": p.get("tp"),
            "sl": p.get("sl"),
        }

    candles_payload = {
        "timeframe": f"M{bot_state.get('interval', 5)}",
        "count": len(candle_items),
        "items": candle_items,
        "bid": bid,
        "ask": ask,
        "markers": markers,
    }

    # Diagnostics (fail-safe)
    diag_data: dict[str, Any] = {
        "strategy_name": strat_name,
        "available": False,
        "error": None,
        "history_bars": len(bars),
        "min_history_bars": (
            TARGET300_MIN_HISTORY if strat_name == "need_money_for_xau"
            else 261 if strat_name == "juara6000"
            else scfg.adaptif_min_history_bars
            if strat_name == "ema_smc_fractal_adaptif"
            else scfg.ema_smc_min_history_bars
            if strat_name in ("ema_smc", "ema_smc_fractal")
            else scfg.snr_vwap_min_history_bars
            if strat_name == "snr_vwap"
            else scfg.agent_min_history_bars
            if strat_name == "agent_ws"
            else scfg.vol_lookback + 2
        ),
        "ema10": ef[-1] if ef else None,
        "ema20": es[-1] if es else None,
        "ema_fast_period": fast_p,
        "ema_slow_period": slow_p,
        "regime": None,
        "gate_allowed": None,
        "gate_blocked": None,
        "adx14": None,
        "atr_ratio": None,
        "width_ratio": None,
        "ema200": None,
        "atr12": None,
        "ema_side": None,
        "smc_side": None,
        "fractal_side": None,
        "fractal_regime": None,
        "fractal_pressure": None,
        "fractal_thr": None,
        "fractal_dim": None,
        "fractal_trendline": None,
    }

    try:
        if strat_name == "need_money_for_xau":
            key = (len(bars), bars[-1].time if bars else None)
            if _NEED_DIAG_CACHE.get("key") != key:
                _NEED_DIAG_CACHE["key"] = key
                _NEED_DIAG_CACHE["diag"] = target300_diagnostics(
                    bars, scfg)
            d = _NEED_DIAG_CACHE["diag"]
            diag_data.update({
                "available": True,
                "ema200": d.get("ema200"),
                "atr14": d.get("atr14"),
                "regime": d.get("regime"),
                "gate_allowed": list(d.get("allowed") or ()),
                "gate_blocked": list(d.get("blocked") or ()),
                "adx14": d.get("adx"),
                "atr_ratio": d.get("atr_ratio"),
                "width_ratio": d.get("width_ratio"),
                "slope_ema200": d.get("slope"),
            })
            for scout in TARGET300_SCOUT_NAMES:
                diag_data[scout + "_side"] = d.get(scout)
        elif strat_name == "juara6000":
            key = (len(bars), bars[-1].time if bars else None)
            if _JUARA_DIAG_CACHE.get("key") != key:
                _JUARA_DIAG_CACHE["key"] = key
                _JUARA_DIAG_CACHE["diag"] = juara_diagnostics(bars, scfg)
            d = _JUARA_DIAG_CACHE["diag"]
            diag_data.update({
                "available": True,
                "ema200": d.get("ema200"),
                "atr14": d.get("atr14"),
                "regime": d.get("regime"),
                "gate_allowed": list(d.get("allowed") or ()),
                "gate_blocked": list(d.get("blocked") or ()),
                "adx14": d.get("adx"),
                "atr_ratio": d.get("atr_ratio"),
                "width_ratio": d.get("width_ratio"),
                "slope_ema200": d.get("slope"),
                "awesomeosc_side": d.get("awesomeosc"),
                "keltnerbo_side": d.get("keltnerbo"),
                "rangebreakout_side": d.get("rangebreakout"),
                "vpvaluearea_side": d.get("vpvaluearea"),
            })
        elif strat_name == "ema_smc_fractal_adaptif":
            d = adaptif_diagnostics(bars, scfg)
            diag_data.update({
                "available": True,
                "ema10": d.get("ema_fast"),
                "ema20": d.get("ema_slow"),
                "ema200": d.get("ema200"),
                "atr12": atr_wilder(bars, scfg.ema_smc_atr_period),
                "atr14": d.get("atr14"),
                "ema_side": d.get("ema_side"),
                "smc_side": d.get("smc_side"),
                "fractal_side": d.get("fractal_side"),
                "fractal_regime": d.get("fractal_regime"),
                "fractal_pressure": d.get("fractal_pressure"),
                "fractal_thr": d.get("fractal_thr"),
                "fractal_dim": d.get("fractal_dim"),
                "fractal_trendline": d.get("fractal_trendline"),
                "regime": d.get("regime"),
                "gate_allowed": list(d.get("allowed") or ()),
                "gate_blocked": list(d.get("blocked") or ()),
                "adx14": d.get("adx"),
                "atr_ratio": d.get("atr_ratio"),
                "width_ratio": d.get("width_ratio"),
                "slope_ema200": d.get("slope"),
            })
        elif strat_name == "ema_smc_fractal":
            d = ema_smc_fractal_diagnostics(bars, scfg)
            diag_data.update({
                "available": True,
                "ema10": d.get("ema_fast"),
                "ema20": d.get("ema_slow"),
                "atr12": d.get("atr"),
                "ema_side": d.get("ema_side"),
                "smc_side": d.get("smc_side"),
                "fractal_side": d.get("fractal_side"),
                "fractal_regime": d.get("fractal_regime"),
                "fractal_pressure": d.get("fractal_pressure"),
                "fractal_thr": d.get("fractal_thr"),
                "fractal_dim": d.get("fractal_dim"),
                "fractal_trendline": d.get("fractal_trendline"),
            })
        elif strat_name == "ema_smc":
            d = ema_smc_diagnostics(bars, scfg)
            diag_data.update({
                "available": True,
                "ema10": d.get("ema_fast"),
                "ema20": d.get("ema_slow"),
                "atr12": d.get("atr"),
                "ema_side": d.get("ema_side"),
                "smc_side": d.get("smc_side"),
            })
        elif strat_name == "snr_vwap":
            d = snr_vwap_diagnostics(bars, scfg)
            diag_data.update({
                "available": True,
                "atr12": atr_wilder(bars, scfg.ema_smc_atr_period),
                "atr_strategy": d.get("atr"),
                "snr_side": d.get("snr_side"),
                "vwap_side": d.get("vwap_side"),
                "vwap": d.get("vwap"),
            })
        elif strat_name == "agent_ws":
            d = agent_diagnostics(bars, scfg)
            diag_data.update({
                "available": True,
                "atr12": atr_wilder(bars, scfg.ema_smc_atr_period),
                "atr_strategy": d.get("atr"),
                "wyckoff_side": d.get("wyckoff_side"),
                "smc_side": d.get("smc_side"),
            })
        else:
            diag_data.update({
                "available": True,
                "atr12": atr_wilder(bars, scfg.ema_smc_atr_period),
            })
    except Exception as e:
        log.warning("Dashboard diagnostics failed: %s", e)
        diag_data["available"] = False
        diag_data["error"] = f"Diagnostik gagal: {e}"

    return candles_payload, diag_data


def _strategy_summary(strat_name: str, scfg: StrategyConfig) -> str:
    if strat_name == "need_money_for_xau":
        return (
            "Need Money For XAU: PremiumDiscount + Stochastic + "
            "SNRBreakout + Retest + iFVG + KeltnerBO | Mask regime "
            "BRUTAL+TREND+SIDEWAYS (COMPRESSION diblok) | 1 posisi | "
            "Tie PD>Stoch>SNR>Retest>iFVG>Keltner | targetStop "
            "1000 USC/hari WIB | Lock R_super/P3_1.5_0.5/"
            "P4.5_1.5_1/W5_3_0.5/ibnu_kecil | TP offset -$0.50 | "
            f"Spread cap ${scfg.max_spread_usd:.2f}"
        )
    if strat_name == "juara6000":
        return (
            "AwesomeOsc + KeltnerBO + RangeBreakout + VPValueArea | "
            "Gate regime adaptif | 1 posisi | Tie AO>Keltner>Range>VP | "
            "Lock tick ibnu_super/ibnu_kecil | TP offset -$0.50 | "
            f"Spread cap ${scfg.max_spread_usd:.2f}"
        )
    if strat_name == "ema_smc_fractal_adaptif":
        return (
            f"EMA{scfg.adaptif_ema_fast}/{scfg.adaptif_ema_slow} Cross + filter EMA{scfg.adaptif_ema_filter} + "
            f"SMC CHoCH swing{scfg.adaptif_smc_swing} + Fractal Drift len{scfg.adaptif_fractal_length} | "
            f"Gate regime adaptif | 1 posisi | Tie SMC>EMA>Fractal | Lock Ibnu | "
            f"TP offset -${scfg.adaptif_tp_offset_usd:.2f} | Spread cap ${scfg.max_spread_usd:.2f}"
        )
    if strat_name == "ema_smc_fractal":
        return (
            f"EMA{scfg.ema_fast}/{scfg.ema_slow} Cross + SMC CHoCH swing{scfg.ema_smc_swing} + "
            f"Fractal Drift | 1 posisi | Tie EMA>SMC>Fractal | TP offset -${scfg.ema_smc_tp_offset_usd:.2f} | "
            f"Spread cap ${scfg.max_spread_usd:.2f}"
        )
    if strat_name == "ema_smc":
        return (
            f"EMA{scfg.ema_fast}/{scfg.ema_slow} Cross + SMC CHoCH swing{scfg.ema_smc_swing} | "
            f"1 posisi | Tie EMA>SMC | TP offset -${scfg.ema_smc_tp_offset_usd:.2f}"
        )
    return f"Strategi {strat_name} | Lot {scfg.fixed_lot} | Spread cap ${scfg.max_spread_usd:.2f}"


# ---------------------------------------------------------------------------
# Full Payload Builder
# ---------------------------------------------------------------------------

def build_dashboard_payload(
    bot_obj: Any,
    cache: ExnessDataCache,
    range_days: int = 30,
    now_utc: datetime | None = None,
) -> dict[str, Any]:
    now_utc = now_utc or datetime.now(timezone.utc)
    now_wib = now_utc.astimezone(WIB)
    state = bot_obj.dashboard_state() if hasattr(bot_obj, "dashboard_state") else dict(bot_obj)
    client = state.get("client") or getattr(bot_obj, "client", None)
    account_id = str(state.get("account_id") or "")

    # 1. Account + Snapshot (cached ~10s)
    acct_snap = cache.get_account_and_snapshot(client)
    account_info = parse_account_info(acct_snap["account"], acct_snap["snapshot"], account_id)

    # 2. Deals history (cached ~60s)
    if range_days == 1:
        range_start_wib = now_wib.replace(hour=0, minute=0, second=0, microsecond=0)
    else:
        range_start_wib = (now_wib - timedelta(days=range_days - 1)).replace(
            hour=0, minute=0, second=0, microsecond=0
        )
    range_start_utc = range_start_wib.astimezone(timezone.utc)

    deals_res = cache.get_deals(
        client,
        cache_key=f"range_{range_days}",
        start_dt=range_start_wib,
        end_dt=now_wib,
    )

    month_start_wib = now_wib.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    if range_start_wib <= month_start_wib:
        month_deals_res = deals_res
    else:
        month_deals_res = cache.get_deals(
            client,
            cache_key=f"month_{now_wib.year}_{now_wib.month}",
            start_dt=month_start_wib,
            end_dt=now_wib,
        )

    trades_asc = pair_and_normalize_trades(
        deals_res["close_deals"],
        deals_res["open_deals"],
        range_start_utc=range_start_utc,
        range_end_utc=now_utc,
    )

    month_trades_asc = (
        trades_asc
        if month_deals_res is deals_res
        else pair_and_normalize_trades(
            month_deals_res["close_deals"],
            month_deals_res["open_deals"],
            range_start_utc=month_start_wib.astimezone(timezone.utc),
            range_end_utc=now_utc,
        )
    )

    deals_unavailable = (deals_res["fetched_at"] is None and bool(deals_res["error"]))
    if deals_unavailable:
        perf = {
            "metrics": {
                "unavailable": True,
                "net_pnl": None,
                "gross_profit": None,
                "gross_loss": None,
                "profit_factor": None,
                "profit_factor_infinite": False,
                "win_rate": None,
                "trades": None,
                "wins": None,
                "losses": None,
                "breakeven": None,
                "avg_win": None,
                "avg_loss": None,
                "expectancy": None,
                "best_trade": None,
                "worst_trade": None,
                "max_drawdown": None,
                "current_streak": {"type": "none", "count": 0, "label": "—"},
                "today_pnl": None,
                "week_pnl": None,
                "month_pnl": None,
            },
            "equity_curve": {
                "label": "Kurva PnL Terealisasi (deposit/penarikan dikecualikan)",
                "is_realized_pnl_only": True,
                "points": [],
            },
            "daily_pnl": [],
            "breakdowns": {"by_side": [], "by_symbol": [], "by_scout": []},
        }
    else:
        perf = compute_performance(
            trades_asc,
            now_wib=now_wib,
            range_start_wib=range_start_wib,
            month_trades_asc=month_trades_asc,
        )

    month_unavailable = (month_deals_res["fetched_at"] is None and bool(month_deals_res["error"]))
    calendar_data = (
        {
            "year": now_wib.year,
            "month": now_wib.month,
            "month_name": MONTHS_ID[now_wib.month],
            "first_weekday": py_calendar.monthrange(now_wib.year, now_wib.month)[0],
            "days_in_month": py_calendar.monthrange(now_wib.year, now_wib.month)[1],
            "today_day": now_wib.day,
            "unavailable": True,
            "total_pnl": None,
            "win_days": None,
            "loss_days": None,
            "total_trades": None,
            "unassigned_count": 0,
            "days": [],
        }
        if month_unavailable
        else build_month_calendar(month_trades_asc, now_wib=now_wib)
    )

    # Recent trades newest first, strip internal sort key
    recent_trades = []
    for t in reversed(trades_asc[-100:]):
        clean = {k: v for k, v in t.items() if k != "_close_dt"}
        recent_trades.append(clean)

    # 3. Positions, Market, Bot, Candles, Diagnostics
    candle_error = None
    state_bars = list(state.get("bars") or [])
    last_state_bar = state_bars[-1].time if state_bars else None
    bars_stale = (
        last_state_bar is None
        or (now_utc - last_state_bar) > timedelta(minutes=20)
    )
    if len(state_bars) < 180 or bars_stale:
        hist = cache.get_candles(
            client,
            str(state.get("symbol") or "XAUUSD"),
            int(state.get("interval") or 5),
            now_utc,
        )
        hist_bars = list(hist.get("bars") or [])
        if hist_bars and (
            len(hist_bars) > len(state_bars)
            or last_state_bar is None
            or hist_bars[-1].time > last_state_bar
        ):
            state = dict(state)
            state["bars"] = hist_bars
            state["last_bar_time"] = hist_bars[-1].time
            if state.get("last_bid") is None or bars_stale:
                state["last_bid"] = hist.get("last_bid")
                state["last_ask"] = hist.get("last_ask")
        elif hist.get("error") and not state_bars:
            candle_error = hist["error"]

    positions = parse_open_positions(acct_snap["snapshot"], state, now_utc)
    candles_payload, diag_data = build_candles_and_diagnostics(state, positions)

    bid = state.get("last_bid")
    ask = state.get("last_ask")
    spread = round(ask - bid, 4) if (bid is not None and ask is not None) else None
    scfg: StrategyConfig = state.get("strategy_cfg") or StrategyConfig()
    spread_cap = scfg.max_spread_usd
    spread_ok = (spread <= spread_cap) if spread is not None else None

    last_tick_ts = float(state.get("last_tick_at") or 0.0)
    last_tick_dt = (
        datetime.fromtimestamp(last_tick_ts, tz=timezone.utc) if last_tick_ts > 0 else None
    )
    tick_age_sec = max(0.0, time.time() - last_tick_ts) if last_tick_ts > 0 else None
    last_bar_age = (
        (now_utc - _parse_ts(state.get("last_bar_time"))).total_seconds()
        if _parse_ts(state.get("last_bar_time")) else None
    )
    if (tick_age_sec is None or tick_age_sec > 1800) and last_bar_age is not None and last_bar_age > 1800:
        freshness = "closed"
    elif tick_age_sec is None:
        freshness = "waiting"
    elif tick_age_sec <= 30:
        freshness = "live"
    elif tick_age_sec <= 180:
        freshness = "delayed"
    else:
        freshness = "stale"

    last_bar_dt = _parse_ts(state.get("last_bar_time"))
    started_at = float(state.get("started_at") or time.time())
    uptime_sec = max(0, int(time.time() - started_at))

    errors: list[dict[str, str]] = []
    if acct_snap["account_error"]:
        errors.append({"source": "account", "message": acct_snap["account_error"]})
    if acct_snap["snapshot_error"]:
        errors.append({"source": "snapshot", "message": acct_snap["snapshot_error"]})
    if deals_res["error"]:
        errors.append({"source": "deals", "message": deals_res["error"]})
    if month_deals_res is not deals_res and month_deals_res.get("error"):
        errors.append({"source": "calendar", "message": month_deals_res["error"]})
    if candle_error:
        errors.append({"source": "candles", "message": candle_error})
    if diag_data.get("error"):
        errors.append({"source": "diagnostics", "message": diag_data["error"]})

    return {
        "is_preview": False,
        "preview_banner": None,
        "generated_at": now_utc.isoformat(),
        "generated_at_wib": _fmt_wib(now_utc),
        "range": {
            "days": range_days,
            "start_wib": _fmt_wib(range_start_wib),
            "end_wib": _fmt_wib(now_wib),
            "label": (
                f"Hari ini ({now_wib.strftime('%d %b %Y')} 00:00 – {now_wib.strftime('%H:%M')} WIB)"
                if range_days == 1
                else f"{range_days} Hari ({range_start_wib.strftime('%d %b %Y')} – {now_wib.strftime('%d %b %Y')} WIB)"
            ),
        },
        "source": {
            "account_cached_at": (
                datetime.fromtimestamp(acct_snap["account_at"], tz=timezone.utc).isoformat()
                if acct_snap["account_at"] else None
            ),
            "snapshot_cached_at": (
                datetime.fromtimestamp(acct_snap["snapshot_at"], tz=timezone.utc).isoformat()
                if acct_snap["snapshot_at"] else None
            ),
            "deals_cached_at": (
                datetime.fromtimestamp(deals_res["fetched_at"], tz=timezone.utc).isoformat()
                if deals_res["fetched_at"] else None
            ),
            "account_stale": acct_snap["account_stale"],
            "snapshot_stale": acct_snap["snapshot_stale"],
            "deals_stale": deals_res["stale"],
            "has_errors": bool(errors),
        },
        "errors": errors,
        "account": account_info,
        "market": {
            "symbol": state.get("symbol", "XAUUSD"),
            "timeframe": f"M{state.get('interval', 5)}",
            "bid": bid,
            "ask": ask,
            "spread": spread,
            "spread_cap": spread_cap,
            "spread_ok": spread_ok,
            "last_tick_at": last_tick_dt.isoformat() if last_tick_dt else None,
            "last_tick_wib": _fmt_wib(last_tick_dt),
            "tick_age_seconds": round(tick_age_sec, 1) if tick_age_sec is not None else None,
            "last_bar_time": last_bar_dt.isoformat() if last_bar_dt else None,
            "last_bar_wib": _fmt_wib(last_bar_dt),
            "freshness": freshness,
            "point_digits": state.get("point_digits", 2),
        },
        "bot": {
            "dry_run": bool(state.get("dry_run", False)),
            "mode_label": "DRY RUN" if state.get("dry_run") else "LIVE",
            "strategy_name": state.get("strategy_name") or "need_money_for_xau",
            "strategy_summary": _strategy_summary(state.get("strategy_name") or "need_money_for_xau", scfg),
            "lot": scfg.fixed_lot,
            "uptime_seconds": uptime_sec,
            "uptime_label": _fmt_duration(uptime_sec),
            "trades_today": max(int(state.get("trades_today") or 0), int((perf.get("metrics") or {}).get("trades_today") or 0)),
            "history_bars": len(state.get("bars") or []),
            "diagnostics": diag_data,
        },
        "positions": positions,
        "performance": perf["metrics"],
        "equity_curve": perf["equity_curve"],
        "daily_pnl": perf["daily_pnl"],
        "calendar": calendar_data,
        "breakdowns": perf["breakdowns"],
        "recent_trades": {
            "total_in_range": len(trades_asc),
            "items": recent_trades,
        },
        "candles": candles_payload,
    }


# ---------------------------------------------------------------------------
# Sample Preview Data (clearly marked PREVIEW — DATA CONTOH)
# ---------------------------------------------------------------------------

def build_preview_payload(range_days: int = 30) -> dict[str, Any]:
    """Generate realistic sample payload for local design screenshots only."""
    now_utc = datetime.now(timezone.utc)
    now_wib = now_utc.astimezone(WIB)

    # 300 deterministic, realistic M5 gold candles for screenshots.
    import random

    rng = random.Random(20261220)
    bars: list[Candle] = []
    price = 3678.40
    t0 = now_utc.replace(second=0, microsecond=0) - timedelta(minutes=5 * 300)
    t0 = t0 - timedelta(minutes=t0.minute % 5)
    for i in range(300):
        drift = 0.045 if i > 242 else -0.012
        impulse = rng.gauss(0, 0.72) + drift
        if i in (61, 154, 272):
            impulse += rng.choice((-1, 1)) * rng.uniform(0.8, 1.4)
        o = round(price, 2)
        c = round(o + impulse, 2)
        hi = round(max(o, c) + rng.uniform(0.12, 0.72), 2)
        lo = round(min(o, c) - rng.uniform(0.12, 0.72), 2)
        bars.append(Candle(
            time=t0 + timedelta(minutes=5 * i),
            open=o,
            high=hi,
            low=lo,
            close=c,
            volume=80 + int(abs(impulse) * 55) + rng.randrange(0, 45),
        ))
        price = c

    last_close = bars[-1].close
    bid = round(last_close + 0.35, 2)
    ask = round(bid + 0.34, 2)
    # Keep preview internally consistent: equity-balance = +29.70 USC and
    # lot 0.10 => floating price difference is +$2.97.
    entry = round(bid - 2.97, 2)

    class _FakePreviewClient:
        def get_account(self):
            return {
                "settings": {"currency": "USC", "leverage": 2000, "status": "Aktif"},
                "state": {"balance": "684.50", "equity": "714.20", "free_margin": "695.40"},
            }

        def get_snapshot(self):
            return {
                "account_state": {
                    "balance": "684.50",
                    "equity": "714.20",
                    "free_margin": "695.40",
                    "margin": "18.80",
                    "margin_level": "3798.94",
                },
                "positions": [
                    {
                        "position_id": "prev-1001",
                        "instrument": "XAUUSD",
                        "direction": "buy",
                        "volume": "0.10",
                        "open_price": f"{entry:.2f}",
                        "create_time": (now_utc - timedelta(minutes=38)).isoformat(),
                        "state": "open",
                    }
                ],
                "orders": [
                    {
                        "order_id": "sltp-1001",
                        "position_id": "prev-1001",
                        "order_type": "sltp",
                        "state": "placed",
                        "take_profit_price": f"{entry + 5.80:.2f}",
                        "stop_loss_price": f"{entry - 4.20:.2f}",
                    }
                ],
            }

        def get_deals_history(self, from_dt, to_dt, deal_type="close", instrument=None, limit=200):
            sample_trades = [
                (14, 10, "buy", 3662.10, 3667.40, 53.00, "ema", "ema10/20-cross"),
                (13, 16, "sell", 3671.80, 3675.20, -34.00, "smc", "choch"),
                (11, 9, "buy", 3654.00, 3660.10, 61.00, "fractal", "fractal-regime-flip"),
                (9, 14, "buy", 3666.50, 3662.30, -42.00, "ema", "ema10/20-cross"),
                (7, 11, "sell", 3684.20, 3677.60, 66.00, "smc", "choch"),
                (6, 15, "buy", 3672.10, 3676.80, 47.00, "ema", "ema10/20-cross"),
                (4, 13, "sell", 3688.40, 3683.90, 45.00, "fractal", "fractal-regime-flip"),
                (3, 19, "buy", 3679.00, 3674.70, -43.00, "ema", "ema10/20-cross"),
                (2, 10, "sell", 3685.10, 3679.30, 58.00, "smc", "choch"),
                (1, 14, "buy", 3674.50, 3679.60, 51.00, "ema", "ema10/20-cross"),
                (0, 8, "sell", 3686.90, 3682.10, 48.00, "fractal", "fractal-regime-flip"),
            ]
            out = []
            for idx, (days_ago, hour_wib, side, ep, xp, pnl, scout, reason) in enumerate(sample_trades, 1):
                if days_ago >= range_days and range_days == 1 and days_ago > 0:
                    continue
                if days_ago == 0:
                    close_wib = now_wib - timedelta(minutes=35)
                else:
                    close_wib = (now_wib - timedelta(days=days_ago)).replace(hour=hour_wib, minute=25, second=12, microsecond=0)
                    if close_wib > now_wib:
                        close_wib -= timedelta(hours=10)
                open_wib = close_wib - timedelta(minutes=20 + idx * 7)
                if not (from_dt <= close_wib <= to_dt) and deal_type == "close":
                    continue
                pid = f"p-demo-{idx}"
                if deal_type == "open":
                    out.append({
                        "event_time": open_wib.astimezone(timezone.utc).isoformat(),
                        "deal": {
                            "deal_id": f"do-{idx}",
                            "position_id": pid,
                            "type": "open",
                            "direction": side,
                            "instrument": "XAUUSD",
                            "volume": "0.10",
                            "price": f"{ep:.2f}",
                            "scout": scout,
                            "reason": reason,
                        },
                    })
                else:
                    out.append({
                        "event_time": close_wib.astimezone(timezone.utc).isoformat(),
                        "deal": {
                            "deal_id": f"dc-{idx}",
                            "position_id": pid,
                            "type": "close",
                            "direction": "sell" if side == "buy" else "buy",
                            "instrument": "XAUUSD",
                            "volume": "0.10",
                            "price": f"{xp:.2f}",
                            "profit": {"amount": f"{pnl:.2f}", "currency": "USC"},
                            "scout": scout,
                            "reason": reason,
                        },
                    })
            return out

    preview_bot_state = {
        "client": _FakePreviewClient(),
        "account_id": "990001234",
        "symbol": "XAUUSD",
        "interval": 5,
        "dry_run": False,
        "strategy_name": "ema_smc_fractal",
        "strategy_cfg": StrategyConfig(fixed_lot=0.10),
        "bars": bars,
        "last_bid": bid,
        "last_ask": ask,
        "last_tick_at": time.time() - 2.0,
        "last_bar_time": bars[-1].time,
        "started_at": time.time() - 15420,
        "trades_today": 2,
        "point_digits": 2,
        "position": {
            "position_id": "prev-1001",
            "side": "buy",
            "open_price": entry,
            "volume": "0.10",
            "open_bar_start": bars[-7].time,
            "open_time": now_utc - timedelta(minutes=38),
            "tp": round(entry + 5.80, 2),
            "sl": round(entry - 4.20, 2),
            "scout": "ema",
            "reason": "ema10/20-cross",
            "risk": 4.20,
            "time_stop_bars": 0,
            "agent_managed": True,
        },
    }

    class _PreviewBot:
        def dashboard_state(self):
            return preview_bot_state

    payload = build_dashboard_payload(_PreviewBot(), ExnessDataCache(account_ttl=0, deals_ttl=0), range_days=range_days, now_utc=now_utc)
    payload["is_preview"] = True
    payload["preview_banner"] = "PREVIEW — DATA CONTOH"
    return payload


# ---------------------------------------------------------------------------
# HTTP Server & Read-Only Handler
# ---------------------------------------------------------------------------

def _read_asset(path: Path) -> bytes:
    return path.read_bytes()


def _read_image_asset(path: Path) -> bytes | None:
    """Read a JPEG, falling back to its committed base64 text twin.

    The GitHub snapshot push path only carries UTF-8 files, so the deployed
    repo stores killua-dashboard*.jpg.b64; local builds may have the JPEGs.
    """
    if path.is_file():
        return path.read_bytes()
    encoded_path = path.with_name(path.name + ".b64")
    if not encoded_path.is_file():
        return None
    try:
        return base64.b64decode(encoded_path.read_text(encoding="ascii"), validate=False)
    except (OSError, ValueError, binascii.Error):
        return None


def _is_secure_cookie_env(headers: Any) -> bool:
    if headers is not None:
        xfp = str(headers.get("X-Forwarded-Proto", "")).strip().lower()
        if xfp == "https":
            return True
    if os.getenv("RAILWAY_PUBLIC_DOMAIN", "").strip():
        return True
    pub = os.getenv("DASHBOARD_PUBLIC_URL", "").strip().lower()
    if pub.startswith("https://"):
        return True
    return False


class DashboardServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: tuple[str, int],
        bot_obj: Any,
        *,
        preview: bool = False,
        signing_key: bytes | None = None,
        cache: ExnessDataCache | None = None,
    ):
        self.bot_obj = bot_obj
        self.preview = preview
        self.signing_key = signing_key
        self.cache = cache or ExnessDataCache()
        # Magic links are one-time: remember consumed nonces until expiry.
        self.used_magic_nonces: dict[str, float] = {}
        self.used_magic_lock = threading.Lock()
        super().__init__(server_address, DashboardRequestHandler)


class DashboardRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = 15

    def log_message(self, format: str, *args: Any) -> None:
        # Never log query parameters (magic-link token protection).
        safe_path = self.path.split("?", 1)[0]
        log.debug("Dashboard HTTP %s %s %s", self.command, safe_path, args[1] if len(args) > 1 else "")

    def _current_signing_key(self) -> bytes:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        if srv.signing_key is not None:
            return srv.signing_key
        bot_obj = srv.bot_obj
        acct_id = ""
        dash_secret = None
        if bot_obj is not None and hasattr(bot_obj, "cfg"):
            acct_id = getattr(bot_obj.cfg, "account_id", "") or ""
            dash_secret = getattr(bot_obj.cfg, "dashboard_secret", None) or None
        return derive_signing_key(dashboard_secret=dash_secret, account_id=acct_id)

    def _expected_account_fingerprint(self) -> str | None:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        bot_obj = srv.bot_obj
        if bot_obj is not None and hasattr(bot_obj, "cfg"):
            acct_id = getattr(bot_obj.cfg, "account_id", "") or ""
            if acct_id:
                return account_fingerprint(acct_id)
        return None

    def _token_account_matches(self, payload: dict[str, Any] | None) -> bool:
        if not payload:
            return False
        expected = self._expected_account_fingerprint()
        return expected is None or payload.get("a") == expected

    def _is_authenticated(self) -> bool:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        if srv.preview or dashboard_public_enabled():
            return True
        cookie_hdr = self.headers.get("Cookie")
        if not cookie_hdr:
            return False
        c = http.cookies.SimpleCookie()
        try:
            c.load(cookie_hdr)
        except http.cookies.CookieError:
            return False
        morsel = c.get(COOKIE_NAME)
        if not morsel:
            return False
        payload = verify_token(morsel.value, self._current_signing_key(), "session")
        return self._token_account_matches(payload)

    def _send_security_headers(self, extra: dict[str, str] | None = None) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self'; "
            "img-src 'self' data:; connect-src 'self'; "
            "frame-ancestors 'none'; base-uri 'self'; form-action 'none'",
        )
        if extra:
            for k, v in extra.items():
                self.send_header(k, v)

    def _send_bytes(
        self,
        status: int,
        content_type: str,
        body: bytes,
        *,
        head_only: bool = False,
        headers: dict[str, str] | None = None,
    ) -> None:
        try:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self._send_security_headers(headers)
            self.end_headers()
            if not head_only and body:
                self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        *,
        head_only: bool = False,
        headers: dict[str, str] | None = None,
    ) -> None:
        hdrs = {
            "Cache-Control": "no-store, no-cache, must-revalidate, private",
            "Pragma": "no-cache",
        }
        if headers:
            hdrs.update(headers)
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send_bytes(status, "application/json; charset=utf-8", body, head_only=head_only, headers=hdrs)

    def _reject_write(self) -> None:
        self._send_json(
            HTTPStatus.METHOD_NOT_ALLOWED,
            {"error": "method_not_allowed", "message": "Dashboard bersifat read-only (hanya GET/HEAD)."},
            headers={"Allow": "GET, HEAD"},
        )

    def do_POST(self) -> None:
        self._reject_write()

    def do_PUT(self) -> None:
        self._reject_write()

    def do_PATCH(self) -> None:
        self._reject_write()

    def do_DELETE(self) -> None:
        self._reject_write()

    def do_OPTIONS(self) -> None:
        self._reject_write()

    def do_HEAD(self) -> None:
        self._dispatch(head_only=True)

    def do_GET(self) -> None:
        self._dispatch(head_only=False)

    def _dispatch(self, *, head_only: bool) -> None:
        try:
            if len(self.path) > 4096:
                self._send_json(
                    HTTPStatus.REQUEST_URI_TOO_LONG,
                    {"error": "uri_too_long"},
                    head_only=head_only,
                )
                return
            self._dispatch_inner(head_only=head_only)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception as e:
            # Never let a dashboard request crash the handler thread or leak
            # internals/query strings (magic tokens) to the client or logs.
            log.warning("Dashboard request failed: %s", type(e).__name__)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "internal_error", "message": "Dashboard gagal memproses permintaan."},
                head_only=head_only,
            )

    def _dispatch_inner(self, *, head_only: bool) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        query = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)

        if path == "/healthz":
            srv: DashboardServer = self.server  # type: ignore[assignment]
            self._send_json(
                HTTPStatus.OK,
                {"ok": True, "status": "preview" if srv.preview else "ok"},
                head_only=head_only,
            )
            return

        if path in ("/assets/killua-dashboard.jpg", "/assets/killua-dashboard-mobile.jpg"):
            img_path = ASSETS_DIR / path.rsplit("/", 1)[-1]
            img_bytes = _read_image_asset(img_path)
            if img_bytes is None:
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, head_only=head_only)
                return
            self._send_bytes(
                HTTPStatus.OK,
                "image/jpeg",
                img_bytes,
                head_only=head_only,
                headers={"Cache-Control": "public, max-age=3600"},
            )
            return

        if path in (
            "/assets/styles.css",
            "/assets/app.js",
            "/assets/motion.js",
            "/assets/vendor/gsap.min.js",
            "/assets/vendor/ScrollTrigger.min.js",
            "/assets/vendor/lenis.min.js",
        ):
            fname = path.rsplit("/", 1)[-1]
            asset_path = DASHBOARD_ASSETS_DIR / path.removeprefix("/assets/")
            if not asset_path.is_file():
                self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, head_only=head_only)
                return
            ctype = "text/css; charset=utf-8" if fname.endswith(".css") else "application/javascript; charset=utf-8"
            self._send_bytes(
                HTTPStatus.OK,
                ctype,
                _read_asset(asset_path),
                head_only=head_only,
                headers={"Cache-Control": "public, max-age=3600" if "/vendor/" in path else "no-cache"},
            )
            return

        if path == "/auth/login":
            self._handle_login(query, head_only=head_only)
            return

        if path == "/api/dashboard":
            self._handle_api_dashboard(query, head_only=head_only)
            return

        if path == "/":
            self._handle_index(head_only=head_only)
            return

        self._send_json(HTTPStatus.NOT_FOUND, {"error": "not_found"}, head_only=head_only)

    def _handle_login(self, query: dict[str, list[str]], *, head_only: bool) -> None:
        srv: DashboardServer = self.server  # type: ignore[assignment]
        token = (query.get("token") or [""])[0]
        key = self._current_signing_key()
        payload = verify_token(token, key, "magic")
        if not self._token_account_matches(payload):
            payload = None
        if payload is not None and not head_only:
            nonce = str(payload.get("n") or "")
            exp = float(payload.get("exp") or 0)
            now_ts = time.time()
            with srv.used_magic_lock:
                srv.used_magic_nonces = {
                    n: e for n, e in srv.used_magic_nonces.items() if e > now_ts
                }
                if not nonce or nonce in srv.used_magic_nonces:
                    payload = None
                else:
                    srv.used_magic_nonces[nonce] = exp
        if payload is None:
            html = (
                "<!doctype html><html lang='id'><head><meta charset='utf-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1'>"
                "<title>Link Login Tidak Valid — KILLUA BLITZ</title>"
                "<link rel='stylesheet' href='/assets/styles.css'></head>"
                "<body class='locked-body'><main class='lock-wrap'>"
                "<section class='glass lock-card'>"
                "<div class='lock-badge'>AKSES DITOLAK</div>"
                "<h1>Link Login Kedaluwarsa atau Tidak Valid</h1>"
                "<p>Kirim perintah <code>/dashboard</code> ke bot Telegram Anda untuk "
                "mendapatkan link login baru (berlaku 10 menit).</p>"
                "<a class='btn-ghost' href='/'>Kembali ke Beranda</a>"
                "</section></main></body></html>"
            ).encode("utf-8")
            self._send_bytes(
                HTTPStatus.UNAUTHORIZED,
                "text/html; charset=utf-8",
                html,
                head_only=head_only,
                headers={"Cache-Control": "no-store"},
            )
            return

        if head_only:
            # Link scanners use HEAD; do not consume the one-time link or
            # issue a session for anything except the owner's real GET.
            self._send_bytes(
                HTTPStatus.OK,
                "text/plain; charset=utf-8",
                b"ok",
                head_only=True,
                headers={"Cache-Control": "no-store"},
            )
            return

        acct_id = ""
        if srv.bot_obj is not None and hasattr(srv.bot_obj, "cfg"):
            acct_id = getattr(srv.bot_obj.cfg, "account_id", "") or ""
        session_tok = sign_token(key, "session", SESSION_TTL_SECONDS, account_id=acct_id)
        cookie_parts = [
            f"{COOKIE_NAME}={session_tok}",
            "Path=/",
            f"Max-Age={SESSION_TTL_SECONDS}",
            "HttpOnly",
            "SameSite=Lax",
        ]
        if _is_secure_cookie_env(self.headers):
            cookie_parts.append("Secure")
        cookie_val = "; ".join(cookie_parts)

        try:
            self.send_response(HTTPStatus.FOUND)
            self.send_header("Location", "/")
            self.send_header("Set-Cookie", cookie_val)
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", "0")
            self._send_security_headers()
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _handle_index(self, *, head_only: bool) -> None:
        if not self._is_authenticated():
            locked_path = DASHBOARD_ASSETS_DIR / "locked.html"
            if locked_path.is_file():
                body = _read_asset(locked_path)
            else:
                body = (
                    "<!doctype html><html lang='id'><head><meta charset='utf-8'>"
                    "<title>KILLUA BLITZ — Terkunci</title></head>"
                    "<body><h1>Dashboard Terkunci</h1>"
                    "<p>Kirim /dashboard ke bot Telegram owner untuk login.</p></body></html>"
                ).encode("utf-8")
            self._send_bytes(
                HTTPStatus.OK,
                "text/html; charset=utf-8",
                body,
                head_only=head_only,
                headers={"Cache-Control": "no-store"},
            )
            return

        index_path = DASHBOARD_ASSETS_DIR / "index.html"
        if not index_path.is_file():
            self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "missing_ui"}, head_only=head_only)
            return
        self._send_bytes(
            HTTPStatus.OK,
            "text/html; charset=utf-8",
            _read_asset(index_path),
            head_only=head_only,
            headers={"Cache-Control": "no-store"},
        )

    def _handle_api_dashboard(self, query: dict[str, list[str]], *, head_only: bool) -> None:
        if not self._is_authenticated():
            self._send_json(
                HTTPStatus.UNAUTHORIZED,
                {
                    "error": "unauthorized",
                    "message": "Akses terkunci. Kirim /dashboard ke bot Telegram untuk login.",
                },
                head_only=head_only,
            )
            return

        raw_range = (query.get("range") or [""])[0].strip()
        if not raw_range:
            range_days = 30
        else:
            try:
                range_days = int(raw_range)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_range", "allowed": sorted(ALLOWED_RANGES)},
                    head_only=head_only,
                )
                return
            if range_days not in ALLOWED_RANGES:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {"error": "invalid_range", "allowed": sorted(ALLOWED_RANGES)},
                    head_only=head_only,
                )
                return

        srv: DashboardServer = self.server  # type: ignore[assignment]
        if srv.preview:
            payload = build_preview_payload(range_days=range_days)
        else:
            payload = build_dashboard_payload(srv.bot_obj, srv.cache, range_days=range_days)
        self._send_json(HTTPStatus.OK, payload, head_only=head_only)


# ---------------------------------------------------------------------------
# Lifecycle Helpers (for bot.py + CLI preview)
# ---------------------------------------------------------------------------

def start_dashboard_thread(
    bot_obj: Any,
    host: str = "0.0.0.0",
    port: int | None = None,
    preview: bool = False,
) -> tuple[DashboardServer | None, threading.Thread | None]:
    """Start the dashboard HTTP server in a daemon thread (fail-safe)."""
    try:
        resolved_port = port if port is not None else int(os.getenv("PORT", "8080") or "8080")
        server = DashboardServer((host, resolved_port), bot_obj, preview=preview)
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.5},
            daemon=True,
            name="dashboard-http",
        )
        thread.start()
        log.info("Dashboard web server listening on http://%s:%d (read-only)", host, resolved_port)
        return server, thread
    except Exception as e:
        log.warning("Dashboard startup failed (trading continues normally): %s", e)
        return None, None


def stop_dashboard_server(server: DashboardServer | None) -> None:
    if server is None:
        return
    try:
        server.shutdown()
        server.server_close()
    except Exception as e:
        log.warning("Dashboard shutdown warning: %s", e)


def main() -> int:
    parser = argparse.ArgumentParser(description="KILLUA BLITZ Read-Only Dashboard")
    parser.add_argument("--preview", action="store_true", help="Jalankan mode preview lokal dengan data contoh")
    parser.add_argument("--host", default="127.0.0.1", help="Host bind (default 127.0.0.1 untuk preview)")
    parser.add_argument("--port", type=int, default=int(os.getenv("PORT", "8080") or "8080"))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    if not args.preview:
        print("Gunakan --preview untuk mode screenshot lokal, atau jalankan via bot.py.")
        return 1

    server = DashboardServer((args.host, args.port), None, preview=True)
    print(f"KILLUA BLITZ Preview Dashboard berjalan di http://{args.host}:{args.port} (PREVIEW — DATA CONTOH)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        stop_dashboard_server(server)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
