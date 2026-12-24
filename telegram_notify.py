"""Telegram notifications + commands for the Exness XAU Alignment bot.

The user's own Telegram bot (created via @BotFather), Bot API, stdlib
only. Two directions:

  * notify() / send_photo(): entry, close, chart and PnL-card alerts.
  * get_updates() long-polling (driven by bot.py): /status, /posisi,
    /saldo, /pnl, /chart, /wallpaper. bot.py only answers the owner's
    TELEGRAM_CHAT_ID; everyone else is ignored.

Setup (Railway Variables, never in chat / git):
  TELEGRAM_BOT_TOKEN = token from @BotFather
  TELEGRAM_CHAT_ID   = your chat id

If either variable is empty, everything here silently does nothing, so
the trading bot still runs without Telegram.
"""
import json
import logging
import os
import urllib.request
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

log = logging.getLogger("xau-sweep.telegram")

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

COMMANDS = [
    ("status", "Status bot + harga terakhir"),
    ("posisi", "Posisi terbuka + floating PnL"),
    ("saldo", "Saldo / equity / free margin"),
    ("pnl", "PnL hari ini + card"),
    ("kalender", "Profit calendar bulan ini"),
    ("chart", "Gambar chart XAUUSD M5 sekarang"),
    ("wallpaper", "Ganti wallpaper card + kalender (kirim foto)"),
    ("dashboard", "Link login web dashboard"),
    ("help", "Daftar command"),
]


def configured() -> bool:
    return bool(TOKEN and CHAT_ID)


def _now_wib() -> str:
    return datetime.now(ZoneInfo("Asia/Jakarta")).strftime("%d %b %Y, %H:%M:%S WIB")


NEED_MONEY_SCOUTS = ("premiumdiscount", "stochastic", "snrbreakout",
                     "retest", "ifvg", "keltnerbo")
_JUARA_UNIQUE_SCOUTS = ("awesomeosc", "rangebreakout", "vpvaluearea")
_NEED_UNIQUE_SCOUTS = NEED_MONEY_SCOUTS[:-1]  # keltnerbo ambigu


def _brand(scout=None, reason=None, strategy_name=None) -> str:
    """Judul strategi dari identitas scout/reason/strategy — BUKAN
    lock_style (keltnerbo ibnu_kecil ada di juara & need-money)."""
    reason = str(reason or "")
    if strategy_name == "need_money_for_xau" or \
            reason.startswith("need-money-for-xau-") or \
            scout in _NEED_UNIQUE_SCOUTS:
        return "NEED MONEY FOR XAU"
    if strategy_name == "juara6000" or \
            reason.startswith("juara6000-") or \
            scout in _JUARA_UNIQUE_SCOUTS:
        return "XAU JUARA6000"
    if scout == "keltnerbo":
        return "NEED MONEY FOR XAU"
    return "XAU JUARA6000"  # perilaku lama strategi lain


# -- message formats ----------------------------------------------------------

