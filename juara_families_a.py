"""Signal families A untuk confluence3 bot juara — port persis definisi backtest.

Sumber definisi (tidak diubah sama sekali, termasuk seeding indikator):
  - restart_grid_2026-12-19.py  : build_signal_sets (11 family)
  - style_grid_2026-12-19.py    : alignment_signals (Alignment)
  - mega_tournament_2026-12-19.py: fractal_series/fractal_flips/add_fractal
    (Fractal, 17 config FRAC_CFGS)

Perbedaan dari backtest HANYA di filter keluaran:
  - Backtest membuang sinyal di luar jendela tanggal (start <= wib(i+1) < end)
    dan di luar i in [260, N-1). Di sini TIDAK ada filter tanggal/warmup:
    setiap sides list panjangnya N, index sejajar bar input, nilai -1/0/+1,
    termasuk bar terakhir (bar closed terbaru untuk live).
  - Lookback intrinsik tiap family tetap (mis. RangeBreakout mulai nb+1,
    Bollinger mulai 20, Stochastic %K mulai 13) karena itu bagian definisi.
  - Konsekuensi: caller yang mau persis kondisi backtest harus menyediakan
    history cukup (>=260 bar sebelum bar yang dieksekusi) dan mengabaikan
    sinyal sebelum warmup itu sendiri.

API:
  family_sides_a(O, H, L, C, V, times_wib)
      -> dict family -> list of sides lists (satu per param variant,
         urutan & label param di FAMILY_PARAMS_A[family], label persis
         key param di backtest).
  O/H/L/C/V: sequence float (list/tuple/numpy array), panjang sama N.
  times_wib: sequence waktu per bar untuk reset VWAP harian WIB; terima
      datetime (naive = dianggap WIB, aware = dikonversi ke WIB), date,
      epoch detik (UTC, dikonversi ke WIB), atau string ISO. Boleh None
      (VWAP tidak pernah reset — hanya untuk tes, bukan live).
"""
import math
from collections import deque
from datetime import date, datetime, timedelta, timezone

__all__ = ["family_sides_a", "FAMILY_PARAMS_A"]

_WIB = timezone(timedelta(hours=7))

# Label param persis key di backtest, urutan sama dengan urutan sides list.
FAMILY_PARAMS_A = {
    "RangeBreakout": ["N10", "N20", "N30", "N50"],
    "SNRBreakout": ["swing3", "swing5", "swing8"],
    "EMACross": ["EMA9/21", "EMA10/20", "EMA18/74", "EMA20/50"],
    "VWAP": ["reclaim", "band1.5"],
    "RSIMeanRev": ["RSI2 10/90", "RSI14 30/70"],
    "BollingerBO": ["BB20,2 BO"],
    "MACDCross": ["MACD12/26/9"],
    "Stochastic": ["Stoch14,3 OB/OS"],
    "ADXEMACross": ["EMA9/21+ADX25", "EMA20/50+ADX25"],
    "Wyckoff": [f"range{rng} vol{vol}"
                for rng in (30, 50, 75, 100, 150)
                for vol in (0, 1.0, 1.2, 1.5)],
    "SMC": ["swing3", "swing5", "swing7", "swing10"],
    "Alignment": ["align-live-gates"],
    "Fractal": [
        f"L{length} dim5 drift{drift} disp0.5 press{press} thr0.4 prot0.5 imp{imp}"
        for length in (20, 30) for drift in (5, 20)
        for press in (3, 10) for imp in (1.25, 99)
    ] + ["L20 dim5 drift20 disp0.5 press10 thr0.6 prot1.0 imp99"],
}


# ---------- helper persis restart_grid (Data._atr/_sma, ema, rolling_extreme)
def _atr(H, L, C, p=14):
    N = len(C)
    out = [0.0] * N
    if N <= p:
        return out
    tr = [0.0] * N
    for i in range(1, N):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
    s = sum(tr[1:p + 1]) / p
    out[p] = s
    for i in range(p + 1, N):
        s = (s * (p - 1) + tr[i]) / p
        out[i] = s
    return out


def _sma(x, p):
    out = [0.0] * len(x)
    s = 0.0
    for i, v in enumerate(x):
        s += v
        if i >= p:
            s -= x[i - p]
        out[i] = s / min(i + 1, p)
    return out


