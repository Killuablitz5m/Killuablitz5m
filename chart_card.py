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

from PIL import Image, ImageDraw, ImageEnhance, ImageFilter, ImageFont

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


# Liquid-glass palette: soft, muted, lots of air. The user rejected
# the ornate version as "terlalu lebay" -- keep this minimal.
SOFT_GREEN = (94, 214, 164)
SOFT_RED = (255, 122, 112)
SOFT_GOLD = (232, 197, 116)
INK = (245, 247, 250)
INK2 = (196, 204, 218)   # secondary text
INK3 = (150, 160, 178)   # tertiary text


def _default_bg(w: int, h: int) -> Image.Image:
    """Quiet dark gradient with one soft glow. Nothing else."""
    img = Image.new("RGB", (w, h), (16, 20, 30))
    d = ImageDraw.Draw(img, "RGBA")
    for yy in range(h):
        t = yy / h
        d.line([(0, yy), (w, yy)],
               fill=(int(22 - 8 * t), int(28 - 10 * t), int(44 - 18 * t)))
    for r in range(520, 0, -40):
        d.ellipse([w - r, -r // 2, w + r // 2, r],
                  fill=(120, 160, 255, 4))
    return img


def _background(w: int, h: int, wallpaper_path=None) -> Image.Image:
    """Wallpaper (or default art) with a gentle darkening so the
    frosted panel and text stay readable without hiding the photo."""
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
        alpha = int(24 + 52 * (yy / h))
        od.line([(0, yy), (w, yy)], fill=(8, 10, 16, alpha))
    return Image.alpha_composite(img.convert("RGBA"), overlay)


def _frosted(img: Image.Image, box, radius: int = 48):
    """Liquid-glass panel: the wallpaper behind the panel, heavily
    blurred and slightly darkened, with a hairline light border and
    a soft top highlight. Returns a draw handle on ``img``."""
    x0, y0, x1, y1 = [int(v) for v in box]
    region = img.crop((x0, y0, x1, y1)).convert("RGB")
    region = region.filter(ImageFilter.GaussianBlur(22))
    region = ImageEnhance.Brightness(region).enhance(0.86)
    region = ImageEnhance.Color(region).enhance(1.12)
    tint = Image.new("RGBA", region.size, (255, 255, 255, 14))
    region = Image.alpha_composite(region.convert("RGBA"), tint)
    mask = Image.new("L", region.size, 0)
    ImageDraw.Draw(mask).rounded_rectangle(
        [0, 0, region.width - 1, region.height - 1],
        radius=radius, fill=196)  # translucent: wallpaper shows through
    img.paste(region, (x0, y0), mask)
    d = ImageDraw.Draw(img)
    d.rounded_rectangle(box, radius=radius,
                        outline=(255, 255, 255, 110), width=2)
    # soft top sheen inside the panel
    sheen = Image.new("RGBA", img.size, (0, 0, 0, 0))
    sd = ImageDraw.Draw(sheen)
    for i in range(90):
        alpha = int(26 * (1 - i / 90))
        sd.line([(x0 + radius, y0 + 3 + i), (x1 - radius, y0 + 3 + i)],
                fill=(255, 255, 255, alpha))
    img.alpha_composite(sheen)
    d = ImageDraw.Draw(img)
    return d


def _hairline(d, x0, x1, y):
    d.line([(x0, y), (x1, y)], fill=(255, 255, 255, 60), width=1)


def render_pnl_card_png(pnl_usc, kind=None, symbol="XAUUSD", side=None,
                        lot=None, entry=None, exit_price=None,
                        balance_usc=None, duration_min=None,
                        title=None, subtitle=None,
                        wallpaper_path=None) -> bytes:
    """Square PnL card, simple liquid-glass design.
    kind: 'tp' | 'sl' | 'time' | 'day' | None."""
    W = H = 1080
    img = _background(W, H, wallpaper_path)
    accent = (SOFT_GREEN if (pnl_usc or 0) > 0
              else SOFT_RED if (pnl_usc or 0) < 0 else SOFT_GOLD)
    kind_label = {"tp": "Kena TP", "sl": "Kena SL", "time": "Time stop",
                  "day": "PnL hari ini"}.get(kind, "Posisi ditutup")

    box = [92, 164, W - 92, H - 164]
    d = _frosted(img, box, radius=52)
    left, right = 164, W - 164

    # top row: symbol left, kind pill right (translucent)
    meta = "  ·  ".join(x for x in (
        symbol, (side or "").upper(),
        f"Lot {lot}" if lot else "") if x)
    d.text((left, 208), meta, font=_font(30), fill=INK2)
    pill = title or kind_label
    pw = _text_w(d, pill, _font(28)) + 48
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ImageDraw.Draw(layer).rounded_rectangle(
        [right - pw, 196, right, 252], radius=28,
        fill=accent + (52,), outline=accent + (150,), width=1)
    img.alpha_composite(layer)
    d = ImageDraw.Draw(img)
    _center(d, right - pw / 2, 208, pill, _font(28), accent)

    if subtitle:
        d.text((left, 272), subtitle, font=_font(27), fill=INK3)

    # PnL, calm and large
    big = "-" if pnl_usc is None else f"{pnl_usc:+,.2f}"
    d.text((left, 356), big, font=_font(118), fill=INK)
    unit_x = left + _text_w(d, big, _font(118)) + 22
    d.text((unit_x, 432), "USC", font=_font(40), fill=INK2)
    if pnl_usc is not None:
        small = f"~ ${pnl_usc / 100:+,.2f}"
        if balance_usc:
            before = balance_usc - pnl_usc
            if before > 0:
                small += f"   ·   {pnl_usc / before * 100:+.1f}% dari modal"
        d.text((left, 510), small, font=_font(33), fill=accent)

    _hairline(d, left, right, 606)

    # plain stat grid, no boxes
    stats = []
    if entry:
        stats.append(("Entry", f"${float(entry):,.2f}"))
    if exit_price:
        stats.append(("Exit", f"${float(exit_price):,.2f}"))
    if duration_min is not None:
        stats.append(("Durasi", f"{duration_min:.0f} menit"))
    if balance_usc is not None:
        stats.append(("Modal tersisa", f"{balance_usc:,.0f} USC"))
    col_w = (right - left) / 2
    for i, (label, value) in enumerate(stats[:4]):
        x = left + (i % 2) * col_w
        y = 648 + (i // 2) * 128
        d.text((x, y), label, font=_font(26), fill=INK3)
        d.text((x, y + 40), value, font=_font(40), fill=INK)

    d.text((left, H - 208),
           datetime.now(WIB).strftime("%d %b %Y · %H:%M WIB"),
           font=_font(26), fill=INK3)
    brand = "XAU Alignment"
    d.text((right - _text_w(d, brand, _font(26)), H - 208), brand,
           font=_font(26), fill=INK3)
    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG")
    return out.getvalue()


MONTHS_ID = ["", "Januari", "Februari", "Maret", "April", "Mei", "Juni",
             "Juli", "Agustus", "September", "Oktober", "November",
             "Desember"]
DAYS_ID = ["Sen", "Sel", "Rab", "Kam", "Jum", "Sab", "Min"]


def render_profit_calendar_png(year, month, daily, symbol="XAUUSD",
                               wallpaper_path=None, today=None,
                               start_day: int = 1) -> bytes:
    """Monthly profit calendar, simple liquid-glass design.

    ``daily``: {day_of_month: pnl_usc} or
    {day: {"pnl": float, "trades": int}}. Green/red tint intensity
    scales with the month's biggest day; today gets a thin ring."""
    first_weekday, days_in_month = _calendar.monthrange(year, month)
    rows = (first_weekday + days_in_month + 6) // 7
    W = 1200
    grid_y = 612
    cell_h = 112
    H = grid_y + rows * (cell_h + 12) + 190
    img = _background(W, H, wallpaper_path)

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
    accent = (SOFT_GREEN if total > 0
              else SOFT_RED if total < 0 else SOFT_GOLD)

    box = [72, 84, W - 72, H - 84]
    d = _frosted(img, box, radius=52)
    left, right = 128, W - 128

    d.text((left, 140), "Profit Calendar", font=_font(52), fill=INK)
    d.text((left, 212), f"{MONTHS_ID[month]} {year}  ·  {symbol}",
           font=_font(30), fill=INK2)

    d.text((left, 292), f"{total:+,.2f}", font=_font(88), fill=INK)
    unit_x = left + _text_w(d, f"{total:+,.2f}", _font(88)) + 18
    d.text((unit_x, 348), "USC", font=_font(34), fill=INK2)
    d.text((left, 404),
           f"~ ${total / 100:+,.2f} bulan ini   ·   "
           f"{win_days} hari plus · {loss_days} hari minus · "
           f"{trades} trade",
           font=_font(29), fill=accent)
    _hairline(d, left, right, 478)

    grid_x = left
    cell_w = (right - left - 6 * 12) / 7
    for i, name in enumerate(DAYS_ID):
        cx = grid_x + i * (cell_w + 12) + cell_w / 2
        _center(d, cx, grid_y - 52, name, _font(25), INK3)

    # translucent day tints on their own layer so they blend
    layer = Image.new("RGBA", img.size, (0, 0, 0, 0))
    ld = ImageDraw.Draw(layer)
    max_abs = max((abs(v[0]) for v in norm.values()), default=0) or 1
    cells = {}
    for day in range(1, days_in_month + 1):
        idx = first_weekday + day - 1
        col, row = idx % 7, idx // 7
        x = grid_x + col * (cell_w + 12)
        y = grid_y + row * (cell_h + 12)
        cells[day] = (x, y)
        pnl, _n = norm.get(day, (None, 0))
        if day < start_day:
            pnl = None
            ld.rounded_rectangle([x, y, x + cell_w, y + cell_h],
                                 radius=24, fill=(255, 255, 255, 4),
                                 outline=(255, 255, 255, 16), width=1)
        elif pnl is None:
            ld.rounded_rectangle([x, y, x + cell_w, y + cell_h],
                                 radius=24, fill=(255, 255, 255, 10),
                                 outline=(255, 255, 255, 34), width=1)
        else:
            base = SOFT_GREEN if pnl > 0 else SOFT_RED if pnl < 0 \
                else SOFT_GOLD
            alpha = int(58 + 104 * min(abs(pnl) / max_abs, 1.0))
            ld.rounded_rectangle([x, y, x + cell_w, y + cell_h],
                                 radius=24, fill=base + (alpha,),
                                 outline=base + (140,), width=1)
    img.alpha_composite(layer)
    d = ImageDraw.Draw(img)

    for day, (x, y) in cells.items():
        pnl, n = norm.get(day, (None, 0))
        if day < start_day:
            pnl, n = None, 0
        is_today = (today is not None and today.year == year
                    and today.month == month and today.day == day)
        if is_today:
            d.rounded_rectangle([x, y, x + cell_w, y + cell_h],
                                radius=24, outline=(255, 255, 255, 220),
                                width=2)
        d.text((x + 16, y + 12), str(day), font=_font(25),
               fill=INK if pnl is not None else INK3)
        if pnl is not None:
            _center(d, x + cell_w / 2, y + 46, f"{pnl:+,.0f}",
                    _font(33), INK)
            if n:
                _center(d, x + cell_w / 2, y + 84, f"{n}x",
                        _font(21), INK2)

    foot_y = grid_y + rows * (cell_h + 12) + 36
    foot = (f"Dari {start_day} {MONTHS_ID[month][:3]} {year} · "
            "per hari dalam USC · WIB") if start_day > 1 else \
        "Per hari dalam USC · WIB"
    d.text((left, foot_y), foot,
           font=_font(25), fill=INK3)
    stamp = datetime.now(WIB).strftime("%d %b %Y · %H:%M WIB")
    d.text((right - _text_w(d, stamp, _font(25)), foot_y), stamp,
           font=_font(25), fill=INK3)
    out = io.BytesIO()
    img.convert("RGB").save(out, format="PNG")
    return out.getvalue()
