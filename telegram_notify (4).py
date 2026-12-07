"""Telegram notifications for Killua Blitz.

Sends a message to the user's own Telegram bot (created via
@BotFather) using the Bot API — no extra dependency, stdlib only.

Setup (Railway Variables, never in chat / git):
  TELEGRAM_BOT_TOKEN = token from @BotFather, e.g. 123456:ABC...
  TELEGRAM_CHAT_ID   = your chat id. Get it by messaging your
                       bot once, then opening in a browser:
                       https://api.telegram.org/bot<TOKEN>/getUpdates
                       and reading message.chat.id (or use
                       @userinfobot / @getmyid_bot).

If either variable is empty, notify() silently does nothing,
so the trading bot still runs without Telegram.
"""
import json
import logging
import os
import urllib.request
from datetime import datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("killua-blitz.telegram")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")


def _now_wib() -> str:
    return datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%d %b %Y, %H:%M:%S WIB")


def format_start(symbol, interval, leverage, notional, entry_mode,
                 swing_size, live, testnet, level_swing_size=10) -> str:
    mode = "🔴 LIVE — REAL ACCOUNT" if live else "🟡 DRY RUN"
    net = "Testnet" if testnet else "Mainnet"
    return (
        "⚡ *KILLUA BLITZ* ⚡\n"
        "━━━━━━━━━━━━━━━\n"
        "🤖 Bot online & siap tempur\n"
        f"{mode} | {net}\n\n"
        f"📊 Pair: {symbol}\n"
        f"⏱️ Timeframe: {interval}m\n"
        f"⚙️ Strategi: Smart Money Breakout (BOS / CHoCH)\n"
        f"📐 Swing Size: {swing_size}  |  Level limit: wick terbaru (swing {level_swing_size})\n"
        f"🚀 Entry: {'Live — langsung saat break' if entry_mode == 'live' else 'Candle Close'}\n"
        f"💥 Leverage: {leverage}x Cross\n"
        f"💵 Order: ${notional:.0f} / trade (~${notional / leverage:.2f} margin)\n"
        f"🎯 TP: TP1 flat +$3 / -$3 dari entry\n"
        f"🛑 SL: -$6 dari entry\n\n"
        "👀 Menunggu sinyal BOS / CHoCH…\n"
        f"🕐 {_now_wib()}"
    )


def format_entry(sig, qty, tp, sl, symbol, interval, leverage,
                 notional) -> str:
    is_long = sig.side == "Buy"
    emoji = "🟢" if is_long else "🔴"
    side = "LONG 📈" if is_long else "SHORT 📉"
    entry = sig.entry_price
    tp_pct = (tp - entry) / entry * 100
    sl_pct = (sl - entry) / entry * 100
    margin = qty * entry / leverage
    rr = abs(tp_pct / sl_pct) if sl_pct else 0
    return (
        "⚡ *KILLUA BLITZ — ENTRY* ⚡\n"
        "━━━━━━━━━━━━━━━\n"
        f"{emoji} *{side}  {symbol}*\n"
        f"📌 Sinyal: *{sig.label}* — "
        f"{'Breakout Swing High' if is_long else 'Breakout Swing Low'}\n"
        f"⏱️ TF: {interval}m  |  🕐 {_now_wib()}\n\n"
        "💰 *ENTRY*\n"
        f"• Harga: ${entry:,.2f}\n"
        f"• Level break: ${sig.level:,.2f}\n"
        f"• Jarak leg (dist): ${sig.dist:,.2f}  |  Bar: {sig.length}\n\n"
        "🎯 *TP1 — FLAT $3*\n"
        f"• Harga: ${tp:,.2f}  ({tp_pct:+.2f}%)\n"
        f"• Estimasi profit: ~${abs(tp - entry) * qty:,.2f}\n\n"
        "🛑 *STOP LOSS*\n"
        f"• Harga: ${sl:,.2f}  ({sl_pct:+.2f}%)\n"
        f"• Estimasi loss: ~${abs(sl - entry) * qty:,.2f}\n\n"
        "📦 *POSISI*\n"
        f"• Qty: {qty} ETH\n"
        f"• Notional: ${qty * entry:,.0f}\n"
        f"• Margin: ~${margin:,.2f}  |  Leverage: {leverage}x Cross\n"
        f"• Risk : Reward: 1 : {rr:.2f}\n\n"
        "⚠️ 100x leverage — awasi trade ini, jangan ditinggal."
    )


def format_pending(side, level, tp, sl, qty, symbol, interval,
                   leverage, label) -> str:
    is_long = side == "Buy"
    emoji = "🟢" if is_long else "🔴"
    direction = "LONG 📈" if is_long else "SHORT 📉"
    return (
        "⏳ *KILLUA BLITZ — LIMIT SIAP* ⏳\n"
        "━━━━━━━━━━━━━━━\n"
        f"{emoji} *{direction}  {symbol}*\n"
        f"📌 Prediksi: *{label}* kalau harga sentuh level ini\n"
        f"⏱️ TF: {interval}m  |  🕐 {_now_wib()}\n\n"
        "🎯 *ENTRY LIMIT — CONDITIONAL (trigger di level)*\n"
        f"• Harga: ${level:,.2f}\n"
        f"• Qty: {qty} ETH\n"
        f"• Leverage: {leverage}x Cross\n\n"
        "🎯 *TP1*\n"
        f"• Harga: ${tp:,.2f}\n\n"
        "🛑 *SL*\n"
        f"• Harga: ${sl:,.2f}  (-$6)\n\n"
        "Order conditional sudah dipasang di Bybit, aktif pas "
        "harga nyentuh level ini. Kalau level berubah (pivot baru), "
        "order lama dibatalkan & diganti yang baru."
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
