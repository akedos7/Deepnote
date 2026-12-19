"""
backtest.py  -  GERIYE DONUK TEST (ileri yuruyen): "o gun bilinenlerle tahmin etseydik ne olurdu?"

Yontem
  Her lig ve her ay icin: o aydan ONCEKI maclarla PRO modeli kurulur (Dixon-Coles gol modeli,
  takim korner/kart/faul katsayilari, hakem profili), o ayin maclari tahmin edilir, sonucla
  karsilastirilir. Gelecekteki hicbir bilgi kullanilmaz.
  Piyasa: football-data'daki KAPANIS oranlari (marj cikarilmis) -> 1X2 ve 2.5 Alt/Ust.

Ic karsilastirmalar (sistem kendi kendini olcer)
  - PRO vs piyasa (1X2, 2.5 Ust)
  - Hakem etkisi: ayni maclar hakem carpaniyla ve carpansiz tahmin edilir; hangisi daha isabetli?
  - Hakemi bilinen / bilinmeyen maclarda kart tahmininin isabeti (temkin notu icin)
  - Guvenilirlik: model %X dediginde gercekte ne oldu (pazar pazar)
  - Lig bazinda piyasa sapmasi (favori dogru fiyatlaniyor mu)
  - Ilk 11: gecmis kadro verisi henuz dolduruluyor; durum raporlanir (ileriye donuk olcum karnede)

Sinir: ClubElo'nun gecmis tarihli puanlari kullanilmaz (canli PRO'da %20 agirlikli); Motor 1 gecmise
  donuk calistirilamaz (o gunku veri yapisi yok). Kupa maclari (UEFA, ulusal kupalar) football-data'da yok.

Cikti: history/backtest_report.txt (panelde Karne sekmesinin altinda), history/backtest_summary.json
Kullanim: python backtest.py            (tam)
          python backtest.py --auto     (run_cycle: gunde bir kez ya da yeni veri gelince)
"""
import argparse
import hashlib
import json
import math
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)
sys.path.insert(0, str(BASE_DIR))
import match_simulator_pro as msp  # noqa: E402
import context_features as cf  # noqa: E402
import style_features as sf  # noqa: E402
import fatigue_features as ff  # noqa: E402
import understat_features as uf  # noqa: E402

HIST = BASE_DIR / "history"
LOCAL = BASE_DIR / "local_data"
REPORT = HIST / "backtest_report.txt"
SUMMARY = HIST / "backtest_summary.json"
STATE = HIST / "backtest_state.json"
TRT = timezone(timedelta(hours=3))
LEAGUES = ["T1", "E0", "SP1", "I1", "D1", "F1", "N1", "P1", "E1", "E2", "E3", "SP2", "D2", "I2", "F2"]
NAMES = {"T1": "Süper Lig", "E0": "Premier League", "SP1": "La Liga", "I1": "Serie A", "D1": "Bundesliga",
         "F1": "Ligue 1", "N1": "Eredivisie", "P1": "Portekiz", "E1": "Championship", "E2": "League One",
         "E3": "League Two", "SP2": "Segunda", "D2": "2. Bundesliga", "I2": "Serie B", "F2": "Ligue 2"}
MIN_TRAIN = 250
EPS = 1e-6
VERSION = 1


N_SEASONS = 5          # yerelde varsa 5 sezon (eski sezonlar bir kez indirilir); test ag kullanmaz


def _no_net(*a, **k):
    raise RuntimeError("backtest ag kullanmaz")


def load_league(code):
    msp.http_get = _no_net
    df = msp.load_history(code, N_SEASONS)
    if df.empty:
        return df
    try:
        from pro_bridge import fill_referees
        df, _ = fill_referees(df, code)
    except Exception:
        pass
    odds = []
    for f in sorted(LOCAL.glob(f"{code}_*.csv")):
        if not f.stem.split("_")[-1].isdigit():
            continue
        try:
            o = pd.read_csv(f, encoding="utf-8-sig", on_bad_lines="skip", low_memory=False)
        except Exception:
            continue
        o.columns = [str(c).strip() for c in o.columns]
        pick = lambda *cs: next((c for c in cs if c in o.columns), None)
        h, d, a = pick("AvgCH", "PSCH", "B365CH", "AvgH"), pick("AvgCD", "PSCD", "B365CD", "AvgD"), pick("AvgCA", "PSCA", "B365CA", "AvgA")
        ov, un = pick("AvgC>2.5", "B365C>2.5", "Avg>2.5"), pick("AvgC<2.5", "B365C<2.5", "Avg<2.5")
        if not (h and d and a):
            continue
        x = pd.DataFrame({"Date": msp.parse_dates(o["Date"]), "HomeTeam": o["HomeTeam"], "AwayTeam": o["AwayTeam"],
                          "oh": pd.to_numeric(o[h], errors="coerce"), "od": pd.to_numeric(o[d], errors="coerce"),
                          "oa": pd.to_numeric(o[a], errors="coerce"),
                          "oo": pd.to_numeric(o[ov], errors="coerce") if ov else np.nan,
                          "ou": pd.to_numeric(o[un], errors="coerce") if un else np.nan})
        odds.append(x)
    if odds:
        od = pd.concat(odds, ignore_index=True).drop_duplicates(subset=["Date", "HomeTeam", "AwayTeam"])
        df = df.merge(od, on=["Date", "HomeTeam", "AwayTeam"], how="left")
    return df


REF_KX = 10.0      # artik hakem modeli: sanal mac sayisi


def residual_referee(train, ym):
    """Hakem carpani = hakemin maclarinda GERCEK sari kart / takimlara gore BEKLENEN sari kart.
    Ham ortalamadan farki: buyuk/sert maclari yoneten hakem, sadece maclari sert diye 'sert' sayilmaz."""
    if ym is None:
        return {}
    d = train.dropna(subset=["Referee", "HY", "AY"])
    if len(d) < 100:
        return {}
    acc = {}
    for r in d.itertuples():
        try:
            lh, la, _, _ = ym.lams(r.HomeTeam, r.AwayTeam)
        except Exception:
            continue
        a = acc.setdefault(r.Referee, [0.0, 0.0, 0])
        a[0] += r.HY + r.AY
        a[1] += lh + la
        a[2] += 1
    if not acc:
        return {}
    e_avg = sum(v[1] for v in acc.values()) / sum(v[2] for v in acc.values())
    return {n: (float(np.clip((A + REF_KX * e_avg) / (E + REF_KX * e_avg), 0.7, 1.4)), k) for n, (A, E, k) in acc.items()}