def format_start(symbol, interval, lot, dry_run, account_id,
                 tp_flat, sl_flat, max_trades, balance_usc=None,
                 strategy_name="alignment") -> str:
    mode = "🟡 DRY RUN — no real orders" if dry_run else "🔴 LIVE — REAL ACCOUNT"
    balance_line = ""
    if balance_usc is not None:
        balance_line = (f"💵 Modal: {balance_usc:,.2f} USC "
                        f"(≈ ${balance_usc / 100:,.2f})\n")
    if strategy_name == "need_money_for_xau":
        return (
            "🥇 *NEED MONEY FOR XAU — EXNESS* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            "🤖 Bot online & siap tempur\n"
            f"{mode}\n\n"
            f"📊 Pair: {symbol}\n"
            f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
            "⚙️ Strategi: Need Money For XAU — PremiumDiscount + "
            "Stochastic + SNRBreakout + Retest + iFVG + KeltnerBO, "
            "mask regime BRUTAL+TREND+SIDEWAYS (COMPRESSION diblok), "
            "1 posisi, tie PD>Stoch>SNR>Retest>iFVG>Keltner\n"
            f"📦 Lot: {lot} (fixed)  |  Spread cap $0.60\n"
            f"🏦 Akun: {account_id} (Exness platform)\n"
            f"{balance_line}"
            "🎯 PremiumDiscount range100+EMA200: TP 1.5R-$0.50 / "
            "SL 2.5xATR14 / TS 24 / lock R_super\n"
            "🎯 Stochastic 14,3 OB/OS+ADX20: TP 3R-$0.50 / "
            "SL 1.75xATR14 / TS 6 / lock P3_1.5_0.5\n"
            "🎯 SNRBreakout swing8+session: TP 5R-$0.50 / "
            "SL 1xATR14 / TS 6 / lock R_super\n"
            "🎯 Retest N20+EMA200: TP 4R-$0.50 / SL 3xATR14 / "
            "TS 96 / lock P4.5_1.5_1\n"
            "🎯 iFVG-full confirm+sweep: TP 4R-$0.50 / "
            "SL 2.5xATR14 / TS 24 / lock W5_3_0.5\n"
            "🎯 KeltnerBO KC20x2+confluence3: TP 2R-$0.50 / "
            "SL 2.5xATR14 / TS 12 / lock ibnu_kecil\n"
            "🛑 targetStop: entry diblok bila realized hari ini "
            "(WIB) sudah >= 1000 USC\n"
            "🔒 Lock tick bot-managed, SL broker digeser bila bisa\n\n"
            "👀 Menunggu sinyal scout…\n"
            "⌨️ Command: /status /posisi /saldo /pnl /kalender "
            "/chart /wallpaper\n"
            f"🕐 {_now_wib()}"
        )
    if strategy_name == "juara6000":
        return (
            "🥇 *XAU JUARA6000 — EXNESS* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            "🤖 Bot online & siap tempur\n"
            f"{mode}\n\n"
            f"📊 Pair: {symbol}\n"
            f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
            "⚙️ Strategi: Juara tantangan 6.000 realistis — "
            "AwesomeOsc + KeltnerBO + RangeBreakout + VPValueArea, "
            "gate regime adaptif, 1 posisi, tie AO>Keltner>Range>VP\n"
            f"📦 Lot: {lot} (fixed)\n"
            f"🏦 Akun: {account_id} (Exness platform)\n"
            f"{balance_line}"
            "🎯 AO: TP 4R-$0.50 / SL 2xATR14 / TS 96, TREND+BRUTAL\n"
            "🎯 KeltnerBO: TP 2R-$0.50 / SL 2.5xATR14 / TS 48, "
            "semua kecuali COMPRESSION\n"
            "🎯 RangeBreakout: TP 4R-$0.50 / SL 2.5xATR14 / TS 48, "
            "SIDEWAYS+BRUTAL\n"
            "🎯 VPValueArea: TP 3R-$0.50 / SL 2.5xATR14 / TS 96, "
            "SIDEWAYS+BRUTAL\n"
            "🔒 Lock tick ibnu_super +$2→+$1 … +$18→+$15 "
            "(Keltner ibnu_kecil +$3→+$2 … +$15→+$14), "
            "bot-managed, SL broker digeser bila bisa\n\n"
            "👀 Menunggu sinyal scout…\n"
            "⌨️ Command: /status /posisi /saldo /pnl /kalender "
            "/chart /wallpaper\n"
            f"🕐 {_now_wib()}"
        )
    if strategy_name == "ema_smc_fractal_adaptif":
        return (
            "🥇 *XAU EMA+SMC+FRACTAL ADAPTIF BEBAS — EXNESS* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            "🤖 Bot online & siap tempur\n"
            f"{mode}\n\n"
            f"📊 Pair: {symbol}\n"
            f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
            "⚙️ Strategi: Gacor Stabil Adaptif Bebas — gate regime "
            "(BRUTAL semua scout, TREND EMA+Fractal, SIDEWAYS "
            "EMA+SMC, COMPRESSION block total), 1 posisi, "
            "tie SMC>EMA>Fractal\n"
            f"📦 Lot: {lot} (fixed)\n"
            f"🏦 Akun: {account_id} (Exness platform)\n"
            f"{balance_line}"
            "🎯 EMA21/55+filter EMA200: TP 1R-$0.50 / SL 3xATR14 / "
            "tanpa time stop\n"
            "🎯 SMC swing10: TP 4R-$0.50 / SL 2xATR14 / time stop "
            "96 bar\n"
            "🎯 FRACTAL len20+filter EMA200: TP 4R-$0.50 / "
            "SL 3xATR12 / time stop 48 bar\n"
            "🔒 Lock Ibnu semua scout: +$6 kunci +$5, +$10→+$9, "
            "+$15→+$14, +$20→+$19, +$25→+$24 (bot-managed, SL "
            "broker digeser bila bisa)\n\n"
            "👀 Menunggu sinyal scout…\n"
            "⌨️ Command: /status /posisi /saldo /pnl /kalender "
            "/chart /wallpaper\n"
            f"🕐 {_now_wib()}"
        )
    if strategy_name == "ema_smc_fractal":
        return (
            "🥇 *XAU AGENT EMA+SMC+FRACTAL — EXNESS* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            "🤖 Bot online & siap tempur\n"
            f"{mode}\n\n"
            f"📊 Pair: {symbol}\n"
            f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
            "⚙️ Strategi: EMA10/20 Cross + SMC CHoCH swing5 + "
            "Fractal Drift scout3 (gacor stabil, rebuild), "
            "1 posisi, tie EMA>SMC>Fractal\n"
            f"📦 Lot: {lot} (fixed)\n"
            f"🏦 Akun: {account_id} (Exness platform)\n"
            f"{balance_line}"
            "🎯 EMA: TP 1.5R-$0.50 / SL 2.5xATR12 / tanpa time stop\n"
            "🎯 SMC: TP 3R-$0.50 / SL 2xATR12 / time stop 48 bar\n"
            "🎯 FRACTAL: TP 2R-$0.50 / SL 2xATR12 / time stop 48 bar\n"
            "🎯 TP dimajukan $0.50 (5 USC lot 0.10, kompensasi spread)\n"
            "🔒 Tanpa step-lock — TP/SL native broker\n\n"
            "👀 Menunggu sinyal scout…\n"
            "⌨️ Command: /status /posisi /saldo /pnl /kalender /chart /wallpaper\n"
            f"🕐 {_now_wib()}"
        )
    if strategy_name == "ema_smc":
        return (
            "🥇 *XAU AGENT EMA+SMC — EXNESS* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            "🤖 Bot online & siap tempur\n"
            f"{mode}\n\n"
            f"📊 Pair: {symbol}\n"
            f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
            "⚙️ Strategi: Agent EMA10/20 Cross + SMC CHoCH swing5, "
            "1 posisi, sinyal pertama menang (tie EMA)\n"
            f"📦 Lot: {lot} (fixed)\n"
            f"🏦 Akun: {account_id} (Exness platform)\n"
            f"{balance_line}"
            "🎯 EMA: TP 1.5R-$0.50 / SL 2.5xATR12 / tanpa time stop\n"
            "🎯 SMC: TP 3R-$0.50 / SL 2xATR12 / time stop 48 bar\n"
            "🎯 TP dimajukan $0.50 (5 USC lot 0.10, kompensasi spread)\n"
            "🔒 Tanpa step-lock — TP/SL native broker\n\n"
            "👀 Menunggu sinyal scout…\n"
            "⌨️ Command: /status /posisi /saldo /pnl /kalender /chart /wallpaper\n"
            f"🕐 {_now_wib()}"
        )
    if strategy_name == "snr_vwap":
        return (
            "🥇 *XAU AGENT SNR+VWAP — EXNESS* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            "🤖 Bot online & siap tempur\n"
            f"{mode}\n\n"
            f"📊 Pair: {symbol}\n"
            f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
            "⚙️ Strategi: Agent SNR Breakout swing8 + VWAP Reclaim "
            "harian WIB, 1 posisi, sinyal pertama menang\n"
            f"📦 Lot: {lot} (fixed)\n"
            f"🏦 Akun: {account_id} (Exness platform)\n"
            f"{balance_line}"
            "🎯 SNR: TP 1.5R / SL 1.5xATR / time stop 48 bar\n"
            "🎯 VWAP: TP 3R / SL 2xATR / tanpa time stop\n"
            "🔒 Tanpa step-lock — TP/SL native broker\n\n"
            "👀 Menunggu sinyal scout…\n"
            "⌨️ Command: /status /posisi /saldo /pnl /kalender /chart /wallpaper\n"
            f"🕐 {_now_wib()}"
        )
    if strategy_name == "agent_ws":
        return (
            "🥇 *XAU AGENT W+S — EXNESS* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            "🤖 Bot online & siap tempur\n"
            f"{mode}\n\n"
            f"📊 Pair: {symbol}\n"
            f"⏱️ Timeframe: {interval}m  |  🕐 Trading 24 jam\n"
            "⚙️ Strategi: Agent Wyckoff Spring/SOS + SMC CHoCH, "
            "1 posisi, sinyal pertama menang\n"
            f"📦 Lot: {lot} (fixed)\n"
            f"🏦 Akun: {account_id} (Exness platform)\n"
            f"{balance_line}"
            "🎯 TP: 2R  |  🛑 SL: 2xATR (1R)\n"
            "🔒 Step-lock: +1R kunci breakeven, +1,5R kunci +0,5R\n"
            "⏳ Time stop: SMC 48 bar, Wyckoff tanpa time stop\n\n"
            "👀 Menunggu sinyal scout…\n"
            "⌨️ Command: /status /posisi /saldo /pnl /kalender /chart /wallpaper\n"
            f"🕐 {_now_wib()}"
        )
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
        f"⏳ Tanpa time stop  |  "
        f"{'Tanpa batas trade/hari' if not max_trades else f'Max {max_trades} trade/hari'}\n\n"
        "👀 Menunggu setup alignment…\n"
        "⌨️ Command: /status /posisi /saldo /pnl /kalender /chart /wallpaper\n"
        f"🕐 {_now_wib()}"
    )


