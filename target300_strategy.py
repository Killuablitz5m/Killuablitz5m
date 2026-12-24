"""Need Money For XAU (modul internal target300_strategy).

Mirror persis mode audit tantangan 300/hari di
backtest/tantangan300_harian_2026-12-25.py/.json (audit cfgs urutan
chief = urutan TARGET300_SCOUTS di bawah), lot 0.10, chief 1 posisi,
spread cap $0.60, TP offset $0.50, mask regime 13 semua scout
(BRUTAL+TREND+SIDEWAYS; COMPRESSION diblok), daily targetStop:
entry diblok bila realized PnL hari itu (per tanggal CLOSE WIB,
dievaluasi di tanggal WIB bar sinyal) sudah >= 1000 USC.

Scout (family/param/filter/SL-ATR/TP-R/TS/lock/noise):
  premiumdiscount PremiumDiscount range100 ema200 2.5/1.5R/24
                  R_super, noise none
  stochastic      Stochastic Stoch14,3 OB/OS adx20 1.75/3R/6
                  P3_1.5_0.5, noise atrband
  snrbreakout     SNRBreakout swing8 session 1.0/5R/6
                  R_super, noise cool12
  retest          Retest N20 break-retest ema200 3.0/4R/96
                  P4.5_1.5_1, noise candle+atrband
  ifvg            iFVG-full confirm exp12 gap>=0ATR age<=96 sweep
                  SL2.5ATR (sl_mode=1) TP4R TS24 W5_3_0.5,
                  noise atrband
  keltnerbo       KeltnerBO KC20x2.0 confluence3 2.5/2R/12
                  ibnu_kecil, noise disp0.3+atrband

Definisi persis rantai audit (jangan parafrase):
- Family sides: juara_families_a/b (port restart_grid/mega510).
- Filter ctx.base (mega510 Ctx): ema200 = (C>EMA200)==(side==1)
  dan C!=EMA200; adx20 = ADX14 audit (style_grid adx_series,
  seeding dxs mulai bar 14) > 20 (strict); session = jam WIB bar
  >=15 atau <4; confluence3 = family LAIN (61 family a/b, bukan
  iFVG) sinyal searah di bar i-3..i.
- Regime audit (adaptif Feat + regime_codes): BRUTAL atr_ratio
  (ATR14/SMA100 ATR14 parsial) >=1.6; COMPRESSION width_ratio
  (range prior-20 / SMA50 parsial) <=0.75; TREND ADX14 audit >=20
  dan |EMA200 slope20|/ATR14 >=0.3; else SIDEWAYS. Prioritas
  BRUTAL > COMPRESSION > TREND > SIDEWAYS. (strategy.regime_series
  TIDAK dipakai: ADX-nya beda seeding 1 bar dari audit.)
- Noise (racik Feat/noise_pass/apply_noise): atrband =
  0.7 <= ATR14/SMA288(ATR14 parsial, termasuk bar ini) <= 1.8;
  candle = body searah >0 dan |body| >= 0.4*range bar sinyal;
  disp0.3 = side*(C-O)/ATR14 >= 0.3; cool12 = cooldown per scout
  dari sinyal scout terakhir yang LOLOS noise (event post-filter,
  pre-chief, pre-mask regime): sinyal berikutnya hanya bila
  i - last_lolos >= 12, dan last hanya update saat lolos.
  Semantik live = semantik audit yang sama, dihitung dari series
  bars yang diberikan (chain mulai bar indeks 260 dari history
  yang tersedia; crosscheck memakai jendela audit persis). Catatan
  live: history bot bergeser (1500 bar), jadi fase chain cool12
  secara teori bisa bergeser saat bar lama terbuang bila pola
  sinyal SNR rapat terus-menerus; persist last-lolos di state bot
  bila mau identik mutlak (lihat laporan wiring).
- iFVG-full confirm (ifvg_audit fvg_records+make_entries+
  entry_passes): FVG di bar i>=260 (bullish H[i-2]<L[i] zona
  [H[i-2],L[i]] -> SELL; bearish L[i-2]>H[i] zona [H[i],L[i-2]]
  -> BUY); inversi FULL pertama j>i (s/d i+288): close menembus
  tepi jauh zona (SELL close<lo, BUY close>hi); age=j-i<=96;
  sweep wajib (BUY min L[j-12:j] < min L[j-32:j-12], SELL
  cermin; j>=32); disp inversi >=0 (body candle inversi searah
  trade, dari entry_passes disp>=disp_min=0); gap>=0ATR selalu
  lolos. Confirm: k=j+1..j+12, batal bila close menembus tepi
  jauh (BUY close<lo / SELL close>hi) sebelum confirm; confirm
  bila bar menyentuh zona (BUY L[k]<=hi / SELL H[k]>=lo) DAN
  close kembali di luar tepi dekat searah + candle searah
  (BUY C[k]>hi & C[k]>O[k]; SELL cermin); entry di close bar
  confirm. Bila beberapa FVG confirm di bar sama, FVG paling
  awal (urutan rid audit) yang dipakai. Ini BUKAN CE-instant
  ifvg-gacor-stabil.
- Lock: R_super relatif dist/risk (trigger 0.3R..2.5R -> lock
  0.1R..2.3R); P3_1.5_0.5/P4.5_1.5_1 = tiers(first,1.5,offset)
  8 tier $; W5_3_0.5 = wide_tiers(5,3,0.5) 8 tier $; ibnu_kecil
  tier $ juara. Level aktif hanya lock < tp_dist, tidak mundur.

Backtest audit (lot 0.10, spread 3.5 USC/trade, entry adverse
half-spread, TP offset $0.50, OHLC-path lock realistis, same-bar
re-entry diblok): combined 18Okt-22Des +19.894,8/DD-479,0/n760/
WR80,9/PF2,50; TV 22Nov-22Des +12.691,4/DD-370,2/n355, min
harian penuh +462,6/median +547,5/21 hari >=300/0 merah;
extended s/d 25Des01:30 +20.410,8/n812. In-sample best-of-692k
chief combos: min-harian overfit (validasi 24Des -111 merah,
MC DD median -573, Yahoo DD -1.004) — bukan janji 300/hari live.
Crosscheck: crosscheck_target300.py.
"""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from strategy import Candle, Signal, StrategyConfig, atr_series, ema_series
from juara_families_a import FAMILY_PARAMS_A, family_sides_a
from juara_families_b import FAMILY_VARIANTS, family_sides_b

