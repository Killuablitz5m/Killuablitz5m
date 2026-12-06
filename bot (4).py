"""
Bot trading Bybit ETHUSDT (futures) berdasarkan indikator
"Smart Money Breakout Signals [AlgoAlpha]" (BOS / CHoCH), TF 5m.

- Sinyal: harga live menembus swing high / swing low aktif (pivot 25 candle).
- Entry : market order langsung saat harga menembus (intrabar, tanpa nunggu candle close).
- TP    : TP1 indikator = level swing +/- dist/3 (dist = range/3), tutup seluruh posisi.
- SL    : flat SL_PCT dari harga entry (default 0.5%).
"""
import html
import logging
import os
import re
import sys
import threading
import time
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal

import requests
from pybit.unified_trading import HTTP, WebSocket

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s",
    stream=sys.stdout,
)
log = logging.getLogger("bot")

# ----------------------------- konfigurasi -----------------------------
TESTNET = os.getenv("TESTNET", "true").lower() == "true"
API_KEY = os.getenv("BYBIT_API_KEY", "")
API_SECRET = os.getenv("BYBIT_API_SECRET", "")
TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID", "")

SYMBOL = "ETHUSDT"
LEVERAGE = os.getenv("LEVERAGE", "100")
NOTIONAL = float(os.getenv("NOTIONAL_USDT", "1000"))  # nilai pesanan
SL_PCT = float(os.getenv("SL_PCT", "0.5")) / 100  # SL flat dari harga entry
SWING = int(os.getenv("SWING_SIZE", "25"))  # sama dengan indikator
MIN_TP_PCT = float(os.getenv("MIN_TP_PCT", "0")) / 100  # 0 = nonaktif
LIQ_GUARD = os.getenv("LIQ_GUARD", "true").lower() == "true"
TF_MS = 5 * 60 * 1000
LINE = "━━━━━━━━━━━━━━━━"


def tg(text):
    log.info(re.sub(r"<[^>]+>", "", text).replace("\n", " | "))
    if not TG_TOKEN or not TG_CHAT:
        return

    def _send():
        try:
            requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT, "text": text, "parse_mode": "HTML",
                      "disable_web_page_preview": True},
                timeout=10,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("Telegram gagal: %s", e)

    threading.Thread(target=_send, daemon=True).start()


