"""Chart + PnL-card image rendering for Telegram (Pillow, no network).

Two images:
  * render_chart_png(...)   -- MT5-style dark candlestick chart with
    entry / TP / SL lines, sent on entry and on close.
  * render_pnl_card_png(...) -- square share-style PnL card sent on
    close.
  * render_profit_calendar_png(...) -- monthly profit calendar
    (daily PnL heatmap), sent by /kalender.
  Both share the same background ("wallpaper"), replaceable from
  Telegram by sending a photo to the bot; see bot.py.

Everything here is pure rendering: bytes in, PNG bytes out, so it is
unit-testable offline. Failures raise; callers catch and fall back to
text-only notifications so trading never depends on an image.
"""
from __future__ import annotations

import calendar as _calendar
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
               fill=(int(14 + 8 * t), int(18 + 10 * t), int(40 - 16 * t)))
    # soft gold + teal glows
    for r in range(460, 0, -30):
        d.ellipse([w - r, -r // 2, w + r // 2, r],
                  fill=(240, 185, 11, 5))
        d.ellipse([-r // 2, h - r, r, h + r // 2],
                  fill=(38, 166, 154, 4))
    # faint diagonal speed lines
    for i in range(-4, 14):
        x = i * 140
        d.line([(x, h), (x + 420, 0)], fill=(255, 255, 255, 7), width=2)
    return img


def _background(w: int, h: int, wallpaper_path=None,
                top_alpha: int = 70, bottom_alpha: int = 185) -> Image.Image:
    """Wallpaper (or default art) darkened with a vertical gradient so
    the photo stays visible at the top and text stays readable."""
    if wallpaper_path and os.path.exists(wallpaper_path):
        try:
            img = _cover(Image.open(wallpaper_path).convert("RGB"), w, h)
        except Exception:
            img = _default_bg(w, h)
    else:
        img = _default_bg(w, h)
    overlay = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    od = ImageDraw.Draw(overlay)
    for yy in range(h):
        alpha = int(top_alpha + (bottom_alpha - top_alpha) * (yy / h))
        od.line([(0, yy), (w, yy)], fill=(5, 6, 12, alpha))
    return Image.alpha_composite(img.convert("RGBA"), overlay)


def _glass(img: Image.Image, box, radius: int = 36,
           fill=(10, 13, 24, 168), outline=(255, 255, 255, 46),
           width: int = 2) -> ImageDraw.ImageDraw:
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    ld.rounded_rectangle(box, radius=radius, fill=fill,
                         outline=outline, width=width)
    img.alpha_composite(layer)
    return ImageDraw.Draw(img)


def _bolt(d, cx, cy, size, fill=GOLD):
    """Little lightning bolt (Killua energy) centred at cx, cy."""
    s = size
    pts = [(cx + 0.18 * s, cy - 0.55 * s), (cx - 0.32 * s, cy + 0.08 * s),
           (cx - 0.02 * s, cy + 0.08 * s), (cx - 0.18 * s, cy + 0.55 * s),
           (cx + 0.32 * s, cy - 0.08 * s), (cx + 0.02 * s, cy - 0.08 * s)]
    d.polygon(pts, fill=fill)


def _brand(d, cx, y, size=38):
    label = "XAU ALIGNMENT"
    w = _text_w(d, label, _font(size))
    _bolt(d, cx - w / 2 - 34, y + size * 0.55, size * 1.15)
    d.text((cx - w / 2, y), label, font=_font(size), fill=GOLD)
    _bolt(d, cx + w / 2 + 34, y + size * 0.55, size * 1.15)


def _accent_bar(d, x0, x1, y, accent, height=8):
    for x in range(int(x0), int(x1)):
        t = (x - x0) / max(x1 - x0, 1)
        glow = 1 - abs(t - 0.5) * 2
        col = tuple(int(c * (0.35 + 0.65 * glow)) for c in accent)
        d.line([(x, y), (x, y + height)], fill=col + (255,))


def render_pnl_card_png(pnl_usc, kind=None, symbol="XAUUSD", side=None,
                        lot=None, entry=None, exit_price=None,
                        balance_usc=None, duration_min=None,
                        title=None, subtitle=None,
                        wallpaper_path=None) -> bytes:
    """Square PnL share card, glass-panel design over the wallpaper.
    kind: 'tp' | 'sl' | 'time' | 'day' | None."""
    W = H = 1080
    img = _background(W, H, wallpaper_path)
    win = pnl_usc is not None and pnl_usc > 0
    accent = GREEN if win else RED if (pnl_usc or 0) < 0 else GOLD
    kind_label = {"tp": "KENA TP", "sl": "KENA SL", "time": "TIME STOP",
                  "day": "PNL HARI INI"}.get(kind, "POSISI DITUTUP")

    # glass panel
    box = [64, 150, W - 64, H - 110]
    d = _glass(img, box, radius=44,
               outline=accent + (120,), width=3)
    _brand(d, W // 2, 196, 40)

    # kind pill
    pill = title or kind_label
    pw = _text_w(d, pill, _font(36)) + 76
    d.rounded_rectangle([(W - pw) / 2, 268, (W + pw) / 2, 340],
                        radius=36, fill=accent + (255,))
    _center(d, W // 2, 284, pill, _font(36),
            (8, 10, 16) if accent != RED else WHITE)

    meta = "   ".join(x for x in (
        symbol, (side or "").upper(),
        f"LOT {lot}" if lot else "") if x)
    _center(d, W // 2, 374, meta, _font(36), TEXT)
    if subtitle:
        _center(d, W // 2, 424, subtitle, _font(29), MUTED)

    # big PnL with soft shadow
    big = "-" if pnl_usc is None else f"{pnl_usc:+,.2f} USC"
    font_big = _font(104 if len(big) <= 13 else 88)
    bw = _text_w(d, big, font_big)
    d.text(((W - bw) / 2 + 4, 484), big, font=font_big,
           fill=(0, 0, 0, 160))
    d.text(((W - bw) / 2, 480), big, font=font_big, fill=accent + (255,))
    if pnl_usc is not None:
        small = f"~ ${pnl_usc / 100:+,.2f}"
        if balance_usc:
            before = balance_usc - pnl_usc
            if before > 0:
                small += f"    {pnl_usc / before * 100:+.1f}% dari modal"
        _center(d, W // 2, 612, small, _font(38), WHITE)

    _accent_bar(d, 150, W - 150, 688, accent)

    # stat boxes: Entry | Exit / Durasi | Modal tersisa
    stats = []
    if entry:
        stats.append(("ENTRY", f"${float(entry):,.2f}"))
    if exit_price:
        stats.append(("EXIT", f"${float(exit_price):,.2f}"))
    if duration_min is not None:
        stats.append(("DURASI", f"{duration_min:.0f} menit"))
    if balance_usc is not None:
        stats.append(("MODAL TERSISA",
                      f"{balance_usc:,.0f} USC"))
    if stats:
        cols = 2 if len(stats) > 1 else 1
        bw2 = (W - 128 - 72 - (cols - 1) * 24) / cols
        for i, (label, value) in enumerate(stats[:4]):
            x = 100 + (i % cols) * (bw2 + 24)
            y = 728 + (i // cols) * 118
            d.rounded_rectangle([x, y, x + bw2, y + 100], radius=22,
                                fill=(23, 28, 43, 255),
                                outline=(120, 130, 155, 255), width=1)
            _center(d, x + bw2 / 2, y + 14, label, _font(24), MUTED)
            _center(d, x + bw2 / 2, y + 48, value, _font(36), WHITE)

    _center(d, W // 2, H - 72,
            datetime.now(WIB).strftime("%d %b %Y, %H:%M WIB"),
            _font(27), MUTED)
    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG")
    return out.getvalue()


MONTHS_ID = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
             "Juli", "Agustus", "September", "Oktober", "November",
             "Desember"]
DAYS_ID = ["SEN", "SEL", "RAB", "KAM", "JUM", "SAB", "MIN"]


def _blend(base, color, t):
    return tuple(int(b + (c - b) * t) for b, c in zip(base, color))


def render_profit_calendar_png(year, month, daily, symbol="XAUUSD",
                               wallpaper_path=None, today=None) -> bytes:
    """Monthly profit calendar heatmap.

    ``daily``: {day_of_month: pnl_usc} or
    {day: {"pnl": float, "trades": int}}. Days without trades stay
    glassy-dark; green/red intensity scales with the month's biggest
    day. ``today`` (a date) gets a gold ring."""
    first_weekday, days_in_month = _calendar.monthrange(year, month)
    rows = (first_weekday + days_in_month + 6) // 7
    W = 1200
    H = 660 + rows * 118 + 170
    img = _background(W, H, wallpaper_path,
                      top_alpha=80, bottom_alpha=200)
    norm = {}
    for day, val in (daily or {}).items():
        if isinstance(val, dict):
            norm[int(day)] = (float(val.get("pnl", 0) or 0),
                              int(val.get("trades", 0) or 0))
        else:
            norm[int(day)] = (float(val or 0), 0)
    total = sum(v[0] for v in norm.values())
    trades = sum(v[1] for v in norm.values())
    win_days = sum(1 for v in norm.values() if v[0] > 0)
    loss_days = sum(1 for v in norm.values() if v[0] < 0)
    best = max(norm.values(), key=lambda v: v[0], default=(0, 0))[0]
    accent = GREEN if total > 0 else RED if total < 0 else GOLD

    box = [48, 56, W - 48, H - 56]
    d = _glass(img, box, radius=44, outline=accent + (110,), width=3)
    _brand(d, W // 2, 104, 38)
    _center(d, W // 2, 162, "PROFIT CALENDAR", _font(58), WHITE)
    _center(d, W // 2, 238, f"{MONTHS_ID[month]} {year}  -  {symbol}",
            _font(34), MUTED)

    # month total
    total_txt = f"{total:+,.2f} USC"
    _center(d, W // 2, 300, total_txt, _font(84), accent + (255,))
    _center(d, W // 2, 404, f"~ ${total / 100:+,.2f}  bulan ini",
            _font(32), TEXT)
    _accent_bar(d, 170, W - 170, 468, accent)

    # stat chips
    chips = [(f"{win_days}", "HARI PLUS"), (f"{loss_days}", "HARI MINUS"),
             (f"{trades}", "TRADE"), (f"{best:+,.0f}", "TERBAIK (USC)")]
    chip_w = (W - 96 - 80 - 3 * 18) / 4
    for i, (value, label) in enumerate(chips):
        x = 88 + i * (chip_w + 18)
        d.rounded_rectangle([x, 500, x + chip_w, 596], radius=22,
                            fill=(23, 28, 43, 255),
                            outline=(120, 130, 155, 255), width=1)
        _center(d, x + chip_w / 2, 514, value, _font(40), WHITE)
        _center(d, x + chip_w / 2, 562, label, _font(21), MUTED)

    # calendar grid (Monday first)
    grid_x, grid_y = 88, 660
    cell_w = (W - 176 - 6 * 14) / 7
    cell_h = 104
    for i, name in enumerate(DAYS_ID):
        cx = grid_x + i * (cell_w + 14) + cell_w / 2
        _center(d, cx, grid_y - 38, name, _font(25),
                GOLD if i >= 5 else MUTED)
    max_abs = max((abs(v[0]) for v in norm.values()), default=0) or 1
    for day in range(1, days_in_month + 1):
        idx = first_weekday + day - 1
        col, row = idx % 7, idx // 7
        x = grid_x + col * (cell_w + 14)
        y = grid_y + row * (cell_h + 14)
        pnl, n = norm.get(day, (None, 0))
        if pnl is None:
            fill = (24, 29, 44, 255)
            outline = (90, 100, 125, 255)
        else:
            base = GREEN if pnl > 0 else RED if pnl < 0 else GOLD
            t = 0.30 + 0.62 * min(abs(pnl) / max_abs, 1.0)
            fill = _blend((16, 20, 32), base, t) + (235,)
            outline = base + (200,)
        is_today = (today is not None and today.year == year
                    and today.month == month and today.day == day)
        d.rounded_rectangle([x, y, x + cell_w, y + cell_h], radius=20,
                            fill=fill,
                            outline=(GOLD + (255,)) if is_today else outline,
                            width=4 if is_today else 1)
        d.text((x + 14, y + 10), str(day), font=_font(26),
               fill=WHITE if pnl is not None else MUTED)
        if pnl is not None:
            txt = f"{pnl:+,.0f}"
            _center(d, x + cell_w / 2, y + 42, txt, _font(34), WHITE)
            if n:
                _center(d, x + cell_w / 2, y + 80, f"{n}x trade",
                        _font(20), (255, 255, 255, 210))

    _center(d, W // 2, H - 128,
            "Angka per hari dalam USC  -  zona waktu WIB",
            _font(25), MUTED)
    _center(d, W // 2, H - 90,
            datetime.now(WIB).strftime("Dibuat %d %b %Y, %H:%M WIB"),
            _font(24), MUTED)
    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG")
    return out.getvalue()