WIB = ZoneInfo("Asia/Jakarta")

TARGET300_DAILY_TARGET_USC = 1000.0
TARGET300_TP_OFFSET_USD = 0.50
TARGET300_MASK = 13  # bit BRUTAL(1)+TREND(4)+SIDEWAYS(8)
TARGET300_REGIMES = ("BRUTAL", "TREND", "SIDEWAYS")
TARGET300_MIN_HISTORY = 400


def _tiers(first: float, spacing: float, offset: float):
    """racik tiers()/pf3 wide_tiers(): 8 tier, trigger <= 38."""
    out, t = [], first
    while len(out) < 8 and t <= 38:
        out.append((round(t, 2), round(t - offset, 2)))
        t += spacing
    return tuple(out)


# R_super: (trigger_R, lock_R) relatif dist/risk posisi.
R_SUPER_LEVELS = ((0.3, 0.1), (0.5, 0.3), (0.8, 0.6), (1.2, 1.0),
                  (1.8, 1.6), (2.5, 2.3))

# Tier $ (trigger, lock). R_super TIDAK di sini karena relatif risk;
# pakai lock_levels(style, dist) / lock_offset(..., risk=dist).
TARGET300_LOCK_LEVELS = {
    "ibnu_kecil": ((3.0, 2.0), (5.0, 4.0), (7.0, 6.0),
                   (10.0, 9.0), (15.0, 14.0)),
    "P3_1.5_0.5": _tiers(3, 1.5, 0.5),
    "P4.5_1.5_1": _tiers(4.5, 1.5, 1),
    "W5_3_0.5": _tiers(5, 3, 0.5),
}
TARGET300_LOCK_STYLES = ("R_super", "P3_1.5_0.5", "P4.5_1.5_1",
                         "W5_3_0.5", "ibnu_kecil")

