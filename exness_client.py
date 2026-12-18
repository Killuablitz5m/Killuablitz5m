"""Exness Trading API client.

Implements the official Exness API (public portal snapshot 2026-11-19,
https://www.exness-api.com):

* Auth: API key identifier in ``EXN-API-KEY`` + Ed25519-signed requests.
  Signed JSON payload ``{api_key, idempotency_key, timestamp,
  sign_version, method, path, body_hash}``; ``body_hash`` is the
  base64url SHA-256 of the transmitted body bytes (empty body hash is
  the constant ``47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU``).
  ``EXN-DATA`` = base64url(payload bytes), ``EXN-SIGN`` =
  base64url(Ed25519 signature of those same bytes).
* Exness-generated signing material is a 128-char hex string: first 32
  bytes = Ed25519 seed, final 32 bytes = public key. A PKCS#8 PEM key
  is also accepted.
* Server timestamp tolerance is 3 s (request accepted only when
  ``0 <= server_now - signed_timestamp <= 3000``), so the client syncs
  a clock offset from HTTP ``Date`` response headers and aims the
  signed timestamp ~300 ms behind the server clock.
* Gateway ``https://api.exness.com`` (or the DNS-widget host from Key
  Management). Account Access Point is discovered once via signed
  ``GET /v1/trading/access-point?account_id={id}`` and cached.

Endpoints used (all verified against the API reference):
* GET  /v1/configuration/accounts/{id}/account
* GET  /v1/configuration/accounts/{id}/limits
* GET  /v1/configuration/accounts/{id}/instruments
* GET  /v1/configuration/accounts/{id}/instruments/{instrument}/conditions
* GET  /v1/market-data/accounts/{id}/candles
* GET  /v1/trading/accounts/{id}/snapshot
* GET  /v1/trading/accounts/{id}/operations/{operation_id}
* GET  /v1/history/accounts/{id}/deals
* POST /v1/trading/accounts/{id}/positions
* PATCH /v1/trading/accounts/{id}/orders/{order_id}   (modify order)
* DELETE /v1/trading/accounts/{id}/positions/{position_id}
* WS   /v1/server-events/accounts/{id}/ws/ticks
* WS   /v1/server-events/accounts/{id}/ws/events

No secret is ever logged. Only error codes / messages from responses
are surfaced.
"""
from __future__ import annotations

import base64
import hashlib
import json
import logging
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from email.utils import parsedate_to_datetime
from datetime import timezone


def _iso_z(dt) -> str:
    """Format a datetime as UTC ISO-8601 with a Z suffix.

    Naive datetimes are assumed to already be UTC.
    """
    if dt.tzinfo is not None:
        dt = dt.astimezone(timezone.utc)
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")

log = logging.getLogger("xau-sweep.exness")

EMPTY_BODY_HASH = "47DEQpj8HBSa-_TImW-5JCeuQeRkm5NMpJWZG3hSuFU"
# RFC 8410 PKCS#8 DER prefix for a 32-byte Ed25519 seed.
_ED25519_DER_PREFIX = bytes.fromhex("302e020100300506032b657004220420")
GATEWAY_DEFAULT = "https://api.exness.com"

TERMINAL_OPERATION_STATUS = {"confirmed", "rejected", "failed"}


class ExnessApiError(Exception):
    def __init__(self, status: int | None, code: str | None,
                 message: str | None):
        super().__init__(f"Exness API error HTTP {status} code={code}: {message}")
        self.status = status
        self.code = code
        self.message = message


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _body_hash(body: bytes) -> str:
    if not body:
        return EMPTY_BODY_HASH
    return _b64url(hashlib.sha256(body).digest())


def load_signing_key(text: str):
    """Load an Ed25519 signing key from Exness 128-hex material or PEM.

    Returns a ``cryptography`` private key object. For the 128-hex form
    the public half is verified against the seed, exactly like the
    official code examples.
    """
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )

    text = text.strip()
    if text.startswith("-----BEGIN"):
        key = serialization.load_pem_private_key(text.encode(), password=None)
    else:
        if len(text) != 128 or any(c not in "0123456789abcdefABCDEF"
                                   for c in text):
            raise ValueError(
                "EXNESS_PRIVATE_KEY must be 128 hex characters or an "
                "unencrypted PKCS#8 PEM key")
        raw = bytes.fromhex(text)
        seed, pub = raw[:32], raw[32:]
        key = serialization.load_der_private_key(
            _ED25519_DER_PREFIX + seed, password=None)
        actual_pub = key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        if actual_pub != pub:
            raise ValueError(
                "Private key public half does not match its seed")
    if not isinstance(key, Ed25519PrivateKey):
        raise ValueError("Expected an Ed25519 private key")
    return key


