"""
coupon_backtest.py - Kupon profilleri (Banko / Ortalama / Surpriz) gecmiste ne getirirdi?

Her mac gunu icin, o gun oynanan 15 ligin maclarindan uc profilin kuponunu kurar ve sonucla puanlar.
Olasiliklar mac oncesi bilinenlerden gelir (PRO: walk-forward, yani yalniz o gune kadarki maclarla egitilmis;
piyasa: kapanis oranindan payi ayiklanmis olasilik). Odeme oranlari football-data kapanis ortalamasi (AvgC).
iddaa oranlari genelde bundan dusuktur: buradaki getiri iddaa icin IYIMSER bir ust sinirdir.

Pazarlar: MS 1/0/2, Cifte Sans (oranlar 1X2'den turetilir), 2.5 Alt/Ust.
Kart/korner ayaklari test edilemez: gecmis kart/korner oranlari CSV'lerde yok.

Kullanim: python coupon_backtest.py          -> history/coupon_backtest.txt + coupon_backtest.json
"""
import json
import math
import random
import sys
import time
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
import backtest as bt          # noqa: E402
import fatigue_features as ff  # noqa: E402

HIST = BASE_DIR / "history"
REPORT = HIST / "coupon_backtest.txt"
SUMMARY = HIST / "coupon_backtest.json"

# profil: ayak olasiligi alt siniri, ayak orani araligi, ayak sayisi, toplam oran araligi, puan
PROFILES = {
    "Banko":    {"pmin": 0.72, "omin": 1.15, "omax": 1.50, "n": (3, 4), "tot": (2.0, 4.0)},
    "Ortalama": {"pmin": 0.52, "omin": 1.45, "omax": 2.10, "n": (4, 5), "tot": (6.0, 15.0)},
    "Sürpriz":  {"pmin": 0.25, "omin": 1.90, "omax": 4.50, "n": (4, 6), "tot": (20.0, 80.0)},
}
SOURCES = {"piyasa": "kapanış oranından payı ayıklanmış olasılık",
           "PRO": "PRO motoru (walk-forward)"}
N_RANDOM = 20          # "Yeniden uret" benzetimi: gun basina profil basina rastgele kupon
SEED = 7


def legs_of(r, src):
    """Bir macin aday ayaklari: (etiket, olasilik, oran, tuttu mu)."""
    out = []
    if "o" in r and "q" in r:
        o1, ox, o2 = r["o"]
        p = r["q"] if src == "piyasa" else r["p"]
        y = r["y"]
        for lab, i in (("MS 1", 0), ("MS 0", 1), ("MS 2", 2)):
            out.append((lab, p[i], [o1, ox, o2][i], y == i))
        dc = lambda a, b: 1 / (1 / a + 1 / b)        # bahis sirketinin CS orani ~ iki sonucun birlesimi
        out.append(("ÇŞ 1-0", p[0] + p[1], dc(o1, ox), y in (0, 1)))
        out.append(("ÇŞ 0-2", p[1] + p[2], dc(ox, o2), y in (1, 2)))
        out.append(("ÇŞ 1-2", p[0] + p[2], dc(o1, o2), y in (0, 2)))
    if "oou" in r and "qo25" in r:
        oo, ou = r["oou"]
        po = r["qo25"] if src == "piyasa" else r["o25"]
        over = r["hg"] + r["ag"] > 2.5
        out.append(("2.5 Üst", po, oo, over))
        out.append(("2.5 Alt", 1 - po, ou, not over))
    return out


def score(prof, p, o):
    ev = p * o - 1
    if prof == "Banko":
        return math.log(p)
    if prof == "Ortalama":
        return math.log(p) + 0.5 * ev
    return ev


def candidates(day_rows, prof, src):
    P = PROFILES[prof]
    by_match = []
    for r in day_rows:
        best = []
        for lab, p, o, hit in legs_of(r, src):
            if p >= P["pmin"] and P["omin"] <= o <= P["omax"]:
                best.append((score(prof, p, o), lab, p, o, hit, f"{r['h']}-{r['a']}"))
        if best:
            by_match.append(sorted(best, reverse=True))
    return by_match           # mac basina en iyi ayaklar (bir kuponda bir mactan tek ayak)