# scout -> (scout, family, param, filter, sl_mult, tp_rr, ts, lock,
#           noise, mask)  urutan = prioritas chief audit.
TARGET300_SCOUTS = (
    ("premiumdiscount", "PremiumDiscount", "range100", "ema200",
     2.5, 1.5, 24, "R_super", "none", TARGET300_MASK),
    ("stochastic", "Stochastic", "Stoch14,3 OB/OS", "adx20",
     1.75, 3.0, 6, "P3_1.5_0.5", "atrband", TARGET300_MASK),
    ("snrbreakout", "SNRBreakout", "swing8", "session",
     1.0, 5.0, 6, "R_super", "cool12", TARGET300_MASK),
    ("retest", "Retest", "N20 break-retest", "ema200",
     3.0, 4.0, 96, "P4.5_1.5_1", "candle+atrband", TARGET300_MASK),
    ("ifvg", "iFVG", "full confirm exp12 gap>=0ATR age<=96 sweep",
     "sweep", 2.5, 4.0, 24, "W5_3_0.5", "atrband", TARGET300_MASK),
    ("keltnerbo", "KeltnerBO", "KC20x2.0", "confluence3",
     2.5, 2.0, 12, "ibnu_kecil", "disp0.3+atrband", TARGET300_MASK),
)
TARGET300_SCOUT_NAMES = tuple(s[0] for s in TARGET300_SCOUTS)
TARGET300_LOCK_BY_SCOUT = {s[0]: s[7] for s in TARGET300_SCOUTS}


def lock_levels(style: str, dist: float | None = None):
    """Tier (trigger_$, lock_$) untuk satu posisi; R_super butuh
    dist/risk. Tanpa filter tp_dist (caller yang filter)."""
    if style == "R_super":
        if not dist or dist <= 0:
            return ()
        return tuple((t * dist, v * dist) for t, v in R_SUPER_LEVELS)
    return TARGET300_LOCK_LEVELS[style]


def lock_offset(style: str, side: int, entry: float, tp_dist: float,
                favourable_price: float,
                current_offset: float | None,
                risk: float | None = None) -> float | None:
    """Step-lock state machine kompatibel juara lock_offset.

    style $ (ibnu_kecil/P3_1.5_0.5/P4.5_1.5_1/W5_3_0.5) dari
    TARGET300_LOCK_LEVELS; R_super relatif risk (wajib risk=dist
    posisi, tanpa risk offset tidak berubah). Level aktif hanya
    lock < tp_dist (filter backtest), tidak pernah mundur."""
    if entry <= 0 or tp_dist <= 0:
        return current_offset
    if style == "R_super" and (not risk or risk <= 0):
        return current_offset
    excursion = (favourable_price - entry) * side
    target = current_offset
    for trigger, lock in lock_levels(style, risk):
        if lock < tp_dist and excursion >= trigger:
            if target is None or lock > target:
                target = lock
    return target


