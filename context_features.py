"""
context_features.py  -  Puan durumu ve motivasyon ozellikleri (her mac tarihi icin, o gune kadarki sonuclardan)

Her takim icin mac ONCESI puan tablosu hesaplanir ve sezon sonuna yakin (son 10 hafta) su durumlar isaretlenir:
  dead        : hicbir hedefe (sampiyonluk, ilk 4) yetisemez ve dusme tehlikesi de yok -> "oynayacak bir seyi kalmadi"
  race_top    : sampiyonluk / ilk 4 yarisinda (hedefe <= 6 puan ya da hedefi <= 3 puanla koruyor)
  race_bottom : dusme hattinin 6 puan yakininda
Bu ozelliklerin gol ve kart beklentisini GERCEKTEN degistirip degistirmedigini backtest.py olcer; kanitlanmadikca
canli tahmine girmez (yalniz panelde bilgi notu olarak gorunur).
"""
import math
from collections import defaultdict

import numpy as np

LATE_LEFT = 10          # sezonun son kac haftasinda ozellikler acilir
RACE_GAP = 6
RELEGATED = 3           # dusen takim sayisi (yaklasik; ligden lige 2-4)
FEATS = ("dead", "race_top", "race_bottom")


def _season_key(d):
    y = d.year if d.month >= 7 else d.year - 1
    return y


def table_features(pts, gp, team, n_teams):
    """pts/gp: o ana kadarki puan ve mac sayisi sozlukleri."""
    total = 2 * (n_teams - 1)
    left = total - gp.get(team, 0)
    out = {f: 0 for f in FEATS}
    order = sorted(pts, key=lambda t: -pts[t])
    if team not in pts or left > LATE_LEFT or left <= 0 or len(order) < n_teams - 2:
        out.update(left=left, pos=(order.index(team) + 1) if team in order else None)
        return out
    pos = order.index(team) + 1
    p = pts[team]
    maxgain = 3 * left
    at = lambda rank: pts[order[min(rank, len(order)) - 1]]
    safe_rank = n_teams - RELEGATED                                  # son guvenli sira
    top_targets = [1, 4]
    race_top = False
    for b in top_targets:
        if pos > b and at(b) - p <= min(RACE_GAP, maxgain):
            race_top = True
        if pos <= b and len(order) > b and p - at(b + 1) <= 3:
            race_top = True
    race_bottom = abs(p - at(safe_rank + 1 if pos <= safe_rank else safe_rank)) <= RACE_GAP and pos > n_teams // 2
    can_reach_top = pos <= 4 or any(pos > t and at(t) - p <= maxgain for t in top_targets)
    if pos > safe_rank:                                               # dusme bolgesinde
        relegated = at(safe_rank) - p > maxgain                       # matematiksel olarak dustu
        dead = relegated
    else:
        can_fall = p - at(safe_rank + 1) <= maxgain
        dead = (not can_reach_top) and (not can_fall)
    dead = dead and not race_top and not race_bottom
    out.update(dead=int(dead), race_top=int(race_top), race_bottom=int(race_bottom), left=left, pos=pos,
               pts=p, gap_top=at(1) - p, gap_safe=p - at(safe_rank + 1) if pos <= safe_rank else p - at(safe_rank))
    return out