def build_signed_headers(api_key: str, key, method: str, path: str,
                         body: bytes = b"", idempotency_key: str = "",
                         timestamp_ms: int | None = None) -> dict[str, str]:
    """Build the signed EXN-* headers for one request.

    ``timestamp_ms`` is injected for tests (the documented RFC 8032
    test vector); normally it is the current time in milliseconds.
    """
    ts = timestamp_ms if timestamp_ms is not None else int(time.time() * 1000)
    payload = json.dumps({
        "api_key": api_key,
        "idempotency_key": idempotency_key,
        "timestamp": ts,
        "sign_version": 1,
        "method": method.upper(),
        "path": path,
        "body_hash": _body_hash(body),
    }, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    signature = key.sign(payload)
    return {
        "EXN-API-KEY": api_key,
        "EXN-IDEMPOTENCY-KEY": idempotency_key,
        "EXN-TIMESTAMP": str(ts),
        "EXN-SIGN-VERSION": "1",
        "EXN-DATA": _b64url(payload),
        "EXN-SIGN": _b64url(signature),
    }


def new_idempotency_key(prefix: str) -> str:
    """Unique write key: 5-128 chars in [A-Za-z0-9._~-]."""
    return f"{prefix}-{uuid.uuid4().hex}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise ExnessApiError(None, "REDIRECT",
                             f"Unexpected redirect to {newurl}")


