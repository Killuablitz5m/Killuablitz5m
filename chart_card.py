"""Chart + PnL-card image rendering for Telegram (Pillow, no network).

Two images:
  * render_chart_png(...)   -- MT5-style dark candlestick chart with
    entry / TP / SL lines, sent on entry and on close.
  * render_pnl_card_png(...) -- square share-style PnL card sent on
    close. The background ("wallpaper") can be replaced from Telegram
    by sending a photo to the bot; see bot.py (_handle_telegram_photo).

Everything here is pure rendering: bytes in, PNG bytes out, so it is
unit-testable offline. Failures raise; callers catch and fall back to
text-only notifications so trading never depends on an image.
"""
from __future__ import annotations

import io
import os
from datetime import datetime
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

WIB = ZoneInfo("Asia/Jakarta")

# TradingView/MT5-dark palette
BG = (19, 23, 34)
PANEL = (26, 31, 46)
GRID = (42, 46, 61)
TEXT = (219, 223, 232)
MUTED = (134, 142, 160)
GREEN = (38, 166, 154)
RED = (239, 83, 80)
GOLD = (240, 185, 11)
WHITE = (255, 255, 255)


def _font(size: int, bold: bool = False):
    # Pillow >= 10.1 ships a scalable default font; older builds only
    # have the tiny bitmap one. Railway installs current Pillow.
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _text_w(draw: ImageDraw.ImageDraw, text: str, font) -> float:
    box = draw.textbbox((0, 0), text, font=font)
    return box[2] - box[0]


def _center(draw, cx, y, text, font, fill):
    draw.text((cx - _text_w(draw, text, font) / 2, y), text,
              font=font, fill=fill)


def _dashed(draw, x0, x1, y, fill, dash=14, gap=9, width=2):
    x = x0
    while x < x1:
        draw.line([(x, y), (min(x + dash, x1), y)], fill=fill, width=width)
        x += dash + gap