def league_context(df):
    """df (Date, HomeTeam, AwayTeam, FTHG, FTAG) -> {(tarih, ev, dep): (ev_ozellik, dep_ozellik)} mac ONCESI tabloyla."""
    df = df.sort_values("Date")
    res = {}
    for sy, g in df.groupby(df.Date.apply(_season_key)):
        n_teams = len(set(g.HomeTeam) | set(g.AwayTeam))
        if n_teams < 10:
            continue
        pts, gp = defaultdict(int), defaultdict(int)
        for d, day in g.groupby(g.Date.dt.normalize()):
            for r in day.itertuples():                                 # ayni gunun maclari birbirini etkilemez
                for t in (r.HomeTeam, r.AwayTeam):
                    pts.setdefault(t, 0)
                res[(d, r.HomeTeam, r.AwayTeam)] = (table_features(pts, gp, r.HomeTeam, n_teams),
                                                     table_features(pts, gp, r.AwayTeam, n_teams))
            for r in day.itertuples():
                if np.isnan(r.FTHG) or np.isnan(r.FTAG):
                    continue
                gp[r.HomeTeam] += 1
                gp[r.AwayTeam] += 1
                if r.FTHG > r.FTAG:
                    pts[r.HomeTeam] += 3
                elif r.FTHG < r.FTAG:
                    pts[r.AwayTeam] += 3
                else:
                    pts[r.HomeTeam] += 1
                    pts[r.AwayTeam] += 1
    return res


def side_x(own, opp):
    """Bir takim icin ozellik vektoru: kendi durumu + rakibin 'oynayacak seyi yok' durumu."""
    late = int(0 < (own.get("left") or 99) <= LATE_LEFT)
    return [late, own.get("dead", 0), own.get("race_top", 0), own.get("race_bottom", 0), opp.get("dead", 0)]


X_NAMES = ["sezonun son 10 haftası (genel)", "kendisi: oynayacak şeyi yok", "kendisi: üst sıra yarışında",
           "kendisi: düşme hattında", "rakibi: oynayacak şeyi yok"]


def fit_offset_poisson(X, y, off, ridge=2.0, iters=30):
    """log E[y] = off + X b  (Newton, hafif ridge). Donus: b, se."""
    X, y, off = np.asarray(X, float), np.asarray(y, float), np.asarray(off, float)
    b = np.zeros(X.shape[1])
    for _ in range(iters):
        mu = np.exp(off + X @ b)
        g = X.T @ (y - mu) - ridge * b
        H = X.T @ (X * mu[:, None]) + ridge * np.eye(X.shape[1])
        step = np.linalg.solve(H, g)
        b += step
        if np.abs(step).max() < 1e-8:
            break
    mu = np.exp(off + X @ b)
    H = X.T @ (X * mu[:, None]) + ridge * np.eye(X.shape[1])
    se = np.sqrt(np.diag(np.linalg.inv(H)))
    return b, se


def describe(f):
    """Panel icin kisa Turkce aciklama."""
    if f.get("pos") is None or f.get("left") is None:
        return None
    s = f"{f['pos']}. sıra"
    if f.get("left", 99) <= LATE_LEFT:
        s += f", {f['left']} maç kaldı"
        if f.get("dead"):
            s += ", oynayacak şeyi yok"
        if f.get("race_top"):
            s += f", üst sıra yarışında (lidere {f.get('gap_top', '?')} puan)"
        if f.get("race_bottom"):
            s += f", düşme hattına {f.get('gap_safe', '?')} puan"
    return s


def current_features(df, home, away, when):
    """Henuz oynanmamis bir mac icin, 'when' tarihinden onceki sonuclarla ev/dep ozellikleri."""
    import pandas as pd
    when = pd.Timestamp(when).normalize()
    sy = when.year if when.month >= 7 else when.year - 1
    g = df[(df.Date < when) & (df.Date >= pd.Timestamp(sy, 7, 1))]
    if g.empty:
        return {}, {}
    n_teams = len(set(g.HomeTeam) | set(g.AwayTeam))
    pts, gp = defaultdict(int), defaultdict(int)
    for r in g.itertuples():
        if np.isnan(r.FTHG) or np.isnan(r.FTAG):
            continue
        gp[r.HomeTeam] += 1
        gp[r.AwayTeam] += 1
        pts[r.HomeTeam] += 3 if r.FTHG > r.FTAG else 1 if r.FTHG == r.FTAG else 0
        pts[r.AwayTeam] += 3 if r.FTAG > r.FTHG else 1 if r.FTHG == r.FTAG else 0
    return table_features(pts, gp, home, n_teams), table_features(pts, gp, away, n_teams)
