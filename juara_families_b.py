"""Signal families port B untuk confluence3 bot juara.

Port persis `new_signal_sets` dari backtest/mega510_2026-12-22.py
(semua family di dalamnya), tanpa filter start/end dan tanpa potongan
indeks 260..N-2 dari base() backtest: tiap varian adalah list sides
(-1/0/+1) sepanjang N, sejajar indeks bar, sinyal di bar close i.

family_sides_b(O, H, L, C, V, times_wib)
    -> dict family -> list of sides lists (semua param variants,
       urutan sama dengan urutan param di backtest; nama paramnya
       ada di FAMILY_VARIANTS).
times_wib: sequence sejajar bar berisi datetime WIB (epoch detik UTC
    juga diterima, dikonversi ke WIB).
atr14 mereplikasi Data._atr(14) restart_grid, VSMA mereplikasi
Data._sma(V, 20), _rolling_extreme mereplikasi rolling_extreme
restart_grid (extreme nb bar SEBELUM i, None kalau i<nb).
Butuh numpy (belum ada di requirements.txt bot).
"""
import math
from collections import deque
from datetime import datetime, timedelta, timezone

import numpy as np

# Nama param tiap varian, urutan = urutan list di hasil family_sides_b.
FAMILY_VARIANTS = {
    "PinBar": ["wick0.55", "wick0.65"],
    "Engulfing": ["engulf"],
    "InsideBar": ["break", "fakey"],
    "OutsideBar": ["outside"],
    "SoldiersCrows": ["3soldiers/crows"],
    "ThreeBarRev": ["3bar"],
    "SwingBOS": ["swing3 HHHL", "swing5 HHHL"],
    "FalseBreakout": ["N20 sweep-rev", "N50 sweep-rev"],
    "Retest": ["N20 break-retest", "N50 break-retest"],
    "Compression": ["NR7 squeeze", "NR20 squeeze"],
    "ChannelBO": ["reg30", "reg60"],
    "SupplyDemand": ["base10", "base20"],
    "ORB": ["asian6-13 break15-22", "london15-16 break16-22"],
    "PO3Judas": ["asian sweep-rev15-20"],
    "PDHPDL": ["pdh/pdl break"],
    "SessionRev": ["london-extreme fade NY"],
    "FVG": ["fvg-entry", "ifvg"],
    "OrderBlock": ["swing3 ob-retest", "swing5 ob-retest"],
    "LiqSweepMSS": ["swing3", "swing5"],
    "EqualSweep": ["tol0.1ATR", "tol0.25ATR"],
    "OTEFib": ["ote0.618", "ote0.786"],
    "SilverBullet": ["fvg 22-23WIB"],
    "PremiumDiscount": ["range50", "range100"],
    "Supertrend": ["mult2.0", "mult3.0"],
    "PSAR": ["af0.02", "af0.03"],
    "Donchian": ["DC20 turtle", "DC55 turtle"],
    "KeltnerBO": ["KC20x1.5", "KC20x2.0"],
    "Ichimoku": ["TK cross"],
    "HeikinAshi": ["HA flip2"],
    "HullCross": ["HMA20 slope", "HMA50 slope"],
    "Alligator": ["alligator fan"],
    "Aroon": ["aroon14", "aroon25"],
    "CCIRev": ["CCI14", "CCI20"],
    "WilliamsR": ["WR14"],
    "ROCMom": ["ROC10 zero", "ROC20 zero"],
    "AwesomeOsc": ["AO zero"],
    "ElderRay": ["elder13"],
    "BBReversion": ["BB20,2.0 rev", "BB20,2.5 rev"],
    "ZScore": ["z20,2.0", "z50,2.0"],
    "LinReg": ["reg30 z2 rev", "reg60 z2 rev"],
    "Kalman": ["kalman q0.001", "kalman q0.01"],
    "VolClimaxRev": ["climax2x fade"],
    "VolumeBO": ["vol1.5x BO20"],
    "VPValueArea": ["POC100 cross", "POC200 cross"],
    "DoubleTopBottom": ["swing3", "swing5"],
    "DivergenceRSI": ["rsi div20"],
    "RegimeEMA": ["ema10/20 hivol"],
    "ATRBreakout": ["range1.5ATR", "range2.0ATR"],
}

_WIB = timezone(timedelta(hours=7))


def _as_wib(t):
    if hasattr(t, "hour") and hasattr(t, "date"):
        return t
    return datetime.fromtimestamp(float(t), timezone.utc).astimezone(_WIB)