def _format_agent_entry(sig, lot, symbol, interval) -> str:
    is_buy = sig.side == "buy"
    emoji = "🟢" if is_buy else "🔴"
    side = "BUY 📈" if is_buy else "SELL 📉"
    adaptif = getattr(sig, "lock_style", "") == "ibnu"
    need_money = _brand(sig.scout, getattr(sig, "reason", "")) == \
        "NEED MONEY FOR XAU"
    juara = not need_money and getattr(sig, "lock_style", "") in \
        ("ibnu_super", "ibnu_kecil")
    scout = {"wyckoff": "Wyckoff",
             "smc": "SMC CHoCH swing10" if adaptif else "SMC CHoCH",
             "snr": "SNR Breakout", "vwap": "VWAP Reclaim",
             "ema": "EMA21/55 Cross" if adaptif else "EMA10/20 Cross",
             "fractal": "Fractal Drift",
             "awesomeosc": "AwesomeOsc AO zero",
             "keltnerbo": "KeltnerBO KC20x2",
             "rangebreakout": "RangeBreakout N30",
             "vpvaluearea": "VPValueArea POC200",
             "premiumdiscount": "PremiumDiscount range100",
             "stochastic": "Stochastic 14,3",
             "snrbreakout": "SNRBreakout swing8",
             "retest": "Retest N20",
             "ifvg": "iFVG-full confirm"}.get(
                 sig.scout, sig.scout)
    tp_dist = abs(sig.tp - sig.entry_price)
    ts = (f"{sig.time_stop_bars} bar" if sig.time_stop_bars
          else "tanpa time stop")
    title = ("NEED MONEY FOR XAU" if need_money
             else "XAU JUARA6000" if juara
             else "XAU ADAPTIF BEBAS" if adaptif
             else "XAU AGENT EMA+SMC+FRACTAL" if sig.scout == "fractal"
             else "XAU AGENT EMA+SMC" if sig.scout == "ema"
             or (sig.scout == "smc" and not getattr(sig, "step_lock", False))
             else "XAU AGENT SNR+VWAP" if sig.scout in ("snr", "vwap")
             else "XAU AGENT W+S")
    rr = tp_dist / sig.risk if sig.risk else 0
    if need_money:
        lock_line = {
            "R_super": "🔒 Lock R_super relatif risk: +0.3R→+0.1R, "
                       "+0.5R→+0.3R, +0.8R→+0.6R, +1.2R→+1.0R, "
                       "+1.8R→+1.6R, +2.5R→+2.3R "
                       "(yang lock-nya < jarak TP)\n",
            "P3_1.5_0.5": "🔒 Lock P3_1.5_0.5: +$3→+$2.5, "
                          "+$4.5→+$4 … +$13.5→+$13 "
                          "(yang lock-nya < jarak TP)\n",
            "P4.5_1.5_1": "🔒 Lock P4.5_1.5_1: +$4.5→+$3.5, "
                          "+$6→+$5 … +$15→+$14 "
                          "(yang lock-nya < jarak TP)\n",
            "W5_3_0.5": "🔒 Lock W5_3_0.5: +$5→+$4.5, +$8→+$7.5 … "
                        "+$26→+$25.5 (yang lock-nya < jarak TP)\n",
            "ibnu_kecil": "🔒 Lock ibnu_kecil: +$3→+$2, +$5→+$4, "
                          "+$7→+$6, +$10→+$9, +$15→+$14 "
                          "(yang lock-nya < jarak TP)\n",
        }.get(getattr(sig, "lock_style", ""), "")
    elif juara:
        lock_line = ("🔒 Lock ibnu_super: +$2→+$1, +$3→+$2, "
                     "+$4→+$3, +$6→+$5, +$8→+$7, +$12→+$10, "
                     "+$18→+$15 (Keltner ibnu_kecil +$3→+$2 … "
                     "+$15→+$14; yang lock-nya < jarak TP)\n")
    elif adaptif:
        lock_line = ("🔒 Lock Ibnu: +$6→kunci +$5, +$10→+$9, "
                     "+$15→+$14, +$20→+$19, +$25→+$24 "
                     "(yang lock-nya < jarak TP)\n")
    elif getattr(sig, "step_lock", False):
        lock_line = "🔒 Step-lock: +1R → breakeven, +1,5R → kunci +0,5R\n"
    else:
        lock_line = ""
    regime_line = (f"🌡️ Regime: {sig.regime}\n"
                   if getattr(sig, "regime", "") else "")
    return (
        f"🥇 *{title} — ENTRY* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        f"{emoji} *{side}  {symbol}*\n"
        f"🕵️ Scout: {scout} ({sig.reason})\n"
        f"{regime_line}"
        f"⏱️ TF: {interval}m  |  🕐 {_now_wib()}\n\n"
        "💰 *ENTRY*\n"
        f"• Harga: ${sig.entry_price:,.2f}\n"
        f"• ATR({getattr(sig, 'atr_period', 14)}): ${sig.atr:.2f}  |  R = ${sig.risk:.2f} "
        f"(≈ {sig.risk * lot * 100:,.0f} USC)\n\n"
        f"🎯 *TP — {rr:.1f}R*\n"
        f"• Harga: ${sig.tp:,.2f}  (jarak ${tp_dist:.2f})\n"
        + (f"• TP offset: -${sig.tp_offset_usd:.2f} (kompensasi spread)\n" if getattr(sig, "tp_offset_usd", 0) else "")
        + f"• Estimasi profit: ~${tp_dist * lot:,.2f}\n\n"
        "🛑 *STOP LOSS*\n"
        f"• Harga: ${sig.sl:,.2f}  (jarak ${sig.risk:.2f})\n"
        f"• Estimasi loss: ~${sig.risk * lot:,.2f}\n\n"
        f"{lock_line}"
        f"⏳ Time stop: {ts}\n"
        f"📦 Lot: {lot}  |  Risk : Reward = 1 : {rr:.2f}\n\n"
        "⚠️ Awasi trade ini, jangan ditinggal."
    )