def render_chart_png(bars, symbol="XAUUSD", interval=5, title="",
                     side=None, entry=None, tp=None, sl=None,
                     last_price=None, max_bars=48) -> bytes:
    """Dark candlestick chart. ``bars`` are strategy.Candle-like objects
    (time/open/high/low/close). Entry/TP/SL drawn as dashed lines."""
    bars = list(bars)[-max_bars:]
    if not bars:
        raise ValueError("no bars to chart")
    W, H = 1200, 675
    left, right, top, bottom = 64, W - 118, 96, H - 58
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)

    prices = [b.high for b in bars] + [b.low for b in bars]
    for p in (entry, tp, sl, last_price):
        if p:
            prices.append(float(p))
    lo, hi = min(prices), max(prices)
    pad = max((hi - lo) * 0.08, 0.5)
    lo, hi = lo - pad, hi + pad

    def y(price):
        return top + (hi - price) / (hi - lo) * (bottom - top)

    # header
    side_txt = f"  {side.upper()}" if side else ""
    d.text((left, 26), f"{symbol}  M{interval}{side_txt}",
           font=_font(34), fill=WHITE)
    sub = title or datetime.now(WIB).strftime("%d %b %Y %H:%M WIB")
    d.text((left, 64), sub, font=_font(21), fill=MUTED)
    if last_price:
        lp = f"{last_price:,.2f}"
        d.text((W - 118 - _text_w(d, lp, _font(30)), 28), lp,
               font=_font(30), fill=GOLD)

    # grid + price labels
    for i in range(6):
        price = lo + (hi - lo) * i / 5
        gy = y(price)
        d.line([(left, gy), (right, gy)], fill=GRID, width=1)
        d.text((right + 10, gy - 11), f"{price:,.2f}",
               font=_font(19), fill=MUTED)

    # candles
    slot = (right - left) / max(len(bars), 1)
    body_w = max(int(slot * 0.62), 3)
    for i, b in enumerate(bars):
        cx = left + slot * i + slot / 2
        color = GREEN if b.close >= b.open else RED
        d.line([(cx, y(b.high)), (cx, y(b.low))], fill=color, width=2)
        y0, y1 = y(max(b.open, b.close)), y(min(b.open, b.close))
        d.rectangle([cx - body_w / 2, y0, cx + body_w / 2,
                     max(y1, y0 + 2)], fill=color)

    # time labels (WIB), ~6 ticks
    step = max(len(bars) // 6, 1)
    for i in range(0, len(bars), step):
        t = bars[i].time
        try:
            label = t.astimezone(WIB).strftime("%H:%M")
        except Exception:
            label = str(t)[11:16]
        cx = left + slot * i + slot / 2
        d.text((cx - _text_w(d, label, _font(18)) / 2, bottom + 12),
               label, font=_font(18), fill=MUTED)

    # entry / TP / SL lines
    for price, label, color in ((tp, "TP", GREEN), (entry, "ENTRY", WHITE),
                                (sl, "SL", RED)):
        if not price:
            continue
        ly = y(float(price))
        _dashed(d, left, right, ly, color)
        tag = f"{label} {float(price):,.2f}"
        tw = _text_w(d, tag, _font(20)) + 16
        d.rounded_rectangle([left + 6, ly - 15, left + 6 + tw, ly + 15],
                            radius=6, fill=color)
        d.text((left + 14, ly - 11), tag, font=_font(20),
               fill=(10, 12, 18) if color != RED else WHITE)

    brand = "XAU ALIGNMENT"
    d.text((right - _text_w(d, brand, _font(17)), H - 30), brand,
           font=_font(17), fill=MUTED)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()


def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    """Resize+crop to fill w x h (center crop), like a wallpaper."""
    scale = max(w / img.width, h / img.height)
    img = img.resize((max(int(img.width * scale), w),
                      max(int(img.height * scale), h)),
                     Image.LANCZOS)
    x = (img.width - w) // 2
    y = (img.height - h) // 2
    return img.crop((x, y, x + w, y + h))


def save_wallpaper(image_bytes: bytes, path: str) -> tuple[int, int]:
    """Validate + store a user photo as the PnL-card wallpaper.
    Returns the stored (width, height). Raises on a non-image."""
    img = Image.open(io.BytesIO(image_bytes))
    img.load()
    img = img.convert("RGB")
    if max(img.size) > 1600:
        img.thumbnail((1600, 1600), Image.LANCZOS)
    tmp = path + ".tmp"
    img.save(tmp, format="JPEG", quality=88)
    os.replace(tmp, path)
    return img.size


def _default_bg(w: int, h: int) -> Image.Image:
    img = Image.new("RGB", (w, h), (10, 12, 22))
    d = ImageDraw.Draw(img, "RGBA")
    for yy in range(h):
        t = yy / h
        d.line([(0, yy), (w, yy)],
               fill=(int(16 + 10 * t), int(20 + 8 * t), int(38 - 14 * t)))
    # soft gold glow, top-right
    for r in range(420, 0, -30):
        d.ellipse([w - r, -r // 2, w + r // 2, r],
                  fill=(240, 185, 11, 5))
    return img


def render_pnl_card_png(pnl_usc, kind=None, symbol="XAUUSD", side=None,
                        lot=None, entry=None, exit_price=None,
                        balance_usc=None, duration_min=None,
                        title=None, subtitle=None,
                        wallpaper_path=None) -> bytes:
    """Square PnL share card. kind: 'tp' | 'sl' | 'time' | 'day' | None."""
    W = H = 1080
    if wallpaper_path and os.path.exists(wallpaper_path):
        try:
            img = _cover(Image.open(wallpaper_path).convert("RGB"), W, H)
        except Exception:
            img = _default_bg(W, H)
    else:
        img = _default_bg(W, H)
    # darken for readability, stronger at the bottom
    overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for yy in range(H):
        alpha = int(90 + 130 * (yy / H))
        od.line([(0, yy), (W, yy)], fill=(5, 6, 12, alpha))
    img = Image.alpha_composite(img.convert("RGBA"), overlay).convert("RGB")
    d = ImageDraw.Draw(img)

    win = pnl_usc is not None and pnl_usc > 0
    accent = GREEN if win else RED if (pnl_usc or 0) < 0 else GOLD
    kind_label = {"tp": "KENA TP", "sl": "KENA SL", "time": "TIME STOP",
                  "day": "PNL HARI INI"}.get(kind, "POSISI DITUTUP")

    _center(d, W // 2, 84, "XAU ALIGNMENT", _font(40), GOLD)
    # kind pill
    pill = title or kind_label
    pw = _text_w(d, pill, _font(34)) + 64
    d.rounded_rectangle([(W - pw) / 2, 150, (W + pw) / 2, 214],
                        radius=32, fill=accent)
    _center(d, W // 2, 164, pill, _font(34),
            (8, 10, 16) if accent != RED else WHITE)

    side_txt = (side or "").upper()
    meta = "  ".join(x for x in (
        symbol, side_txt, f"Lot {lot}" if lot else "") if x)
    _center(d, W // 2, 258, meta, _font(38), TEXT)
    if subtitle:
        _center(d, W // 2, 308, subtitle, _font(28), MUTED)

    # big PnL
    if pnl_usc is None:
        big, small = "-", ""
    else:
        big = f"{pnl_usc:+,.2f} USC"
        small = f"~ ${pnl_usc / 100:+,.2f}"
        if balance_usc:
            before = balance_usc - pnl_usc
            if before > 0:
                small += f"   ({pnl_usc / before * 100:+.1f}% modal)"
    _center(d, W // 2, 400, big, _font(96), accent)
    if small:
        _center(d, W // 2, 522, small, _font(40), TEXT)

    # detail rows
    rows = []
    if entry:
        rows.append(("Entry", f"${float(entry):,.2f}"))
    if exit_price:
        rows.append(("Exit", f"${float(exit_price):,.2f}"))
    if duration_min is not None:
        rows.append(("Durasi", f"{duration_min:.0f} menit"))
    if balance_usc is not None:
        rows.append(("Modal tersisa",
                     f"{balance_usc:,.2f} USC (~ ${balance_usc/100:,.2f})"))
    y = 640
    for label, value in rows:
        d.text((150, y), label, font=_font(32), fill=MUTED)
        d.text((W - 150 - _text_w(d, value, _font(32)), y), value,
               font=_font(32), fill=WHITE)
        y += 58
        d.line([(150, y - 12), (W - 150, y - 12)], fill=GRID, width=1)

    _center(d, W // 2, H - 92,
            datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB"),
            _font(28), MUTED)
    out = io.BytesIO()
    img.save(out, format="PNG")
    return out.getvalue()