def nb_total_over(lh, la, r, line, n=40):
    ph, pa = msp.pmf_nb(lh, r, n), msp.pmf_nb(la, r, n)
    tot = np.convolve(ph, pa)
    return float(tot[int(math.floor(line)) + 1:].sum())


def month_starts(first, last):
    m = pd.Timestamp(first.year, first.month, 1)
    while m <= last:
        yield m
        m = (m + pd.offsets.MonthBegin(1)).normalize()


def run_league(code, df, now, cups=None):
    recs = []
    cur_season_start = pd.Timestamp(msp.season_start_year(now.date()), 7, 1)
    done = df[df.Date < pd.Timestamp(now.date())]
    first_test = done.Date.min() + pd.Timedelta(days=120)              # model kurulacak kadar veri birikince
    ctxmap = cf.league_context(done)
    stmap = sf.rolling_styles(done)
    sched = ff.Schedule(df, code, cups if cups is not None else {})
    us = uf.Understat(code)
    us = us if us.n else None
    for ms in month_starts(first_test, done.Date.max()):
        me = (ms + pd.offsets.MonthBegin(1)).normalize()
        train = done[(done.Date < ms) & (done.Date >= ms - pd.Timedelta(days=3 * 365))]
        test = done[(done.Date >= ms) & (done.Date < me)]
        if len(train) < MIN_TRAIN or test.empty:
            continue
        try:
            dc = msp.DixonColes().fit(train, ref_date=ms)
        except Exception as e:
            print(f"  {code} {ms:%Y-%m}: model kurulamadi ({e})")
            continue
        rates = {k: msp.fit_rate_model(train, h, a, ref_date=ms) for k, (h, a) in msp.STATS.items()}
        ref = msp.RefereeModel(train)
        ref = ref if ref.ok else None
        rres = residual_referee(train, rates.get("yellow"))
        rd = train.dropna(subset=["HR", "AR"]).tail(600)
        red = (float(rd.HR.mean()), float(rd.AR.mean())) if len(rd) >= 100 else None
        foul_line = float(np.floor((train.HF + train.AF).dropna().tail(600).median())) + 0.5 if "HF" in train else 23.5
        for r in test.itertuples():
            try:
                M = dc.matrix(r.HomeTeam, r.AwayTeam, allow_new=True)
            except Exception:
                continue
            g = np.arange(M.shape[0])
            p1, px, p2 = float(np.tril(M, -1).sum()), float(np.trace(M)), float(np.triu(M, 1).sum())
            tot = np.add.outer(g, g)
            fh_, fa_ = ctxmap.get((r.Date.normalize(), r.HomeTeam, r.AwayTeam), ({}, {}))
            rec = {"lg": code, "d": r.Date.strftime("%Y-%m-%d"), "h": r.HomeTeam, "a": r.AwayTeam,
                   "lh0": float((M.sum(axis=1) * g).sum()), "la0": float((M.sum(axis=0) * g).sum()),
                   "xh": cf.side_x(fh_, fa_), "xa": cf.side_x(fa_, fh_),
                   "th": ff.side_x(sched.info(r.HomeTeam, r.Date.date()), sched.info(r.AwayTeam, r.Date.date())),
                   "ta": ff.side_x(sched.info(r.AwayTeam, r.Date.date()), sched.info(r.HomeTeam, r.Date.date())),
                   "uh": uf.side_vec(us.profile(r.HomeTeam, r.Date.strftime("%Y-%m-%d")), us.profile(r.AwayTeam, r.Date.strftime("%Y-%m-%d"))) if us else None,
                   "ua": uf.side_vec(us.profile(r.AwayTeam, r.Date.strftime("%Y-%m-%d")), us.profile(r.HomeTeam, r.Date.strftime("%Y-%m-%d"))) if us else None,
                   "sh": sf.side_vec(*stmap.get((r.Date.normalize(), r.HomeTeam, r.AwayTeam), (None, None))),
                   "sa": sf.side_vec(*reversed(stmap.get((r.Date.normalize(), r.HomeTeam, r.AwayTeam), (None, None)))),
                   "p": [p1, px, p2], "o25": float(M[tot > 2.5].sum()), "btts": float(M[1:, 1:].sum()),
                   "y": int(0 if r.FTHG > r.FTAG else 1 if r.FTHG == r.FTAG else 2), "hg": int(r.FTHG), "ag": int(r.FTAG)}
            oh, od_, oa = getattr(r, "oh", np.nan), getattr(r, "od", np.nan), getattr(r, "oa", np.nan)
            if all(isinstance(v, float) and v > 1 for v in (oh, od_, oa)):
                ih, idr, ia = 1 / oh, 1 / od_, 1 / oa
                s = ih + idr + ia
                rec["q"] = [ih / s, idr / s, ia / s]
                rec["o"] = [oh, od_, oa]
            oo, ou = getattr(r, "oo", np.nan), getattr(r, "ou", np.nan)
            if isinstance(oo, float) and isinstance(ou, float) and oo > 1 and ou > 1:
                rec["qo25"] = (1 / oo) / (1 / oo + 1 / ou)
                rec["oou"] = [oo, ou]
            # hakem
            rname = r.Referee if isinstance(r.Referee, str) and r.Referee.strip() else None
            rm = ref.mod(rname) if (ref and rname) else {"name": None, "n": 0, "cards": 1.0, "fouls": 1.0}
            rec["ref"] = rname
            rec["ref_n"] = rm["n"]
            rec["ref_c"] = rm["cards"]
            kx, nx = rres.get(rname, (1.0, 0)) if rname else (1.0, 0)
            rec["ref_nx"] = nx
            # korner
            cm = rates.get("corners")
            if cm and not np.isnan(getattr(r, "HC", np.nan)):
                lh, la, _, _ = cm.lams(r.HomeTeam, r.AwayTeam)
                rec["c95"] = nb_total_over(lh, la, cm.r, 9.5)
                rec["cn"] = int(r.HC + r.AC)
                rec["clh"], rec["cla"], rec["cr"], rec["hc"], rec["ac"] = lh, la, cm.r, int(r.HC), int(r.AC)
            # sari kart: hakemli ve hakemsiz
            ym = rates.get("yellow")
            if ym and not np.isnan(getattr(r, "HY", np.nan)):
                lh, la, _, _ = ym.lams(r.HomeTeam, r.AwayTeam)
                k = rm["cards"]
                rec["y35"], rec["y45"] = nb_total_over(lh, la, ym.r, 3.5), nb_total_over(lh, la, ym.r, 4.5)
                rec["y35r"], rec["y45r"] = nb_total_over(lh * k, la * k, ym.r, 3.5), nb_total_over(lh * k, la * k, ym.r, 4.5)
                rec["y35x"], rec["y45x"] = nb_total_over(lh * kx, la * kx, ym.r, 3.5), nb_total_over(lh * kx, la * kx, ym.r, 4.5)
                rec["ye"], rec["yer"], rec["yex"] = lh + la, (lh + la) * k, (lh + la) * kx
                rec["yn"] = int(r.HY + r.AY)
                rec["ylh"], rec["yla"], rec["yr"], rec["hy"], rec["ay"] = lh, la, ym.r, int(r.HY), int(r.AY)
            if red and not np.isnan(getattr(r, "HR", np.nan)):
                lr = red[0] + red[1]
                rec["red"], rec["redr"] = 1 - math.exp(-lr), 1 - math.exp(-lr * math.sqrt(rm["cards"]))
                rec["rn"] = int((r.HR + r.AR) > 0)
            fm = rates.get("fouls")
            if fm and not np.isnan(getattr(r, "HF", np.nan)):
                lh, la, _, _ = fm.lams(r.HomeTeam, r.AwayTeam)
                rec["fl"] = foul_line
                rec["f"] = nb_total_over(lh, la, fm.r, foul_line, 70)
                rec["fr"] = nb_total_over(lh * rm["fouls"], la * rm["fouls"], fm.r, foul_line, 70)
                rec["fn"] = int(r.HF + r.AF)
                rec["flh"], rec["fla"], rec["frr"], rec["hf"], rec["af"] = lh, la, fm.r, int(r.HF), int(r.AF)
            # sut ve isabetli sut (v2 pazarlari icin olcum)
            for stat, hc_, ac_, line, key in (("shots", "HS", "AS", 24.5, "sh"), ("sot", "HST", "AST", 8.5, "st")):
                sm = rates.get(stat)
                hv, av = getattr(r, hc_, np.nan), getattr(r, ac_, np.nan)
                if sm and not (np.isnan(hv) or np.isnan(av)):
                    lh, la, _, _ = sm.lams(r.HomeTeam, r.AwayTeam)
                    rec[key] = nb_total_over(lh, la, sm.r, line, 80)
                    rec[f"_{key}"] = int(hv + av > line)
                    rec[f"{key}h"] = nb_total_over(lh, 0.0, sm.r, line / 2, 60)
                    rec[f"_{key}h"] = int(hv > line / 2)
            recs.append(rec)
    return recs


