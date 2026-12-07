"""
Killua Blitz — ETHUSDT perpetual futures bot for Bybit (Railway).

Specs (user-confirmed, 2026-12-07):
  1. Runs on Railway (see Dockerfile / railway.json).
  2. Bybit CEX API (pybit, Unified Trading, linear / USDT perp).
  3. Leverage 100x, CROSS margin.
  4. Order notional USDT 1000 per trade  =>  margin $10 at 100x.
     qty = 1000 / entry_price, rounded down to Bybit qty step.
  5. Pair ETHUSDT only.
  6. Strategy = Smart Money Breakout Signals [AlgoAlpha]:
     swingSize 25 pivots, BOS/CHoCH break of last swing
     high/low, one signal per level (see strategy.py).
  7. TP focus / only TP1 = NEAREST target (prevHigh + dist/3
     long / prevLow - dist/3 short). This is the level the
     indicator's stats table calls "TP1 Win Rate" (100% on
     the user's ETHUSDT 5m screenshot, 69 signals).
     No TP2 / TP3 orders are placed.
  8. SL only -0.5% from entry price
     (long: entry*0.995, short: entry*1.005).
  9. Entry ASAP on CHoCH/BOS: ENTRY_MODE=live (default) reacts
     to the live price the moment it crosses the swing level
     via the Bybit kline websocket. Set ENTRY_MODE=close to
     wait for the 5m candle to close instead (the indicator's
     default 'Candle Close' confirmation, slower but no
     intrabar repaint).

REAL ACCOUNT — this bot trades real money on Bybit mainnet
(user's explicit choice, 2026-12-07, no testnet):
  * BYBIT_TESTNET defaults to "false" (mainnet).
  * LIVE_TRADING defaults to "true" — it places real orders
    as soon as it runs with valid API keys.
  * 100x leverage is extremely risky: a 1% move against you
    wipes the $10 margin (liquidation is near the 0.5% SL,
    but slippage / gaps can exceed it). Never trade money
    you cannot afford to lose.
  * API keys go in Railway environment variables ONLY.
    Never paste them in chat, never commit them to git.
    Create a Bybit key with Futures trading only, no
    withdrawal, IP-whitelisted to Railway if possible.
  * One open position at a time, ETHUSDT only, no
    martingale, no position adding.
"""

import logging
import math
import os
import signal
import sys
import time

from dotenv import load_dotenv

from strategy import BreakoutStrategy
from telegram_notify import format_entry as tg_format_entry
from telegram_notify import format_start as tg_format_start
from telegram_notify import notify as tg_notify

load_dotenv()

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [KilluaBlitz] %(levelname)s %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
log = logging.getLogger("killua-blitz")

# ---------------------------------------------------------------- config
SYMBOL = os.getenv("SYMBOL", "ETHUSDT")
INTERVAL = os.getenv("INTERVAL", "5")          # 5-minute candles, as in screenshot
SWING_SIZE = int(os.getenv("SWING_SIZE", "25"))
ENTRY_MODE = os.getenv("ENTRY_MODE", "live")   # "live" (ASAP) or "close"
LEVERAGE = int(os.getenv("LEVERAGE", "100"))
ORDER_NOTIONAL_USDT = float(os.getenv("ORDER_NOTIONAL_USDT", "1000"))
SL_PCT = float(os.getenv("SL_PCT", "0.005"))   # 0.5%
TESTNET = os.getenv("BYBIT_TESTNET", "false").lower() == "true"
LIVE_TRADING = os.getenv("LIVE_TRADING", "true").lower() == "true"
API_KEY = os.getenv("BYBIT_API_KEY", "")
API_SECRET = os.getenv("BYBIT_API_SECRET", "")

CATEGORY = "linear"  # USDT perpetual


def qty_for(price: float, qty_step: float, min_qty: float) -> float:
    raw = ORDER_NOTIONAL_USDT / price
    qty = math.floor(raw / qty_step) * qty_step
    qty = round(qty, 10)
    if qty < min_qty:
        raise ValueError(
            f"qty {qty} < Bybit minQty {min_qty} at price {price}")
    return qty


def round_price(price: float, tick: float) -> float:
    return round(math.floor(price / tick) * tick, 10)