class ExnessClient:
    def __init__(self, api_key: str, private_key_text: str, account_id: str,
                 gateway: str = GATEWAY_DEFAULT, timeout: float = 15.0):
        if not api_key or not private_key_text or not account_id:
            raise ValueError(
                "EXNESS_API_KEY, EXNESS_PRIVATE_KEY and EXNESS_ACCOUNT_ID "
                "are all required")
        if not account_id.isdigit() or int(account_id) <= 0:
            raise ValueError("EXNESS_ACCOUNT_ID must be a positive integer "
                             "as a decimal string")
        self.api_key = api_key
        self.account_id = account_id
        self.gateway = gateway.rstrip("/")
        self.timeout = timeout
        self._key = load_signing_key(private_key_text)
        self._clock_offset_ms = 0
        self._access_point: str | None = None
        self._opener = urllib.request.build_opener(_NoRedirect())

    # -- clock sync ----------------------------------------------------
    def _sync_clock(self, headers) -> None:
        date = headers.get("Date") if headers else None
        if not date:
            return
        try:
            server_dt = parsedate_to_datetime(date)
            server_ms = int(server_dt.timestamp() * 1000)
            self._clock_offset_ms = server_ms - int(time.time() * 1000)
        except Exception:
            pass

    def _timestamp_ms(self) -> int:
        # Aim ~300 ms behind the server clock: the server accepts
        # 0 <= server_now - signed_timestamp <= 3000.
        return int(time.time() * 1000) + self._clock_offset_ms - 300

    # -- low-level request ----------------------------------------------
    def _request(self, method: str, path: str, base: str | None = None,
                 body: dict | None = None, idempotency_key: str = "",
                 _retry_auth: bool = True, _rate_retries: int = 3) -> dict:
        body_bytes = (json.dumps(body, separators=(",", ":"),
                                 ensure_ascii=False).encode("utf-8")
                      if body is not None else b"")
        base = (base or self._access_point or self.gateway).rstrip("/")
        headers = build_signed_headers(
            self.api_key, self._key, method, path, body_bytes,
            idempotency_key=idempotency_key,
            timestamp_ms=self._timestamp_ms())
        if body_bytes:
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(base + path, data=body_bytes or None,
                                     headers=headers, method=method.upper())
        try:
            with self._opener.open(req, timeout=self.timeout) as resp:
                self._sync_clock(resp.headers)
                raw = resp.read()
                return json.loads(raw) if raw else {}
        except urllib.error.HTTPError as e:
            self._sync_clock(e.headers)
            if e.code == 429 and _rate_retries > 0:
                retry_after = e.headers.get("Retry-After") if e.headers else None
                wait = float(retry_after) if retry_after else 5.0
                log.warning("Rate limited (429), backing off %.1fs", wait)
                time.sleep(min(wait, 30))
                return self._request(method, path, base, body,
                                     idempotency_key, _retry_auth,
                                     _rate_retries - 1)
            if e.code == 429:
                raise ExnessApiError(429, "REQUEST_RATE_LIMIT",
                                     "Rate limited, retries exhausted")
            code, message = None, None
            try:
                err = json.loads(e.read() or b"{}")
                code = err.get("code") or err.get("error_code")
                message = err.get("error_message") or err.get("message")
            except Exception:
                pass
            if e.code in (401, 403) and _retry_auth:
                # Possibly a stale clock offset: re-sync and retry once.
                self._clock_offset_ms = 0
                return self._request(method, path, base, body,
                                     idempotency_key, False)
            raise ExnessApiError(e.code, code, message or f"HTTP {e.code}")
        except urllib.error.URLError as e:
            raise ExnessApiError(None, "NETWORK", str(e.reason))

    # -- discovery / configuration ---------------------------------------
    def discover_access_point(self) -> str:
        if self._access_point:
            return self._access_point
        res = self._request(
            "GET",
            f"/v1/trading/access-point?account_id={self.account_id}",
            base=self.gateway)
        ap = res.get("access_point")
        if not isinstance(ap, str) or not ap:
            raise ExnessApiError(None, "DISCOVERY",
                                 "Discovery response is missing access_point")
        self._access_point = ap.rstrip("/")
        log.info("Discovered Access Point: %s", self._access_point)
        return self._access_point

    def get_account(self) -> dict:
        self.discover_access_point()
        return self._request(
            "GET", f"/v1/configuration/accounts/{self.account_id}/account")

    def get_limits(self) -> dict:
        self.discover_access_point()
        return self._request(
            "GET", f"/v1/configuration/accounts/{self.account_id}/limits")

    def get_instruments(self) -> list[str]:
        self.discover_access_point()
        res = self._request(
            "GET",
            f"/v1/configuration/accounts/{self.account_id}/instruments")
        return res.get("instruments", []) or []

    def get_instrument_condition(self, instrument: str) -> dict:
        self.discover_access_point()
        return self._request(
            "GET",
            "/v1/configuration/accounts/{}/instruments/{}/conditions".format(
                self.account_id, urllib.parse.quote(instrument, safe="")))

    # -- market data -------------------------------------------------------
    def get_candles(self, instrument: str, timeframe: str, from_dt,
                    to_dt=None, count: int | None = None,
                    price_type: str = "both") -> list[dict]:
        """Candle history (oldest first).

        Either ``to_dt`` or ``count`` must be given (docs: ``from`` plus
        ``to`` or a nonzero ``count`` between -1000 and 1000).
        """
        self.discover_access_point()
        params = {
            "instrument": instrument,
            "price_type": price_type,
            "timeframe": timeframe,
            "from": _iso_z(from_dt),
        }
        if to_dt is not None:
            params["to"] = _iso_z(to_dt)
        elif count is not None:
            params["count"] = str(count)
        else:
            raise ValueError("get_candles needs to_dt or count")
        query = urllib.parse.urlencode(params)
        res = self._request(
            "GET", f"/v1/market-data/accounts/{self.account_id}/candles?{query}")
        return res.get("candles", []) or []

    # -- trading state -------------------------------------------------------
    def get_snapshot(self) -> dict:
        self.discover_access_point()
        return self._request(
            "GET", f"/v1/trading/accounts/{self.account_id}/snapshot")

    def get_operation_status(self, operation_id: str) -> dict:
        self.discover_access_point()
        return self._request(
            "GET",
            f"/v1/trading/accounts/{self.account_id}/operations/{operation_id}")

    def get_deals_history(self, from_dt, to_dt, deal_type: str = "open",
                          instrument: str | None = None,
                          limit: int = 200) -> list[dict]:
        self.discover_access_point()
        params = {
            "from": _iso_z(from_dt),
            "to": _iso_z(to_dt),
            "limit": str(limit),
            "deal_type": deal_type,
        }
        if instrument:
            params["instrument"] = instrument
        query = urllib.parse.urlencode(params)
        res = self._request(
            "GET",
            f"/v1/history/accounts/{self.account_id}/deals?{query}")
        return res.get("items", []) or []

    # -- trading operations --------------------------------------------------
    def open_position(self, instrument: str, side: str, volume: str,
                      stop_loss_price: str | None = None,
                      take_profit_price: str | None = None,
                      comment: str | None = None,
                      idempotency_key: str | None = None) -> dict:
        """POST /positions. Returns the 202 ACK {operation_id, ...}."""
        body: dict = {"instrument": instrument, "side": side,
                      "volume": volume}
        if stop_loss_price is not None:
            body["stop_loss_price"] = stop_loss_price
        if take_profit_price is not None:
            body["take_profit_price"] = take_profit_price
        if comment:
            body["comment"] = comment
        return self._request(
            "POST",
            f"/v1/trading/accounts/{self.account_id}/positions",
            body=body,
            idempotency_key=idempotency_key
            or new_idempotency_key("open-position"))

    def modify_order(self, order_id: str,
                     stop_loss_price: str | None = None,
                     take_profit_price: str | None = None,
                     price: str | None = None,
                     comment: str | None = None,
                     idempotency_key: str | None = None) -> dict:
        """PATCH /orders/{order_id} (operationId modifyOrder).

        Documented in the official Exness API developer portal
        (ModifyOrderRequest: price / stop_loss_price /
        take_profit_price, at least one required). There is NO
        documented PATCH for a position itself: an open position's
        SL/TP live on a separate active order of type "sltp" linked
        by position_id in the snapshot's orders list, and this is
        the documented way to move its levels. Returns the 202 ACK;
        confirm via wait_for_operation. Live behaviour on an sltp
        order has not been observed yet — callers must verify via
        snapshot and fall back if it does not take.
        """
        body: dict = {}
        if price is not None:
            body["price"] = price
        if stop_loss_price is not None:
            body["stop_loss_price"] = stop_loss_price
        if take_profit_price is not None:
            body["take_profit_price"] = take_profit_price
        if comment is not None:
            body["comment"] = comment
        if not body:
            raise ValueError(
                "modify_order needs price, stop_loss_price or "
                "take_profit_price")
        return self._request(
            "PATCH",
            f"/v1/trading/accounts/{self.account_id}/orders/{order_id}",
            body=body,
            idempotency_key=idempotency_key
            or new_idempotency_key("modify-order"))

    def close_position(self, position_id: str, volume: str | None = None,
                       idempotency_key: str | None = None) -> dict:
        """DELETE /positions/{id}. Returns the 202 ACK."""
        path = (f"/v1/trading/accounts/{self.account_id}/positions/"
                f"{position_id}")
        if volume is not None:
            path += f"?volume={urllib.parse.quote(volume, safe='')}"
        return self._request(
            "DELETE", path, body=None,
            idempotency_key=idempotency_key
            or new_idempotency_key("close-position"))

    def wait_for_operation(self, operation_id: str, timeout: float = 30.0,
                           poll_interval: float = 1.0) -> dict:
        """Poll operation status until terminal (confirmed/rejected/failed)."""
        deadline = time.time() + timeout
        last: dict = {}
        while time.time() < deadline:
            last = self.get_operation_status(operation_id)
            status = last.get("status")
            if status in TERMINAL_OPERATION_STATUS:
                return last
            time.sleep(poll_interval)
        last.setdefault("status", "timeout")
        return last