# ------------------------------------------------------------------ olculer
def ll_bin(p, y):
    p = min(max(p, EPS), 1 - EPS)
    return -math.log(p if y else 1 - p)


def ll_cat(ps, y):
    return -math.log(max(ps[y], EPS))


def paired(a, b):
    d = np.array(a) - np.array(b)
    if len(d) < 2:
        return float("nan"), float("nan"), float("nan")
    m, se = d.mean(), d.std(ddof=1) / math.sqrt(len(d))
    return float(m), float(m - 1.96 * se), float(m + 1.96 * se)


def verdict(m, lo, hi, a, b, n, min_n=150):
    if n < min_n:
        return f"yetersiz veri ({n}<{min_n})"
    if hi < 0:
        return f"{a} DAHA İYİ"
    if lo > 0:
        return f"{b} DAHA İYİ"
    return "anlamlı fark yok"


def logit(p):
    p = min(max(p, 1e-4), 1 - 1e-4)
    return math.log(p / (1 - p))


def platt_fit(xs):
    """p' = sigmoid(a + b*logit(p)); Newton ile log-loss en kucuk."""
    a, b = 0.0, 1.0
    z = np.array([logit(p) for p, _ in xs])
    y = np.array([t for _, t in xs], dtype=float)
    for _ in range(25):
        q = 1 / (1 + np.exp(-(a + b * z)))
        w = q * (1 - q) + 1e-9
        g = np.array([np.sum(q - y), np.sum((q - y) * z)])
        H = np.array([[np.sum(w), np.sum(w * z)], [np.sum(w * z), np.sum(w * z * z)]]) + 1e-6 * np.eye(2)
        step = np.linalg.solve(H, g)
        a, b = a - step[0], b - step[1]
        if np.abs(step).max() < 1e-7:
            break
    return float(a), float(b)


def platt(p, ab):
    return 1 / (1 + math.exp(-(ab[0] + ab[1] * logit(p))))


def walk_forward(R, key, yk, min_train=800):
    """Her ay icin yalniz ONCEKI aylardan ogren, o ayi duzelt. Donus: (ham LL, duzeltilmis LL, n, son parametre)."""
    xs = sorted([(r["d"], r[key], r[yk]) for r in R if key in r and yk in r])
    months = sorted({d[:7] for d, _, _ in xs})
    raw, cal, ab = [], [], None
    for m in months:
        tr = [(p, y) for d, p, y in xs if d[:7] < m]
        te = [(p, y) for d, p, y in xs if d[:7] == m]
        if len(tr) < min_train:
            continue
        ab = platt_fit(tr)
        raw += [ll_bin(p, y) for p, y in te]
        cal += [ll_bin(platt(p, ab), y) for p, y in te]
    full = platt_fit([(p, y) for _, p, y in xs]) if len(xs) >= min_train else None
    return raw, cal, full


def blend_forward(R, min_train=800):
    xs = sorted([r for r in R if "q" in r], key=lambda r: r["d"])
    months = sorted({r["d"][:7] for r in xs})
    grid = [i / 20 for i in range(21)]
    mix = lambda r, w: [w * a + (1 - w) * b for a, b in zip(r["p"], r["q"])]
    out_raw, out_mix, out_mkt, w_last = [], [], [], None
    for m in months:
        tr = [r for r in xs if r["d"][:7] < m]
        te = [r for r in xs if r["d"][:7] == m]
        if len(tr) < min_train:
            continue
        w_last = min(grid, key=lambda w: sum(ll_cat(mix(r, w), r["y"]) for r in tr))
        out_raw += [ll_cat(r["p"], r["y"]) for r in te]
        out_mix += [ll_cat(mix(r, w_last), r["y"]) for r in te]
        out_mkt += [ll_cat(r["q"], r["y"]) for r in te]
    w_full = min(grid, key=lambda w: sum(ll_cat(mix(r, w), r["y"]) for r in xs)) if len(xs) >= min_train else None
    return out_raw, out_mix, out_mkt, w_full