# ------------------------------------------------------------------ audit
def _adx_audit(bars: list[Candle], p: int = 14) -> list[float]:
    """style_grid adx_series persis (ctx.adx audit): Wilder TR/DM
    seed jumlah p nilai pertama, DX mulai bar p, rata-rata dxs
    s/d p nilai lalu Wilder."""
    n = len(bars)
    out = [0.0] * n
    tr_s = plus_s = minus_s = 0.0
    dxs: list[float] = []
    for i in range(1, n):
        up = bars[i].high - bars[i - 1].high
        dn = bars[i - 1].low - bars[i].low
        plus = up if (up > dn and up > 0) else 0.0
        minus = dn if (dn > up and dn > 0) else 0.0
        tr = max(bars[i].high - bars[i].low,
                 abs(bars[i].high - bars[i - 1].close),
                 abs(bars[i].low - bars[i - 1].close))
        if i <= p:
            tr_s += tr
            plus_s += plus
            minus_s += minus
            if i < p:
                continue
        else:
            tr_s = tr_s - tr_s / p + tr
            plus_s = plus_s - plus_s / p + plus
            minus_s = minus_s - minus_s / p + minus
        if tr_s == 0:
            continue
        pdi, mdi = 100 * plus_s / tr_s, 100 * minus_s / tr_s
        dx = 100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) else 0.0
        dxs.append(dx)
        out[i] = sum(dxs) / len(dxs) if len(dxs) <= p else \
            (out[i - 1] * (p - 1) + dx) / p
    return out


def _sma_partial(values, period):
    out, total = [], 0.0
    for i, v in enumerate(values):
        total += v
        if i >= period:
            total -= values[i - period]
        out.append(total / min(i + 1, period))
    return out


def _regime_audit(bars, atr, ema200, adx):
    """adaptif Feat.regime(20, 0.3, 1.6, 0.75) per bar."""
    n = len(bars)
    atr_sma = _sma_partial(atr, 100)
    width = [0.0] * n
    for i in range(20, n):
        window = bars[i - 20:i]
        width[i] = max(b.high for b in window) - \
            min(b.low for b in window)
    width_sma = _sma_partial(width, 50)
    out = []
    for i in range(n):
        atr_r = atr[i] / max(atr_sma[i], 1e-9)
        width_r = width[i] / max(width_sma[i], 1e-9)
        slope = (ema200[i] - ema200[i - 20]) / max(atr[i], 1e-9) \
            if i >= 20 else 0.0
        if atr_r >= 1.6:
            regime = "BRUTAL"
        elif width_r <= 0.75:
            regime = "COMPRESSION"
        elif adx[i] >= 20 and abs(slope) >= 0.3:
            regime = "TREND"
        else:
            regime = "SIDEWAYS"
        out.append((regime, atr_r, width_r, slope))
    return out


def _variant_sides(fams: dict, family: str, param: str):
    params = FAMILY_PARAMS_A.get(family) or FAMILY_VARIANTS.get(family)
    if params is None or param not in params:
        raise KeyError(f"family/param tidak dikenal: {family} {param}")
    return fams[family][params.index(param)]


def _wib_hour(t: datetime) -> int:
    if t.tzinfo is None:
        return t.hour  # naive dianggap WIB (pola juara_families)
    return t.astimezone(WIB).hour