def build(by_match, prof, rng=None):
    """En iyi puanli ayaklardan (rng verilirse puan agirlikli rastgele) toplam oran araligina uyan kupon."""
    P = PROFILES[prof]
    nmin, nmax = P["n"]
    if len(by_match) < nmin:
        return None
    pool = [m[0] for m in by_match]                   # her mactan en iyi ayak
    if rng:
        # puan agirlikli sira: yuksek puan once gelme egiliminde, ama her seferinde farkli
        w = [math.exp(3 * x[0]) for x in pool]
        order = []
        idx = list(range(len(pool)))
        while idx:
            k = rng.choices(idx, weights=[w[i] for i in idx])[0]
            order.append(pool[k])
            idx.remove(k)
        pool = order
    else:
        pool = sorted(pool, reverse=True)
    lo, hi = P["tot"]
    for n in range(nmin, nmax + 1):
        if len(pool) < n:
            break
        legs = pool[:n]
        tot = math.prod(x[3] for x in legs)
        if lo <= tot <= hi:
            return legs
        if tot > hi:                                   # fazla yuksek: en yuksek oranli ayagi siradakiyle degistir
            rest = pool[n:]
            for alt in rest:
                cand = sorted(legs, key=lambda x: -x[3])
                trial = [alt] + cand[1:]
                t2 = math.prod(x[3] for x in trial)
                if lo <= t2 <= hi:
                    return trial
    return None


def evaluate(coupons):
    n = len(coupons)
    if not n:
        return None
    pay = [math.prod(x[3] for x in c) if all(x[4] for x in c) else 0.0 for c in coupons]
    hit = [1 if v > 0 else 0 for v in pay]
    pred = [math.prod(x[2] for x in c) for c in coupons]
    roi = sum(pay) / n - 1
    # gun bazinda bootstrap (kuponlar bagimsiz)
    rng = random.Random(1)
    boots = []
    for _ in range(1000):
        s = [pay[rng.randrange(n)] for _ in range(n)]
        boots.append(sum(s) / n - 1)
    boots.sort()
    streak = mx = 0
    for h in hit:
        streak = 0 if h else streak + 1
        mx = max(mx, streak)
    leg_hits = [x[4] for c in coupons for x in c]
    leg_pred = [x[2] for c in coupons for x in c]
    singles = [(x[3] if x[4] else 0) - 1 for c in coupons for x in c]
    return {"n": n, "legs": sum(len(c) for c in coupons) / n,
            "avg_odds": sum(math.prod(x[3] for x in c) for c in coupons) / n,
            "pred_hit": sum(pred) / n, "hit": sum(hit) / n,
            "roi": roi, "roi_lo": boots[25], "roi_hi": boots[974], "worst_streak": mx,
            "leg_pred": sum(leg_pred) / len(leg_pred), "leg_hit": sum(leg_hits) / len(leg_hits),
            "single_roi": sum(singles) / len(singles)}


def pct(x):
    return f"%{x * 100:.1f}" if x is not None else "-"