class KilluaBlitz:
    def __init__(self):
        from pybit.unified_trading import HTTP, WebSocket

        self.strategy = BreakoutStrategy(swing_size=SWING_SIZE, sl_pct=SL_PCT)
        self.qty_step = 0.01
        self.min_qty = 0.01
        self.tick_size = 0.01
        self.has_position = False
        self._stop = False

        if not API_KEY or not API_SECRET:
            raise SystemExit(
                "BYBIT_API_KEY / BYBIT_API_SECRET not set. "
                "Set them in Railway variables (never in chat / git).")
        self.http = HTTP(testnet=TESTNET, api_key=API_KEY, api_secret=API_SECRET)
        self.ws = WebSocket(testnet=TESTNET, channel_type=CATEGORY)
        log.info("symbol=%s interval=%sm swing=%d entry=%s lev=%dx cross "
                 "notional=$%.0f testnet=%s LIVE=%s",
                 SYMBOL, INTERVAL, SWING_SIZE, ENTRY_MODE, LEVERAGE,
                 ORDER_NOTIONAL_USDT, TESTNET, LIVE_TRADING)
        if LIVE_TRADING and not TESTNET:
            log.warning("LIVE MAINNET TRADING ENABLED — real money, 100x!")

    # ---- Bybit setup ----
    def setup(self):
        info = self.http.get_instruments_info(category=CATEGORY, symbol=SYMBOL)
        lot = info["result"]["list"][0]["lotSizeFilter"]
        price = info["result"]["list"][0]["priceFilter"]
        self.qty_step = float(lot["qtyStep"])
        self.min_qty = float(lot["minOrderQty"])
        self.tick_size = float(price["tickSize"])
        log.info("qtyStep=%s minQty=%s tickSize=%s",
                 self.qty_step, self.min_qty, self.tick_size)
        # 100x CROSS, one-way mode (positionIdx 0)
        try:
            self.http.set_leverage(category=CATEGORY, symbol=SYMBOL,
                                   buyLeverage=str(LEVERAGE),
                                   sellLeverage=str(LEVERAGE))
            log.info("leverage set to %dx", LEVERAGE)
        except Exception as e:  # already set / same value is fine
            log.info("set_leverage: %s", e)
        try:
            self.http.switch_margin_mode(category=CATEGORY, symbol=SYMBOL,
                                         tradeMode=0, buyLeverage=str(LEVERAGE),
                                         sellLeverage=str(LEVERAGE))
            log.info("margin mode: CROSS (tradeMode=0)")
        except Exception as e:
            log.info("switch_margin_mode: %s", e)
        self.refresh_position()
        self.load_history()

    def refresh_position(self):
        pos = self.http.get_positions(category=CATEGORY, symbol=SYMBOL)
        size = float(pos["result"]["list"][0]["size"])
        self.has_position = size != 0
        log.info("open position size=%s", size)

    def load_history(self):
        klines = self.http.get_kline(category=CATEGORY, symbol=SYMBOL,
                                     interval=INTERVAL, limit=200)
        rows = sorted(klines["result"]["list"], key=lambda r: int(r[0]))
        for r in rows:
            self.strategy.check_closed_candle({
                "open": float(r[1]), "high": float(r[2]),
                "low": float(r[3]), "close": float(r[4])})
        log.info("history loaded: %d closed %sm candles, "
                 "prevHigh=%s prevLow=%s",
                 len(rows), INTERVAL,
                 self.strategy.prev_high, self.strategy.prev_low)

    # ---- trading ----
    def on_signal(self, sig):
        log.info("SIGNAL %s %s entry=%.2f TP1=%.2f SL=%.2f "
                 "level=%.2f dist=%.2f length=%d",
                 sig.side, sig.label, sig.entry_price, sig.tp_price,
                 sig.sl_price, sig.level, sig.dist, sig.length)
        self.refresh_position()
        if self.has_position:
            log.info("skip: already in a position")
            return
        # TP1 must still be ahead of entry. On a big breakout
        # candle the close can already be past TP1 — placing a
        # long with TP below entry (or short with TP above it)
        # would close instantly, so skip that signal instead.
        if sig.side == "Buy" and sig.tp_price <= sig.entry_price:
            log.info("skip: TP1 %.2f already passed at entry %.2f",
                     sig.tp_price, sig.entry_price)
            return
        if sig.side == "Sell" and sig.tp_price >= sig.entry_price:
            log.info("skip: TP1 %.2f already passed at entry %.2f",
                     sig.tp_price, sig.entry_price)
            return
        qty = qty_for(sig.entry_price, self.qty_step, self.min_qty)
        tp = round_price(sig.tp_price, self.tick_size)
        sl = round_price(sig.sl_price, self.tick_size)
        log.info("order: %s %.4f ETH (~$%.0f notional, ~$%.2f margin) "
                 "TP1=%.2f SL=%.2f", sig.side, qty,
                 qty * sig.entry_price, qty * sig.entry_price / LEVERAGE,
                 tp, sl)
        if not LIVE_TRADING:
            log.info("DRY RUN (LIVE_TRADING=false) — no order placed")
            return
        self.http.place_order(
            category=CATEGORY, symbol=SYMBOL, side=sig.side,
            orderType="Market", qty=str(qty),
            takeProfit=str(tp), stopLoss=str(sl),
            tpTriggerBy="LastPrice", slTriggerBy="LastPrice",
            positionIdx=0)
        self.has_position = True
        log.info("MARKET ORDER PLACED %s %s ETH TP1=%s SL=%s",
                 sig.side, qty, tp, sl)
        tg_notify(tg_format_entry(
            sig, qty, tp, sl, SYMBOL, INTERVAL, LEVERAGE,
            ORDER_NOTIONAL_USDT))

    # ---- websocket ----
    def _kline_handler(self, msg):
        data = msg.get("data") or []
        if not data:
            return
        k = data[0]
        candle = {"open": float(k["open"]), "high": float(k["high"]),
                  "low": float(k["low"]), "close": float(k["close"])}
        if k.get("confirm"):  # candle closed
            sig = self.strategy.check_closed_candle(candle)
            if sig and ENTRY_MODE == "close":
                self.on_signal(sig)
            self.refresh_position()
        elif ENTRY_MODE == "live":
            sig = self.strategy.check_live_price(candle["close"])
            if sig:
                self.on_signal(sig)

    def run(self):
        self.setup()
        tg_notify(tg_format_start(
            SYMBOL, INTERVAL, LEVERAGE, ORDER_NOTIONAL_USDT,
            ENTRY_MODE, SWING_SIZE, LIVE_TRADING, TESTNET))
        self.ws.kline_stream(INTERVAL, SYMBOL, self._kline_handler)
        log.info("listening to %s %sm kline — waiting for BOS/CHoCH…",
                 SYMBOL, INTERVAL)
        while not self._stop:
            time.sleep(1)

    def stop(self, *_):
        self._stop = True
        log.info("shutting down…")


if __name__ == "__main__":
    bot = KilluaBlitz()
    signal.signal(signal.SIGINT, bot.stop)
    signal.signal(signal.SIGTERM, bot.stop)
    try:
        bot.run()
    except KeyboardInterrupt:
        pass