def _rows(R, kind):
    """Her mac iki satir (ev, dep): ozellikler, gercek sayi, temel beklenti."""
    out = []
    for r in R:
        if kind == "goals":
            out += [(r["d"], r["xh"], r["hg"], r["lh0"]), (r["d"], r["xa"], r["ag"], r["la0"])]
        elif "ylh" in r:
            out += [(r["d"], r["xh"], r["hy"], r["ylh"]), (r["d"], r["xa"], r["ay"], r["yla"])]
    return out


def _pois_matrix(lh, la, n=11, rho=-0.05):
    return msp.matrix_from_lams(lh, la, rho=rho, maxg=n - 1)


def context_section(R, P):
    """Ozellikler gol/kart beklentisini degistiriyor mu? 1) betimsel oran 2) ileri yuruyen test."""
    res = {}
    late = [r for r in R if any(r["xh"]) or any(r["xa"])]
    P(f" Sezon sonu durumu işaretlenmiş maç: {len(late)} (toplam {len(R)})")
    for kind, nm in (("goals", "Gol"), ("yellow", "Sarı kart")):
        rows = _rows(R, kind)
        P(f" {nm}: gerçek / beklenen (1.00 = model zaten doğru; parantez %95 aralık)")
        for j, xn in enumerate(cf.X_NAMES):
            sel = [(y, lam) for _, x, y, lam in rows if x[j]]
            if len(sel) < 40:
                P(f"   {xn:<30} yetersiz ({len(sel)})")
                continue
            Y, L = sum(y for y, _ in sel), sum(l for _, l in sel)
            ratio, half = Y / L, 1.96 * math.sqrt(Y) / L
            P(f"   {xn:<30} {len(sel):>5} takım-maç | {ratio:.2f} [{ratio - half:.2f}, {ratio + half:.2f}]")
    # ileri yuruyen: once ogren, sonra uygula
    months = sorted({r["d"][:7] for r in late})
    for kind in ("goals", "yellow"):
        rows = _rows(R, kind)
        base_ll, adj_ll, n_eval, b_last = [], [], 0, None
        for m in months:
            tr = [(x, y, lam) for d, x, y, lam in rows if d[:7] < m and any(x)]
            te = [r for r in late if r["d"][:7] == m and (kind == "goals" or "ylh" in r)]
            if len(tr) < 300 or not te:
                continue
            b, _ = cf.fit_offset_poisson([x for x, _, _ in tr], [y for _, y, _ in tr], [math.log(max(l, 1e-3)) for _, _, l in tr])
            b_last = b
            for r in te:
                fh, fa = math.exp(float(np.dot(b, r["xh"]))), math.exp(float(np.dot(b, r["xa"])))
                if kind == "goals":
                    y = r["y"]
                    for lh, la, acc in ((r["lh0"], r["la0"], base_ll), (r["lh0"] * fh, r["la0"] * fa, adj_ll)):
                        M = _pois_matrix(lh, la)
                        ps = [float(np.tril(M, -1).sum()), float(np.trace(M)), float(np.triu(M, 1).sum())]
                        acc.append(ll_cat(ps, y))
                else:
                    yv = int(r["yn"] > 4.5)
                    base_ll.append(ll_bin(nb_total_over(r["ylh"], r["yla"], r["yr"], 4.5), yv))
                    adj_ll.append(ll_bin(nb_total_over(r["ylh"] * fh, r["yla"] * fa, r["yr"], 4.5), yv))
        rows_all = [(x, y, lam) for _, x, y, lam in rows if any(x)]
        full = None
        if len(rows_all) >= 300:
            b, se = cf.fit_offset_poisson([x for x, _, _ in rows_all], [y for _, y, _ in rows_all],
                                          [math.log(max(l, 1e-3)) for _, _, l in rows_all])
            full = {"beta": [float(v) for v in b], "se": [float(v) for v in se]}
        nm = "Gol (maç sonucu)" if kind == "goals" else "Sarı kart 4.5 Üst"
        if len(base_ll) >= 50:
            m_, lo, hi = paired(adj_ll, base_ll)
            v = verdict(m_, lo, hi, "BAĞLAMLI", "BAĞLAMSIZ", len(base_ll))
            P(f" İleri yürüyen test, {nm}: {len(base_ll)} maç | bağlamsız {np.mean(base_ll):.4f} | bağlamlı {np.mean(adj_ll):.4f} | "
              f"fark {m_:+.4f} [{lo:+.4f}, {hi:+.4f}] -> {v}")
        else:
            v = f"yetersiz veri ({len(base_ll)} maç)"
            P(f" İleri yürüyen test, {nm}: {v}")
        if full:
            P("   öğrenilen etki (tüm veri): " + ", ".join(f"{xn} ×{math.exp(bb):.2f}" for xn, bb in zip(cf.X_NAMES, full["beta"])))
        res[kind] = {"verdict": v, **(full or {})}
    P(" Kural: 'BAĞLAMLI DAHA İYİ' çıkmadıkça puan durumu canlı tahmine KATILMAZ, panelde yalnız not olarak görünür.")
    return res


STYLE_KINDS = {
    "goals": ("Gol (maç sonucu)", "lh0", "la0", "hg", "ag", None),
    "corners": ("Korner 9.5 Üst", "clh", "cla", "hc", "ac", "cr"),
    "yellow": ("Sarı kart 4.5 Üst", "ylh", "yla", "hy", "ay", "yr"),
    "fouls": ("Faul çizgisi", "flh", "fla", "hf", "af", "frr"),
}


def _style_eval(r, kind, fh, fa):
    _, kh, ka, _, _, kr = STYLE_KINDS[kind]
    if kind == "goals":
        M = _pois_matrix(r[kh] * fh, r[ka] * fa)
        return ll_cat([float(np.tril(M, -1).sum()), float(np.trace(M)), float(np.triu(M, 1).sum())], r["y"])
    line = {"corners": 9.5, "yellow": 4.5}.get(kind) or r["fl"]
    tot = r["cn"] if kind == "corners" else r["yn"] if kind == "yellow" else r["fn"]
    n = 70 if kind == "fouls" else 40
    return ll_bin(nb_total_over(r[kh] * fh, r[ka] * fa, r[kr], line, n), int(tot > line))


