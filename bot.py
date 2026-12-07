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
     swingSize 10 pivots (whole bot on swing 10, user
     choice 2026-12-07), BOS/CHoCH break of last swing
     high/low, one signal per level (see strategy.py).
  7. TP focus / only TP1 = FLAT $3 from entry (user choice,
     2026-12-07): long entry 1415 -> TP 1418,
     short entry 1415 -> TP 1412. No TP2 / TP3 orders
     are placed. The indicator's dist-based TP is no
     longer used for the TP price.
  8. SL only -$6 / +$6 FLAT from entry price
     (long: entry-6, short: entry+6).
  9. Entry: ENTRY_MODE=limit (default, since 2026-12-07 fix).
     The bot PREDICTS the BOS/CHoCH and places a CONDITIONAL
     limit order at the swing level (Buy @ prevHigh,
     Sell @ prevLow) with TP1 + SL attached, so the fill
     price IS the level — no more market-order lag (the old
     live mode entered at 1464 instead of 1462, and at 1418
     instead of 1421, after TP1 was already passed).
     Conditional, not a plain Limit: a plain Buy Limit above
     the market (or Sell Limit below it) would fill
     IMMEDIATELY at the market price instead of waiting for
     the level, so the order carries triggerPrice=level,
     triggerBy=LastPrice, triggerDirection=1 (Buy, price
     rises to level) or 2 (Sell, price falls to level) — it
     only activates when price touches the level. (Bybit
     rejects a triggerPrice without triggerDirection,
     ErrCode 10001, and the uncaught error used to crash
     the bot; place_order is now wrapped so a rejection
     only logs and the bot keeps running.)
 10. LEVELS are the NEWEST swing wick (user choice,
     2026-12-07): limit levels use level_swing_size=10
     (~50 min on 5m) instead of the confirmed swing-25
     pivots — swing 3 was too noisy, swing 25 too slow
     (the 1478.46 wick only became a level at ~12:10,
     after price had already run past it). The BOS/CHoCH
     signal direction now also comes from the swing-10
     pivots. A level is used ONLY while unbroken: once a
     candle CLOSES beyond it, it is consumed and never
     bought/sold again — one signal per level. When a new
     pivot replaces a level,
     the old order is cancelled and a new one is placed at
     the new level. ENTRY_MODE=live (market on live cross)
     and ENTRY_MODE=close (market on candle close) are still
     available, but they can slip past TP1 in a fast move.
     (Second bug fix, 2026-12-07 10:06 WIB: the first limit
     version also placed NOTHING on the 10:02 deploy — see
     strategy.pending_tp_sl — because history replay had
     deactivated both levels.)