class Bot:
    def __init__(self):
        self.http = HTTP(testnet=TESTNET, api_key=API_KEY, api_secret=API_SECRET)
        self.lock = threading.RLock()

        # candle tertutup: [start_ms, high, low, close]; base = index absolut bar pertama
        self.bars = []
        self.base = 0
        self.cur = None  # candle yang sedang berjalan {start, high, low}

        # state indikator
        self.prev_high = self.prev_low = None
        self.prev_high_idx = self.prev_low_idx = None
        self.high_active = self.low_active = False
        self.last_dir = 0
        self.fired = set()  # (arah, index pivot) yang sudah dipakai

        # state trading
        self.in_position = False
        self.busy = False
        self.last_tick = time.time()
        self.wins = self.losses = 0
        self.total_pnl = 0.0

        self.load_instrument()

    # ------------------------- helper Bybit -------------------------
    def load_instrument(self):
        info = self.http.get_instruments_info(category="linear", symbol=SYMBOL)
        item = info["result"]["list"][0]
        self.tick = Decimal(item["priceFilter"]["tickSize"])
        self.step = Decimal(item["lotSizeFilter"]["qtyStep"])
        self.min_qty = Decimal(item["lotSizeFilter"]["minOrderQty"])

    def setup_account(self):
        try:
            self.http.switch_margin_mode(
                category="linear", symbol=SYMBOL, tradeMode=1,
                buyLeverage=LEVERAGE, sellLeverage=LEVERAGE,
            )
        except Exception as e:  # noqa: BLE001
            log.warning("switch_margin_mode: %s (set Isolated manual di app kalau perlu)", e)
        try:
            self.http.set_leverage(
                category="linear", symbol=SYMBOL,
                buyLeverage=LEVERAGE, sellLeverage=LEVERAGE,
            )
        except Exception as e:  # noqa: BLE001
            log.info("set_leverage: %s", e)  # biasanya "leverage not modified"

    def px(self, x):
        v = (Decimal(str(x)) / self.tick).to_integral_value(ROUND_HALF_UP) * self.tick
        return format(v, "f")

    def calc_qty(self, price):
        q = Decimal(str(NOTIONAL)) / Decimal(str(price))
        q = (q / self.step).to_integral_value(ROUND_DOWN) * self.step
        return format(max(q, self.min_qty), "f")

    def get_pos(self):
        lst = self.http.get_positions(category="linear", symbol=SYMBOL)["result"]["list"]
        for p in lst:
            if float(p.get("size") or 0) > 0:
                return p
        return None

    # ------------------------- data candle -------------------------
    def load_history(self):
        """Ambil candle via REST lalu replay logika indikator (tanpa trading)."""
        rows = self.http.get_kline(
            category="linear", symbol=SYMBOL, interval="5", limit=1000
        )["result"]["list"]
        rows = sorted(rows, key=lambda r: int(r[0]))
        now = int(time.time() * 1000)
        closed = [r for r in rows if int(r[0]) + TF_MS <= now]
        forming = [r for r in rows if int(r[0]) + TF_MS > now]

        with self.lock:
            self.bars, self.base = [], 0
            self.prev_high = self.prev_low = None
            self.prev_high_idx = self.prev_low_idx = None
            self.high_active = self.low_active = False
            self.last_dir = 0
            for r in closed:
                self.push_bar(int(r[0]), float(r[2]), float(r[3]), float(r[4]), live=False)
            if forming:
                f = forming[-1]
                self.cur = {"start": int(f[0]), "high": float(f[2]), "low": float(f[3])}
            else:
                self.cur = None
        log.info("History dimuat: %d candle", len(closed))

    def push_bar(self, start, high, low, close, live):
        self.bars.append([start, high, low, close])
        if len(self.bars) > 3000:
            del self.bars[:1000]
            self.base += 1000
        self.update_pivots()
        if self.prev_high is not None and self.high_active and close > self.prev_high:
            self.close_break(1, close, live)
        if self.prev_low is not None and self.low_active and close < self.prev_low:
            self.close_break(-1, close, live)

    def update_pivots(self):
        n = SWING
        pos = len(self.bars) - 1
        if pos < 2 * n:
            return
        i = self.base + pos
        window = self.bars[pos - 2 * n: pos + 1]
        center = self.bars[pos - n]
        if center[1] >= max(b[1] for b in window):
            self.prev_high, self.prev_high_idx, self.high_active = center[1], i - n, True
        if center[2] <= min(b[2] for b in window):
            self.prev_low, self.prev_low_idx, self.low_active = center[2], i - n, True

    def register_break(self, d):
        label = "CHoCH" if self.last_dir == -d else "BOS"
        self.last_dir = d
        if d == 1:
            self.high_active = False
        else:
            self.low_active = False
        return label

    def close_break(self, d, price, live):
        idx = self.prev_high_idx if d == 1 else self.prev_low_idx
        if not live or (d, idx) in self.fired:
            self.register_break(d)
            return
        # cadangan: tick intrabar terlewat, break baru ketahuan saat candle close
        self.fire(d, price, None)

    def tp_level(self, d, level, level_idx, extra):
        """TP1 indikator: level +/- dist/3, dist = (highest-lowest selama length bar)/3."""
        last_idx = self.base + len(self.bars) - 1
        cur_idx = last_idx + (1 if extra else 0)
        length = max(1, cur_idx - level_idx)
        first = max(cur_idx - length + 1, self.base)
        window = self.bars[first - self.base:]
        highs = [b[1] for b in window]
        lows = [b[2] for b in window]
        if extra:
            highs.append(extra[0])
            lows.append(extra[1])
        v = max(highs) - min(lows)
        dist = v / 3
        return level + dist / 3 if d == 1 else level - dist / 3

    # ------------------------- callback websocket -------------------------
    def on_kline(self, msg):
        try:
            for d in msg.get("data", []):
                start = int(d["start"])
                h, l, c = float(d["high"]), float(d["low"]), float(d["close"])
                with self.lock:
                    if d.get("confirm"):
                        self.on_confirmed(start, h, l, c)
                    elif self.cur is None or self.cur["start"] != start:
                        self.cur = {"start": start, "high": h, "low": l}
                    else:
                        self.cur["high"] = max(self.cur["high"], h)
                        self.cur["low"] = min(self.cur["low"], l)
        except Exception:  # noqa: BLE001
            log.exception("error on_kline")

    def on_confirmed(self, start, h, l, c):
        if self.bars and start <= self.bars[-1][0]:
            return
        if self.bars and start > self.bars[-1][0] + TF_MS:
            log.warning("Ada candle terlewat, sinkron ulang")
            self.load_history()
            return
        self.push_bar(start, h, l, c, live=True)
        if self.cur and self.cur["start"] == start:
            self.cur = None

    def on_trade(self, msg):
        try:
            for t in msg.get("data", []):
                p = float(t["p"])
                with self.lock:
                    self.on_tick(p)
        except Exception:  # noqa: BLE001
            log.exception("error on_trade")

    def on_tick(self, p):
        self.last_tick = time.time()
        if self.cur is None:
            if not self.bars:
                return
            self.cur = {"start": self.bars[-1][0] + TF_MS, "high": p, "low": p}
        self.cur["high"] = max(self.cur["high"], p)
        self.cur["low"] = min(self.cur["low"], p)
        extra = (self.cur["high"], self.cur["low"])

        if self.prev_high is not None and self.high_active and p > self.prev_high:
            if (1, self.prev_high_idx) in self.fired:
                self.high_active = False
            else:
                self.fire(1, p, extra)
        if self.prev_low is not None and self.low_active and p < self.prev_low:
            if (-1, self.prev_low_idx) in self.fired:
                self.low_active = False
            else:
                self.fire(-1, p, extra)

    # ------------------------- sinyal & eksekusi -------------------------
    def fire(self, d, p, extra):
        level, idx = (self.prev_high, self.prev_high_idx) if d == 1 else (self.prev_low, self.prev_low_idx)
        self.fired.add((d, idx))
        label = self.register_break(d)
        tp = self.tp_level(d, level, idx, extra)
        arah = "LONG" if d == 1 else "SHORT"
        ico = "🟢" if d == 1 else "🔴"
        tp_pct = (tp - p) / p * 100
        msg = (f"📡 <b>SINYAL {arah}</b> · {label}\n"
               f"{ico} {SYMBOL} · 5m\n{LINE}\n"
               f"📍 Level swing  <code>{level:.2f}</code>\n"
               f"💹 Harga        <code>{p:.2f}</code>\n"
               f"🎯 TP1          <code>{tp:.2f}</code> ({tp_pct:+.2f}%)")

        if self.in_position or self.busy:
            tg(msg + f"\n{LINE}\n⏭ <i>Diabaikan: posisi masih terbuka</i>")
            return
        if (d == 1 and p >= tp) or (d == -1 and p <= tp):
            tg(msg + f"\n{LINE}\n⏭ <i>Di-skip: harga sudah melewati TP1</i>")
            return
        if MIN_TP_PCT > 0 and abs(tp - p) / p < MIN_TP_PCT:
            tg(msg + f"\n{LINE}\n⏭ <i>Di-skip: jarak ke TP1 terlalu kecil</i>")
            return

        self.busy = True
        tg(msg)
        threading.Thread(target=self.enter, args=(d, p, tp), daemon=True).start()

    def enter(self, d, p, tp):
        try:
            side = "Buy" if d == 1 else "Sell"
            sl_est = p * (1 - SL_PCT) if d == 1 else p * (1 + SL_PCT)
            self.http.place_order(
                category="linear", symbol=SYMBOL, side=side, orderType="Market",
                qty=self.calc_qty(p), positionIdx=0,
                takeProfit=self.px(tp), stopLoss=self.px(sl_est),
                tpTriggerBy="LastPrice", slTriggerBy="LastPrice", tpslMode="Full",
            )

            pos = None
            for _ in range(15):
                time.sleep(0.3)
                pos = self.get_pos()
                if pos:
                    break
            if not pos:
                tg("⚠️ <b>PERIKSA MANUAL</b>\nOrder dikirim tapi posisi tidak terdeteksi. Cek langsung di Bybit!")
                return

            avg = float(pos["avgPrice"])
            sl = avg * (1 - SL_PCT) if d == 1 else avg * (1 + SL_PCT)
            if self.px(sl) != self.px(sl_est):  # koreksi SL ke harga fill sebenarnya
                try:
                    self.http.set_trading_stop(
                        category="linear", symbol=SYMBOL, positionIdx=0, tpslMode="Full",
                        takeProfit=self.px(tp), stopLoss=self.px(sl),
                        tpTriggerBy="LastPrice", slTriggerBy="LastPrice",
                    )
                except Exception as e:  # noqa: BLE001
                    log.warning("set_trading_stop: %s", e)

            liq = float(pos.get("liqPrice") or 0)
            if LIQ_GUARD and liq > 0 and ((d == 1 and liq >= sl) or (d == -1 and liq <= sl)):
                self.http.place_order(
                    category="linear", symbol=SYMBOL, side="Sell" if d == 1 else "Buy",
                    orderType="Market", qty=pos["size"], reduceOnly=True, positionIdx=0,
                )
                tg(f"⚠️ <b>POSISI DITUTUP OTOMATIS</b>\n{LINE}\n"
                   f"Harga likuidasi <code>{liq:.2f}</code> lebih dekat dari SL "
                   f"<code>{sl:.2f}</code>.\n"
                   f"💡 <i>Turunkan leverage atau perkecil SL.</i>")
                return

            self.in_position = True
            tp_pct = (float(self.px(tp)) - avg) / avg * 100
            sl_pct = (float(self.px(sl)) - avg) / avg * 100
            tg(f"{'🟢' if d == 1 else '🔴'} <b>ENTRY {'LONG' if d == 1 else 'SHORT'}</b> · {SYMBOL}\n"
               f"{LINE}\n"
               f"💰 Fill   <code>{avg:.2f}</code>\n"
               f"📦 Qty    <code>{pos['size']}</code> ETH (~{NOTIONAL:.0f} USDT)\n"
               f"🎯 TP1    <code>{self.px(tp)}</code> ({tp_pct:+.2f}%)\n"
               f"🛡 SL     <code>{self.px(sl)}</code> ({sl_pct:+.2f}%)\n"
               f"☠️ Liq    <code>{liq:.2f}</code>")
        except Exception as e:  # noqa: BLE001
            log.exception("enter gagal")
            tg(f"❌ <b>GAGAL ENTRY</b>\n<code>{html.escape(str(e))}</code>")
        finally:
            self.busy = False

    def monitor(self):
        """Pantau posisi; kabari Telegram saat posisi tertutup (TP/SL)."""
        was_open = False
        while True:
            time.sleep(3)
            try:
                if self.busy:
                    continue
                is_open = self.get_pos() is not None
                self.in_position = is_open
                if was_open and not is_open:
                    lst = self.http.get_closed_pnl(
                        category="linear", symbol=SYMBOL, limit=1
                    )["result"]["list"]
                    if lst:
                        x = lst[0]
                        pnl = float(x["closedPnl"])
                        roe = pnl / (NOTIONAL / float(LEVERAGE)) * 100
                        win = pnl >= 0
                        self.wins += 1 if win else 0
                        self.losses += 0 if win else 1
                        self.total_pnl += pnl
                        tg(f"{'🎯 <b>TAKE PROFIT</b>' if win else '🛑 <b>STOP LOSS</b>'} · {SYMBOL}\n"
                           f"{LINE}\n"
                           f"➡️ Entry  <code>{x['avgEntryPrice']}</code>\n"
                           f"⬅️ Exit   <code>{x['avgExitPrice']}</code>\n"
                           f"{'💵' if win else '💸'} PnL    <b>{pnl:+.2f} USDT</b> ({roe:+.0f}% margin)\n"
                           f"{LINE}\n"
                           f"📊 Sejak bot start: {self.wins}W · {self.losses}L · "
                           f"<b>{self.total_pnl:+.2f} USDT</b>")
                    else:
                        tg("ℹ️ Posisi tertutup.")
                was_open = is_open
            except Exception as e:  # noqa: BLE001
                log.warning("monitor: %s", e)