def format_lock(symbol, side, scout, locked_offset, lock_price,
                broker_confirmed, regime=None) -> str:
    label = ("breakeven" if locked_offset == 0
             else f"+{locked_offset:.2f} terkunci")
    how = ("SL broker digeser" if broker_confirmed
           else "SL broker gagal digeser, bot jaga virtual")
    return (
        "🔒 *STEP-LOCK AKTIF* 🔒\n"
        "━━━━━━━━━━━━━━━\n"
        f"📊 {symbol} {(side or '').upper()}  |  Scout: {scout}"
        + (f"  |  Regime: {regime}" if regime else "") + "\n"
        f"• Lock: {label} di ${lock_price:,.2f}\n"
        f"• {how}\n"
        f"🕐 {_now_wib()}"
    )


def format_adopted_unknown(symbol, side, entry, sl, tp) -> str:
    return (
        "⚠️ *POSISI ADOPSI — TIDAK DIKENAL* ⚠️\n"
        "━━━━━━━━━━━━━━━\n"
        f"📊 {symbol} {(side or '').upper()} @ ${float(entry or 0):,.2f}\n"
        "Posisi ini bukan dibuka bot agent (atau state-nya hilang), "
        "jadi step-lock & time stop TIDAK dijalankan. "
        "TP/SL broker dibiarkan apa adanya.\n"
        + (f"🎯 TP broker: ${float(tp):,.2f}\n" if tp else "")
        + (f"🛑 SL broker: ${float(sl):,.2f}\n" if sl else "")
        + f"🕐 {_now_wib()}"
    )


