"""
style_features.py  -  Oyun stili profili (football-data mac istatistiklerinden, yalniz mac ONCESI veriyle)

Her takim icin son 20 lig macinin ortalamasi:
  sut (attigi / yedigi), isabet orani, faul (yaptigi / rakibin ona yaptigi), korner, "ustunluk" = sut payi.
Bir takimin bir mactaki beklentisini etkileyebilecek ESLESME ozellikleri (takim + rakip):
  ustunluk farki     : rakibe gore ne kadar baskin (baskilanan takim daha cok faul/kart yapar mi?)
  kendi sut hacmi    : hucum hacmi
  rakibin yedigi sut : rakip savunmasi ne kadar sut veriyor
  kendi faul egilimi : sert oynuyor mu
  rakibin faul cekmesi: rakip top surup faul mu kazaniyor
  kendi isabet orani : sut kalitesi
PRO'nun takim katsayilari bunlarin "ortalama" etkisini zaten tasir; burada olculen, ESLESMENIN ek etkisidir.
Kanitlanmadikca canli tahmine girmez (backtest.py olcer, pro_bridge.py uygular).
"""
from collections import defaultdict, deque

import numpy as np

WINDOW = 20
MIN_GAMES = 5
NAMES = ["üstünlük farkı", "kendi şut hacmi", "rakibin yediği şut", "kendi faul eğilimi",
         "rakibin faul çekmesi", "kendi isabet oranı"]


def _avg(q, k):
    v = [x[k] for x in q if x.get(k) is not None]
    return sum(v) / len(v) if v else None


def profile(q):
    if len(q) < MIN_GAMES:
        return None
    s, sa = _avg(q, "s"), _avg(q, "sa")
    st = _avg(q, "st")
    return {"s": s, "sa": sa, "f": _avg(q, "f"), "fd": _avg(q, "fd"), "c": _avg(q, "c"),
            "acc": (st / s) if (st is not None and s) else None,
            "dom": (s / (s + sa)) if (s and sa) else None, "n": len(q)}


def side_vec(own, opp):
    """Ham ozellik vektoru (olceklendirme egitim verisinden yapilir). Eksik deger -> None."""
    if not own or not opp:
        return None
    v = [(own["dom"] - opp["dom"]) if (own["dom"] is not None and opp["dom"] is not None) else None,
         own["s"], opp["sa"], own["f"], opp["fd"], own["acc"]]
    return v


def rolling_styles(df):
    """{(tarih, ev, dep): (ev_profili, dep_profili)} - her mac icin yalniz onceki maclardan."""
    df = df.sort_values("Date")
    hist = defaultdict(lambda: deque(maxlen=WINDOW))
    out = {}
    num = lambda v: None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)
    for d, day in df.groupby(df.Date.dt.normalize()):
        for r in day.itertuples():
            out[(d, r.HomeTeam, r.AwayTeam)] = (profile(hist[r.HomeTeam]), profile(hist[r.AwayTeam]))
        for r in day.itertuples():
            hs, as_, hst, ast = (num(getattr(r, k, None)) for k in ("HS", "AS", "HST", "AST"))
            hf, af, hc, ac = (num(getattr(r, k, None)) for k in ("HF", "AF", "HC", "AC"))
            hist[r.HomeTeam].append({"s": hs, "sa": as_, "st": hst, "f": hf, "fd": af, "c": hc})
            hist[r.AwayTeam].append({"s": as_, "sa": hs, "st": ast, "f": af, "fd": hf, "c": ac})
    return out


def current_profiles(df, home, away, when):
    import pandas as pd
    g = df[df.Date < pd.Timestamp(when).normalize()].sort_values("Date")
    ph, pa = deque(maxlen=WINDOW), deque(maxlen=WINDOW)
    num = lambda v: None if v is None or (isinstance(v, float) and np.isnan(v)) else float(v)
    for r in g.itertuples():
        for team, q in ((home, ph), (away, pa)):
            if r.HomeTeam == team:
                q.append({"s": num(r.HS), "sa": num(r.AS), "st": num(r.HST), "f": num(r.HF), "fd": num(r.AF), "c": num(r.HC)})
            elif r.AwayTeam == team:
                q.append({"s": num(r.AS), "sa": num(r.HS), "st": num(r.AST), "f": num(r.AF), "fd": num(r.HF), "c": num(r.AC)})
    return profile(ph), profile(pa)


def standardize_fit(rows):
    """rows: ham vektorler (None icerebilir) -> (ortalama, std)"""
    A = np.array([[np.nan if v is None else v for v in r] for r in rows], float)
    mu = np.nanmean(A, axis=0)
    sd = np.nanstd(A, axis=0)
    sd[~np.isfinite(sd) | (sd < 1e-9)] = 1.0
    mu[~np.isfinite(mu)] = 0.0
    return mu, sd


def standardize(v, mu, sd):
    return [0.0 if (x is None or not np.isfinite(x)) else float(np.clip((x - m) / s, -3, 3)) for x, m, s in zip(v, mu, sd)]


def describe(p):
    if not p:
        return None
    parts = []
    if p.get("dom") is not None:
        parts.append(f"şut payı %{p['dom'] * 100:.0f}")
    if p.get("s") is not None:
        parts.append(f"{p['s']:.1f} şut")
    if p.get("acc") is not None:
        parts.append(f"isabet %{p['acc'] * 100:.0f}")
    if p.get("f") is not None:
        parts.append(f"{p['f']:.1f} faul")
    if p.get("fd") is not None:
        parts.append(f"{p['fd']:.1f} faul çekiyor")
    if p.get("c") is not None:
        parts.append(f"{p['c']:.1f} korner")
    return " · ".join(parts) + f" (son {p['n']} maç)"