def std_gate(R, P, hk, ak, names, yes, no, min_train=1500, ridge=20.0):
    """Olceklenmis ozellik vektoru (hk/ak) icin ileri yuruyen test; pazar basina karar."""
    out = {}
    for kind, (nm, kh, ka, yh, ya, _) in STYLE_KINDS.items():
        recs = sorted([r for r in R if kh in r and r.get(hk) and r.get(ak)], key=lambda r: r["d"])
        months = sorted({r["d"][:7] for r in recs})
        base, adj = [], []
        for m in months:
            tr = [r for r in recs if r["d"][:7] < m]
            te = [r for r in recs if r["d"][:7] == m]
            if len(tr) < min_train:
                continue
            mu, sd = sf.standardize_fit([r[hk] for r in tr] + [r[ak] for r in tr])
            X = [sf.standardize(r[hk], mu, sd) for r in tr] + [sf.standardize(r[ak], mu, sd) for r in tr]
            Y = [r[yh] for r in tr] + [r[ya] for r in tr]
            O = [math.log(max(r[kh], 1e-3)) for r in tr] + [math.log(max(r[ka], 1e-3)) for r in tr]
            b, _ = cf.fit_offset_poisson(X, Y, O, ridge=ridge)
            for r in te:
                fh = math.exp(float(np.dot(b, sf.standardize(r[hk], mu, sd))))
                fa = math.exp(float(np.dot(b, sf.standardize(r[ak], mu, sd))))
                base.append(_style_eval(r, kind, 1.0, 1.0))
                adj.append(_style_eval(r, kind, fh, fa))
        if len(base) < 150:
            P(f" {nm:<18} yetersiz veri ({len(base)} maç)")
            out[kind] = {"verdict": f"yetersiz veri ({len(base)})"}
            continue
        m_, lo, hi = paired(adj, base)
        v = verdict(m_, lo, hi, yes, no, len(base))
        mu, sd = sf.standardize_fit([r[hk] for r in recs] + [r[ak] for r in recs])
        X = [sf.standardize(r[hk], mu, sd) for r in recs] + [sf.standardize(r[ak], mu, sd) for r in recs]
        Y = [r[yh] for r in recs] + [r[ya] for r in recs]
        O = [math.log(max(r[kh], 1e-3)) for r in recs] + [math.log(max(r[ka], 1e-3)) for r in recs]
        b, se = cf.fit_offset_poisson(X, Y, O, ridge=ridge)
        P(f" {nm:<18} {len(base):>5} maç | yok {np.mean(base):.4f} | var {np.mean(adj):.4f} | fark {m_:+.4f} [{lo:+.4f}, {hi:+.4f}] -> {v}")
        P("   1 standart sapma artınca: " + ", ".join(f"{n} ×{math.exp(bb):.2f}" + ("*" if abs(bb) > 2 * ss else "")
                                                     for n, bb, ss in zip(names, b, se)))
        out[kind] = {"verdict": v, "beta": [float(x) for x in b], "mu": [float(x) for x in mu], "sd": [float(x) for x in sd]}
    return out


def style_section(R, P, min_train=1500):
    out = std_gate(R, P, "sh", "sa", sf.NAMES, "STİLLİ", "STİLSİZ", min_train)
    P(" (* = tek başına anlamlı etki) Kural: 'STİLLİ DAHA İYİ' çıkmayan pazarda stil canlı tahmine katılmaz.")
    return out


def understat_section(R, P):
    n = sum(1 for r in R if r.get("uh"))
    lgs = sorted({r["lg"] for r in R if r.get("uh")})
    if n < 300:
        P(f" Understat verisi henüz yok ya da az ({n} maç). fetch_understat.py 5 büyük ligi indirince test edilir.")
        return {}
    P(f" {n} maç, ligler: {', '.join(NAMES.get(c, c) for c in lgs)}")
    out = std_gate(R, P, "uh", "ua", uf.NAMES, "UNDERSTATLI", "UNDERSTATSIZ", min_train=1200)
    P(" Ölçülen, PRO'nun şut-bazlı xG vekilinin ÜSTÜNE gerçek xG ve presin katkısıdır.")
    P(" Kural: 'UNDERSTATLI DAHA İYİ' çıkmayan pazarda canlı tahmine katılmaz.")
    return out


def fatigue_section(R, P, min_train=1500):
    out = {}
    for j, nm in enumerate(ff.NAMES):
        n = sum(1 for r in R if r.get("th") and r["th"][j]) + sum(1 for r in R if r.get("ta") and r["ta"][j])
        P(f"   {nm:<32} {n:>6} takım-maç")
    for kind, (nm, kh, ka, yh, ya, _) in STYLE_KINDS.items():
        recs = sorted([r for r in R if kh in r and r.get("th")], key=lambda r: r["d"])
        months = sorted({r["d"][:7] for r in recs})
        base, adj = [], []
        for m in months:
            tr = [r for r in recs if r["d"][:7] < m]
            te = [r for r in recs if r["d"][:7] == m]
            if len(tr) < min_train:
                continue
            X = [r["th"] for r in tr] + [r["ta"] for r in tr]
            Y = [r[yh] for r in tr] + [r[ya] for r in tr]
            O = [math.log(max(r[kh], 1e-3)) for r in tr] + [math.log(max(r[ka], 1e-3)) for r in tr]
            b, _ = cf.fit_offset_poisson(X, Y, O, ridge=10.0)
            for r in te:
                fh, fa = math.exp(float(np.dot(b, r["th"]))), math.exp(float(np.dot(b, r["ta"])))
                base.append(_style_eval(r, kind, 1.0, 1.0))
                adj.append(_style_eval(r, kind, fh, fa))
        if len(base) < 150:
            P(f" {nm:<18} yetersiz veri ({len(base)})")
            out[kind] = {"verdict": f"yetersiz veri ({len(base)})"}
            continue
        m_, lo, hi = paired(adj, base)
        v = verdict(m_, lo, hi, "YORGUNLUKLU", "YORGUNLUKSUZ", len(base))
        X = [r["th"] for r in recs] + [r["ta"] for r in recs]
        Y = [r[yh] for r in recs] + [r[ya] for r in recs]
        O = [math.log(max(r[kh], 1e-3)) for r in recs] + [math.log(max(r[ka], 1e-3)) for r in recs]
        b, se = cf.fit_offset_poisson(X, Y, O, ridge=10.0)
        P(f" {nm:<18} {len(base):>5} maç | yok {np.mean(base):.4f} | var {np.mean(adj):.4f} | fark {m_:+.4f} [{lo:+.4f}, {hi:+.4f}] -> {v}")
        P("   etki: " + ", ".join(f"{n} ×{math.exp(bb):.2f}" + ("*" if abs(bb) > 2 * ss else "") for n, bb, ss in zip(ff.NAMES, b, se)))
        out[kind] = {"verdict": v, "beta": [float(x) for x in b]}
    P(" (* = tek başına anlamlı) 'dinlenme üstünlüğü' etkisi rakipten 4 gün fazla dinlenme içindir.")
    P(" Kural: 'YORGUNLUKLU DAHA İYİ' çıkmayan pazarda yorgunluk canlı tahmine katılmaz.")
    return out