def _atr14(H, L, C):
    """Replikasi restart_grid Data._atr(14): Wilder, seed SMA TR[1:15]
    di indeks 14, nol sebelumnya. N<=14 -> semua nol (backtest crash)."""
    p = 14; N = len(C)
    out = [0.0] * N; tr = [0.0] * N
    for i in range(1, N):
        tr[i] = max(H[i] - L[i], abs(H[i] - C[i-1]), abs(L[i] - C[i-1]))
    if N <= p:
        return out
    s = sum(tr[1:p+1]) / p; out[p] = s
    for i in range(p+1, N):
        s = (s * (p-1) + tr[i]) / p; out[i] = s
    return out


def _vsma(V):
    """Replikasi restart_grid Data._sma(V, 20) = d.VSMA."""
    p = 20; out = [0.0] * len(V); s = 0.0
    for i, v in enumerate(V):
        s += v
        if i >= p: s -= V[i-p]
        out[i] = s / min(i+1, p)
    return out


def _rolling_extreme(x, nb, want_max):
    """Replikasi restart_grid rolling_extreme:
    out[i] = extreme of x[i-nb:i] (prior nb bars, excl i); None if i<nb."""
    out = [None] * len(x); dq = deque()
    for i, v in enumerate(x):
        if i > 0:
            j = i - 1; w = x[j]
            while dq and ((x[dq[-1]] <= w) if want_max else (x[dq[-1]] >= w)):
                dq.pop()
            dq.append(j)
        while dq and dq[0] < i - nb:
            dq.popleft()
        if i >= nb and dq:
            out[i] = x[dq[0]]
    return out


def _ema(x, p):
    """Replikasi restart_grid ema: seed x[0], k=2/(p+1)."""
    k = 2 / (p + 1); out = [x[0]]
    for v in x[1:]:
        out.append(v * k + out[-1] * (1 - k))
    return out


# --- helpers persis mega510_2026-12-22.py ---
def sma(x, p):
    x = np.asarray(x, float); out = np.zeros(len(x)); cs = np.cumsum(np.insert(x, 0, 0))
    for i in range(len(x)):
        a = max(0, i - p + 1); out[i] = (cs[i+1] - cs[a]) / (i + 1 - a)
    return out

def rstd(x, p):
    x = np.asarray(x, float); m = sma(x, p); m2 = sma(x*x, p)
    return np.sqrt(np.maximum(m2 - m*m, 0))

def ema_np(x, p):
    return np.array(_ema(list(x), p))

def rsi_series(C, p):
    N = len(C); out = np.full(N, 50.0); gain = loss = 0.0
    for i in range(1, N):
        ch = C[i] - C[i-1]; g = max(ch, 0.0); l = max(-ch, 0.0)
        if i <= p:
            gain += g/p; loss += l/p
            if i < p: continue
        else:
            gain = (gain*(p-1)+g)/p; loss = (loss*(p-1)+l)/p
        out[i] = 100.0 if loss == 0 else 100 - 100/(1+gain/loss)
    return out

def cross_sides(fast, slow):
    N = len(fast); s = [0]*N
    for i in range(1, N):
        if fast[i] > slow[i] and fast[i-1] <= slow[i-1]: s[i] = 1
        elif fast[i] < slow[i] and fast[i-1] >= slow[i-1]: s[i] = -1
    return s