REAL ACCOUNT — this bot trades real money on Bybit mainnet
(user's explicit choice, 2026-12-07, no testnet):
  * BYBIT_TESTNET defaults to "false" (mainnet).
  * LIVE_TRADING defaults to "true" — it places real orders
    as soon as it runs with valid API keys.
  * 100x leverage is extremely risky: a 1% move against you
    wipes the $10 margin (liquidation is near the $6 SL,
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
from telegram_notify import format_pending as tg_format_pending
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
SWING_SIZE = int(os.getenv("SWING_SIZE", "10"))  # whole bot on swing 10
ENTRY_MODE = os.getenv("ENTRY_MODE", "limit")
LEVEL_SWING_SIZE = int(os.getenv("LEVEL_SWING_SIZE", "10"))  # fast wick levels  # "limit" (default), "live", or "close"
LEVERAGE = int(os.getenv("LEVERAGE", "100"))
ORDER_NOTIONAL_USDT = float(os.getenv("ORDER_NOTIONAL_USDT", "1000"))
SL_OFFSET = float(os.getenv("SL_OFFSET", "6"))  # flat SL, ETH price points
TP_OFFSET = float(os.getenv("TP_OFFSET", "3"))  # flat TP, ETH price points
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

        self.strategy = BreakoutStrategy(swing_size=SWING_SIZE, sl_offset=SL_OFFSET,
                                         tp_offset=TP_OFFSET,
                                         level_swing_size=LEVEL_SWING_SIZE)
        self.qty_step = 0.01
        self.min_qty = 0.01
        self.tick_size = 0.01
        self.has_position = False
        self._stop = False
        # limit mode: side -> {"order_id", "price", "tp", "sl", "qty"}
        self.pending = {}
        self.last_price = None
        self._entry_notified = False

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
        row = pos["result"]["list"][0]
        size = float(row["size"])
        was_open = self.has_position
        self.has_position = size != 0
        log.info("open position size=%s", size)
        if self.has_position and not was_open:
            # A limit order just filled: cancel the opposite
            # pending order and notify the real fill.
            self.cancel_all_pending(except_side=None)
            avg = float(row.get("avgPrice") or 0)
            side = row.get("side", "")
            log.info("POSITION OPENED %s avg=%.2f size=%s", side, avg, size)
        if not self.has_position:
            self._entry_notified = False
        return row

    # ---- limit-entry mode (predict BOS/CHoCH) ----
    def cancel_pending(self, side):
        info = self.pending.pop(side, None)
        if not info:
            return
        try:
            self.http.cancel_order(category=CATEGORY, symbol=SYMBOL,
                                   orderId=info["order_id"])
            log.info("cancelled pending %s limit @%.2f", side, info["price"])
        except Exception as e:
            log.info("cancel_pending %s: %s", side, e)

    def cancel_all_pending(self, except_side=None):
        for side in list(self.pending):
            if side != except_side:
                self.cancel_pending(side)

    def sync_pending_orders(self):
        """Place / replace limit orders at the current swing
        levels. Called on every closed candle (pivot levels
        only change on closed candles)."""
        if ENTRY_MODE != "limit":
            return
        if self.has_position:
            self.cancel_all_pending()
            return
        for side, level in (("Buy", self.strategy.limit_level("Buy")),
                            ("Sell", self.strategy.limit_level("Sell"))):
            if level is None:
                self.cancel_pending(side)
                continue
            # Price already past the level: a limit at that
            # price would never fill at the breakout — the
            # level is gone, wait for the next pivot.
            if self.last_price is not None:
                if side == "Buy" and self.last_price >= level:
                    self.cancel_pending(side)
                    continue
                if side == "Sell" and self.last_price <= level:
                    self.cancel_pending(side)
                    continue
            existing = self.pending.get(side)
            if existing and abs(existing["price"] - level) < 1e-9:
                continue  # same level, order already waiting
            calc = self.strategy.pending_tp_sl(side)
            if calc is None:
                continue
            tp_raw, sl_raw, dist, length, label = calc
            # TP1 must be ahead of the limit entry (= level).
            if side == "Buy" and tp_raw <= level:
                continue
            if side == "Sell" and tp_raw >= level:
                continue
            self.cancel_pending(side)
            qty = qty_for(level, self.qty_step, self.min_qty)
            price = round_price(level, self.tick_size)
            tp = round_price(tp_raw, self.tick_size)
            sl = round_price(sl_raw, self.tick_size)
            if not LIVE_TRADING:
                log.info("DRY RUN — would place %s limit @%.2f TP1=%.2f "
                         "SL=%.2f", side, price, tp, sl)
                continue
            # CONDITIONAL limit: triggerPrice=level, so the
            # order only activates when LastPrice touches the
            # level. A plain Limit here would fill instantly
            # at the market price (Buy Limit above market /
            # Sell Limit below market are marketable).
            # Bybit REQUIRES triggerDirection with a trigger
            # price (ErrCode 10001 "TriggerDirection invalid"
            # on the 10:12 WIB deploy, which also crashed the
            # bot — the exception escaped sync_pending_orders
            # and Railway restarted it in a loop). 1 = trigger
            # when price RISES to the level (Buy @ prevHigh),
            # 2 = trigger when price FALLS to it (Sell @ prevLow).
            trigger_direction = 1 if side == "Buy" else 2
            try:
                resp = self.http.place_order(
                    category=CATEGORY, symbol=SYMBOL, side=side,
                    orderType="Limit", qty=str(qty), price=str(price),
                    timeInForce="GTC",
                    triggerPrice=str(price), triggerBy="LastPrice",
                    triggerDirection=trigger_direction,
                    takeProfit=str(tp), stopLoss=str(sl),
                    tpTriggerBy="LastPrice", slTriggerBy="LastPrice",
                    positionIdx=0)
            except Exception as e:
                # A rejected order must NOT kill the bot: log it
                # and keep running (the other side / next candle
                # can still place its order).
                log.info("place %s limit @%.2f FAILED: %s",
                         side, price, e)
                continue
            order_id = resp["result"]["orderId"]
            self.pending[side] = {"order_id": order_id, "price": price,
                                  "tp": tp, "sl": sl, "qty": qty,
                                  "label": label, "dist": dist}
            log.info("LIMIT PLACED (trigger) %s @%.2f (%s) qty=%s TP1=%.2f SL=%.2f "
                     "orderId=%s", side, price, label, qty, tp, sl, order_id)
            tg_notify(tg_format_pending(
                side, price, tp, sl, qty, SYMBOL, INTERVAL, LEVERAGE, label))

    def load_history(self):
        klines = self.http.get_kline(category=CATEGORY, symbol=SYMBOL,
                                     interval=INTERVAL, limit=200)
        rows = sorted(klines["result"]["list"], key=lambda r: int(r[0]))
        for r in rows:
            self.strategy.check_closed_candle({
                "open": float(r[1]), "high": float(r[2]),
                "low": float(r[3]), "close": float(r[4])})
        if rows:
            self.last_price = float(rows[-1][4])
        log.info("history loaded: %d closed %sm candles, "
                 "prevHigh=%s prevLow=%s fastHigh=%s fastLow=%s",
                 len(rows), INTERVAL,
                 self.strategy.prev_high, self.strategy.prev_low,
                 self.strategy.fast_high, self.strategy.fast_low)
        self._adopt_open_orders()

    def _adopt_open_orders(self):
        """Adopt conditional limit orders already on Bybit from
        a previous bot instance (e.g. after a redeploy), so
        sync_pending_orders() does not place a duplicate at
        the same level. Only Limit orders with a triggerPrice
        and NOT reduceOnly are adopted — TP/SL orders of an
        open position are Market/reduceOnly and are left
        alone. A failure here must never stop the bot."""
        try:
            oo = self.http.get_open_orders(category=CATEGORY, symbol=SYMBOL)
            for o in oo["result"]["list"]:
                if o.get("orderType") != "Limit":
                    continue
                if o.get("reduceOnly"):
                    continue
                trig = o.get("triggerPrice")
                if not trig:
                    continue
                side = o.get("side")
                if side not in ("Buy", "Sell"):
                    continue
                price = float(trig)
                self.pending[side] = {
                    "order_id": o["orderId"], "price": price,
                    "tp": float(o.get("takeProfit") or 0),
                    "sl": float(o.get("stopLoss") or 0),
                    "qty": float(o.get("qty") or 0),
                    "label": "", "dist": 0}
                log.info("adopted existing %s conditional limit @%.2f",
                         side, price)
        except Exception as e:
            log.info("adopt open orders: %s", e)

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
        self.last_price = candle["close"]
        if k.get("confirm"):  # candle closed
            sig = self.strategy.check_closed_candle(candle)
            if sig and ENTRY_MODE == "close":
                self.on_signal(sig)
            row = self.refresh_position()
            if ENTRY_MODE == "limit":
                if self.has_position and not self._entry_notified:
                    # Limit filled: report the real fill.
                    # TP1 + SL were attached to the limit order.
                    avg = float(row.get("avgPrice") or 0)
                    filled_side = "Buy" if row.get("side") == "Buy" else "Sell"
                    log.info("LIMIT FILLED %s avg=%.2f", filled_side, avg)
                    tg_notify(
                        f"⚡ *KILLUA BLITZ — ENTRY* ⚡\n"
                        f"{'🟢 LONG 📈' if filled_side == 'Buy' else '🔴 SHORT 📉'}  {SYMBOL}\n"
                        f"Entry (limit fill): ${avg:,.2f}\n"
                        f"Qty: {row.get('size')} ETH  |  TF 5m  |  100x Cross\n"
                        f"TP1 + SL -$6 sudah terpasang di order.")
                    self._entry_notified = True
                self.sync_pending_orders()
        elif ENTRY_MODE == "live":
            sig = self.strategy.check_live_price(candle["close"])
            if sig:
                self.on_signal(sig)

    def run(self):
        self.setup()
        if ENTRY_MODE == "limit":
            self.sync_pending_orders()
        tg_notify(tg_format_start(
            SYMBOL, INTERVAL, LEVERAGE, ORDER_NOTIONAL_USDT,
            ENTRY_MODE, SWING_SIZE, LIVE_TRADING, TESTNET,
            LEVEL_SWING_SIZE))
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
