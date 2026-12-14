"""Telegram notifications for the Exness XAU Hammer bot.

Same pattern as Killua Blitz: the user's own Telegram bot (created via
@BotFather), Bot API, stdlib only.

Setup (Railway Variables, never in chat / git):
  TELEGRAM_BOT_TOKEN = token from @BotFather
  TELEGRAM_CHAT_ID   = your chat id

If either variable is empty, notify() silently does nothing, so the
trading bot still runs without Telegram.
"""
import json
import logging
import os
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("xau-sweep.telegram")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


def _now_wib() -> str:
    return datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%d %b %Y, %H:%M:%S WIB")


def format_start(symbol, interval, lot, dry_run, account_id,
                 tp_flat, sl_flat, max_trades, balance_usc=None) -> str:
    mode = "🟡 DRY RUN — no real orders" if dry_run else "🔴 LIVE — REAL ACCOUNT"
    balance_line = ""
    if balance_usc is not None:
        balance_line = (f"💵 Modal: {balance_usc:,.2f} USC "
                        f"(≈ ${balance_usc / 100:,.2f})\n")
    return (
        "🥇 *XAU ALIGNMENT — EXNESS* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        "🤖 Bot online & siap tempur\n"
        f"{mode}\n\n"
        f"📊 Pair: {symbol}\n"
        f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
        "⚙️ Strategi: Alignment 4 candle — badan bawah sejajar + wick merah panjang BUY / badan atas sejajar + wick hijau panjang SELL\n"
        f"📦 Lot: {lot} (fixed)\n"
        f"🏦 Akun: {account_id} (Exness platform)\n"
        f"{balance_line}"
        f"🎯 TP: flat ${tp_flat}  |  🛑 SL: flat ${sl_flat}\n"
        f"⏳ Time stop: 8 bar  |  "
        f"{'Tanpa batas trade/hari' if not max_trades else f'Max {max_trades} trade/hari'}\n\n"
        "👀 Menunggu setup alignment…\n"
        f"🕐 {_now_wib()}"
    )


def format_entry(sig, lot, symbol, interval) -> str:
    is_buy = sig.side == "buy"
    emoji = "🟢" if is_buy else "🔴"
    side = "BUY 📈" if is_buy else "SELL 📉"
    pattern = ("badan bawah sejajar, wick bawah merah lebih panjang"
               if is_buy else
               "badan atas sejajar, wick atas hijau lebih panjang")
    risk_usd = abs(sig.risk) * lot
    tp_dist = abs(sig.tp - sig.entry_price)
    tp_usd = tp_dist * lot
    rr = tp_dist / sig.risk if sig.risk else 0
    return (
        "🥇 *XAU ALIGNMENT — ENTRY* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        f"{emoji} *{side}  {symbol}*\n"
        f"📌 Sinyal: {pattern}\n"
        f"⏱️ TF: {interval}m  |  🕐 {_now_wib()}\n\n"
        "💰 *ENTRY*\n"
        f"• Harga: ${sig.entry_price:,.2f}\n"
        f"• ATR(14): ${sig.atr:.2f}\n\n"
        "🎯 *TP — FLAT*\n"
        f"• Harga: ${sig.tp:,.2f}  (jarak ${tp_dist:.2f})\n"
        f"• Estimasi profit: ~${tp_usd:,.2f}\n\n"
        "🛑 *STOP LOSS — FLAT*\n"
        f"• Harga: ${sig.sl:,.2f}  (jarak ${sig.risk:.2f})\n"
        f"• Estimasi loss: ~${risk_usd:,.2f}\n\n"
        "📦 *POSISI*\n"
        f"• Lot: {lot}  |  Risk : Reward = 1 : {rr:.2f}\n\n"
        "⚠️ Akun cent $18 — awasi trade ini, jangan ditinggal."
    )


def format_close(reason, symbol, pnl_usc=None, balance_usc=None,
                 kind=None) -> str:
    """kind: 'tp' | 'sl' | 'time' | None (generic close)."""
    titles = {
        "tp": "🎯 *KENA TP* 🎯",
        "sl": "🛑 *KENA SL* 🛑",
        "time": "⏳ *TIME STOP* ⏳",
    }
    title = titles.get(kind, "🥇 *XAU ALIGNMENT — POSISI DITUTUP* 🥇")
    pnl_line = ""
    if pnl_usc is not None:
        pnl_line = (f"• PnL: {pnl_usc:+,.2f} USC "
                    f"(≈ ${pnl_usc / 100:+,.2f})\n")
    balance_line = ""
    if balance_usc is not None:
        balance_line = (f"💵 *Modal tersisa: {balance_usc:,.2f} USC "
                        f"(≈ ${balance_usc / 100:,.2f})*\n")
    return (
        f"{title}\n"
        "━━━━━━━━━━━━━━━\n"
        f"📊 {symbol}\n"
        f"📌 Alasan: {reason}\n"
        f"{pnl_line}"
        f"{balance_line}"
        f"🕐 {_now_wib()}"
    )


def format_reject(reason, symbol) -> str:
    return (
        "🥇 *XAU ALIGNMENT — DITOLAK* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        f"📊 {symbol}\n"
        f"📌 {reason}\n"
        f"🕐 {_now_wib()}"
    )


def notify(text: str) -> bool:
    if not TOKEN or not CHAT_ID:
        return False
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    payload = json.dumps(
        {"chat_id": CHAT_ID, "text": text, "parse_mode": "Markdown"}
    ).encode()
    req = urllib.request.Request(
        url, data=payload,
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status == 200
    except Exception as e:  # never crash trading on a failed notif
        log.warning("Telegram notify failed: %s", e)
        return False
