"""Telegram notifications for the Exness XAU Sweep bot.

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


def format_start(symbol, interval, lot, dry_run, account_id) -> str:
    mode = "🟡 DRY RUN — no real orders" if dry_run else "🔴 LIVE — REAL ACCOUNT"
    return (
        "🥇 *XAU SWEEP — EXNESS* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        "🤖 Bot online & siap tempur\n"
        f"{mode}\n\n"
        f"📊 Pair: {symbol}\n"
        f"⏱️ Timeframe: {interval}m\n"
        f"⚙️ Strategi: Round-Number Liquidity Sweep → VWAP Reversion\n"
        f"📦 Lot: {lot} (fixed)\n"
        f"🏦 Akun: {account_id} (Exness platform)\n"
        "🎯 TP: VWAP harian  |  🛑 SL: ujung sapu ± $0.20\n"
        "⏳ Time stop: 8 bar  |  Max 4 trade/hari\n\n"
        "👀 Menunggu sapu level bulat $5…\n"
        f"🕐 {_now_wib()}"
    )


def format_entry(sig, lot, symbol, interval) -> str:
    is_buy = sig.side == "buy"
    emoji = "🟢" if is_buy else "🔴"
    side = "BUY 📈" if is_buy else "SELL 📉"
    risk_usd = abs(sig.risk) * lot
    tp_dist = abs(sig.tp - sig.entry_price)
    tp_usd = tp_dist * lot
    rr = tp_dist / sig.risk if sig.risk else 0
    return (
        "🥇 *XAU SWEEP — ENTRY* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        f"{emoji} *{side}  {symbol}*\n"
        f"📌 Sinyal: sapu level ${sig.level:,.2f} (dalam ${sig.sweep_depth:.2f})\n"
        f"⏱️ TF: {interval}m  |  🕐 {_now_wib()}\n\n"
        "💰 *ENTRY*\n"
        f"• Harga: ${sig.entry_price:,.2f}\n"
        f"• ATR(14): ${sig.atr:.2f}  |  VWAP: ${sig.vwap:,.2f}\n\n"
        "🎯 *TP — VWAP HARIAN*\n"
        f"• Harga: ${sig.tp:,.2f}  (jarak ${tp_dist:.2f})\n"
        f"• Estimasi profit: ~${tp_usd:,.2f}\n\n"
        "🛑 *STOP LOSS*\n"
        f"• Harga: ${sig.sl:,.2f}  (jarak ${sig.risk:.2f})\n"
        f"• Estimasi loss: ~${risk_usd:,.2f}\n\n"
        "📦 *POSISI*\n"
        f"• Lot: {lot}  |  Risk : Reward = 1 : {rr:.2f}\n\n"
        "⚠️ Akun cent $18 — awasi trade ini, jangan ditinggal."
    )


def format_close(reason, symbol, pnl_usd=None) -> str:
    pnl_line = ""
    if pnl_usd is not None:
        pnl_line = f"• PnL: ${pnl_usd:+,.2f}\n"
    return (
        "🥇 *XAU SWEEP — POSISI DITUTUP* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        f"📊 {symbol}\n"
        f"📌 Alasan: {reason}\n"
        f"{pnl_line}"
        f"🕐 {_now_wib()}"
    )


def format_reject(reason, symbol) -> str:
    return (
        "🥇 *XAU SWEEP — DITOLAK* 🥇\n"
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