def main():
    t0 = time.time()
    now = datetime.now(timezone.utc)
    cups, _ = ff.cup_dates()
    R = []
    for code in bt.LEAGUES:
        if not list(bt.LOCAL.glob(f"{code}_*.csv")):
            continue
        df = bt.load_league(code)
        if df.empty:
            continue
        R += bt.run_league(code, df, now, cups)
    days = defaultdict(list)
    for r in R:
        if "o" in r:
            days[r["d"]].append(r)
    print(f"{len(R)} mac, oranli {sum(len(v) for v in days.values())}, {len(days)} gun")

    res = {}
    rng = random.Random(SEED)
    seasons = defaultdict(lambda: defaultdict(list))
    for src in SOURCES:
        for prof in PROFILES:
            best, rand = [], []
            for d in sorted(days):
                bm = candidates(days[d], prof, src)
                c = build(bm, prof)
                if c:
                    best.append(c)
                    y = int(d[:4]) if int(d[5:7]) >= 7 else int(d[:4]) - 1
                    seasons[(src, prof)][y].append(c)
                for _ in range(N_RANDOM):
                    c2 = build(bm, prof, rng)
                    if c2:
                        rand.append(c2)
            res[(src, prof)] = {"en_iyi": evaluate(best), "rastgele": evaluate(rand),
                                "sezon": {y: evaluate(v) for y, v in sorted(seasons[(src, prof)].items())}}

    L = []
    L.append(f"KUPON PROFILLERI — GERIYE DONUK TEST ({now.strftime('%d.%m.%Y')})")
    L.append(f"{len(R)} mac, {len(days)} mac gunu, 15 lig, 5 sezon. Odeme: kapanis ortalama orani (iddaa icin iyimser ust sinir).")
    L.append("Her gun her profil icin bir kupon (en iyi puanli) + 'yeniden uret' benzetimi (gun basina 20 rastgele kupon).")
    L.append("Getiri: 1 birim yatirimla kupon basina ortalama kazanc; %95 araligi sifirin altindaysa profil zarar ettirir.\n")
    hdr = f"{'Kaynak':<7} {'Profil':<9} {'Kupon':>6} {'Ayak':>5} {'Ort.oran':>8} {'Tahmini':>8} {'Gercek':>7} {'Getiri':>8} {'%95 aralik':>17} {'Kotu seri':>9} {'Tekli getiri':>12}"
    for kind, title in (("en_iyi", "EN IYI KUPON (gun basina 1)"), ("rastgele", "YENIDEN URET BENZETIMI")):
        L.append(title)
        L.append(hdr)
        for (src, prof), v in res.items():
            e = v[kind]
            if not e:
                L.append(f"{src:<7} {prof:<9} kupon kurulamadi")
                continue
            L.append(f"{src:<7} {prof:<9} {e['n']:>6} {e['legs']:>5.1f} {e['avg_odds']:>8.2f} {pct(e['pred_hit']):>8} {pct(e['hit']):>7} "
                     f"{pct(e['roi']):>8} {pct(e['roi_lo']) + ' / ' + pct(e['roi_hi']):>17} {e['worst_streak']:>9} {pct(e['single_roi']):>12}")
        L.append("")
    L.append("SEZON BAZINDA GETIRI (en iyi kupon)")
    for (src, prof), v in res.items():
        L.append(f"  {src:<7} {prof:<9} " + "  ".join(f"{y}-{(y + 1) % 100:02d}: {pct(e['roi'])} ({e['n']})" for y, e in v["sezon"].items() if e))
    L.append("")
    L.append("OKUMA")
    L.append(" - 'Tahmini' kuponun tutma olasiligi (ayak olasiliklari carpimi), 'Gercek' tutma orani. Yakinsa olasiliklar dogru.")
    L.append(" - 'Tekli getiri' ayni ayaklari tek tek oynamanin getirisi: kombine payi nasil buyuttugunu gosterir.")
    L.append(" - Piyasa kaynakli kuponda deger beklenmez (olasilik ayni orandan geliyor); getiri yaklasik payin kendisidir.")
    L.append(" - PRO kaynakli kupon piyasadan iyiyse PRO'nun 1X2/2.5'te gizli bir avantaji olurdu.")
    txt = "\n".join(L)
    HIST.mkdir(exist_ok=True)
    REPORT.write_text(txt + "\n", encoding="utf-8")
    SUMMARY.write_text(json.dumps({f"{s}|{p}": {k: v[k] for k in ("en_iyi", "rastgele")} for (s, p), v in res.items()},
                                  ensure_ascii=False, indent=1), encoding="utf-8")
    print(txt)
    print(f"\n{time.time() - t0:.0f} sn")


if __name__ == "__main__":
    main()