def ifvg_full_candidates(bars: list[Candle], atr: list[float],
                         window: bool = False) -> dict:
    """Bar confirm -> kandidat iFVG-full terpilih (FVG paling awal).

    Replikasi fvg_records(inv_type=0)+make_entries(model=confirm,
    expiry=12)+entry_passes(sweep=1, disp>=0, age<=96, gap>=0).
    window=True: aturan dataset audit entry_i < N-1 (crosscheck);
    window=False (live): bar terakhir boleh jadi bar confirm."""
    n = len(bars)
    O = [b.open for b in bars]
    H = [b.high for b in bars]
    L = [b.low for b in bars]
    C = [b.close for b in bars]
    out: dict[int, dict] = {}
    for i in range(260, n - 1):
        if H[i - 2] < L[i]:
            lo, hi, side = H[i - 2], L[i], -1
        elif L[i - 2] > H[i]:
            lo, hi, side = H[i], L[i - 2], 1
        else:
            continue
        thr = lo if side == -1 else hi  # inversi full: tepi jauh
        inv = None
        for j in range(i + 1, min(i + 289, n)):
            if (C[j] < thr) if side == -1 else (C[j] > thr):
                inv = j
                break
        if inv is None or inv - i > 96:
            continue
        j = inv
        # sweep wajib (12 bar vs 20 bar sebelumnya, sebelum inversi)
        if j < 32:
            continue
        if side == 1:
            if not min(L[j - 12:j]) < min(L[j - 32:j - 12]):
                continue
        else:
            if not max(H[j - 12:j]) > max(H[j - 32:j - 12]):
                continue
        # entry_passes disp >= 0: body candle inversi searah trade
        atr_j = atr[j] if atr[j] > 0 else 1.0
        if (C[j] - O[j]) * side / atr_j < 0:
            continue
        # confirm retest s/d inv+12
        entry_i = None
        for k in range(inv + 1, min(inv + 13, n)):
            if side == 1 and C[k] < lo:
                break
            if side == -1 and C[k] > hi:
                break
            touched = L[k] <= hi if side == 1 else H[k] >= lo
            if touched:
                ok = (C[k] > hi and C[k] > O[k]) if side == 1 \
                    else (C[k] < lo and C[k] < O[k])
                if ok:
                    entry_i = k
                    break
        if entry_i is None:
            continue
        if window and entry_i >= n - 1:
            continue
        if entry_i in out:
            continue  # FVG lebih awal sudah menang bar ini (rid)
        out[entry_i] = {
            "side": side, "fvg_i": i, "inv_i": inv,
            "age": inv - i, "zone_lo": lo, "zone_hi": hi,
            "gap_atr": (hi - lo) / (atr[i] if atr[i] > 0 else 1.0),
        }
    return out


def _noise_pass(bars, atr, atr_ratio288, i, side, token) -> bool:
    """racik noise_pass untuk token yang dipakai strategi ini."""
    b = bars[i]
    if token == "atrband":
        return 0.7 <= atr_ratio288[i] <= 1.8
    if token == "candle":
        rng = b.high - b.low
        return (side * (b.close - b.open) > 0 and rng > 0
                and abs(b.close - b.open) >= 0.4 * rng)
    if token == "disp0.3":
        disp = (b.close - b.open) / atr[i] if atr[i] > 0 else 0.0
        return side * disp >= 0.3
    raise KeyError(token)


def _apply_noise(sides, bars, atr, atr_ratio288, noise, eligible):
    """racik apply_noise atas event (bar sinyal) terurut.

    eligible(i): event masuk chain audit (jendela dataset /
    warmup). Sinyal non-eligible tidak update cooldown dan
    hasilnya 0 di series mode jendela; mode live eligible=i>=260
    sehingga bar terakhir selalu eligible."""
    if not noise or noise == "none":
        return list(sides)
    toks = noise.split("+")
    cool = 0
    preds = []
    for t in toks:
        if t.startswith("cool"):
            cool = int(t[4:])
        else:
            preds.append(t)
    out = [0] * len(sides)
    last_sig = -10 ** 9
    for i, side in enumerate(sides):
        if not side or not eligible(i):
            continue
        if any(not _noise_pass(bars, atr, atr_ratio288, i, side, t)
               for t in preds):
            continue
        if cool and i - last_sig < cool:
            continue
        last_sig = i
        out[i] = side
    return out