def format_adopted_reconstructed(symbol, side, entry, sl, tp,
                                 locked_offset, scout=None,
                                 strategy_name=None) -> str:
    brand = _brand(scout, strategy_name=strategy_name)
    label = ("adaptif" if scout == "adaptif-adopted"
             or strategy_name == "ema_smc_fractal_adaptif" else brand)
    return (
        "♻️ *POSISI ADOPSI — LOCK DIREKONSTRUKSI* ♻️\n"
        "━━━━━━━━━━━━━━━\n"
        f"📊 {symbol} {(side or '').upper()} @ ${float(entry or 0):,.2f}\n"
        "State bot hilang (redeploy), tapi comment broker membuktikan "
        f"ini posisi {label} kita"
        + (f" (scout {scout})" if scout else "")
        + ". Lock dibangun ulang dari entry + high/low bar sejak "
        "entry.\n"
        + (f"🔒 Lock aktif: +${locked_offset:.2f}\n"
           if locked_offset is not None else
           "🔒 Lock belum aktif\n")
        + "⏳ Time stop OFF (scout tidak diketahui); SL/TP broker "
        "tetap jalan.\n"
        + (f"🎯 TP broker: ${float(tp):,.2f}\n" if tp else "")
        + (f"🛑 SL broker: ${float(sl):,.2f}\n" if sl else "")
        + f"🕐 {_now_wib()}"
    )