# ---------------------------------------------------------------------------
# WebSocket (ticks + events), reconnecting, runs in its own thread
# ---------------------------------------------------------------------------

class ExnessWS(threading.Thread):
    """One signed WebSocket subscription with automatic reconnect.

    ``on_message`` receives each parsed JSON message. The thread keeps
    reconnecting with backoff until :meth:`stop` is called; a failure
    never kills the trading loop (REST polling is the backstop).
    """

    def __init__(self, client: ExnessClient, path: str,
                 subscribe: dict, on_message, name: str = "exness-ws"):
        super().__init__(name=name, daemon=True)
        self.client = client
        self.path = path
        self.subscribe = subscribe
        self.on_message = on_message
        self._stop = threading.Event()
        self.connected = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def _connect_once(self):
        import websocket  # websocket-client

        ap = self.client.discover_access_point()
        ws_url = ("wss://" if ap.startswith("https://") else "ws://") + \
            ap.split("://", 1)[1] + self.path
        headers = build_signed_headers(
            self.client.api_key, self.client._key, "GET", self.path, b"",
            idempotency_key="", timestamp_ms=self.client._timestamp_ms())
        header_list = [f"{k}: {v}" for k, v in headers.items()]
        ws = websocket.WebSocketApp(
            ws_url, header=header_list,
            subprotocols=["exness-ws-protocol"],
            on_open=lambda w: (self.connected.set(),
                               w.send(json.dumps(
                                   {"id": f"sub-{uuid.uuid4().hex[:8]}",
                                    "subscribe": self.subscribe}))),
            on_message=lambda w, msg: self._handle(msg),
            on_error=lambda w, err: log.warning("WS %s error: %s",
                                                self.name, err),
            on_close=lambda w, code, msg: self.connected.clear(),
        )
        ws.run_forever(ping_interval=20, ping_timeout=10)

    def _handle(self, raw: str) -> None:
        try:
            msg = json.loads(raw)
        except Exception:
            return
        if isinstance(msg, dict):
            try:
                self.on_message(msg)
            except Exception:
                log.exception("WS %s message handler failed", self.name)

    def run(self) -> None:
        backoff = 1.0
        while not self._stop.is_set():
            try:
                self._connect_once()
            except Exception as e:  # never crash the bot on WS failure
                log.warning("WS %s connect failed: %s", self.name, e)
            if self._stop.wait(timeout=min(backoff, 30)):
                break
            backoff = min(backoff * 2, 30)