def main():
    bot = Bot()
    bot.setup_account()
    bot.load_history()

    pos = bot.get_pos()
    if pos:
        bot.in_position = True
        tg(f"ℹ️ <b>Ada posisi terbuka saat start</b>\n"
           f"{pos['side']} {pos['size']} {SYMBOL}. Bot menunggu sampai posisi tutup.")

    threading.Thread(target=bot.monitor, daemon=True).start()

    ws = WebSocket(testnet=TESTNET, channel_type="linear")
    ws.kline_stream(interval=5, symbol=SYMBOL, callback=bot.on_kline)
    ws.trade_stream(symbol=SYMBOL, callback=bot.on_trade)

    tg(f"🤖 <b>BOT AKTIF</b> · {'🧪 TESTNET' if TESTNET else '🔥 LIVE'}\n"
       f"{LINE}\n"
       f"📊 Pair    <b>{SYMBOL}</b> · 5m\n"
       f"⚙️ Mode    x{LEVERAGE} · Isolated\n"
       f"💵 Order   {NOTIONAL:.0f} USDT (margin {NOTIONAL / float(LEVERAGE):.0f})\n"
       f"🛡 SL      {SL_PCT * 100:.2f}%\n"
       f"🎯 TP      TP1 flat\n"
       f"{LINE}\n"
       f"👀 <i>Menunggu sinyal BOS / CHoCH...</i>")

    while True:
        time.sleep(15)
        if time.time() - bot.last_tick > 180:
            tg("⚠️ <b>Data harga terhenti 3 menit</b>\nBot restart otomatis.")
            time.sleep(2)
            os._exit(1)  # Railway akan menjalankan ulang


if __name__ == "__main__":
    main()