def format_entry(sig, lot, symbol, interval) -> str:
    if getattr(sig, "scout", "alignment") in ("wyckoff", "smc", "snr",
                                              "vwap", "ema", "fractal",
                                              "awesomeosc", "keltnerbo",
                                              "rangebreakout",
                                              "vpvaluearea",
                                              "premiumdiscount",
                                              "stochastic",
                                              "snrbreakout", "retest",
                                              "ifvg"):
        return _format_agent_entry(sig, lot, symbol, interval)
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
        "⚠️ Awasi trade ini, jangan ditinggal."
    )


def format_close(reason, symbol, pnl_usc=None, balance_usc=None,
                 kind=None, side=None, entry=None, exit_price=None,
                 lot=None, estimated=False, scout=None,
                 regime=None, strategy_name=None,
                 scout_reason=None) -> str:
    """kind: 'tp' | 'sl' | 'time' | None (generic close)."""
    titles = {
        "tp": "🎯 *KENA TP* 🎯",
        "sl": "🛑 *KENA SL* 🛑",
        "time": "⏳ *TIME STOP* ⏳",
        "lock": "🔒 *STEP-LOCK EXIT* 🔒",
    }
    brand = _brand(scout, scout_reason, strategy_name)
    title = titles.get(kind, f"🥇 *{brand} — POSISI DITUTUP* 🥇")
    lines = [title, "━━━━━━━━━━━━━━━",
             f"📊 {symbol}" + (f" {(side or '').upper()}" if side else "")
             + (f"  |  Lot {lot}" if lot else ""),
             f"📌 Alasan: {reason}"]
    if scout and scout != "unknown":
        lines.append(f"🕵️ Scout: {scout}"
                     + (f"  |  🌡️ Regime: {regime}" if regime else ""))
    if entry:
        lines.append(f"• Entry: ${float(entry):,.2f}"
                     + (f"  →  Exit: ${float(exit_price):,.2f}"
                        if exit_price else ""))
    if pnl_usc is not None:
        est = " (estimasi)" if estimated else ""
        lines.append(f"• PnL: {pnl_usc:+,.2f} USC "
                     f"(≈ ${pnl_usc / 100:+,.2f}){est}")
    if balance_usc is not None:
        lines.append(f"💵 *Modal tersisa: {balance_usc:,.2f} USC "
                     f"(≈ ${balance_usc / 100:,.2f})*")
    lines.append(f"🕐 {_now_wib()}")
    return "\n".join(lines)


def format_reject(reason, symbol, strategy_name=None,
                  scout=None) -> str:
    brand = _brand(scout, strategy_name=strategy_name)
    return (
        f"🥇 *{brand} — DITOLAK* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        f"📊 {symbol}\n"
        f"📌 {reason}\n"
        f"🕐 {_now_wib()}"
    )


def format_help(strategy_name=None) -> str:
    rows = "\n".join(f"/{name} — {desc}" for name, desc in COMMANDS)
    brand = _brand(strategy_name=strategy_name)
    return (f"🥇 *{brand} — COMMAND* 🥇\n"
            "━━━━━━━━━━━━━━━\n"
            f"{rows}\n\n"
            "🖼️ Ganti wallpaper card PnL + profit calendar: kirim foto "
            "(caption /wallpaper), atau /wallpaper reset buat balik "
            "ke bawaan.\n"
            f"🕐 {_now_wib()}")