def calib(pairs, bins):
    out = []
    for lo, hi in zip(bins[:-1], bins[1:]):
        xs = [(p, y) for p, y in pairs if lo <= p < hi]
        if len(xs) >= 20:
            out.append({"lo": lo, "hi": hi, "n": len(xs), "pred": sum(p for p, _ in xs) / len(xs),
                        "act": sum(y for _, y in xs) / len(xs)})
    return out


def fmt_cal(rows):
    return "\n".join(f"   %{r['lo']*100:>3.0f}-%{r['hi']*100:<3.0f} | {r['n']:>5} maç | model %{r['pred']*100:4.1f} -> gerçek %{r['act']*100:4.1f}"
                     f"  {'✓' if abs(r['pred']-r['act']) <= max(0.03, 1.96*math.sqrt(r['act']*(1-r['act'])/r['n'])) else '!'}"
                     for r in rows) or "   (yetersiz)"


def binary_block(R, key, ykey, name, base_from=None):
    xs = [(r[key], r[ykey]) for r in R if key in r and ykey in r]
    if len(xs) < 30:
        return None, f" {name:<22} yetersiz veri"
    br = sum(y for _, y in xs) / len(xs)
    ll = sum(ll_bin(p, y) for p, y in xs) / len(xs)
    llb = sum(ll_bin(br, y) for _, y in xs) / len(xs)
    brier = sum((p - y) ** 2 for p, y in xs) / len(xs)
    skill = (1 - ll / llb) * 100 if llb > 0 else 0.0
    return xs, f" {name:<22} {len(xs):>6} maç | log-loss {ll:.4f} (taban {llb:.4f}, beceri %{skill:+.1f}) | Brier {brier:.4f}"