def target300_series(bars: list[Candle], start: datetime | None = None,
                     end: datetime | None = None) -> list[dict]:
    """Per-bar scout sides post filter+noise + regime + atr14.

    start/end (aware, WIB): mode jendela audit untuk crosscheck —
    event scout hanya i di [260,N-1) dengan start<=wib(i+1)<end,
    event iFVG hanya entry di [260,N-1) dengan start<=wib(entry)
    <end, confluence hanya menghitung sinyal family yang eligible
    jendela yang sama, chain cool12 hanya atas event eligible.
    Tanpa start/end (live): semua bar dihitung, chain cool12 mulai
    indeks 260 dari history yang diberikan, bar terakhir boleh
    sinyal/confirm. Row: regime/atr14/ema200/adx/atr_ratio288/
    <scout> (post noise) / <scout>_raw / <scout>_filtered
    (post filter, pre noise) / ifvg_cand."""
    n = len(bars)
    if n < 2:
        return []
    window = start is not None and end is not None
    O = [b.open for b in bars]
    H = [b.high for b in bars]
    L = [b.low for b in bars]
    C = [b.close for b in bars]
    V = [b.volume for b in bars]
    times = [b.time for b in bars]
    atr = atr_series(bars, 14)
    ema200 = ema_series(C, 200)
    adx = _adx_audit(bars)
    regimes = _regime_audit(bars, atr, ema200, adx)
    # racik Feat.atr_ratio: ATR / SMA288 ATR parsial termasuk bar ini
    atr_sma288 = _sma_partial(atr, 288)
    atr_ratio288 = [atr[i] / atr_sma288[i] if atr_sma288[i] > 0
                    else 1.0 for i in range(n)]

    def scout_eligible(i: int) -> bool:
        if window:
            return 260 <= i < n - 1 and start <= times[i + 1] < end
        return i >= 260

    def ifvg_eligible(i: int) -> bool:
        if window:
            return 260 <= i < n - 1 and start <= times[i] < end
        return i >= 260

    fams: dict = {}
    fams.update(family_sides_a(O, H, L, C, V, times))
    fams.update(family_sides_b(O, H, L, C, V, times))

    raw: dict[str, list[int]] = {}
    for scout, family, param, *_ in TARGET300_SCOUTS:
        if scout == "ifvg":
            continue
        raw[scout] = list(_variant_sides(fams, family, param))
    cand = ifvg_full_candidates(bars, atr, window=window)
    raw["ifvg"] = [cand[i]["side"] if i in cand else 0
                   for i in range(n)]

    # confluence3 untuk keltnerbo: family lain searah di i-3..i
    conf = {1: [False] * n, -1: [False] * n}
    for fam, variants in fams.items():
        if fam == "KeltnerBO":
            continue
        for variant in variants:
            for j, s in enumerate(variant):
                if s and scout_eligible(j):
                    for i in range(j, min(j + 4, n)):
                        conf[s][i] = True

    filtered: dict[str, list[int]] = {}
    for scout, family, param, filt, *_ in TARGET300_SCOUTS:
        sides = [0] * n
        for i in range(n):
            s = raw[scout][i]
            if not s:
                continue
            if filt == "ema200":
                ok = (C[i] > ema200[i]) == (s == 1) and C[i] != ema200[i]
            elif filt == "adx20":
                ok = adx[i] > 20
            elif filt == "session":
                hour = _wib_hour(times[i])
                ok = hour >= 15 or hour < 4
            elif filt == "confluence3":
                ok = conf[s][i]
            elif filt == "sweep":  # iFVG: filter sudah di kandidat
                ok = True
            else:  # pragma: no cover
                raise KeyError(filt)
            if ok:
                sides[i] = s
        filtered[scout] = sides

    sides_out: dict[str, list[int]] = {}
    for scout, family, param, filt, sl_m, tp_rr, ts, lock, noise, \
            mask in TARGET300_SCOUTS:
        eligible = ifvg_eligible if scout == "ifvg" else scout_eligible
        if noise == "none":
            # audit: apply_noise none = event apa adanya; di mode
            # jendela event non-eligible memang tidak ada.
            sides_out[scout] = [
                filtered[scout][i] if eligible(i) else 0
                for i in range(n)] if window else list(filtered[scout])
        else:
            sides_out[scout] = _apply_noise(
                filtered[scout], bars, atr, atr_ratio288, noise,
                eligible)

    rows = []
    for i in range(n):
        regime, atr_r, width_r, slope = regimes[i]
        row = {"regime": regime, "atr14": atr[i], "ema200": ema200[i],
               "adx": adx[i], "atr_ratio": atr_r,
               "width_ratio": width_r, "slope": slope,
               "atr_ratio288": atr_ratio288[i],
               "ifvg_cand": cand.get(i)}
        for scout in TARGET300_SCOUT_NAMES:
            row[scout] = sides_out[scout][i]
            row[scout + "_raw"] = raw[scout][i]
            row[scout + "_filtered"] = filtered[scout][i]
        rows.append(row)
    return rows