def format_status(*, symbol, interval, lot, dry_run, bid, ask,
                  has_position, trades_today, uptime_min,
                  last_bar_wib=None) -> str:
    mode = "🟡 DRY RUN" if dry_run else "🔴 LIVE"
    price = (f"Bid ${bid:,.2f}  |  Ask ${ask:,.2f}  |  "
             f"Spread ${ask - bid:.2f}") if bid and ask else "belum ada tick"
    return (
        "🥇 *STATUS BOT* 🥇\n"
        "━━━━━━━━━━━━━━━\n"
        f"🤖 Online ({mode})  |  Uptime {uptime_min:.0f} menit\n"
        f"📊 {symbol} M{interval}  |  Lot {lot}\n"
        f"💹 {price}\n"
        f"📦 Posisi: {'TERBUKA — cek /posisi' if has_position else 'tidak ada, menunggu setup'}\n"
        f"🔢 Trade hari ini: {trades_today}\n"
        + (f"🕯️ Bar terakhir: {last_bar_wib}\n" if last_bar_wib else "")
        + f"🕐 {_now_wib()}"
    )


def format_position(*, symbol, side, entry, lot, tp, sl, price_now,
                    floating_usc, bars_open, time_stop_bars,
                    scout=None, locked_offset=None,
                    agent_managed=True, regime=None) -> str:
    emoji = "🟢" if side == "buy" else "🔴"
    float_line = (f"• Floating PnL: {floating_usc:+,.2f} USC "
                  f"(≈ ${floating_usc / 100:+,.2f})\n"
                  if floating_usc is not None else "")
    return (
        "📦 *POSISI TERBUKA* 📦\n"
        "━━━━━━━━━━━━━━━\n"
        f"{emoji} *{(side or '').upper()} {symbol}*  |  Lot {lot}\n"
        f"• Entry: ${float(entry):,.2f}\n"
        + (f"• Harga sekarang: ${price_now:,.2f}\n" if price_now else "")
        + float_line
        + (f"🎯 TP: ${float(tp):,.2f}\n" if tp else "")
        + (f"🛑 SL: ${float(sl):,.2f}\n" if sl else "")
        + (f"🕵️ Scout: {scout}\n" if scout else "")
        + (f"🌡️ Regime entry: {regime}\n" if regime else "")
        + ("⚠️ Posisi adopsi tidak dikenal — step-lock/time stop off\n"
           if not agent_managed else "")
        + (f"🔒 Lock aktif: "
           f"{'breakeven' if locked_offset == 0 else f'+${locked_offset:.2f}'}\n"
           if locked_offset is not None else "")
        + (f"⏳ Bar ke-{bars_open} (time stop {time_stop_bars} bar)\n"
           if time_stop_bars else f"⏳ Bar ke-{bars_open}\n")
        + f"🕐 {_now_wib()}"
    )


def format_balance(*, balance_usc, equity_usc=None, free_margin_usc=None) -> str:
    if balance_usc is None:
        return ("💵 *SALDO*\n━━━━━━━━━━━━━━━\n"
                "Saldo nggak kebaca dari API Exness barusan, coba lagi "
                "sebentar.\n" f"🕐 {_now_wib()}")
    lines = ["💵 *SALDO* 💵", "━━━━━━━━━━━━━━━",
             f"• Balance: {balance_usc:,.2f} USC "
             f"(≈ ${balance_usc / 100:,.2f})"]
    if equity_usc is not None:
        lines.append(f"• Equity: {equity_usc:,.2f} USC "
                     f"(≈ ${equity_usc / 100:,.2f})")
    if free_margin_usc is not None:
        lines.append(f"• Free margin: {free_margin_usc:,.2f} USC "
                     f"(≈ ${free_margin_usc / 100:,.2f})")
    lines.append(f"🕐 {_now_wib()}")
    return "\n".join(lines)


def format_pnl_day(*, total_usc, wins, losses, balance_usc=None) -> str:
    lines = ["🧾 *PNL HARI INI (WIB)* 🧾", "━━━━━━━━━━━━━━━",
             f"• Total: {total_usc:+,.2f} USC "
             f"(≈ ${total_usc / 100:+,.2f})",
             f"• Trade close: {wins + losses}  "
             f"(menang {wins} / kalah {losses})"]
    if balance_usc is not None:
        lines.append(f"💵 Modal: {balance_usc:,.2f} USC "
                     f"(≈ ${balance_usc / 100:,.2f})")
    lines.append(f"🕐 {_now_wib()}")
    return "\n".join(lines)