def report(R, now, coverage, lineup_info, fat_info=""):
    L = []
    P = L.append
    P("=" * 78)
    P(f"GERİYE DÖNÜK TEST  ({now.astimezone(TRT).strftime('%d.%m.%Y %H:%M')} TRT)")
    P("=" * 78)
    P("Her ay, o aydan ÖNCEKİ verilerle kurulan PRO modeliyle tahmin edildi (geleceği görmeden).")
    P("Piyasa = kapanış oranları, marj çıkarılmış. log-loss / Brier: DÜŞÜK = İYİ.")
    P("Beceri % = herkese aynı ortalama oranı söylemeye göre iyileşme (0 = bilgi yok).")
    P("Not: ClubElo ve Motor 1 geçmişe dönük çalıştırılamaz; kupa maçları bu testte yok.")
    P("")
    P(f"Kapsam: {len(R)} maç, {len({r['lg'] for r in R})} lig, {min(r['d'] for r in R)} - {max(r['d'] for r in R)}")
    P("")
    P("1) PRO vs PİYASA")
    x = [r for r in R if "q" in r]
    if x:
        a = [ll_cat(r["p"], r["y"]) for r in x]
        b = [ll_cat(r["q"], r["y"]) for r in x]
        m, lo, hi = paired(a, b)
        P(f" 1X2      {len(x):>6} maç | PRO {np.mean(a):.4f} | piyasa {np.mean(b):.4f} | fark {m:+.4f} [{lo:+.4f}, {hi:+.4f}] -> "
          f"{verdict(m, lo, hi, 'PRO', 'PİYASA', len(x))}")
    x = [r for r in R if "qo25" in r]
    if x:
        yy = lambda r: int(r["hg"] + r["ag"] > 2.5)
        a = [ll_bin(r["o25"], yy(r)) for r in x]
        b = [ll_bin(r["qo25"], yy(r)) for r in x]
        m, lo, hi = paired(a, b)
        P(f" 2.5 Üst  {len(x):>6} maç | PRO {np.mean(a):.4f} | piyasa {np.mean(b):.4f} | fark {m:+.4f} [{lo:+.4f}, {hi:+.4f}] -> "
          f"{verdict(m, lo, hi, 'PRO', 'PİYASA', len(x))}")
    P(" (fark negatifse PRO daha iyi; köşeli parantez %95 güven aralığı)")
    P("")
    P("2) PAZAR BAZINDA PRO İSABETİ")
    for r in R:
        r["_o25"] = int(r["hg"] + r["ag"] > 2.5)
        r["_btts"] = int(r["hg"] > 0 and r["ag"] > 0)
        if "cn" in r:
            r["_c95"] = int(r["cn"] > 9.5)
        if "yn" in r:
            r["_y35"], r["_y45"] = int(r["yn"] > 3.5), int(r["yn"] > 4.5)
        if "fn" in r:
            r["_f"] = int(r["fn"] > r["fl"])
    blocks = {}
    for key, yk, nm in (("o25", "_o25", "2.5 Üst"), ("btts", "_btts", "KG Var"), ("c95", "_c95", "Korner 9.5 Üst"),
                        ("y35r", "_y35", "Sarı 3.5 Üst"), ("y45r", "_y45", "Sarı 4.5 Üst"), ("redr", "rn", "Kırmızı kart var"),
                        ("fr", "_f", "Faul çizgi üstü"), ("sh", "_sh", "Şut 24.5 Üst"), ("st", "_st", "İsabetli şut 8.5 Üst"),
                        ("shh", "_shh", "Ev şut 12.25 Üst"), ("sth", "_sth", "Ev isabetli 4.25 Üst")):
        xs, line = binary_block(R, key, yk, nm)
        blocks[nm] = xs
        P(line)
    P("")
    P("3) GÜVENİLİRLİK: PRO %X dediğinde gerçekte ne oldu?  (✓ tutarlı, ! sapma var)")
    summ = {"calibration": {}}
    fav = [(max(r["p"]), int(r["p"].index(max(r["p"])) == r["y"])) for r in R]
    bins = [0.3, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.75, 0.8, 1.01]
    c = calib(fav, bins)
    summ["calibration"]["fav"] = c
    P(" Maç sonucu favorisi:")
    P(fmt_cal(c))
    mf = [(max(r["q"]), int(r["q"].index(max(r["q"])) == r["y"])) for r in R if "q" in r]
    if mf:
        cm = calib(mf, bins)
        summ["calibration"]["fav_market"] = cm
        P(" (karşılaştırma) Piyasanın favorisi:")
        P(fmt_cal(cm))
    pb = [0.0, 0.3, 0.4, 0.45, 0.5, 0.55, 0.6, 0.65, 0.7, 0.8, 1.01]
    for nm, key in (("2.5 Üst", "o25"), ("KG Var", "btts"), ("Korner 9.5 Üst", "c95"), ("Sarı 4.5 Üst", "y45r")):
        xs = blocks.get(nm) if nm != "Sarı 4.5 Üst" else blocks.get("Sarı 4.5 Üst")
        if xs:
            c = calib(xs, pb)
            summ["calibration"][key] = c
            P(f" {nm}:")
            P(fmt_cal(c))
    P("")
    P("4) HAKEM ETKİSİ (aynı maçlar, hakem çarpanlı vs çarpansız tahmin)")
    known = [r for r in R if r.get("ref") and r.get("ref_n", 0) >= 5 and "yn" in r]
    unknown = [r for r in R if "yn" in r and not (r.get("ref") and r.get("ref_n", 0) >= 5)]
    P(f" Hakemi bilinen ve geçmişi olan maç: {len(known)} | bilinmeyen/yeni hakem: {len(unknown)}")
    ref_sig = {}
    P(" a) Şu anki PRO yöntemi (hakemin ham kart ortalaması / lig ortalaması):")
    for nm, k0, k1, yk in (("Sarı 3.5 Üst", "y35", "y35r", "_y35"), ("Sarı 4.5 Üst", "y45", "y45r", "_y45"),
                           ("Kırmızı kart", "red", "redr", "rn"), ("Faul çizgisi", "f", "fr", "_f")):
        xs = [r for r in known if k0 in r and yk in r]
        if len(xs) < 50:
            P(f" {nm:<14} yetersiz veri")
            continue
        a = [ll_bin(r[k1], r[yk]) for r in xs]
        b = [ll_bin(r[k0], r[yk]) for r in xs]
        m, lo, hi = paired(a, b)
        v = verdict(m, lo, hi, "HAKEMLİ", "HAKEMSİZ", len(xs))
        ref_sig[nm] = v
        P(f" {nm:<14} {len(xs):>5} maç | hakemli {np.mean(a):.4f} | hakemsiz {np.mean(b):.4f} | fark {m:+.4f} [{lo:+.4f}, {hi:+.4f}] -> {v}")
    P(" b) Yeni yöntem (hakemin maçlarında gerçek kart / takımlara göre beklenen kart):")
    kx = [r for r in R if r.get("ref_nx", 0) >= 5 and "y35x" in r]
    for nm, k0, k1, yk in (("Sarı 3.5 Üst", "y35", "y35x", "_y35"), ("Sarı 4.5 Üst", "y45", "y45x", "_y45")):
        xs = [r for r in kx if yk in r]
        if len(xs) < 50:
            P(f" {nm:<14} yetersiz veri")
            continue
        a = [ll_bin(r[k1], r[yk]) for r in xs]
        b = [ll_bin(r[k0], r[yk]) for r in xs]
        m, lo, hi = paired(a, b)
        v = verdict(m, lo, hi, "HAKEMLİ", "HAKEMSİZ", len(xs))
        ref_sig[nm + " (yeni)"] = v
        P(f" {nm:<14} {len(xs):>5} maç | hakemli {np.mean(a):.4f} | hakemsiz {np.mean(b):.4f} | fark {m:+.4f} [{lo:+.4f}, {hi:+.4f}] -> {v}")
    if kx:
        P(f" Beklenen sarı kart hatası (yeni yöntem): hakemli {np.mean([abs(r['yex'] - r['yn']) for r in kx]):.2f} | "
          f"hakemsiz {np.mean([abs(r['ye'] - r['yn']) for r in kx]):.2f} kart")
    if known:
        mae1 = np.mean([abs(r["yer"] - r["yn"]) for r in known])
        mae0 = np.mean([abs(r["ye"] - r["yn"]) for r in known])
        P(f" Beklenen sarı kart hatası (ort. mutlak): hakemli {mae1:.2f} | hakemsiz {mae0:.2f} kart")
    if known and unknown:
        k_ll = np.mean([ll_bin(r["y45r"], r["_y45"]) for r in known])
        u_ll = np.mean([ll_bin(r["y45"], r["_y45"]) for r in unknown])
        P(f" Sarı 4.5 Üst isabeti: hakemi bilinen maçlarda {k_ll:.4f}, bilinmeyenlerde {u_ll:.4f} (düşük = iyi)")
    summ["referee"] = ref_sig
    P(" Hakem verisi kapsamı (lig: hakemli maç / toplam):")
    P("   " + ", ".join(f"{NAMES.get(c, c)} {v[0]}/{v[1]}" for c, v in sorted(coverage.items())))
    P("")
    P("5) LİG BAZINDA")
    P("   Lig             maç | 1X2 PRO  piyasa   fark   | piyasa favorisi: söylediği -> gerçek")
    lgsum = {}
    for lg in sorted({r["lg"] for r in R}):
        x = [r for r in R if r["lg"] == lg and "q" in r]
        if len(x) < 40:
            continue
        a = np.mean([ll_cat(r["p"], r["y"]) for r in x])
        b = np.mean([ll_cat(r["q"], r["y"]) for r in x])
        fp = np.mean([max(r["q"]) for r in x])
        fh = np.mean([int(r["q"].index(max(r["q"])) == r["y"]) for r in x])
        se = math.sqrt(fh * (1 - fh) / len(x))
        flag = "  <- favori DÜŞÜK fiyatlı" if fh - fp > 1.96 * se else ("  <- favori YÜKSEK fiyatlı" if fp - fh > 1.96 * se else "")
        lgsum[lg] = {"n": len(x), "pro": float(a), "mkt": float(b), "fav_pred": float(fp), "fav_act": float(fh)}
        P(f"   {NAMES.get(lg, lg):<14}{len(x):>5} | {a:.4f}  {b:.4f}  {a - b:+.4f} | %{fp*100:4.1f} -> %{fh*100:4.1f}{flag}")
    summ["leagues"] = lgsum
    P("")
    P("6) SİSTEMİN KENDİ KENDİNE ÖĞRENDİKLERİ (her ay yalnız önceki aylardan öğrenip o ayda test)")
    learned = {}
    for nm, key, yk in (("2.5 Üst", "o25", "_o25"), ("KG Var", "btts", "_btts"), ("Korner 9.5 Üst", "c95", "_c95"),
                        ("Sarı 3.5 Üst", "y35", "_y35"), ("Sarı 4.5 Üst", "y45", "_y45")):
        raw, cal, full = walk_forward(R, key, yk)
        if len(raw) < 150:
            P(f" {nm:<16} yetersiz veri")
            continue
        m, lo, hi = paired(cal, raw)
        v = verdict(m, lo, hi, "DÜZELTME", "HAM", len(raw))
        learned[key] = {"platt": full, "verdict": v, "gain": -m}
        P(f" {nm:<16} {len(raw):>5} maç | ham {np.mean(raw):.4f} -> düzeltilmiş {np.mean(cal):.4f} | fark {m:+.4f} [{lo:+.4f}, {hi:+.4f}] -> {v}")
    raw, mixd, mkt, w = blend_forward(R)
    if len(raw) >= 150:
        m, lo, hi = paired(mixd, mkt)
        learned["blend_1x2"] = {"w_pro": w, "verdict": verdict(m, lo, hi, "KARIŞIM", "PİYASA", len(raw))}
        P(f" 1X2 PRO+piyasa karışımı {len(raw)} maç | PRO {np.mean(raw):.4f} | karışım {np.mean(mixd):.4f} | piyasa {np.mean(mkt):.4f}")
        P(f"   karışım vs piyasa fark {m:+.4f} [{lo:+.4f}, {hi:+.4f}] -> {learned['blend_1x2']['verdict']} | "
          f"öğrenilen ağırlık: PRO %{(w or 0) * 100:.0f}, piyasa %{(1 - (w or 0)) * 100:.0f}")
    summ["learned"] = learned
    P(" Yorum: 'DÜZELTME DAHA İYİ' çıkan pazarlarda PRO'nun ham yüzdesi sistematik olarak fazla/az emin;")
    P(" düzeltilmiş yüzde daha güvenilir. Piyasa ağırlığı yüksekse PRO'nun piyasaya ekledigi bilgi azdır.")
    P("")
    P("7) PUAN DURUMU / MOTİVASYON (sezonun son 10 haftası)")
    ctx_s = context_section(R, P)
    summ["context"] = ctx_s
    P("")
    P("8) OYUN STİLİ EŞLEŞMESİ (son 20 maçtan şut, isabet, faul, korner profili)")
    summ["style"] = style_section(R, P)
    P("")
    P("9) YORGUNLUK / ROTASYON (dinlenme günü, Avrupa maçı öncesi/sonrası)")
    P(f" Takvim: {fat_info}")
    summ["fatigue"] = fatigue_section(R, P)
    P("")
    P("10) UNDERSTAT: GERÇEK xG, PRES (PPDA), DEEP (5 büyük lig)")
    summ["understat"] = understat_section(R, P)
    P("")
    P("11) İLK 11 ETKİSİ")
    P(f" Geçmiş kadro verisi: {lineup_info}")
    P(" Kadro etkisi ileriye dönük ölçülür (Karne -> İLK 11 ETKİSİ). Gerekli veri dolana kadar")
    P(" kadro bilgisi tahmini DEĞİŞTİRMEZ; kart/faul pazarlarında kadro etkisi hiç kullanılmaz.")
    P("")
    P("NASIL KULLANILIR")
    P(" - Bir pazarda 'beceri %' 0'a yakınsa o pazarın yüzdeleri ortalamadan farklı bilgi taşımıyor.")
    P(" - Güvenilirlik tablosunda '!' olan aralıklarda modelin yüzdesine temkinli yaklaş.")
    P(" - Hakem etkisi 'anlamlı fark yok' ise hakem çarpanı kart tahminini iyileştirmiyor demektir.")
    return "\n".join(L), summ