def family_sides_b(O, H, L, C, V, times_wib):
    O = [float(x) for x in O]; H = [float(x) for x in H]
    L = [float(x) for x in L]; C = [float(x) for x in C]
    V = [float(x) for x in V]; N = len(C)
    if N == 0:
        return {fam: [[] for _ in names] for fam, names in FAMILY_VARIANTS.items()}
    times = [_as_wib(t) for t in times_wib]
    On,Hn,Ln,Cn,Vn = map(lambda x: np.array(x,float), (O,H,L,C,V))
    atr = np.array(_atr14(H, L, C))
    def base(sides):
        return list(sides)
    sets = {}
    body = np.abs(Cn-On); rng = Hn-Ln
    # --- candlestick / price action ---
    for wick in (0.55, 0.65):
        s=[0]*N
        for i in range(N):
            if rng[i]<=0: continue
            lw = min(O[i],C[i])-L[i]; uw = H[i]-max(O[i],C[i])
            if lw >= wick*rng[i] and C[i]>O[i]: s[i]=1
            elif uw >= wick*rng[i] and C[i]<O[i]: s[i]=-1
        sets.setdefault("PinBar",{})[f"wick{wick}"]=base(s)
    s=[0]*N
    for i in range(1,N):
        if C[i-1]<O[i-1] and C[i]>O[i] and C[i]>=O[i-1] and O[i]<=C[i-1]: s[i]=1
        elif C[i-1]>O[i-1] and C[i]<O[i] and C[i]<=O[i-1] and O[i]>=C[i-1]: s[i]=-1
    sets["Engulfing"]={"engulf":base(s)}
    for mode in ("break","fakey"):
        s=[0]*N
        for i in range(2,N):
            if H[i-1]<=H[i-2] and L[i-1]>=L[i-2]:  # inside bar at i-1
                if mode=="break":
                    if C[i]>H[i-2]: s[i]=1
                    elif C[i]<L[i-2]: s[i]=-1
                else:
                    if H[i]>H[i-2] and C[i]<H[i-1]: s[i]=-1
                    elif L[i]<L[i-2] and C[i]>L[i-1]: s[i]=1
        sets.setdefault("InsideBar",{})[mode]=base(s)
    s=[0]*N
    for i in range(1,N):
        if H[i]>H[i-1] and L[i]<L[i-1]:
            if C[i]>O[i] and C[i]>H[i-1]: s[i]=1
            elif C[i]<O[i] and C[i]<L[i-1]: s[i]=-1
    sets["OutsideBar"]={"outside":base(s)}
    s=[0]*N
    for i in range(2,N):
        if all(C[j]>O[j] for j in (i-2,i-1,i)) and C[i]>C[i-1]>C[i-2]: s[i]=1
        elif all(C[j]<O[j] for j in (i-2,i-1,i)) and C[i]<C[i-1]<C[i-2]: s[i]=-1
    sets["SoldiersCrows"]={"3soldiers/crows":base(s)}
    s=[0]*N
    for i in range(2,N):
        if C[i-2]<O[i-2] and min(O[i-1],C[i-1])<C[i-2] and C[i]>O[i] and C[i]>max(O[i-2],C[i-2]): s[i]=1
        elif C[i-2]>O[i-2] and max(O[i-1],C[i-1])>C[i-2] and C[i]<O[i] and C[i]<min(O[i-2],C[i-2]): s[i]=-1
    sets["ThreeBarRev"]={"3bar":base(s)}
    # --- structure ---
    for k in (3,5):
        s=[0]*N; ph=[]; pl=[]; last_ph=last_pl=None
        for i in range(N):
            j=i-k
            if j>=k:
                if H[j]==max(H[j-k:j+k+1]): ph.append(H[j]); last_ph=H[j]
                if L[j]==min(L[j-k:j+k+1]): pl.append(L[j]); last_pl=L[j]
            if last_ph is not None and len(ph)>=2 and len(pl)>=2 and i>0:
                if ph[-1]>ph[-2] and pl[-1]>pl[-2] and C[i]>last_ph and C[i-1]<=last_ph: s[i]=1
                elif ph[-1]<ph[-2] and pl[-1]<pl[-2] and C[i]<last_pl and C[i-1]>=last_pl: s[i]=-1
        sets.setdefault("SwingBOS",{})[f"swing{k} HHHL"]=base(s)
    for nb in (20,50):
        hi=_rolling_extreme(H,nb,True); lo=_rolling_extreme(L,nb,False); s=[0]*N
        for i in range(nb+1,N):
            if hi[i] is None: continue
            if H[i]>hi[i] and C[i]<hi[i] and C[i]<O[i]: s[i]=-1
            elif L[i]<lo[i] and C[i]>lo[i] and C[i]>O[i]: s[i]=1
        sets.setdefault("FalseBreakout",{})[f"N{nb} sweep-rev"]=base(s)
    for nb in (20,50):
        hi=_rolling_extreme(H,nb,True); lo=_rolling_extreme(L,nb,False); s=[0]*N
        broke=None  # (level, side, expiry)
        for i in range(nb+1,N):
            if hi[i] is None: continue
            if broke and i>broke[2]: broke=None
            if C[i]>hi[i] and C[i-1]<=hi[i]: broke=(hi[i],1,i+24)
            elif C[i]<lo[i] and C[i-1]>=lo[i]: broke=(lo[i],-1,i+24)
            elif broke:
                lvl,side,_=broke
                if side==1 and L[i]<=lvl+0.2*atr[i] and C[i]>lvl and C[i]>O[i]: s[i]=1; broke=None
                elif side==-1 and H[i]>=lvl-0.2*atr[i] and C[i]<lvl and C[i]<O[i]: s[i]=-1; broke=None
        sets.setdefault("Retest",{})[f"N{nb} break-retest"]=base(s)
    for nb in (7,20):
        # compression: range of last nb smallest vs prior; breakout of nb range
        hi=_rolling_extreme(H,nb,True); lo=_rolling_extreme(L,nb,False); s=[0]*N
        width=np.zeros(N)
        for i in range(nb,N): width[i]=hi[i]-lo[i]
        wma=sma(width,50)
        for i in range(nb+1,N):
            if hi[i] is None or wma[i]==0: continue
            if width[i] < 0.7*wma[i]:
                if C[i]>hi[i] and C[i-1]<=hi[i]: s[i]=1
                elif C[i]<lo[i] and C[i-1]>=lo[i]: s[i]=-1
        sets.setdefault("Compression",{})[f"NR{nb} squeeze"]=base(s)
    for nb in (30,60):
        # channel: linreg slope + band breakout (trendline/channel proxy)
        s=[0]*N; x=np.arange(nb); xm=x.mean(); den=((x-xm)**2).sum()
        for i in range(nb,N):
            y=Cn[i-nb+1:i+1]; slope=((x-xm)*(y-y.mean())).sum()/den
            resid=y-(y.mean()+slope*(x-xm)); sd=resid.std()
            if sd==0: continue
            z=resid[-1]/sd
            if slope>0 and z>1.0 and C[i]>C[i-1]: s[i]=1
            elif slope<0 and z<-1.0 and C[i]<C[i-1]: s[i]=-1
        sets.setdefault("ChannelBO",{})[f"reg{nb}"]=base(s)
    for nb in (10,20):
        # supply/demand: tight base then impulsive departure, entry on departure close
        s=[0]*N
        for i in range(nb,N):
            base_rng=max(H[i-nb:i])-min(L[i-nb:i])
            if base_rng < 1.5*atr[i] and atr[i]>0:
                if C[i]>max(H[i-nb:i]) and body[i]>0.8*atr[i]: s[i]=1
                elif C[i]<min(L[i-nb:i]) and body[i]>0.8*atr[i]: s[i]=-1
        sets.setdefault("SupplyDemand",{})[f"base{nb}"]=base(s)
    # --- session / intraday ---
    def session_range_sides(h0,h1,trade_h0,trade_h1,mode):
        s=[0]*N; cur=None; hi=lo=None; fired=set()
        for i in range(N):
            w=times[i]; day=w.date()
            if day!=cur: cur=day; hi=lo=None
            if h0<=w.hour<h1:
                hi=H[i] if hi is None else max(hi,H[i]); lo=L[i] if lo is None else min(lo,L[i])
            if hi is not None and trade_h0<=w.hour<trade_h1 and day not in fired:
                if mode=="break":
                    if C[i]>hi and C[i-1]<=hi: s[i]=1; fired.add(day)
                    elif C[i]<lo and C[i-1]>=lo: s[i]=-1; fired.add(day)
                else:  # sweep reversal (Judas/PO3)
                    if H[i]>hi and C[i]<hi: s[i]=-1; fired.add(day)
                    elif L[i]<lo and C[i]>lo: s[i]=1; fired.add(day)
        return s
    sets["ORB"]={"asian6-13 break15-22":base(session_range_sides(6,13,15,22,"break")),
                 "london15-16 break16-22":base(session_range_sides(15,16,16,22,"break"))}
    sets["PO3Judas"]={"asian sweep-rev15-20":base(session_range_sides(6,13,15,20,"rev"))}
    # PDH/PDL
    s=[0]*N; days={}
    for i in range(N):
        day=times[i].date(); days.setdefault(day,[]).append(i)
    dl=sorted(days)
    for di in range(1,len(dl)):
        prev=days[dl[di-1]]; pdh=max(H[j] for j in prev); pdl=min(L[j] for j in prev)
        for i in days[dl[di]]:
            if i>0 and C[i]>pdh and C[i-1]<=pdh: s[i]=1
            elif i>0 and C[i]<pdl and C[i-1]>=pdl: s[i]=-1
    sets["PDHPDL"]={"pdh/pdl break":base(s)}
    # session reversal: extreme of London move faded at NY
    s=[0]*N
    for day,idxs in days.items():
        lon=[i for i in idxs if 15<=times[i].hour<20]
        ny=[i for i in idxs if 20<=times[i].hour<23]
        if len(lon)<10 or not ny: continue
        move=C[lon[-1]]-O[lon[0]]
        if abs(move)>2.5*atr[lon[-1]]:
            i=ny[0]; s[i]=-1 if move>0 else 1
    sets["SessionRev"]={"london-extreme fade NY":base(s)}
    # --- SMC/ICT mechanical ---
    for mode in ("fvg-entry","ifvg"):
        s=[0]*N; gaps=[]  # (lo,hi,side,expiry)
        for i in range(2,N):
            if L[i]>H[i-2]: gaps.append((H[i-2],L[i],1,i+48))
            if H[i]<L[i-2]: gaps.append((H[i],L[i-2],-1,i+48))
            gaps=[g for g in gaps if i<=g[3]]
            for glo,ghi,side,_ in gaps:
                if mode=="fvg-entry":
                    if side==1 and L[i]<=ghi and C[i]>glo and C[i]>O[i]: s[i]=1
                    elif side==-1 and H[i]>=glo and C[i]<ghi and C[i]<O[i]: s[i]=-1
                else:
                    if side==1 and C[i]<glo and C[i-1]>=glo: s[i]=-1
                    elif side==-1 and C[i]>ghi and C[i-1]<=ghi: s[i]=1
        sets.setdefault("FVG",{})[mode]=base(s)
    for k in (3,5):
        # order block: last opposite candle before BOS, entry on retest
        s=[0]*N; last_ph=last_pl=None; obs=[]
        for i in range(N):
            j=i-k
            if j>=k:
                if H[j]==max(H[j-k:j+k+1]): last_ph=H[j]
                if L[j]==min(L[j-k:j+k+1]): last_pl=L[j]
            if i>0 and last_ph is not None and C[i]>last_ph and C[i-1]<=last_ph:
                for m in range(i-1,max(i-10,0),-1):
                    if C[m]<O[m]: obs.append((L[m],H[m],1,i+96)); break
            if i>0 and last_pl is not None and C[i]<last_pl and C[i-1]>=last_pl:
                for m in range(i-1,max(i-10,0),-1):
                    if C[m]>O[m]: obs.append((L[m],H[m],-1,i+96)); break
            obs=[o for o in obs if i<=o[3]]
            for olo,ohi,side,_ in obs:
                if side==1 and L[i]<=ohi and C[i]>olo and C[i]>O[i]: s[i]=1
                elif side==-1 and H[i]>=olo and C[i]<ohi and C[i]<O[i]: s[i]=-1
        sets.setdefault("OrderBlock",{})[f"swing{k} ob-retest"]=base(s)
    for k in (3,5):
        # liquidity sweep + MSS: sweep swing, then close through opposite minor swing
        s=[0]*N; last_ph=last_pl=None; swept=None
        for i in range(N):
            j=i-k
            if j>=k:
                if H[j]==max(H[j-k:j+k+1]): last_ph=H[j]
                if L[j]==min(L[j-k:j+k+1]): last_pl=L[j]
            if last_ph is not None and H[i]>last_ph and C[i]<last_ph: swept=(-1,i+12,last_pl)
            elif last_pl is not None and L[i]<last_pl and C[i]>last_pl: swept=(1,i+12,last_ph)
            elif swept and i<=swept[1]:
                side,_,lvl=swept
                if lvl is not None:
                    if side==-1 and C[i]<lvl: s[i]=-1; swept=None
                    elif side==1 and C[i]>lvl: s[i]=1; swept=None
            if swept and i>swept[1]: swept=None
        sets.setdefault("LiqSweepMSS",{})[f"swing{k}"]=base(s)
    for tol in (0.1,0.25):
        # equal highs/lows sweep reversal
        s=[0]*N; ph=[]; pl=[]
        for i in range(N):
            j=i-3
            if j>=3:
                if H[j]==max(H[j-3:j+4]): ph.append(H[j])
                if L[j]==min(L[j-3:j+4]): pl.append(L[j])
            if len(ph)>=2 and abs(ph[-1]-ph[-2])<tol*atr[i] and H[i]>max(ph[-2:]) and C[i]<max(ph[-2:]): s[i]=-1
            elif len(pl)>=2 and abs(pl[-1]-pl[-2])<tol*atr[i] and L[i]<min(pl[-2:]) and C[i]>min(pl[-2:]): s[i]=1
        sets.setdefault("EqualSweep",{})[f"tol{tol}ATR"]=base(s)
    for lvl in (0.618,0.786):
        # OTE: impulse leg (20-bar range break) pullback to fib level, reversal candle
        s=[0]*N; leg=None
        hi=_rolling_extreme(H,20,True); lo=_rolling_extreme(L,20,False)
        for i in range(21,N):
            if hi[i] is None: continue
            if C[i]>hi[i] and C[i-1]<=hi[i]: leg=(lo[i],C[i],1,i+48)
            elif C[i]<lo[i] and C[i-1]>=lo[i]: leg=(hi[i],C[i],-1,i+48)
            elif leg and i<=leg[3]:
                a,b,side,_=leg; ote=b-(b-a)*lvl if side==1 else b+(a-b)*lvl
                if side==1 and L[i]<=ote and C[i]>ote and C[i]>O[i]: s[i]=1; leg=None
                elif side==-1 and H[i]>=ote and C[i]<ote and C[i]<O[i]: s[i]=-1; leg=None
            if leg and i>leg[3]: leg=None
        sets.setdefault("OTEFib",{})[f"ote{lvl}"]=base(s)
    # silver bullet: FVG entry only 22:00-23:00 WIB (10-11 NY approx)
    fvg=sets["FVG"]["fvg-entry"]
    sets["SilverBullet"]={"fvg 22-23WIB":[sd if times[i].hour==22 else 0
                                           for i,sd in enumerate(fvg)]}
    for nb in (50,100):
        hi=_rolling_extreme(H,nb,True); lo=_rolling_extreme(L,nb,False); s=[0]*N
        for i in range(nb,N):
            if hi[i] is None or hi[i]==lo[i]: continue
            pos=(C[i]-lo[i])/(hi[i]-lo[i])
            if pos<0.25 and C[i]>O[i] and C[i-1]<=O[i-1]: s[i]=1
            elif pos>0.75 and C[i]<O[i] and C[i-1]>=O[i-1]: s[i]=-1
        sets.setdefault("PremiumDiscount",{})[f"range{nb}"]=base(s)
    # --- indicators ---
    for mult in (2.0,3.0):
        # supertrend
        s=[0]*N; trend=1; fu=fl=None
        hl2=(Hn+Ln)/2
        for i in range(1,N):
            bu=hl2[i]+mult*atr[i]; bl=hl2[i]-mult*atr[i]
            if fu is None: fu,fl=bu,bl
            fu=bu if (bu<fu or C[i-1]>fu) else fu
            fl=bl if (bl>fl or C[i-1]<fl) else fl
            nt=trend
            if trend==1 and C[i]<fl: nt=-1
            elif trend==-1 and C[i]>fu: nt=1
            if nt!=trend: s[i]=nt; trend=nt
        sets.setdefault("Supertrend",{})[f"mult{mult}"]=base(s)
    for af in (0.02,0.03):
        s=[0]*N; trend=1; ep=H[0]; sar=L[0]; a=af
        for i in range(1,N):
            sar=sar+a*(ep-sar)
            if trend==1:
                sar=min(sar,L[i-1],L[i-2] if i>=2 else L[i-1])
                if H[i]>ep: ep=H[i]; a=min(a+af,0.2)
                if C[i]<sar: trend=-1; s[i]=-1; ep=L[i]; a=af; sar=max(H[i-1],H[i])
            else:
                sar=max(sar,H[i-1],H[i-2] if i>=2 else H[i-1])
                if L[i]<ep: ep=L[i]; a=min(a+af,0.2)
                if C[i]>sar: trend=1; s[i]=1; ep=H[i]; a=af; sar=min(L[i-1],L[i])
        sets.setdefault("PSAR",{})[f"af{af}"]=base(s)
    for nb in (20,55):
        hi=_rolling_extreme(H,nb,True); lo=_rolling_extreme(L,nb,False); s=[0]*N
        for i in range(nb,N):
            if hi[i] is None: continue
            if C[i]>hi[i]: s[i]=1
            elif C[i]<lo[i]: s[i]=-1
        sets.setdefault("Donchian",{})[f"DC{nb} turtle"]=base(s)
    for mult in (1.5,2.0):
        mid=ema_np(Cn,20); band=mult*atr; s=[0]*N
        for i in range(1,N):
            if C[i]>mid[i]+band[i] and C[i-1]<=mid[i-1]+band[i-1]: s[i]=1
            elif C[i]<mid[i]-band[i] and C[i-1]>=mid[i-1]-band[i-1]: s[i]=-1
        sets.setdefault("KeltnerBO",{})[f"KC20x{mult}"]=base(s)
    # ichimoku TK cross + cloud side
    def midline(nb):
        out=np.zeros(N)
        for i in range(nb,N): out[i]=(max(H[i-nb+1:i+1])+min(L[i-nb+1:i+1]))/2
        return out
    ten, kij = midline(9), midline(26); s=cross_sides(ten,kij)
    sets["Ichimoku"]={"TK cross":base(s)}
    # heikin ashi trend flip
    ha_c=(On+Hn+Ln+Cn)/4; ha_o=np.zeros(N); ha_o[0]=O[0]
    for i in range(1,N): ha_o[i]=(ha_o[i-1]+ha_c[i-1])/2
    s=[0]*N
    for i in range(2,N):
        if ha_c[i]>ha_o[i] and ha_c[i-1]>ha_o[i-1] and ha_c[i-2]<=ha_o[i-2]: s[i]=1
        elif ha_c[i]<ha_o[i] and ha_c[i-1]<ha_o[i-1] and ha_c[i-2]>=ha_o[i-2]: s[i]=-1
    sets["HeikinAshi"]={"HA flip2":base(s)}
    def wma(x,p):
        w=np.arange(1,p+1); out=np.zeros(len(x))
        for i in range(p-1,len(x)): out[i]=(x[i-p+1:i+1]*w).sum()/w.sum()
        return out
    for p in (20,50):
        h=wma(2*wma(Cn,p//2)-wma(Cn,p),int(math.sqrt(p)))
        sets.setdefault("HullCross",{})[f"HMA{p} slope"]=base(cross_sides(h,np.roll(h,1)))
    jaw=np.roll(sma((Hn+Ln)/2,13),8); teeth=np.roll(sma((Hn+Ln)/2,8),5); lips=np.roll(sma((Hn+Ln)/2,5),3)
    s=[0]*N
    for i in range(20,N):
        if lips[i]>teeth[i]>jaw[i] and not (lips[i-1]>teeth[i-1]>jaw[i-1]): s[i]=1
        elif lips[i]<teeth[i]<jaw[i] and not (lips[i-1]<teeth[i-1]<jaw[i-1]): s[i]=-1
    sets["Alligator"]={"alligator fan":base(s)}
    for p in (14,25):
        up=np.zeros(N); dn=np.zeros(N)
        for i in range(p,N):
            up[i]=100*(p-(i-(i-p+np.argmax(H[i-p+1:i+1]))))/p
            dn[i]=100*(p-(i-(i-p+np.argmin(L[i-p+1:i+1]))))/p
        sets.setdefault("Aroon",{})[f"aroon{p}"]=base(cross_sides(up,dn))
    for p in (14,20):
        tp=(Hn+Ln+Cn)/3; m=sma(tp,p); md=np.zeros(N)
        for i in range(p,N): md[i]=np.abs(tp[i-p+1:i+1]-m[i]).mean()
        cci=np.where(md>0,(tp-m)/(0.015*np.maximum(md,1e-9)),0)
        s=[0]*N
        for i in range(1,N):
            if cci[i]>-100 and cci[i-1]<=-100: s[i]=1
            elif cci[i]<100 and cci[i-1]>=100: s[i]=-1
        sets.setdefault("CCIRev",{})[f"CCI{p}"]=base(s)
    for p in (14,):
        wr=np.full(N,-50.0)
        for i in range(p,N):
            hh,ll=max(H[i-p+1:i+1]),min(L[i-p+1:i+1])
            wr[i]=-100*(hh-C[i])/(hh-ll) if hh>ll else -50
        s=[0]*N
        for i in range(1,N):
            if wr[i]>-80 and wr[i-1]<=-80: s[i]=1
            elif wr[i]<-20 and wr[i-1]>=-20: s[i]=-1
        sets["WilliamsR"]={f"WR{p}":base(s)}
    for p in (10,20):
        roc=np.zeros(N); roc[p:]=(Cn[p:]/Cn[:-p]-1)*100
        sets.setdefault("ROCMom",{})[f"ROC{p} zero"]=base(cross_sides(roc,np.zeros(N)))
    ao=sma((Hn+Ln)/2,5)-sma((Hn+Ln)/2,34)
    sets["AwesomeOsc"]={"AO zero":base(cross_sides(ao,np.zeros(N)))}
    e13=ema_np(Cn,13); bull=Hn-e13; bear=Ln-e13; s=[0]*N
    for i in range(1,N):
        if bull[i]>0 and bear[i]>bear[i-1] and C[i]>e13[i] and C[i-1]<=e13[i-1]: s[i]=1
        elif bear[i]<0 and bull[i]<bull[i-1] and C[i]<e13[i] and C[i-1]>=e13[i-1]: s[i]=-1
    sets["ElderRay"]={"elder13":base(s)}
    for p,mult in ((20,2.0),(20,2.5)):
        m=sma(Cn,p); sd=rstd(Cn,p); s=[0]*N
        for i in range(1,N):
            if C[i]>m[i]-mult*sd[i] and C[i-1]<=m[i-1]-mult*sd[i-1]: s[i]=1
            elif C[i]<m[i]+mult*sd[i] and C[i-1]>=m[i-1]+mult*sd[i-1]: s[i]=-1
        sets.setdefault("BBReversion",{})[f"BB{p},{mult} rev"]=base(s)
    for p,z in ((20,2.0),(50,2.0)):
        m=sma(Cn,p); sd=rstd(Cn,p); zz=np.where(sd>0,(Cn-m)/np.maximum(sd,1e-9),0); s=[0]*N
        for i in range(1,N):
            if zz[i]>-z and zz[i-1]<=-z: s[i]=1
            elif zz[i]<z and zz[i-1]>=z: s[i]=-1
        sets.setdefault("ZScore",{})[f"z{p},{z}"]=base(s)
    for nb in (30,60):
        s=[0]*N; x=np.arange(nb); xm=x.mean(); den=((x-xm)**2).sum()
        for i in range(nb,N):
            y=Cn[i-nb+1:i+1]; slope=((x-xm)*(y-y.mean())).sum()/den
            resid=y-(y.mean()+slope*(x-xm)); sd=resid.std()
            if sd==0: continue
            z=resid[-1]/sd
            if z<-2 and C[i]>O[i]: s[i]=1
            elif z>2 and C[i]<O[i]: s[i]=-1
        sets.setdefault("LinReg",{})[f"reg{nb} z2 rev"]=base(s)
    for q in (0.001,0.01):
        # kalman local-level trend
        xest=C[0]; pest=1.0; r=1.0; trend=np.zeros(N)
        for i in range(N):
            pest=pest+q; k=pest/(pest+r); xest=xest+k*(C[i]-xest); pest=(1-k)*pest
            trend[i]=xest
        sets.setdefault("Kalman",{})[f"kalman q{q}"]=base(cross_sides(Cn,trend))
    # volume proxy (tick volume)
    vsma=np.array(_vsma(V)); s=[0]*N
    for i in range(1,N):
        if V[i]>2.0*vsma[i] and rng[i]>1.5*atr[i]:
            if C[i]<O[i]: s[i]=1   # climax down -> fade
            elif C[i]>O[i]: s[i]=-1
    sets["VolClimaxRev"]={"climax2x fade":base(s)}
    hi=_rolling_extreme(H,20,True); lo=_rolling_extreme(L,20,False); s=[0]*N
    for i in range(21,N):
        if hi[i] is None: continue
        if V[i]>1.5*vsma[i]:
            if C[i]>hi[i]: s[i]=1
            elif C[i]<lo[i]: s[i]=-1
    sets["VolumeBO"]={"vol1.5x BO20":base(s)}
    for nb in (100,200):
        # rolling volume profile proxy: POC = typical price of max-vol bin (20 bins)
        s=[0]*N; tp=(Hn+Ln+Cn)/3
        for i in range(nb,N,1):
            seg=slice(i-nb,i); lo_,hi_=L[i-nb:i].min() if False else min(L[i-nb:i]),max(H[i-nb:i])
            if hi_<=lo_: continue
            bins=np.linspace(lo_,hi_,21); idx=np.clip(np.digitize(tp[seg],bins)-1,0,19)
            vol=np.bincount(idx,weights=Vn[seg],minlength=20)
            poc=(bins[np.argmax(vol)]+bins[np.argmax(vol)+1])/2
            if C[i-1]<poc and C[i]>poc: s[i]=1
            elif C[i-1]>poc and C[i]<poc: s[i]=-1
        sets.setdefault("VPValueArea",{})[f"POC{nb} cross"]=base(s)
    # double top/bottom
    for k in (3,5):
        s=[0]*N; ph=[]; pl=[]
        for i in range(N):
            j=i-k
            if j>=k:
                if H[j]==max(H[j-k:j+k+1]): ph.append((j,H[j]))
                if L[j]==min(L[j-k:j+k+1]): pl.append((j,L[j]))
            if len(ph)>=2 and abs(ph[-1][1]-ph[-2][1])<0.3*atr[i]:
                neck=min(L[ph[-2][0]:ph[-1][0]+1])
                if C[i]<neck and C[i-1]>=neck: s[i]=-1
            if len(pl)>=2 and abs(pl[-1][1]-pl[-2][1])<0.3*atr[i]:
                neck=max(H[pl[-2][0]:pl[-1][0]+1])
                if C[i]>neck and C[i-1]<=neck: s[i]=1
        sets.setdefault("DoubleTopBottom",{})[f"swing{k}"]=base(s)
    # RSI divergence proxy
    rsi=rsi_series(Cn,14); s=[0]*N
    for i in range(30,N):
        if L[i]==min(L[i-20:i+1]) and rsi[i]>min(rsi[i-20:i]) and rsi[i]<40 and C[i]>O[i]: s[i]=1
        elif H[i]==max(H[i-20:i+1]) and rsi[i]<max(rsi[i-20:i]) and rsi[i]>60 and C[i]<O[i]: s[i]=-1
    sets["DivergenceRSI"]={"rsi div20":base(s)}
    # regime-switch proxy: EMA cross only in high-vol regime / meanrev in low
    e10,e20=ema_np(Cn,10),ema_np(Cn,20); volr=np.divide(atr,sma(atr,100),out=np.zeros(N),where=sma(atr,100)>0); s=[0]*N
    cs=cross_sides(e10,e20)
    for i in range(N):
        if volr[i]>1.0: s[i]=cs[i]
    sets["RegimeEMA"]={"ema10/20 hivol":base(s)}
    for mult in (1.5,2.0):
        s=[0]*N
        for i in range(1,N):
            if rng[i]>mult*atr[i] and body[i]>0.7*rng[i]:
                s[i]=1 if C[i]>O[i] else -1
        sets.setdefault("ATRBreakout",{})[f"range{mult}ATR"]=base(s)
    return {fam: list(variants.values()) for fam, variants in sets.items()}