def format_calendar(*, year, month, total_usc, win_days, loss_days,
                    trades, unassigned=0, from_label=None) -> str:
    months = ["", "Januari", "Februari", "Maret", "April", "Mei",
              "Juni", "Juli", "Agustus", "September", "Oktober",
              "November", "Desember"]
    lines = [f"🗓️ *PROFIT CALENDAR — {months[month]} {year}* 🗓️",
             "━━━━━━━━━━━━━━━",
             f"• Total bulan ini: {total_usc:+,.2f} USC "
             f"(≈ ${total_usc / 100:+,.2f})",
             f"• Hari plus {win_days} / hari minus {loss_days}  |  "
             f"{trades} trade close"]
    if from_label:
        lines.append(f"• Dihitung dari {from_label}")
    if unassigned:
        lines.append(f"• {unassigned} deal tanpa tanggal dari API, "
                     "nggak masuk kalender")
    lines.append("Bulan lalu: /kalender lalu")
    lines.append(f"🕐 {_now_wib()}")
    return "\n".join(lines)


# -- Bot API transport --------------------------------------------------------

def _api(method: str, payload: dict, timeout: int = 15):
    url = f"https://api.telegram.org/bot{TOKEN}/{method}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode())


def notify(text: str) -> bool:
    if not configured():
        return False
    try:
        res = _api("sendMessage", {"chat_id": CHAT_ID, "text": text,
                                   "parse_mode": "Markdown"})
        return bool(res.get("ok"))
    except Exception as e:  # never crash trading on a failed notif
        log.warning("Telegram notify failed: %s", e)
        return False


def send_photo(png_bytes: bytes, caption: str = "",
               filename: str = "chart.png") -> bool:
    if not configured() or not png_bytes:
        return False
    boundary = uuid.uuid4().hex
    parts = []

    def field(name, value):
        parts.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"\r\n\r\n{value}\r\n'.encode())

    field("chat_id", CHAT_ID)
    if caption:
        field("caption", caption[:1024])
        field("parse_mode", "Markdown")
    parts.append(
        f"--{boundary}\r\nContent-Disposition: form-data; "
        f'name="photo"; filename="{filename}"\r\n'
        "Content-Type: image/png\r\n\r\n".encode())
    parts.append(png_bytes)
    parts.append(f"\r\n--{boundary}--\r\n".encode())
    req = urllib.request.Request(
        f"https://api.telegram.org/bot{TOKEN}/sendPhoto",
        data=b"".join(parts),
        headers={"Content-Type":
                 f"multipart/form-data; boundary={boundary}"},
        method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status == 200
    except Exception as e:
        log.warning("Telegram send_photo failed: %s", e)
        return False


def get_updates(offset=None, timeout: int = 25) -> list:
    """Long-poll for commands/photos. Returns [] on any failure
    (including a 409 when a redeploy briefly runs two pollers)."""
    if not configured():
        return []
    payload = {"timeout": timeout,
               "allowed_updates": ["message"]}
    if offset is not None:
        payload["offset"] = offset
    try:
        res = _api("getUpdates", payload, timeout=timeout + 10)
        return res.get("result", []) or []
    except Exception as e:
        log.warning("Telegram get_updates failed: %s", e)
        return []


def download_file(file_id: str) -> bytes | None:
    """Download a photo the owner sent (for the PnL-card wallpaper)."""
    if not configured():
        return None
    try:
        res = _api("getFile", {"file_id": file_id})
        path = (res.get("result") or {}).get("file_path")
        if not path:
            return None
        url = f"https://api.telegram.org/file/bot{TOKEN}/{path}"
        with urllib.request.urlopen(url, timeout=30) as resp:
            return resp.read()
    except Exception as e:
        log.warning("Telegram download_file failed: %s", e)
        return None


def set_commands() -> bool:
    if not configured():
        return False
    try:
        res = _api("setMyCommands", {"commands": [
            {"command": name, "description": desc}
            for name, desc in COMMANDS]})
        return bool(res.get("ok"))
    except Exception as e:
        log.warning("Telegram set_commands failed: %s", e)
        return False