def data_sig():
    h = hashlib.sha1()
    for f in sorted(LOCAL.glob("*.csv")):
        st = f.stat()
        h.update(f"{f.name}{st.st_size}{int(st.st_mtime) // 3600}".encode())
    h.update(str(VERSION).encode())
    return h.hexdigest()[:16]


def main():
    ap = argparse.ArgumentParser(description="Geriye donuk test")
    ap.add_argument("--auto", action="store_true", help="Gunde bir kez / veri degisince calis")
    args = ap.parse_args()
    now = datetime.now(timezone.utc)
    st = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    sig = data_sig()
    if args.auto and REPORT.exists():
        last = st.get("last_run_utc")
        fresh = last and (now - datetime.fromisoformat(last)).total_seconds() < 20 * 3600
        if fresh and st.get("sig") == sig:
            print("backtest: veri degismedi, son calisma 20 saatten yeni -> atlandi")
            return
    t0 = time.time()
    R, coverage = [], {}
    cups, n_cup_files = ff.cup_dates()
    cup_cov = {}
    for code in LEAGUES:
        if not list(LOCAL.glob(f"{code}_*.csv")):
            continue
        df = load_league(code)
        if df.empty:
            continue
        coverage[code] = (int(df.Referee.notna().sum()), len(df))
        recs = run_league(code, df, now, cups)
        cup_cov[code] = ff.Schedule(df.head(0), code, cups).cup_matched
        R += recs
        print(f"  {code}: {len(recs)} mac test edildi")
    if not R:
        print("backtest: test edilecek veri yok")
        return
    db = json.loads((HIST / "player_db.json").read_text(encoding="utf-8")) if (HIST / "player_db.json").exists() else {}
    hs = json.loads((HIST / "history_state.json").read_text(encoding="utf-8")) if (HIST / "history_state.json").exists() else {}
    lineup_info = (f"{len(db.get('fixtures_done', []))} maçın oyuncu verisi var, "
                   f"doldurulacak {hs.get('players_left', '?')} maç (günlük artan API-Football kotasıyla)")
    fat_info = (f"{n_cup_files} kupa/Avrupa sezon listesi, eşleşen kupa maçı: "
                + ", ".join(f"{NAMES.get(c, c)} {v}" for c, v in sorted(cup_cov.items()) if v)) if n_cup_files else \
        "Kupa/Avrupa maç listesi henüz yok (fetch_history.py indirecek); yalnız lig takvimi kullanıldı"
    txt, summ = report(R, now, coverage, lineup_info, fat_info)
    HIST.mkdir(exist_ok=True)
    REPORT.write_text(txt + "\n", encoding="utf-8")
    summ.update(generated_utc=now.isoformat(), n=len(R),
                ref_coverage={k: {"with_ref": v[0], "total": v[1]} for k, v in coverage.items()})
    SUMMARY.write_text(json.dumps(summ, ensure_ascii=False, indent=1), encoding="utf-8")
    STATE.write_text(json.dumps({"last_run_utc": now.isoformat(), "sig": sig}), encoding="utf-8")
    print(f"backtest: {len(R)} mac, {time.time() - t0:.0f} sn -> {REPORT.name}")


if __name__ == "__main__":
    main()