def target300_diagnostics(bars: list[Candle],
                          cfg: StrategyConfig | None = None,
                          daily_realized_usc: float = 0.0) -> dict:
    """Diagnostik bar terakhir untuk log/dashboard bot."""
    diag = {"history": len(bars), "regime": "SIDEWAYS",
            "allowed": (), "blocked": TARGET300_SCOUT_NAMES,
            "atr14": 0.0, "ema200": 0.0, "adx": 0.0,
            "atr_ratio": 0.0, "width_ratio": 0.0, "slope": 0.0,
            "atr_ratio288": 0.0, "ifvg_cand": None,
            "daily_realized_usc": daily_realized_usc,
            "daily_target_usc": TARGET300_DAILY_TARGET_USC,
            "target_stop": daily_realized_usc
            >= TARGET300_DAILY_TARGET_USC}
    for scout in TARGET300_SCOUT_NAMES:
        diag[scout] = 0
        diag[scout + "_raw"] = 0
        diag[scout + "_filtered"] = 0
    if not bars:
        return diag
    series = target300_series(bars)
    if not series:
        return diag
    row = series[-1]
    diag.update(row)
    diag["history"] = len(bars)
    diag["allowed"] = TARGET300_SCOUT_NAMES \
        if row["regime"] in TARGET300_REGIMES else ()
    diag["blocked"] = () if diag["allowed"] else TARGET300_SCOUT_NAMES
    return diag


def evaluate_target300_signal(bars: list[Candle], bid: float,
                              ask: float, spread_usd: float,
                              cfg: StrategyConfig | None = None,
                              daily_realized_usc: float = 0.0,
                              ) -> Signal | None:
    """Sinyal chief bar terakhir, atau None.

    daily_realized_usc: realized PnL (USC) trade yang CLOSE pada
    tanggal WIB bar sinyal ini (semantik chief_daily audit:
    realized per tanggal close, dicek di tanggal entry/sinyal).
    >= 1000 -> targetStop, tidak ada entry baru hari itu. Parent
    bot yang menghitung dari deals; reset per tanggal WIB."""
    cfg = cfg or StrategyConfig()
    if daily_realized_usc >= TARGET300_DAILY_TARGET_USC:
        return None
    if len(bars) < TARGET300_MIN_HISTORY:
        return None
    if spread_usd > cfg.max_spread_usd:
        return None
    diag = target300_diagnostics(bars, cfg, daily_realized_usc)
    if diag["regime"] not in TARGET300_REGIMES:
        return None  # mask13: COMPRESSION blok semua scout
    chosen = None
    for scout, family, param, filt, sl_m, tp_rr, ts, lock, noise, \
            mask in TARGET300_SCOUTS:
        if diag[scout]:
            chosen = (scout, sl_m, tp_rr, ts, lock)
            break
    if chosen is None:
        return None
    scout, sl_m, tp_rr, ts, lock = chosen
    side = diag[scout]
    atr = diag["atr14"]
    if not atr or atr <= 0:
        return None
    risk = sl_m * atr
    tp_dist = max(tp_rr * risk - TARGET300_TP_OFFSET_USD, 0.01)
    entry = ask if side == 1 else bid
    return Signal(
        side="buy" if side == 1 else "sell",
        entry_price=entry, sl=entry - risk * side,
        tp=entry + tp_dist * side, risk=risk, level=bars[-1].close,
        sweep_depth=0.0, vwap=0.0, atr=atr, scout=scout,
        reason=f"need-money-for-xau-{scout}", time_stop_bars=ts,
        step_lock=True, atr_period=14,
        tp_offset_usd=TARGET300_TP_OFFSET_USD,
        regime=diag["regime"], lock_style=lock)