def _ema(x, p):
    if not x:
        return []
    k = 2 / (p + 1)
    out = [x[0]]
    for v in x[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


def _rolling_extreme(x, nb, want_max):
    """out[i] = extreme of x[i-nb:i] (prior nb bars, excl i); None if i<nb."""
    out = [None] * len(x)
    dq = deque()
    for i, v in enumerate(x):
        if i > 0:
            j = i - 1
            w = x[j]
            while dq and ((x[dq[-1]] <= w) if want_max else (x[dq[-1]] >= w)):
                dq.pop()
            dq.append(j)
        while dq and dq[0] < i - nb:
            dq.popleft()
        if i >= nb and dq:
            out[i] = x[dq[0]]
    return out


def _wib_day(t):
    if t is None:
        return None
    if isinstance(t, datetime):
        return t.astimezone(_WIB).date() if t.tzinfo else t.date()
    if isinstance(t, date):
        return t
    if isinstance(t, (int, float)):
        ts = t / 1000.0 if abs(t) > 1e11 else float(t)  # epoch ms -> s
        return datetime.fromtimestamp(ts, timezone.utc).astimezone(_WIB).date()
    if isinstance(t, str):
        return _wib_day(datetime.fromisoformat(t.replace("Z", "+00:00")))
    raise TypeError(f"times_wib element tidak dikenal: {type(t)!r}")


# ---------- Fractal persis mega_tournament (fractal_series/fractal_flips)
def _fractal_series(H, L, C, length, dim_smooth):
    N = len(C)
    half = length // 2

    def roll(x, w, fn):
        out = [None] * N
        dq = deque()
        for i, v in enumerate(x):
            while dq and ((x[dq[-1]] <= v) if fn == "max" else (x[dq[-1]] >= v)):
                dq.pop()
            dq.append(i)
            while dq[0] <= i - w:
                dq.popleft()
            if i >= w - 1:
                out[i] = x[dq[0]]
        return out

    hmax = roll(H, length, "max")
    lmin = roll(L, length, "min")
    hmax_h = roll(H, half, "max")
    lmin_h = roll(L, half, "min")
    D = [1.5] * N
    for i in range(length - 1, N):
        full = hmax[i] - lmin[i]
        r2 = hmax_h[i] - lmin_h[i]
        r1 = hmax_h[i - half] - lmin_h[i - half]
        if full > 0 and r1 + r2 > 0:
            D[i] = min(2.0, max(1.0, math.log((r1 + r2) / full) / math.log(2) + 1))
    Ds = _ema(D, dim_smooth)
    tl = [C[0]] * N if N else []
    for i in range(1, N):
        alpha = min(1.0, max(0.01, math.exp(-4.6 * (Ds[i] - 1))))
        tl[i] = alpha * C[i] + (1 - alpha) * tl[i - 1]
    return Ds, tl


def _fractal_sides(H, L, C, atr, length, dim, drift_lb, disp_w,
                   press_smooth, thr, prot, impulse):
    N = len(C)
    sides = [0] * N
    if N == 0:
        return sides
    Ds, tl = _fractal_series(H, L, C, length, dim)
    raw = [0.0] * N
    for i in range(N):
        if i >= drift_lb and atr[i] > 0:
            drift = (tl[i] - tl[i - drift_lb]) / atr[i]
            disp = max(-2.0, min(2.0, (C[i] - tl[i]) / atr[i]))
            raw[i] = drift + disp_w * disp
    press = _ema(raw, press_smooth)
    state = 0
    for i in range(N):
        t = thr * (1 + prot * max(0.0, Ds[i] - 1))
        if state == 0:
            state = 1 if press[i] >= 0 else -1
        elif state == -1:
            if (press[i] > t and C[i] > tl[i]) or (
                    impulse < 9 and atr[i] > 0
                    and C[i] > tl[i] + impulse * atr[i]
                    and i > 0 and C[i] > H[i - 1]):
                state = 1
                sides[i] = 1
        elif state == 1:
            if (press[i] < -t and C[i] < tl[i]) or (
                    impulse < 9 and atr[i] > 0
                    and C[i] < tl[i] - impulse * atr[i]
                    and i > 0 and C[i] < L[i - 1]):
                state = -1
                sides[i] = -1
    return sides


def family_sides_a(O, H, L, C, V, times_wib):
    O = [float(x) for x in O]
    H = [float(x) for x in H]
    L = [float(x) for x in L]
    C = [float(x) for x in C]
    V = [float(x) for x in V]
    N = len(C)
    if not (len(O) == len(H) == len(L) == len(V) == N):
        raise ValueError("O/H/L/C/V panjang harus sama")
    days = ([_wib_day(t) for t in times_wib]
            if times_wib is not None else [None] * N)
    if len(days) != N:
        raise ValueError("times_wib panjang harus sama dengan bar")

    atr = _atr(H, L, C, 14)       # d.ATR backtest (Wilder, seed mean TR 1..14)
    vsma = _sma(V, 20)            # d.VSMA backtest
    sets = {}

    # RangeBreakout
    lst = []
    for nb in (10, 20, 30, 50):
        hi = _rolling_extreme(H, nb, True)
        lo = _rolling_extreme(L, nb, False)
        sides = [0] * N
        for i in range(nb + 1, N):
            if C[i] > hi[i] and C[i - 1] <= hi[i]:
                sides[i] = 1
            elif C[i] < lo[i] and C[i - 1] >= lo[i]:
                sides[i] = -1
        lst.append(sides)
    sets["RangeBreakout"] = lst

    # SNRBreakout
    lst = []
    for k in (3, 5, 8):
        sides = [0] * N
        last_ph = last_pl = None
        for i in range(N):
            j = i - k
            if j >= k:
                if H[j] == max(H[j - k:j + k + 1]):
                    last_ph = H[j]
                if L[j] == min(L[j - k:j + k + 1]):
                    last_pl = L[j]
            if i > 0 and last_ph is not None and C[i] > last_ph \
                    and C[i - 1] <= last_ph:
                sides[i] = 1
            elif i > 0 and last_pl is not None and C[i] < last_pl \
                    and C[i - 1] >= last_pl:
                sides[i] = -1
        lst.append(sides)
    sets["SNRBreakout"] = lst

    # EMACross
    lst = []
    for f, s in ((9, 21), (10, 20), (18, 74), (20, 50)):
        ef, es = _ema(C, f), _ema(C, s)
        sides = [0] * N
        for i in range(1, N):
            if ef[i] > es[i] and ef[i - 1] <= es[i - 1]:
                sides[i] = 1
            elif ef[i] < es[i] and ef[i - 1] >= es[i - 1]:
                sides[i] = -1
        lst.append(sides)
    sets["EMACross"] = lst

    # VWAP (reset harian WIB, typical price, volume-weighted, + sigma)
    vwap = [0.0] * N
    sigma = [0.0] * N
    cum_pv = cum_v = cum_p2v = 0.0
    cur_day = None
    for i in range(N):
        if days[i] != cur_day:
            cur_day = days[i]
            cum_pv = cum_v = cum_p2v = 0.0
        tp = (H[i] + L[i] + C[i]) / 3.0
        cum_pv += tp * V[i]
        cum_v += V[i]
        cum_p2v += tp * tp * V[i]
        if cum_v > 0:
            m = cum_pv / cum_v
            vwap[i] = m
            sigma[i] = math.sqrt(max(cum_p2v / cum_v - m * m, 0.0))
        else:
            vwap[i] = tp
    sides = [0] * N
    for i in range(1, N):
        if C[i] > vwap[i] and C[i - 1] <= vwap[i - 1]:
            sides[i] = 1
        elif C[i] < vwap[i] and C[i - 1] >= vwap[i - 1]:
            sides[i] = -1
    reclaim = sides
    sides = [0] * N
    for i in range(1, N):
        up_i, up_p = vwap[i] + 1.5 * sigma[i], vwap[i - 1] + 1.5 * sigma[i - 1]
        dn_i, dn_p = vwap[i] - 1.5 * sigma[i], vwap[i - 1] - 1.5 * sigma[i - 1]
        if C[i] > up_i and C[i - 1] <= up_p:
            sides[i] = 1
        elif C[i] < dn_i and C[i - 1] >= dn_p:
            sides[i] = -1
    sets["VWAP"] = [reclaim, sides]

    # RSIMeanRev (Wilder)
    def rsi_series(p):
        out = [50.0] * N
        gain = loss = 0.0
        for i in range(1, N):
            ch = C[i] - C[i - 1]
            g = max(ch, 0.0)
            l = max(-ch, 0.0)
            if i <= p:
                gain += g / p
                loss += l / p
                if i < p:
                    continue
            else:
                gain = (gain * (p - 1) + g) / p
                loss = (loss * (p - 1) + l) / p
            out[i] = 100.0 if loss == 0 else 100 - 100 / (1 + gain / loss)
        return out

    lst = []
    for p, lo_, hi_ in ((2, 10, 90), (14, 30, 70)):
        r = rsi_series(p)
        sides = [0] * N
        for i in range(1, N):
            if r[i] > lo_ and r[i - 1] <= lo_:
                sides[i] = 1
            elif r[i] < hi_ and r[i - 1] >= hi_:
                sides[i] = -1
        lst.append(sides)
    sets["RSIMeanRev"] = lst

    # BollingerBO (BB20,2, population sd, band bar berjalan vs bar sebelumnya)
    sides = [0] * N
    p = 20
    for i in range(p, N):
        w = C[i - p + 1:i + 1]
        m = sum(w) / p
        sd = math.sqrt(sum((x - m) ** 2 for x in w) / p)
        wp = C[i - p:i]
        mp = sum(wp) / p
        sdp = math.sqrt(sum((x - mp) ** 2 for x in wp) / p)
        if C[i] > m + 2 * sd and C[i - 1] <= mp + 2 * sdp:
            sides[i] = 1
        elif C[i] < m - 2 * sd and C[i - 1] >= mp - 2 * sdp:
            sides[i] = -1
    sets["BollingerBO"] = [sides]

    # MACDCross 12/26/9
    e12, e26 = _ema(C, 12), _ema(C, 26)
    macd = [a - b for a, b in zip(e12, e26)]
    sig = _ema(macd, 9)
    sides = [0] * N
    for i in range(1, N):
        if macd[i] > sig[i] and macd[i - 1] <= sig[i - 1]:
            sides[i] = 1
        elif macd[i] < sig[i] and macd[i - 1] >= sig[i - 1]:
            sides[i] = -1
    sets["MACDCross"] = [sides]

    # Stochastic 14,3 OB/OS
    kk = [50.0] * N
    for i in range(13, N):
        hi = max(H[i - 13:i + 1])
        lo = min(L[i - 13:i + 1])
        kk[i] = 100 * (C[i] - lo) / (hi - lo) if hi > lo else 50.0
    dline = [sum(kk[max(0, i - 2):i + 1]) / len(kk[max(0, i - 2):i + 1])
             for i in range(N)]
    sides = [0] * N
    for i in range(1, N):
        if kk[i] > dline[i] and kk[i - 1] <= dline[i - 1] and kk[i] < 20:
            sides[i] = 1
        elif kk[i] < dline[i] and kk[i - 1] >= dline[i - 1] and kk[i] > 80:
            sides[i] = -1
    sets["Stochastic"] = [sides]

    # ADXEMACross (Wilder ADX14 >= 25)
    def adx_series(p=14):
        out = [0.0] * N
        tr_s = plus_s = minus_s = 0.0
        dxs = []
        for i in range(1, N):
            up = H[i] - H[i - 1]
            dn = L[i - 1] - L[i]
            plus = up if (up > dn and up > 0) else 0.0
            minus = dn if (dn > up and dn > 0) else 0.0
            tr = max(H[i] - L[i], abs(H[i] - C[i - 1]), abs(L[i] - C[i - 1]))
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
            pdi = 100 * plus_s / tr_s
            mdi = 100 * minus_s / tr_s
            dx = 100 * abs(pdi - mdi) / (pdi + mdi) if (pdi + mdi) else 0.0
            dxs.append(dx)
            if len(dxs) <= p:
                out[i] = sum(dxs) / len(dxs)
            else:
                out[i] = (out[i - 1] * (p - 1) + dx) / p
        return out

    adx = adx_series(14)
    lst = []
    for f, s in ((9, 21), (20, 50)):
        ef, es = _ema(C, f), _ema(C, s)
        sides = [0] * N
        for i in range(1, N):
            if adx[i] < 25:
                continue
            if ef[i] > es[i] and ef[i - 1] <= es[i - 1]:
                sides[i] = 1
            elif ef[i] < es[i] and ef[i - 1] >= es[i - 1]:
                sides[i] = -1
        lst.append(sides)
    sets["ADXEMACross"] = lst

    # Wyckoff Spring+SOS (range x vol filter VSMA20)
    lst = []
    for rng in (30, 50, 75, 100, 150):
        hi = _rolling_extreme(H, rng, True)
        lo = _rolling_extreme(L, rng, False)
        raw_side = [0] * N
        for i in range(rng + 1, N):
            if L[i] < lo[i] and C[i] > lo[i] and C[i] > O[i]:
                raw_side[i] = 1
            elif H[i] > hi[i] and C[i] < hi[i] and C[i] < O[i]:
                raw_side[i] = -1
            elif C[i] > hi[i] and C[i - 1] <= hi[i] \
                    and abs(C[i] - O[i]) >= 0.8 * atr[i]:
                raw_side[i] = 1
            elif C[i] < lo[i] and C[i - 1] >= lo[i] \
                    and abs(C[i] - O[i]) >= 0.8 * atr[i]:
                raw_side[i] = -1
        for vol in (0, 1.0, 1.2, 1.5):
            lst.append([raw_side[i] if (raw_side[i] and
                        (V[i] >= vol * vsma[i] if vsma[i] else True)) else 0
                        for i in range(N)])
    sets["Wyckoff"] = lst

    # SMC CHoCH (Pine-faithful: trend state + cross lawan trend sebelumnya)
    lst = []
    for swing in (3, 5, 7, 10):
        sides = [0] * N
        last_ph = last_pl = None
        trend = 0
        for i in range(N):
            j = i - swing
            if j >= swing:
                if H[j] == max(H[j - swing:j + swing + 1]):
                    last_ph = H[j]
                if L[j] == min(L[j - swing:j + swing + 1]):
                    last_pl = L[j]
            prev_trend = trend
            if last_ph is not None and C[i] > last_ph:
                trend = 1
            elif last_pl is not None and C[i] < last_pl:
                trend = -1
            if i > 0 and last_ph is not None and prev_trend == -1 \
                    and C[i] > last_ph and C[i - 1] <= last_ph:
                sides[i] = 1
            elif i > 0 and last_pl is not None and prev_trend == 1 \
                    and C[i] < last_pl and C[i - 1] >= last_pl:
                sides[i] = -1
        lst.append(sides)
    sets["SMC"] = lst

    # Alignment (align-live-gates: body >= $0.8, wick gate candle2/3,
    # bottom/top sejajar <= $0.30 + wick menyempit)
    sides = [0] * N
    for i in range(2, N):
        c1, c2, c3 = i - 2, i - 1, i
        col = lambda j: 1 if C[j] > O[j] else (-1 if C[j] < O[j] else 0)
        body = lambda j: abs(C[j] - O[j])
        if min(body(c1), body(c2), body(c3)) < 0.8:
            continue
        if any(H[j] - L[j] > 0 and body(j) <= 0.10 * (H[j] - L[j])
               for j in (c2, c3)):
            continue
        s = 0
        if col(c1) == -1 and col(c2) == -1 and col(c3) == 1:
            b2, b3 = min(O[c2], C[c2]), min(O[c3], C[c3])
            if abs(b2 - b3) <= 0.30 and (b2 - L[c2]) > (b3 - L[c3]):
                s = 1
        elif col(c1) == 1 and col(c2) == 1 and col(c3) == -1:
            t2, t3 = max(O[c2], C[c2]), max(O[c3], C[c3])
            if abs(t2 - t3) <= 0.30 and (H[c2] - t2) > (H[c3] - t3):
                s = -1
        if s:
            sides[i] = s
    sets["Alignment"] = [sides]

    # Fractal (17 config FRAC_CFGS mega_tournament; imp99 = impulse off)
    lst = []
    for length in (20, 30):
        for drift in (5, 20):
            for press in (3, 10):
                for imp in (1.25, 99):
                    lst.append(_fractal_sides(
                        H, L, C, atr, length, 5, drift, 0.5,
                        press, 0.4, 0.5, imp))
    lst.append(_fractal_sides(H, L, C, atr, 20, 5, 20, 0.5, 10, 0.6, 1.0, 99))
    sets["Fractal"] = lst

    return sets
