"""
build_dashboard.py  -  dashboard.html uretir (her run_cycle dongusunun sonunda)

Tek dosya, internet gerektirmez, veri sayfanin icine gomulu. Tarayicida ac; 5 dakikada bir
ve uygulamaya geri donuldugunde kendini yeniler. Ayni klasore PWA dosyalarini da yazar.

Sekmeler:
  Bugun  : gunun tum maclari (baslayanlar silinmez, "Basladi/Bitti" etiketiyle kalir).
           Kart: takimlar, xG, 1/X/2 cubugu, 2.5 Ust / KG / korner rozetleri.
           Acilinca: olasi skorlar, IY/MS ve toplamlar, baglam (hakem, ilk 11, oran,
           motor karsilastirmasi) ve TUM iddaa pazarlari (PRO / Motor 1 arasinda gecis).
  Gecmis : defterdeki maclar; skor, maç oncesi tahmin, tuttu/tutmadi. Karta tiklayinca o macin
           tum iddaa pazarlari icin mac oncesi olasilik + sonuc (iki motor da).
  Karne  : history/grade_report.txt
"""
import json
import math
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
OUT_DIR = Path(os.getenv("DASHBOARD_DIR") or BASE_DIR)
TRT = timezone(timedelta(hours=3))
HISTORY_DAYS = 60
IDDAA_HISTORY_DAYS = 14          # gecmiste pazar bazli dokum (sayfa boyutu icin sinirli)
PRO_CODES = {"TSL", "EPL", "LL", "SA", "BL1", "FL1", "ERE", "PPL", "UCL", "UEL", "UECL", "ELC", "ENG1", "ENG2",
             "LL2", "BL2", "SB", "FL2", "BL3", "CDR", "EFLC", "DFBP", "CDF"}
sys.path.insert(0, str(BASE_DIR))
try:
    import iddaa_markets as im
    CAT = im.catalog()
except Exception:
    im, CAT = None, {}
ORDER = [mid for mid, _ in sorted(CAT.items(), key=lambda x: x[1][2])]
try:
    import sim_engine as se
except Exception:
    se = None


def rj(p, default):
    p = Path(p)
    if not p.exists():
        return default
    try:
        return json.loads(p.read_text(encoding="utf-8-sig"))
    except ValueError:
        return default


def _dig(d, ks):
    for k in ks:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def vec(d):
    """{id: p} -> katalog sirasinda binde tamsayi listesi (-1 = yok). Sayfa boyutunu kucuk tutar."""
    if not d:
        return None
    return [int(round(d[i] * 1000)) if d.get(i) is not None else -1 for i in ORDER]


def results_merged():
    """results.json + API-Football mac sonu ozeti: panel sonucu ve ilk yari/korner/kart'i hemen gosterir
    (grade_results 12 saatte bir calisir). Skorlar uyusmuyorsa results.json kazanir."""
    res = {k: dict(v) for k, v in rj(BASE_DIR / "history" / "results.json", {}).items()}
    for mid, a in rj(BASE_DIR / "history" / "af_results.json", {}).items():
        if a.get("hg") is None:
            continue
        r = res.get(mid)
        if r is None:
            res[mid] = {k: a.get(k) for k in ("hg", "ag", "hthg", "htag", "hc", "ac", "hy", "ay", "hr", "ar", "hsh", "ash", "hst", "ast", "hf", "af", "gm", "hy1", "ay1")}
        elif (r.get("hg"), r.get("ag")) == (a["hg"], a["ag"]):
            for k in ("hthg", "htag", "hc", "ac", "hy", "ay", "hr", "ar", "hsh", "ash", "hst", "ast", "hf", "af", "gm", "hy1", "ay1"):
                if r.get(k) is None and a.get(k) is not None:
                    r[k] = a[k]
    return res


def res_vec(result):
    if not result or im is None or result.get("hg") is None:
        return None
    out = []
    for i in ORDER:
        v = im.settle(i, result)
        out.append(-1 if v is None else (1 if v else 0))
    return out


def m1_iddaa(comp, lam):
    """Motor 1 (sim_engine) icin ayni iddaa pazarlari: onun gol beklentisi + DC rho + korner/kart ortalamasi."""
    if not im or not lam or lam.get("final_home") is None:
        return None
    lh, la = float(lam["final_home"]), float(lam["final_away"])
    if se:
        lg = se.LEAGUE_DEFAULTS.get(comp, se.DEFAULT_LEAGUE)
        M, ht = se.build_score_matrix(lh, la, rho=lg["rho"], max_goals=10), lg["ht_share"]
    else:
        M, ht = [[im.pois(i, lh) * im.pois(j, la) for j in range(11)] for i in range(11)], 0.44
    c, k = lam.get("corners_exp"), lam.get("cards_exp")
    corners = (c * 0.53, c * 0.47, None) if c else None       # Motor 1 yalniz toplam verir; ev/dep payi yaklasik
    yellow = (k * 0.48, k * 0.52, None) if k else None
    try:
        return {x["id"]: x["p"] for x in im.compute(M, ht, corners, yellow, None)}
    except Exception:
        return None


def top_list(mk):
    return [[s["score"], s["prob"]] for s in (mk or {}).get("top_scores") or []][:6]


def parse_pro_top(s):
    out = []
    for part in (s or "").split(","):
        part = part.strip()
        if "(" in part:
            sc, pr = part.split("(", 1)
            try:
                out.append([sc.strip().replace(":", "-"), float(pr.strip(" %)")) / 100])
            except ValueError:
                pass
    return out[:6]


META_KEYS = ("id", "ko", "t", "c", "cn", "h", "a", "inpro")
SNAP_DIR = BASE_DIR / "history" / "snapshots"
LIVE_KEEP_H = 4                  # baslamis mac, tarih degisse de Bugun'de bu kadar saat kalir


def parse_utc(s):
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def trt_day(ko):
    d = parse_utc(ko)
    return d.astimezone(TRT).date().isoformat() if d else "bilinmiyor"


def logged_records():
    out = {}
    lf = BASE_DIR / "history" / "predictions_log.jsonl"
    if lf.exists():
        for ln in lf.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            out.setdefault(r.get("match_id"), r)
    return out


def make_row(m, p, q):
    """Tek mac icin panel satiri (o anki Motor 1 + PRO + piyasa + ilk 11 + iddaa vektorleri)."""
    mk = p.get("markets") or {}
    g = lambda *ks: _dig(mk, ks)
    lam = p.get("lambdas") or {}
    o = m.get("odds") or {}
    fp = o.get("fair_probs") or {}
    lu = m.get("lineups") or {}
    htft = sorted(((k, v) for k, v in (mk.get("htft") or {}).items()), key=lambda x: -x[1])[:4]
    m1 = None
    if p:
        m1 = {"1": g("1x2", "1"), "X": g("1x2", "X"), "2": g("1x2", "2"), "o15": g("totals", "over_1.5"),
              "o25": g("totals", "over_2.5"), "u25": g("totals", "under_2.5"), "btts": g("btts", "yes"),
              "ht1": g("ht_1x2", "1"), "htX": g("ht_1x2", "X"), "ht2": g("ht_1x2", "2"),
              "xg": [lam.get("final_home"), lam.get("final_away")], "corn": lam.get("corners_exp"),
              "card": lam.get("cards_exp"), "top": top_list(mk), "htft": htft}
    pr = None
    if q:
        pp = q.get("p") or {}
        L = q.get("lambdas") or {}
        pr = {**pp, "u25": (1 - pp["o25"]) if pp.get("o25") is not None else None,
              "xg": [L.get("home"), L.get("away")], "corn": L.get("corners_t"), "card": L.get("yellow_t"),
              "top": parse_pro_top(q.get("top_scores")), "src": q.get("model_source"), "note": q.get("note"),
              "late": bool(q.get("simulated_at_utc") and q["simulated_at_utc"] >= (m.get("kickoff_utc") or "z")),
              "deg": bool(q.get("degraded")), "lvl": q.get("data_level"),
              "caut": q.get("caution"), "cc": q.get("card_conf"),
              "stand": q.get("standing"), "ctxa": q.get("ctx_applied"),
              "sty": q.get("style"), "stya": q.get("style_applied"),
              "fat": q.get("fatigue"), "fata": q.get("fatigue_applied"),
              "us": q.get("understat"), "usa": q.get("understat_applied")}
    ce = p.get("clubelo") or {}
    return {
        "id": m["match_id"], "ko": m.get("kickoff_utc"), "t": m.get("kickoff_time_trt"), "c": m.get("competition"),
        "cn": m.get("competition_name"), "h": m.get("home_team"), "a": m.get("away_team"),
        "inpro": m.get("competition") in PRO_CODES,
        "eh": ce.get("home"), "ea": ce.get("away"), "conf": p.get("confidence"),
        "ref": m.get("referee") or q.get("referee"), "refm": q.get("referee_card_mult"),
        "val": (p.get("best_value_1x2") or {}).get("market"),
        "m1": m1, "pro": pr,
        "mkt": {"1": fp.get("home"), "X": fp.get("draw"), "2": fp.get("away"), "src": o.get("source"),
                "upd": o.get("updated_at"), "odds": [o.get("home"), o.get("draw"), o.get("away")]} if fp else None,
        "lu": {s: {k: (lu.get(s) or {}).get(k) for k in ("att_ratio", "missing_regulars", "missing_names", "xi_rating", "reg_rating", "foul_ratio", "xg_ratio",
                                                           "gk_changed", "coverage", "formation", "ok")}
               for s in ("home", "away")} if lu else None,
        "lus": m.get("lineup_status"),
        "od": (m.get("af_odds") or {}).get("o") or None,
        "odn": (m.get("af_odds") or {}).get("n_bm"),
        "e": {"pro": vec({x["id"]: x["p"] for x in q.get("iddaa") or []}) if q else None,
              "m1": vec(m1_iddaa(m.get("competition"), lam)) if p else None},
    }


def split_row(row):
    return {k: row.get(k) for k in META_KEYS}, {k: v for k, v in row.items() if k not in META_KEYS}


def lineups_in_sim(m, p):
    """Ilk 11 aciklandi VE Motor 1 bu kadroyla hesaplandi mi?"""
    return m.get("lineup_status") == "done" and bool(p.get("lineups"))


class Snaps:
    """history/snapshots/<gun>.json: her mac icin A (ilk 11 oncesi) ve B (ilk 11 sonrasi) ani.
    Mac basladiktan sonra hicbir asama degismez; panel basladiktan sonra bunu gosterir."""
    def __init__(self):
        self.days, self.dirty = {}, set()

    def day(self, d):
        if d not in self.days:
            self.days[d] = rj(SNAP_DIR / f"{d}.json", {})
        return self.days[d]

    def save(self):
        SNAP_DIR.mkdir(parents=True, exist_ok=True)
        for d in self.dirty:
            tmp = SNAP_DIR / f"{d}.json.tmp"
            tmp.write_text(json.dumps(self.days[d], ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
            os.replace(tmp, SNAP_DIR / f"{d}.json")


def update_snapshots(snaps, now):
    mt = rj(BASE_DIR / "matches_today.json", {})
    preds = {p["match_id"]: p for p in rj(BASE_DIR / "predictions_today.json", {}).get("predictions", [])}
    pro = {p["match_id"]: p for p in rj(BASE_DIR / "predictions_pro.json", {}).get("predictions", [])}
    current = {}
    for m in mt.get("matches", []):
        p, q = preds.get(m["match_id"]) or {}, pro.get(m["match_id"]) or {}
        row = make_row(m, p, q)
        current[m["match_id"]] = row
        if not p:
            continue
        ko = parse_utc(m.get("kickoff_utc"))
        d = trt_day(m.get("kickoff_utc"))
        sd = snaps.day(d)
        ent = sd.setdefault(m["match_id"], {})
        meta, body = split_row(row)
        body["at"] = now.isoformat()
        if ko and now < ko:
            stage = "B" if lineups_in_sim(m, p) else "A"
            if stage == "A" and "B" in ent:
                continue                                   # kadro bir kez geldiyse geri donulmez
            ent["meta"] = meta
            ent[stage] = body
            ent.setdefault(stage + "_first", now.isoformat())
            snaps.dirty.add(d)
        elif "A" not in ent and "B" not in ent:            # sistem mac oncesi calismadi: gec kayit
            body["late"] = True
            ent["meta"] = meta
            ent["A"] = body
            snaps.dirty.add(d)
    return current


def card_from_entry(ent, logged, rec=None):
    st = {k: ent[k] for k in ("A", "B") if k in ent}
    if not st and rec:
        st = {"K": body_from_log(rec)}
    meta = ent.get("meta") or {}
    return {**meta, "st": st, "def": "B" if "B" in st else ("A" if "A" in st else "K"),
            "first": {k: ent.get(k + "_first") for k in ("A", "B")}, "logged": logged}


def today_rows(snaps, current, now):
    logged = logged_records()
    mt = rj(BASE_DIR / "matches_today.json", {})
    rows, seen = [], set()
    for m in mt.get("matches", []):
        mid = m["match_id"]
        ent = snaps.day(trt_day(m.get("kickoff_utc"))).get(mid)
        if ent and (ent.get("A") or ent.get("B")):
            rows.append(card_from_entry(ent, mid in logged))
        else:
            meta, body = split_row(current[mid])
            rows.append({**meta, "st": {"N": body}, "def": "N", "first": {}, "logged": mid in logged})
        seen.add(mid)
    # tarih degisince listeden dusen ama hala oynanan maclar
    for d in {(now - timedelta(hours=LIVE_KEEP_H)).astimezone(TRT).date().isoformat(), now.astimezone(TRT).date().isoformat()}:
        for mid, ent in snaps.day(d).items():
            ko = parse_utc((ent.get("meta") or {}).get("ko"))
            if mid not in seen and ko and now - timedelta(hours=LIVE_KEEP_H) <= ko <= now:
                rows.append(card_from_entry(ent, mid in logged))
                seen.add(mid)
    rows.sort(key=lambda r: (r.get("ko") or "", r.get("c") or "", r.get("h") or ""))
    return rows, mt.get("date_trt")


def body_from_log(r):
    pick = lambda d: {k: (d or {}).get(k) for k in ("1", "X", "2", "o15", "o25", "btts", "c95", "y45", "red",
                                                    "ht1", "htX", "ht2")} if d else None
    m1 = pick(r.get("model"))
    lam = r.get("lambdas") or {}
    if m1:
        m1.update({"xg": [lam.get("final_home"), lam.get("final_away")], "corn": lam.get("corners_exp"),
                   "card": lam.get("cards_exp"),
                   "u25": (1 - m1["o25"]) if m1.get("o25") is not None else None,
                   "top": top_list(r.get("markets_full"))})
    pr = pick(r.get("pro"))
    pi = r.get("pro_info") or {}
    if pr:
        L = pi.get("lambdas") or {}
        pr.update({"xg": [L.get("home"), L.get("away")], "corn": L.get("corners_t"), "card": L.get("yellow_t"),
                   "u25": (1 - pr["o25"]) if pr.get("o25") is not None else None, "src": pi.get("model_source"),
                   "lvl": pi.get("data_level")})
    mkt = pick(r.get("market"))
    if mkt and mkt.get("1") is not None:
        mkt["odds"] = [(r.get("odds") or {}).get(k) for k in ("1", "X", "2")]
        mkt["src"] = r.get("odds_source")
    else:
        mkt = None
    lu = r.get("lineups") or {}
    lus = {sd: {k: (lu.get(sd) or {}).get(k) for k in ("att_ratio", "missing_regulars", "missing_names", "xi_rating", "reg_rating", "foul_ratio", "xg_ratio",
                                                      "gk_changed", "coverage", "formation", "ok")}
           for sd in ("home", "away")} if lu else None
    return {"m1": m1, "pro": pr, "mkt": mkt, "ref": r.get("referee"), "lu": lus, "lus": r.get("lineup_status"), "conf": r.get("confidence"),
            "val": (r.get("value_pick") or {}).get("market"), "fresh": r.get("odds_fresh"),
            "at": r.get("logged_at_utc"),
            "e": {"pro": vec(r.get("pro_iddaa")), "m1": vec(m1_iddaa(r.get("competition"), r.get("lambdas")))}}


def history_days(snaps, now):
    """Gun gun gecmis: snapshot + defter + sonuc. data/<gun>.json olarak yazilir, panel ihtiyac olunca ceker."""
    res = results_merged()
    logged = logged_records()
    cutoff = (now - timedelta(days=HISTORY_DAYS)).astimezone(TRT).date().isoformat()
    days = {}
    for f in SNAP_DIR.glob("*.json") if SNAP_DIR.exists() else []:
        if f.stem >= cutoff:
            for mid, ent in snaps.day(f.stem).items():
                ko = parse_utc((ent.get("meta") or {}).get("ko"))
                if ko and ko <= now:
                    days.setdefault(f.stem, {})[mid] = card_from_entry(ent, mid in logged, logged.get(mid))
    for mid, r in logged.items():
        d = trt_day(r.get("kickoff_utc"))
        if d < cutoff or mid in days.get(d, {}):
            continue
        ko = parse_utc(r.get("kickoff_utc"))
        if not ko or ko > now:
            continue
        meta = {"id": mid, "ko": r.get("kickoff_utc"), "t": None, "c": r.get("competition"), "cn": None,
                "h": r.get("home"), "a": r.get("away"), "inpro": r.get("competition") in PRO_CODES}
        days.setdefault(d, {})[mid] = {**meta, "st": {"K": body_from_log(r)}, "def": "K", "first": {}, "logged": True}
    out = {}
    for d, rows in days.items():
        L = []
        for mid, row in rows.items():
            x = res.get(mid) or {}
            row["res"] = {k: x.get(k) for k in ("hg", "ag", "hthg", "htag", "hc", "ac", "hy", "ay", "hr", "ar")} if x else None
            row["r"] = res_vec(x) if x else None
            L.append(row)
        L.sort(key=lambda r: (r.get("ko") or "", r.get("h") or ""))
        out[d] = L
    return out


def status_info():
    os_ = rj(BASE_DIR / "odds_state.json", {})
    af = rj(BASE_DIR / "history" / "af_state.json", {})
    gs = rj(BASE_DIR / "history" / "grade_state.json", {})
    return {"odds_left": os_.get("last_remaining"), "af_used": af.get("used"), "graded_at": gs.get("last_run_utc")}


BT = BASE_DIR / "history" / "backtest_report.txt"
TEMPLATE_FILE = BASE_DIR / "dashboard_template.html"


COUPON_DIR = BASE_DIR / "coupons"


def coupon_ledger():
    """coupons/*.json (panelden disa aktarilan kupon arsivleri) -> mod ve profil bazinda karne.
    Ayni kupon birden fazla dosyada olabilir (her hafta tum arsiv aktarilir): kimlikle tekillestirilir."""
    if im is None or not COUPON_DIR.exists():
        return None
    seen = {}
    for f in sorted(COUPON_DIR.glob("*.json")):
        try:
            j = json.loads(f.read_text(encoding="utf-8"))
        except Exception:
            continue
        for c in (j.get("coupons") if isinstance(j, dict) else j) or []:
            if isinstance(c, dict) and c.get("id") and c.get("legs"):
                seen[c["id"]] = c
    if not seen:
        return None
    res = results_merged()
    groups = {}
    for c in seen.values():
        st, ok_all = [], True
        for lg in c["legs"]:
            r = res.get(lg.get("mid"))
            v = im.settle(lg.get("cid", ""), r) if r and r.get("hg") is not None else None
            st.append(v)
        first_ko = min((lg.get("ko") or "9") for lg in c["legs"])
        late = bool(c.get("created")) and c["created"] > first_ko
        key = f"{c.get('mode', '?')}|{c.get('prof', '?')}"
        g = groups.setdefault(key, {"n": 0, "settled": 0, "won": 0, "pending": 0, "late": 0, "pay": 0.0,
                                    "pred": 0.0, "pay_src": {}})
        g["n"] += 1
        if late:
            g["late"] += 1
            continue
        if any(v is False for v in st):
            g["settled"] += 1
            g["pred"] += float(c.get("cp") or 0)
        elif all(v is True for v in st):
            io = c.get("iddaa") or []
            if len(io) == len(c["legs"]) and all(isinstance(x, (int, float)) and x > 1 for x in io):
                tot, src = math.prod(io), "iddaa"
            elif c.get("tot_odd"):
                tot, src = float(c["tot_odd"]), "ortalama"
            else:
                tot, src = float(c.get("tot_fair") or 0), "adil"
            g["settled"] += 1
            g["won"] += 1
            g["pay"] += tot
            g["pred"] += float(c.get("cp") or 0)
            g["pay_src"][src] = g["pay_src"].get(src, 0) + 1
        else:
            g["pending"] += 1
    for g in groups.values():
        n = g["settled"]
        g["hit"] = g["won"] / n if n else None
        g["pred_hit"] = g["pred"] / n if n else None
        g["roi"] = (g["pay"] / n - 1) if n else None
    return {"n": len(seen), "groups": groups}


def engine_summary(now):
    """Karne (motor bazinda): defterdeki mac oncesi tahminler + sonuclar.
    Her motor icin: mac sayisi, favori isabeti, 1X2 log-loss / Brier, 2.5 Ust ve KG isabeti,
    piyasaya gore fark (guven araligi), haftalik kararlilik ve son 14 gun / oncesi."""
    import math
    res = results_merged()
    recs = [r for r in logged_records().values() if r.get("match_id") in res and res[r["match_id"]].get("hg") is not None]
    out = {}
    eps = 1e-6
    for key, field in (("pro", "pro"), ("m1", "model"), ("mkt", "market")):
        rows = []
        for r in recs:
            p = r.get(field) or {}
            if p.get("1") is None:
                continue
            x = res[r["match_id"]]
            y = "1" if x["hg"] > x["ag"] else "X" if x["hg"] == x["ag"] else "2"
            s3 = sum(p.get(k) or 0 for k in ("1", "X", "2")) or 1
            ps = {k: (p.get(k) or 0) / s3 for k in ("1", "X", "2")}
            fav = max(ps, key=ps.get)
            row = {"d": (r.get("kickoff_utc") or "")[:10], "ll": -math.log(max(ps[y], eps)),
                   "br": sum((ps[k] - (k == y)) ** 2 for k in ps), "fav": int(fav == y), "pf": ps[fav], "id": r["match_id"]}
            if p.get("o25") is not None:
                o = int(x["hg"] + x["ag"] > 2.5)
                row["o25"] = int((p["o25"] >= 0.5) == bool(o))
                row["o25ll"] = -math.log(max(p["o25"] if o else 1 - p["o25"], eps))
            if p.get("btts") is not None:
                b = int(x["hg"] > 0 and x["ag"] > 0)
                row["kg"] = int((p["btts"] >= 0.5) == bool(b))
            rows.append(row)
        if not rows:
            out[key] = {"n": 0}
            continue
        mean = lambda xs: sum(xs) / len(xs) if xs else None
        weeks = {}
        for r_ in rows:
            try:
                wk = datetime.fromisoformat(r_["d"]).isocalendar()[:2]
            except ValueError:
                continue
            weeks.setdefault(wk, []).append(r_["ll"])
        wll = [mean(v) for v in weeks.values() if len(v) >= 5]
        cut = (now - timedelta(days=14)).date().isoformat()
        rec_, old_ = [r_ for r_ in rows if r_["d"] >= cut], [r_ for r_ in rows if r_["d"] < cut]
        conf_bins = []
        for lo, hi in ((0, .45), (.45, .55), (.55, .65), (.65, 1.01)):
            b = [r_ for r_ in rows if lo <= r_["pf"] < hi]
            if b:
                conf_bins.append({"lo": lo, "hi": hi, "n": len(b), "pred": mean([r_["pf"] for r_ in b]), "act": mean([r_["fav"] for r_ in b])})
        out[key] = {"n": len(rows), "fav": mean([r_["fav"] for r_ in rows]), "ll": mean([r_["ll"] for r_ in rows]),
                    "br": mean([r_["br"] for r_ in rows]),
                    "o25": mean([r_["o25"] for r_ in rows if "o25" in r_]), "kg": mean([r_["kg"] for r_ in rows if "kg" in r_]),
                    "weeks": len(wll), "wstd": (sum((w - mean(wll)) ** 2 for w in wll) / (len(wll) - 1)) ** .5 if len(wll) >= 2 else None,
                    "ll_recent": mean([r_["ll"] for r_ in rec_]), "n_recent": len(rec_), "ll_old": mean([r_["ll"] for r_ in old_]),
                    "bins": conf_bins, "_rows": {r_["id"]: r_["ll"] for r_ in rows}}
    mk = out.get("mkt", {}).get("_rows") or {}
    for key in ("pro", "m1"):
        mine = out.get(key, {}).get("_rows") or {}
        common = [i for i in mine if i in mk]
        if len(common) >= 2:
            d = [mine[i] - mk[i] for i in common]
            m = sum(d) / len(d)
            se = (sum((v - m) ** 2 for v in d) / (len(d) - 1)) ** .5 / len(d) ** .5
            out[key]["vs_mkt"] = {"n": len(d), "diff": m, "lo": m - 1.96 * se, "hi": m + 1.96 * se}
    for v in out.values():
        v.pop("_rows", None)
    bt = rj(BASE_DIR / "history" / "backtest_summary.json", {})
    out["bt"] = {"n": bt.get("n"), "learned": bt.get("learned"), "referee": bt.get("referee"),
                 "context": {k: (v or {}).get("verdict") for k, v in (bt.get("context") or {}).items()},
                 "style": {k: (v or {}).get("verdict") for k, v in (bt.get("style") or {}).items()},
                 "fatigue": {k: (v or {}).get("verdict") for k, v in (bt.get("fatigue") or {}).items()},
                 "understat": {k: (v or {}).get("verdict") for k, v in (bt.get("understat") or {}).items()},
                 "leagues": bt.get("leagues")} if bt else None
    return out


def write_if_changed(path, text):
    if path.exists() and path.read_text(encoding="utf-8") == text:
        return False
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)
    return True


def main():
    now = parse_utc(os.getenv("DEEPNOTE_NOW")) or datetime.now(timezone.utc)      # DEEPNOTE_NOW: yalniz test icin
    snaps = Snaps()
    current = update_snapshots(snaps, now)
    snaps.save()
    rows, day = today_rows(snaps, current, now)
    hist = history_days(snaps, now)
    ddir = OUT_DIR / "data"
    ddir.mkdir(parents=True, exist_ok=True)
    days = []
    for d in sorted(hist, reverse=True):
        L = hist[d]
        write_if_changed(ddir / f"{d}.json", json.dumps({"day": d, "rows": L}, ensure_ascii=False, separators=(",", ":")))
        days.append({"d": d, "n": len(L), "done": sum(1 for r in L if r.get("res") and r["res"].get("hg") is not None)})
    keep = {f"{x['d']}.json" for x in days} | {"latest.json"}
    for f in ddir.glob("*.json"):
        if f.name not in keep:
            f.unlink()
    rep = BASE_DIR / "history" / "grade_report.txt"
    cat = [[mid, CAT[mid][0], CAT[mid][1]] for mid in ORDER]
    embed = {days[0]["d"]: hist[days[0]["d"]]} if days else {}        # dosyadan acilinca da en son gun gorunsun
    data = {"generated": now.isoformat(), "day": day, "today": rows, "days": days, "hist": embed, "cat": cat,
            "report": (rep.read_text(encoding="utf-8") if rep.exists() else "Henüz karne yok.")
            + ("\n\n" + BT.read_text(encoding="utf-8") if BT.exists() else ""),
            "cal": (rj(BASE_DIR / "history" / "backtest_summary.json", {}).get("calibration") or {}),
            "eng": engine_summary(now), "status": status_info(), "ck": coupon_ledger()}
    blob = json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("</", "<\\/")
    template = TEMPLATE_FILE.read_text(encoding="utf-8") if TEMPLATE_FILE.exists() else TEMPLATE
    html = template.replace("__DATA__", blob)
    write_if_changed(ddir / "latest.json", json.dumps(data, ensure_ascii=False, separators=(",", ":")))   # uygulama yerinde yenilenir
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = OUT_DIR / "dashboard.html.tmp"
    tmp.write_text(html, encoding="utf-8")
    os.replace(tmp, OUT_DIR / "dashboard.html")
    (OUT_DIR / "manifest.webmanifest").write_text(MANIFEST, encoding="utf-8")
    (OUT_DIR / "sw.js").write_text(SW, encoding="utf-8")
    (OUT_DIR / "icon.svg").write_text(ICON, encoding="utf-8")
    print(f"dashboard.html yazildi: bugun {len(rows)} mac, gecmis {sum(x['n'] for x in days)} mac / {len(days)} gun, "
          f"{len(html) // 1024} KB -> {OUT_DIR / 'dashboard.html'}")


MANIFEST = json.dumps({"name": "Deepnote Match Intelligence", "short_name": "Deepnote", "start_url": "./",
                       "display": "standalone", "background_color": "#0b0f14", "theme_color": "#0b0f14",
                       "icons": [{"src": "icon.svg", "sizes": "any", "type": "image/svg+xml"}]}, ensure_ascii=False)
SW = """// Once agdan (taze veri), ag yoksa son kopya.
const C='deepnote-v4';
self.addEventListener('install',e=>self.skipWaiting());
self.addEventListener('activate',e=>self.clients.claim());
self.addEventListener('fetch',e=>{if(e.request.method!=='GET')return;
 e.respondWith(fetch(e.request,{cache:'no-store'}).then(r=>{const c=r.clone();caches.open(C).then(x=>x.put(e.request,c));return r})
 .catch(()=>caches.match(e.request)));});
"""
ICON = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 64 64">
<defs><linearGradient id="g" x1="0" y1="0" x2="1" y2="1"><stop offset="0" stop-color="#1b4d3e"/><stop offset="1" stop-color="#0e2a24"/></linearGradient></defs>
<rect x="2" y="2" width="60" height="60" rx="15" fill="url(#g)" stroke="#2f8f6f" stroke-width="2"/>
<circle cx="32" cy="32" r="17" fill="none" stroke="#d9fbe9" stroke-width="3"/>
<path d="M32 23.5l7.6 5.5-2.9 8.9h-9.4l-2.9-8.9z" fill="#d9fbe9"/>
<path d="M32 23.5V15.5M39.6 29l7.4-2.6M36.7 37.9l4.6 6.6M27.3 37.9l-4.6 6.6M24.4 29l-7.4-2.6" stroke="#d9fbe9" stroke-width="2.4" stroke-linecap="round"/>
</svg>"""

TEMPLATE = r"""<!DOCTYPE html>
<html lang="tr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Deepnote Match Intelligence</title>
<link rel="manifest" href="manifest.webmanifest"><link rel="icon" href="icon.svg"><meta name="theme-color" content="#0b0f14">
<style>
:root{--bg:#0a0e13;--pn:#111821;--pn2:#162030;--ln:#223044;--tx:#e8eef5;--mu:#8796a8;--ac:#34d399;--a2:#38bdf8;--wa:#f5b942;--er:#f87171;--x:#64748b}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--tx);font:14px/1.45 Inter,system-ui,-apple-system,Segoe UI,Roboto,sans-serif}
.mono{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace;font-variant-numeric:tabular-nums}
header{position:sticky;top:0;z-index:9;background:rgba(10,14,19,.94);backdrop-filter:blur(6px);border-bottom:1px solid var(--ln)}
.wrap{max-width:1200px;margin:0 auto;padding:0 16px}.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.hdr{display:flex;justify-content:space-between;align-items:center;gap:12px;padding:12px 0 8px;flex-wrap:wrap}
.logo{display:flex;gap:10px;align-items:center}.logo img{width:36px;height:36px}
.stg{display:inline-flex;gap:0;border:1px solid var(--ln);border-radius:8px;overflow:hidden;margin-left:auto}.stg button{background:none;border:0;color:var(--mu);font:inherit;font-size:11.5px;padding:3px 9px;cursor:pointer}.stg button.on{background:#0f2a22;color:var(--ac)}.stg button:disabled{opacity:.35;cursor:default}
.help h3{margin:18px 0 6px;color:var(--ac);font-size:14px}.help dl{display:grid;grid-template-columns:minmax(150px,230px) 1fr;gap:6px 14px;margin:0}.help dt{font-weight:600}.help dd{margin:0;color:var(--mu)}.help table{border-collapse:collapse;width:100%;font-size:13px}.help td,.help th{border-bottom:1px solid var(--ln);padding:6px 8px;text-align:left;vertical-align:top}
@media(max-width:640px){.help dl{grid-template-columns:1fr}.help dd{margin-bottom:8px}}
h1{font-size:17px;margin:0}.mu{color:var(--mu)}.sm{font-size:12px}
.btn{background:var(--pn2);color:var(--tx);border:1px solid var(--ln);border-radius:9px;padding:6px 12px;cursor:pointer;font:inherit;font-size:13px}
.btn.on{border-color:var(--ac);color:var(--ac);background:#0f2a22}
input{background:var(--pn2);border:1px solid var(--ln);color:var(--tx);border-radius:9px;padding:6px 10px;font:inherit;min-width:170px}
.filters{padding:0 0 10px}
@media(max-width:700px){header{position:static}.hdr input{flex:1;min-width:0}}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:14px 0}
@media(max-width:700px){.stats{grid-template-columns:repeat(2,1fr)}}
.stat{background:var(--pn);border:1px solid var(--ln);border-radius:12px;padding:10px 14px}.stat span{font-size:11px;color:var(--mu);letter-spacing:.06em;text-transform:uppercase}
.stat b{display:block;font-size:22px;margin-top:2px}
.card{background:var(--pn);border:1px solid var(--ln);border-radius:14px;margin:0 0 10px;overflow:hidden}
.ch{display:flex;gap:6px;align-items:center;flex-wrap:wrap;padding:10px 14px 0}
.tag{font-size:11px;padding:2px 7px;border-radius:6px;border:1px solid var(--ln);color:var(--mu)}
.tag.t{color:var(--a2);border-color:#1e4a63;font-weight:600}.tag.lg{color:var(--tx)}.tag.live{color:var(--wa);border-color:#6b5320}
.tag.conf{color:var(--wa);border-color:#5a4a1f}.tag.ok{color:var(--ac);border-color:#1f5a45}
.tag.warn{color:#f87171;border-color:#7f1d1d}
.cm{display:grid;grid-template-columns:minmax(220px,1fr) minmax(300px,1.25fr) auto 28px;gap:14px;align-items:center;padding:8px 14px 12px;cursor:pointer}
@media(max-width:860px){.cm{grid-template-columns:1fr}.chev{display:none}}
.teams{display:grid;grid-template-columns:1fr auto 1fr;align-items:center;gap:8px}
.tm b{font-size:16px;display:block;line-height:1.2}.tm small{color:var(--mu);font-size:11px}.tm.r{text-align:right}
.vs{font-size:11px;color:var(--mu);border:1px solid var(--ln);border-radius:8px;padding:3px 7px}
.score{font-size:20px;font-weight:700;padding:2px 10px;border-radius:8px;background:var(--pn2);border:1px solid var(--ln)}
.pb .top{display:flex;justify-content:space-between;font-size:12px;color:var(--mu)}.pb .top b{color:var(--a2);font-weight:600}
.lab{display:flex;justify-content:space-between;font-size:12px;margin:4px 0 3px}.lab .h{color:var(--ac)}.lab .x{color:#cbd5e1}.lab .a{color:var(--a2)}
.bar{display:flex;height:8px;border-radius:6px;overflow:hidden;background:var(--pn2)}.bar i{display:block}
.b1{background:var(--ac)}.bx{background:var(--x)}.b2{background:var(--a2)}
.bar.hit .w{outline:2px solid #fff;outline-offset:-2px}
.cmp{font-size:11px;color:var(--mu);margin-top:5px}
.chips{display:flex;gap:6px}.chip{min-width:64px;text-align:center;border:1px solid var(--ln);border-radius:10px;padding:5px 7px;background:var(--pn2)}
.chip span{display:block;font-size:10.5px;color:var(--mu)}.chip b{font-size:14px}.chip.hi{border-color:#1f5a45;background:#0f2a22}.chip.hi b{color:var(--ac)}
.chip.ok{border-color:#1f5a45}.chip.no{border-color:#5b2626}
.chev{width:28px;height:28px;border-radius:50%;border:1px solid var(--ln);display:grid;place-items:center;color:var(--mu);transition:.2s}
.card.open .chev{transform:rotate(180deg)}
.det{display:none;border-top:1px solid var(--ln);padding:14px;background:#0d131b}.card.open .det{display:block}
.g3{display:grid;grid-template-columns:1fr 1.1fr 1.1fr;gap:12px}@media(max-width:860px){.g3{grid-template-columns:1fr}}
.box{border:1px solid var(--ln);border-radius:12px;padding:12px;background:var(--pn)}
.box h4{margin:0 0 10px;font-size:12px;color:var(--ac);letter-spacing:.06em}
.tiles{display:grid;grid-template-columns:repeat(3,1fr);gap:6px}.tile{border:1px solid var(--ln);border-radius:9px;text-align:center;padding:7px 4px;background:var(--pn2)}
.tile b{display:block;font-size:15px}.tile span{font-size:11px;color:var(--ac)}
.kv{display:flex;justify-content:space-between;gap:10px;border-bottom:1px solid #1a2636;padding:6px 0;font-size:13px}.kv:last-child{border:0}.kv span{color:var(--mu)}
.pills{display:flex;flex-wrap:wrap;gap:5px;margin-top:8px}.pill{font-size:11.5px;border:1px solid var(--ln);border-radius:7px;padding:2px 7px;background:var(--pn2)}
.note{font-size:12px;color:var(--mu);margin-top:6px}
.mini{display:grid;grid-template-columns:62px 1fr 92px;gap:8px;align-items:center;font-size:12px;margin:4px 0}
.mk{margin-top:14px}.mkh{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px}
.mkh h4{margin:0;font-size:12px;color:var(--ac);letter-spacing:.06em}
.idd{columns:2 380px;column-gap:16px}
details{break-inside:avoid;border-bottom:1px solid #1a2636;padding:6px 0}summary{cursor:pointer;font-size:13px;list-style:none}summary::-webkit-details-marker{display:none}
summary:before{content:'▸ ';color:var(--mu)}details[open] summary:before{content:'▾ '}
.opts{display:flex;flex-wrap:wrap;gap:5px;margin:7px 0 3px}
.opt{border:1px solid var(--ln);border-radius:8px;padding:3px 8px;font-size:12px;background:var(--pn2);min-width:58px;text-align:center}
.opt small{display:block;color:var(--mu);font-size:10.5px}.opt b{font-size:13px}
.opt.best{border-color:var(--a2)}.opt.ok{border-color:var(--ac);background:#0f2a22}.opt.ok b{color:var(--ac)}.opt.no{opacity:.55}
.hit{color:var(--ac)}.miss{color:var(--er)}
.day{display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin:18px 2px 8px}.day b{font-size:15px}
pre{white-space:pre-wrap;background:var(--pn);border:1px solid var(--ln);border-radius:12px;padding:14px;font-size:12.5px;overflow:auto}
.empty{padding:30px;text-align:center;color:var(--mu)}
</style></head><body>
<header><div class="wrap">
 <div class="hdr"><div class="logo"><img src="icon.svg" alt=""><div><h1>Deepnote Match Intelligence</h1><div class="sm mu mono" id="meta"></div></div></div>
  <div class="row"><input id="q" placeholder="Takım veya lig ara"><button class="btn" id="rf" title="Yenile">↻</button>
   <button class="btn on" data-t="today">Bugün</button><button class="btn" data-t="hist">Geçmiş</button><button class="btn" data-t="rep">Karne</button><button class="btn" data-t="help">Rehber</button></div></div>
 <div class="row filters" id="filters"></div>
</div></header>
<main class="wrap" id="main"></main>
<script id="data" type="application/json">__DATA__</script>
<script>
const D=JSON.parse(document.getElementById('data').textContent);
const pct=v=>v==null?'–':Math.round(v*100)+'%', f2=v=>v==null?'–':(+v).toFixed(2), f1=v=>v==null?'–':(+v).toFixed(1);
const trt=(s,o)=>s?new Date(s).toLocaleString('tr-TR',Object.assign({timeZone:'Europe/Istanbul'},o||{day:'2-digit',month:'2-digit',hour:'2-digit',minute:'2-digit'})):'–';
const esc=s=>String(s??'').replace(/[&<>"]/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[c]));
const CAT=D.cat||[];const GROUPS=[],GI={};CAT.forEach(([id,g,n],k)=>{if(!(g in GI)){GI[g]=GROUPS.length;GROUPS.push({g,it:[]})}GROUPS[GI[g]].it.push([k,id,n])});
const OPEN=new Set(['Maç Sonucu','Çifte Şans','Alt/Üst','Karşılıklı Gol','İlk Yarı / Maç Sonucu','Korner Sayısı Alt/Üst','Sarı Kart Alt/Üst']);
let tab='today',lg='',flt='',q='',eng={};
const st=D.status||{};
document.getElementById('meta').textContent=`${trt(D.generated)} · Odds API kalan ${st.odds_left??'?'} · API-Football ${st.af_used??0}/100`;
const hasP=x=>x&&x['1']!=null;
const engOf=r=>{const k=eng[r.id];if(k==='m1'&&hasP(r.m1))return 'm1';if(k==='pro'&&hasP(r.pro))return 'pro';return hasP(r.pro)?'pro':'m1'};
const prim=r=>engOf(r)==='pro'?r.pro:r.m1;
const primName=r=>engOf(r)==='pro'?'PRO':'Motor 1';
function engBar(r){if(!(hasP(r.pro)&&hasP(r.m1)))return '';const k=engOf(r);
 return `<span class="stg">${[['pro','PRO'],['m1','Motor 1']].map(([e,n])=>`<button class="${k===e?'on':''}" onclick="event.stopPropagation();eng['${esc(r.id)}']='${e}';render(true)">${n}</button>`).join('')}</span>`}
function relRow(r){if(engOf(r)!=='pro'||!D.cal)return '';const p=r.pro;const C=D.cal;
 const look=(k,v)=>{const b=(C[k]||[]).find(x=>v!=null&&v>=x.lo&&v<x.hi);return b?`%${Math.round(v*100)} → geçmişte <b class="${Math.abs(b.act-b.pred)>.04?'miss':'hit'}">%${Math.round(b.act*100)}</b> <span class="mu">(${b.n})</span>`:null};
 const fv=Math.max(p['1']||0,p['X']||0,p['2']||0);
 const it=[['Favori',look('fav',fv)],['2.5 Üst',look('o25',p.o25)],['KG Var',look('btts',p.btts)],['Korner 9.5 Ü',look('c95',p.c95)],['Sarı 4.5 Ü',look('y45r',p.y45)]].filter(x=>x[1]);
 return it.length?`<div class="kv"><span>Geçmiş isabet (PRO bu aralıkta)</span><b class="sm">${it.map(([n,v])=>n+' '+v).join(' · ')}</b></div>`:''}
function cautBox(r){const c=r.pro&&r.pro.caut;if(!c||!c.length)return '';const lv=r.pro.cc||'';
 return `<div class="note"><b class="${lv==='iyi'?'hit':lv==='orta'?'':'miss'}">Kart / faul / korner güveni: ${esc(lv)}</b><ul style="margin:4px 0 0 16px;padding:0">${c.map(x=>`<li>${esc(x)}</li>`).join('')}</ul></div>`}
const SEL={};const STN={A:'İlk 11 öncesi',B:'İlk 11 sonrası',K:'Defter kaydı',N:'Güncel'};
function view(r){const k=SEL[r.id]&&r.st[SEL[r.id]]?SEL[r.id]:r.def;return Object.assign({},r,r.st[k]||{},{_k:k})}
function stageBar(r){const ks=['A','B'].filter(k=>r.st[k]);if(!ks.length||(!r.st.A&&!r.st.B))return '';
 const t=k=>r.st[k]&&r.st[k].at?' '+trt(r.st[k].at,{hour:'2-digit',minute:'2-digit'}):'';
 return `<span class="stg">${['A','B'].map(k=>`<button class="${r._k===k?'on':''}" ${r.st[k]?'':'disabled'} title="${r.st[k]?'Son güncelleme'+t(k):'Bu aşama yok'}" onclick="event.stopPropagation();SEL['${esc(r.id)}']='${k}';render(true)">${STN[k]}${r.st[k]?'<span class=mu>'+t(k)+'</span>':''}</button>`).join('')}</span>`}
function frozenTag(r){const now=Date.now(),ko=Date.parse(r.ko);if(now<ko)return '';
 return r.late?'<span class="tag warn">maç öncesi kayıt yok (sistem kapalıydı)</span>':`<span class="tag">maç önü verisi donduruldu: ${STN[r._k]||''}</span>`}
function status(r){const now=Date.now(),ko=Date.parse(r.ko);if(now<ko)return '';return now<ko+2*3600e3?'<span class="tag live">● Başladı</span>':'<span class="tag">Bitti</span>'}
function bar(p,hit){if(!p||p['1']==null)return '<div class="bar"></div>';const s=(p['1']||0)+(p['X']||0)+(p['2']||0)||1;
 const w=k=>(p[k]||0)/s*100;return `<div class="bar">${['1','X','2'].map(k=>`<i class="${k==='1'?'b1':k==='X'?'bx':'b2'}" style="width:${w(k)}%;${hit===k?'box-shadow:inset 0 0 0 2px #fff':''}"></i>`).join('')}</div>`}
function labs(p){return `<div class="lab mono"><span class="h">1: ${pct(p&&p['1'])}</span><span class="x">X: ${pct(p&&p['X'])}</span><span class="a">2: ${pct(p&&p['2'])}</span></div>`}
function cmpLine(r){const o=[];if(r.pro&&r.pro['1']!=null&&r.m1)o.push(`Motor 1 ${pct(r.m1['1'])}/${pct(r.m1['X'])}/${pct(r.m1['2'])}`);
 if(r.mkt&&r.mkt['1']!=null)o.push(`Piyasa ${pct(r.mkt['1'])}/${pct(r.mkt['X'])}/${pct(r.mkt['2'])}`);return o.length?`<div class="cmp mono">${primName(r)} gösteriliyor · ${o.join(' · ')}</div>`:''}
function chip(lbl,v,thr,res){const hi=thr!=null&&v!=null&&v>=thr;return `<div class="chip ${hi?'hi':''} ${res===1?'ok':res===0?'no':''}"><span>${lbl}</span><b class="mono">${typeof v==='number'&&v<=1?pct(v):(v??'–')}</b>${res===1?' <span class="hit">✓</span>':res===0?' <span class="miss">✗</span>':''}</div>`}
// --- iddaa pazar dokumu (vektor: katalog sirasinda binde olasilik)
function iddaa(id,r){const e=r.e||{};const have=['pro','m1'].filter(k=>e[k]);if(!have.length)return '';
 const cur=eng[id]&&e[eng[id]]?eng[id]:(e[engOf(r)]?engOf(r):have[0]);const v=e[cur],rs=r.r;const LN=/_(\d+\.5)_[OU]$/;
 const P=k=>v[k]<0?null:v[k]/1000,R=k=>rs?rs[k]:-1;
 let ok=0,tot=0,h='';
 GROUPS.forEach(G=>{const it=G.it.filter(([k])=>v[k]>=0);if(!it.length)return;const best=new Set();let sum;
  const lines=new Set(it.map(([,mid])=>(mid.match(LN)||[])[1]));
  if(it.every(([,mid])=>LN.test(mid))&&lines.size>1){const L={};it.forEach(x=>{const l=x[1].match(LN)[1];(L[l]=L[l]||[]).push(x)});let key=null,d=9;
   Object.entries(L).forEach(([l,xs])=>{best.add(xs.reduce((a,b)=>P(b[0])>P(a[0])?b:a)[0]);const o=xs.find(x=>x[1].endsWith('_O'));if(o&&Math.abs(P(o[0])-.5)<d){d=Math.abs(P(o[0])-.5);key=l}});
   const xs=L[key]||[];const b=xs.reduce((a,c)=>P(c[0])>P(a[0])?c:a,xs[0]);sum=`denge ${key}: ${xs.map(x=>`${esc(x[2])} ${pct(P(x[0]))}`).join(' / ')}${b&&R(b[0])>=0?(R(b[0])?' <span class="hit">✓</span>':' <span class="miss">✗</span>'):''}`;
  }else{const b=it.reduce((a,c)=>P(c[0])>P(a[0])?c:a);best.add(b[0]);sum=`en olası ${esc(b[2])} ${pct(P(b[0]))}${R(b[0])>=0?(R(b[0])?' <span class="hit">✓</span>':' <span class="miss">✗</span>'):''}`}
  it.forEach(([k])=>{if(best.has(k)&&R(k)>=0){tot++;if(R(k))ok++}});
  h+=`<details ${OPEN.has(G.g)?'open':''}><summary>${esc(G.g)} <span class="sm mu">· ${sum}</span></summary><div class="opts">`+
   it.map(([k,mid,n])=>`<div class="opt mono ${best.has(k)?'best':''} ${R(k)===1?'ok':R(k)===0?'no':''}"><small>${esc(n)}</small><b>${pct(P(k))}</b>${R(k)===1?' ✓':''}</div>`).join('')+'</div></details>'});
 const btns=have.map(k=>`<button class="btn ${k===cur?'on':''}" onclick="event.stopPropagation();eng['${esc(id)}']='${k}';render(true)">${k==='pro'?'PRO':'Motor 1'}</button>`).join('');
 const s=rs?`<span class="sm mu">favori seçenek tuttu: <b class="hit">${ok}</b>/${tot}</span>`:'';
 return `<div class="mk"><div class="mkh"><h4>TÜM İDDAA PAZARLARI</h4><div class="row">${s}${btns}</div></div><div class="idd">${h}</div>
  <div class="note">Mavi çerçeve: gruptaki (Alt/Üst'te her çizgideki) en olası seçenek${rs?' · yeşil: gerçekleşen':''}. Motor 1 pazarları onun gol/korner/kart ortalamalarından türetilir.</div></div>`}
function luTxt(s){if(!s)return '<span class="mu">–</span>';if(!s.ok)return `<span class="mu">açıklandı (oyuncu verisi yetersiz, kapsama ${pct(s.coverage)})</span>`;
 return `${esc(s.formation||'')} · hücum gücü ${f2(s.att_ratio)}${s.xg_ratio!=null?` · xG katkısı ×${f2(s.xg_ratio)}`:''}${s.xi_rating!=null?` · reyting ${(+s.xi_rating).toFixed(2)} (düzenli ${(+s.reg_rating).toFixed(2)})`:''}${s.foul_ratio!=null?` · faul eğilimi ×${f2(s.foul_ratio)}`:''} · eksik düzenli ${s.missing_regulars}${(s.missing_names||[]).length?' ('+esc(s.missing_names.join(', '))+')':''}${s.gk_changed?' · <span class="miss">kaleci değişti</span>':''}`}
function scores(p){const t=(p&&p.top)||[];if(!t.length)return '<span class="mu">–</span>';
 return `<div class="tiles">${t.slice(0,6).map(([s,v])=>`<div class="tile mono"><b>${esc(String(s).replace('-',' - '))}</b><span>${pct(v)}</span></div>`).join('')}</div>`}
function todayCard(r){const p=prim(r)||{},xg=p.xg||[];const tot=xg[0]!=null?xg[0]+xg[1]:null;
 const conf=r.conf==='HIGH'?'YÜKSEK VERİ':r.conf==='MEDIUM'?'ORTA VERİ':r.conf?'DÜŞÜK VERİ':'';
 const proMsg=!r.inpro?'Bu lig PRO kapsamında değil':'PRO tahmini henüz yok (pipeline.log → "PRO motor" satırına bak)';
 return `<div class="card" id="c_${esc(r.id)}"><div class="ch"><span class="tag t mono">${esc(r.t||'')} TRT</span><span class="tag lg">${esc(r.c)}</span><span class="sm mu">${esc(r.cn||'')}</span>${conf?`<span class="tag conf">${conf}</span>`:''}${status(r)}${r.logged?'<span class="tag ok">deftere kaydedildi</span>':''}${r.pro&&r.pro.late?'<span class="tag">PRO maç başladıktan sonra hesaplandı</span>':''}${r.pro&&r.pro.deg?'<span class="tag warn">PRO: lig verisi yok, yalnız Elo</span>':''}${frozenTag(r)}${engBar(r)}${stageBar(r)}</div>
 <div class="cm" onclick="this.parentNode.classList.toggle('open')">
  <div class="teams"><div class="tm"><b>${esc(r.h)}</b><small class="mono">Elo ${r.eh?Math.round(r.eh):'–'}</small></div><span class="vs">VS</span><div class="tm r"><b>${esc(r.a)}</b><small class="mono">Elo ${r.ea?Math.round(r.ea):'–'}</small></div></div>
  <div class="pb"><div class="top"><span>xG beklentisi · ${primName(r)}</span><span class="mono"><b>${f2(xg[0])} - ${f2(xg[1])}</b> (Top. ${f2(tot)})</span></div>${labs(p)}${bar(p)}${cmpLine(r)}</div>
  <div class="chips">${chip('2.5 Üst',p.o25,.58)}${chip('KG Var',p.btts,.58)}${chip('Korner',p.corn!=null?f1(p.corn):null)}</div><div class="chev">⌄</div></div>
 <div class="det"><div class="g3">
  <div class="box"><h4>OLASI SKORLAR</h4>${scores(p)}</div>
  <div class="box"><h4>İY / MS & TOPLAMLAR</h4>
   <div class="kv"><span>İlk yarı (1 / X / 2)</span><b class="mono">${pct(p.ht1)} / ${pct(p.htX)} / ${pct(p.ht2)}</b></div>
   <div class="kv"><span>Alt/Üst: 1.5 Üst · 2.5 Üst · 2.5 Alt</span><b class="mono">${pct(p.o15)} · ${pct(p.o25)} · ${pct(p.u25)}</b></div>
   <div class="kv"><span>Beklenen korner / ${r.pro?'sarı kart':'kart'}</span><b class="mono">${f1(p.corn)} / ${f1(p.card)}</b></div>
   <div class="kv"><span>Korner 9.5 Üst · Sarı 4.5 Üst · Kırmızı</span><b class="mono">${p.c95!=null||p.y45!=null?`${pct(p.c95)} · ${pct(p.y45)} · ${pct(p.red)}`:'<span class="mu">Motor 1 hesaplamıyor</span>'}</b></div>
   ${relRow(r)}
   ${r.m1&&r.m1.htft?`<div class="pills">${r.m1.htft.map(([k,v])=>`<span class="pill mono">${esc(k.replace('X','0'))}: ${pct(v)}</span>`).join('')}</div>`:''}</div>
  <div class="box"><h4>BAĞLAM & NOTLAR</h4>
   <div class="kv"><span>Hakem</span><b>${esc(r.ref||'açıklanmadı')}${r.refm?` <span class="mu mono">×${f2(r.refm)} kart</span>`:''}</b></div>
   ${r.pro&&r.pro.stand?`<div class="kv"><span>Puan durumu ev</span><b class="sm">${esc(r.pro.stand.home||'–')}</b></div><div class="kv"><span>Puan durumu dep</span><b class="sm">${esc(r.pro.stand.away||'–')}</b></div>${(r.pro.ctxa||[]).length?`<div class="note">Sezon sonu etkisi tahmine katıldı: ${r.pro.ctxa.map(k=>k==='yellow'?'sarı kart':'gol').join(', ')} (geriye dönük testte kanıtlandı)</div>`:''}`:''}
   ${r.pro&&r.pro.us&&(r.pro.us.home||r.pro.us.away)?`<div class="kv"><span>xG / pres ev</span><b class="sm">${esc(r.pro.us.home||'–')}</b></div><div class="kv"><span>xG / pres dep</span><b class="sm">${esc(r.pro.us.away||'–')}</b></div>${(r.pro.usa||[]).length?`<div class="note">Understat verisi tahmine katıldı: ${r.pro.usa.map(k=>({goals:'gol',corners:'korner',yellow:'sarı kart',fouls:'faul'})[k]).join(', ')} (geriye dönük testte kanıtlandı)</div>`:''}`:''}
   ${r.pro&&r.pro.fat?`<div class="kv"><span>Takvim ev</span><b class="sm">${esc(r.pro.fat.home||'–')}</b></div><div class="kv"><span>Takvim dep</span><b class="sm">${esc(r.pro.fat.away||'–')}</b></div>${(r.pro.fata||[]).length?`<div class="note">Yorgunluk tahmine katıldı: ${r.pro.fata.map(k=>({goals:'gol',corners:'korner',yellow:'sarı kart',fouls:'faul'})[k]).join(', ')} (geriye dönük testte kanıtlandı)</div>`:''}`:''}
   ${r.pro&&r.pro.sty?`<div class="kv"><span>Stil ev</span><b class="sm">${esc(r.pro.sty.home||'–')}</b></div><div class="kv"><span>Stil dep</span><b class="sm">${esc(r.pro.sty.away||'–')}</b></div>${(r.pro.stya||[]).length?`<div class="note">Stil eşleşmesi tahmine katıldı: ${r.pro.stya.map(k=>({goals:'gol',corners:'korner',yellow:'sarı kart',fouls:'faul'})[k]).join(', ')} (geriye dönük testte kanıtlandı)</div>`:''}`:''}
   <div class="kv"><span>İlk 11 ev</span><b class="sm">${luTxt(r.lu&&r.lu.home)}</b></div>
   <div class="kv"><span>İlk 11 dep</span><b class="sm">${luTxt(r.lu&&r.lu.away)}</b></div>
   <div class="kv"><span>Oran</span><b class="mono sm">${r.mkt?`${r.mkt.odds.map(f2).join(' / ')} <span class="mu">(${esc(r.mkt.src||'')}, ${trt(r.mkt.upd)})</span>`:'<span class="mu">yok</span>'}</b></div>
   <div style="margin-top:8px">${[['PRO',r.pro],['Motor 1',r.m1],['Piyasa',r.mkt]].map(([n,x])=>`<div class="mini"><span class="mu">${n}</span>${x&&x['1']!=null?bar(x):'<span class="mu sm">'+(n==='PRO'?proMsg:'yok')+'</span>'}<span class="mono sm">${x&&x['1']!=null?pct(x['1'])+' '+pct(x['X'])+' '+pct(x['2']):''}</span></div>`).join('')}</div>
   ${r.pro&&r.pro.src?`<div class="note">PRO kaynağı: ${esc(r.pro.src)}${r.pro.lvl?' · veri: '+esc(r.pro.lvl):''}</div>`:''}${r.pro&&r.pro.note?`<div class="note">${esc(r.pro.note)}</div>`:''}
   ${r.val?`<div class="note">Motor 1 değer sinyali: ${esc(r.val)} — karne doğrulayana kadar güvenme.</div>`:''}${cautBox(r)}</div>
 </div>${iddaa(r.id,r)}</div></div>`}
function histCard(r){const x=r.res,done=x&&x.hg!=null;const y=done?(x.hg>x.ag?'1':x.hg==x.ag?'X':'2'):null;
 const p=prim(r);const fav=p&&p['1']!=null?['1','X','2'].reduce((a,b)=>p[b]>p[a]?b:a):null;
 const o25=done?(x.hg+x.ag>2.5?1:0):null,kg=done?(x.hg>0&&x.ag>0?1:0):null;
 const c95=done&&x.hc!=null?(x.hc+x.ac>9.5?1:0):null;
 const fv=(pp)=>{if(!pp||pp['1']==null||!y)return '';const f=['1','X','2'].reduce((a,b)=>pp[b]>pp[a]?b:a);return f===y?' <span class="hit">✓</span>':' <span class="miss">✗</span>'};
 const lines=[['PRO',r.pro],['Motor 1',r.m1],['Piyasa',r.mkt]].filter(([,v])=>v&&v['1']!=null);
 return `<div class="card" id="h_${esc(r.id)}"><div class="ch"><span class="tag t mono">${trt(r.ko,{hour:'2-digit',minute:'2-digit'})}</span><span class="tag lg">${esc(r.c)}</span>${r.fresh===false?'<span class="tag">toplu (eski) oranla</span>':''}${r.logged?'<span class="tag ok">defterde</span>':''}${r._k==='K'?'<span class="tag">defter kaydı (aşama verisi yok)</span>':''}${r.late?'<span class="tag warn">maç öncesi kayıt yok</span>':''}${r.ref&&r.ref!=='-'?`<span class="sm mu">Hakem: ${esc(r.ref)}</span>`:''}${engBar(r)}${stageBar(r)}</div>
 <div class="cm" onclick="this.parentNode.classList.toggle('open')">
  <div class="teams"><div class="tm"><b>${esc(r.h)}</b></div>${done?`<span class="score mono">${x.hg} - ${x.ag}</span>`:'<span class="vs">bekleniyor</span>'}<div class="tm r"><b>${esc(r.a)}</b></div></div>
  <div class="pb"><div class="top"><span>${STN[r._k]||'Maç öncesi'} · ${primName(r)}</span>${done&&x.hthg!=null?`<span class="mono">İY ${x.hthg}-${x.htag}</span>`:''}</div>${labs(p)}${bar(p,y)}
   <div class="cmp mono">${lines.map(([n,v])=>`${n} ${pct(v['1'])}/${pct(v['X'])}/${pct(v['2'])}${fv(v)}`).join(' · ')}</div></div>
  <div class="chips">${chip('2.5 Üst',p&&p.o25,null,o25)}${chip('KG Var',p&&p.btts,null,kg)}${chip('Korner',done&&x.hc!=null?x.hc+x.ac:null,null,null)}</div><div class="chev">⌄</div></div>
 <div class="det">${iddaa(r.id,r)||'<div class="mu sm">Bu maç için pazar dökümü yok.</div>'}</div></div>`}
function keep(r){if(lg&&r.c!==lg)return false;if(q&&!(r.h+' '+r.a+' '+r.c).toLowerCase().includes(q.toLowerCase()))return false;
 if(tab==='today'&&flt){const p=prim(r)||{};const xg=p.xg||[];if(flt==='o25'&&!(p.o25>=.58))return false;if(flt==='kg'&&!(p.btts>=.58))return false;if(flt==='xg'&&!((xg[0]||0)+(xg[1]||0)>=3))return false}return true}
function filters(list){const cs=[...new Set(list.map(r=>r.c))].sort();
 const f=tab==='today'?[['','Tümü'],['o25','2.5 Üst ≥58%'],['kg','KG Var ≥58%'],['xg','Yüksek xG ≥3.00']].map(([k,n])=>`<button class="btn ${flt===k?'on':''}" data-f="${k}">${n}</button>`).join(''):'';
 document.getElementById('filters').innerHTML=f+'<span style="flex:1"></span>'+[['','TÜM LİGLER'],...cs.map(c=>[c,c])].map(([c,n])=>`<button class="btn ${lg===c?'on':''}" data-l="${c}">${n}</button>`).join('');
 document.querySelectorAll('[data-f]').forEach(b=>b.onclick=()=>{flt=b.dataset.f;render()});document.querySelectorAll('[data-l]').forEach(b=>b.onclick=()=>{lg=b.dataset.l;render()})}
function renderToday(){const L=D.today.map(view).filter(keep);const ps=L.map(prim).filter(Boolean);
 const xg=ps.map(p=>(p.xg||[])[0]!=null?p.xg[0]+p.xg[1]:null).filter(v=>v!=null);
 const stats=`<div class="stats"><div class="stat"><span>Listelenen maç</span><b class="mono">${L.length}</b></div><div class="stat"><span>Ort. toplam xG</span><b class="mono" style="color:var(--a2)">${xg.length?(xg.reduce((a,b)=>a+b,0)/xg.length).toFixed(2):'–'}</b></div>
 <div class="stat"><span>2.5 Üst sinyal (≥58%)</span><b class="mono" style="color:var(--ac)">${ps.filter(p=>p.o25>=.58).length}</b></div><div class="stat"><span>KG Var sinyal (≥58%)</span><b class="mono" style="color:var(--wa)">${ps.filter(p=>p.btts>=.58).length}</b></div></div>`;
 return stats+(L.length?L.map(todayCard).join(''):'<div class="empty">Bu filtreye uyan maç yok.</div>')}
const HD=Object.assign({},D.hist||{}),LOADING=new Set(),OPEND=new Set((D.days||[]).slice(0,3).map(x=>x.d));
function loadDay(d){if(HD[d]||LOADING.has(d)||!location.protocol.startsWith('http'))return;LOADING.add(d);
 fetch('data/'+d+'.json?t='+Date.now(),{cache:'no-store'}).then(r=>r.json()).then(j=>{HD[d]=j.rows;LOADING.delete(d);if(tab==='hist')render(true)}).catch(()=>{LOADING.delete(d);HD[d]=null;if(tab==='hist')render(true)})}
function histRows(){return Object.values(HD).filter(Boolean).flat()}
function renderHist(){const days=D.days||[];if(!days.length)return '<div class="empty">Henüz geçmiş yok. Maç başladıktan sonra burada görünür.</div>';
 return days.map(({d,n,done})=>{const lbl=new Date(d+'T12:00:00Z').toLocaleDateString('tr-TR',{day:'2-digit',month:'long',weekday:'long'});
  const open=OPEND.has(d);if(open)loadDay(d);
  const rs=(HD[d]||[]).map(view).filter(keep);const dn=rs.filter(r=>r.res&&r.res.hg!=null);
  const rate=(k)=>{let c=0,h=0;dn.forEach(r=>{const v=r[k];if(!v||v['1']==null)return;const y=r.res.hg>r.res.ag?'1':r.res.hg==r.res.ag?'X':'2';c++;if(['1','X','2'].reduce((a,b)=>v[b]>v[a]?b:a)===y)h++});return c?`${k==='m1'?'Motor 1':k==='pro'?'PRO':'Piyasa'} ${h}/${c}`:''};
  const head=`<div class="day" style="cursor:pointer" onclick="OPEND.has('${d}')?OPEND.delete('${d}'):OPEND.add('${d}');render(true)"><b>${open?'▾':'▸'} ${esc(lbl)}</b><span class="sm mu mono">${n} maç · sonuçlanan ${done}${open&&dn.length?' · favori tuttu: '+['pro','m1','mkt'].map(rate).filter(Boolean).join(' · '):''}</span></div>`;
  if(!open)return head;
  if(HD[d]===undefined)return head+'<div class="empty">yükleniyor…</div>';
  if(HD[d]===null)return head+'<div class="empty">Bu gün yüklenemedi (panel dosyadan açıldıysa yalnız son gün görünür).</div>';
  return head+(rs.length?rs.map(histCard).join(''):'<div class="empty sm">Bu filtreye uyan maç yok.</div>')}).join('')+
  '<p class="sm mu">Her kartta "İlk 11 öncesi / İlk 11 sonrası" arasında geçiş yapabilirsin; maç başladıktan sonra bu kayıtlar değişmez. Karta tıkla: tüm iddaa pazarlarında maç öncesi olasılık ve sonuç.</p>'}
const HELP=`<div class="help" style="margin-top:14px">
<h3>İki motor</h3>
<table><tr><th></th><th>Motor 1 (sim_engine, Gemini'den gelen)</th><th>PRO (match_simulator_pro)</th></tr>
<tr><td>Gol modeli</td><td>Bu sezonun maçlarından gol/xG ortalamaları + Elo, Monte Carlo simülasyon</td><td>Dixon-Coles: 3 sezon, yakın maçlara daha çok ağırlık, rakip gücüne göre düzeltilmiş; %20 ClubElo</td></tr>
<tr><td>İlk 11</td><td>Kullanır (kadro etkisi, karne anlamlı bulana kadar kapalı)</td><td>Kullanmaz</td></tr>
<tr><td>Hakem</td><td>Kayıt olarak tutar</td><td>Kart çarpanı olarak kullanır (geçmiş verisi olan liglerde)</td></tr>
<tr><td>Korner / kart</td><td>Yalnız toplam ortalama</td><td>Takım bazında ev/deplasman katsayısı + Negatif Binom dağılım</td></tr>
<tr><td>Piyasa oranı</td><td>Değer sinyali için karşılaştırır</td><td>Hiç kullanmaz (bağımsız görüş)</td></tr>
<tr><td>Kupa maçı</td><td>Elo + varsayılanlar</td><td>Elo farkı + takımın kendi ligindeki gol ortamı; korner/kart kendi liginden</td></tr>
<tr><td>Bilinen zayıflık</td><td>xG ölçek hatası gol beklentisini ~%25 şişiriyor (düzeltilmedi)</td><td>Lig verisi inemezse yalnız Elo'ya düşer (kırmızı etiket)</td></tr></table>
<p class="sm mu">Hangisinin daha iyi olduğunu tek maç değil, Karne sekmesindeki log-loss / Brier ölçüleri söyler (yaklaşık 150+ maçtan sonra anlamlı).</p>
<h3>Kart üstü etiketler</h3><dl>
<dt>23:00 TRT · UECL</dt><dd>Başlama saati (Türkiye) ve lig kodu.</dd>
<dt>YÜKSEK / ORTA / DÜŞÜK VERİ</dt><dd>Motor 1'in o maç için ne kadar veri bulduğu (lig geçmişi, Elo, oran). Doğruluk değil, veri miktarı.</dd>
<dt>● Başladı / Bitti</dt><dd>Saate göre; canlı skor çekilmiyor.</dd>
<dt>deftere kaydedildi</dt><dd>Maçtan ~45 dk önce tahmin değiştirilemez deftere yazıldı; Karne bunu puanlar.</dd>
<dt>İlk 11 öncesi / İlk 11 sonrası</dt><dd>Aynı maçın iki anı. Öncesi: kadro açıklanmadan son hesap. Sonrası: kadro açıklanıp Motor 1 onunla yeniden hesapladıktan sonra. Yanındaki saat son güncelleme. Maç başlayınca ikisi de dondurulur, yenileyince kaybolmaz.</dd>
<dt>maç önü verisi donduruldu</dt><dd>Maç başladı; gösterilen, başlamadan önceki son hesap.</dd>
<dt>PRO maç başladıktan sonra hesaplandı</dt><dd>PRO o maçı ilk kez başladıktan sonra hesapladı; deftere girmez, sadece bilgi.</dd>
<dt>PRO: lig verisi yok, yalnız Elo</dt><dd>Geçmiş maç dosyaları inemedi; PRO yarım çalıştı. Deftere girmez, saatte bir yeniden denenir.</dd>
<dt>toplu (eski) oranla</dt><dd>Defter kaydında oran maç gününden önceki toplu çekimden kaldı (taze değil).</dd></dl>
<h3>Kart içi sayılar</h3><dl>
<dt>xG beklentisi 1.44 - 1.31</dt><dd>Modelin ev ve deplasman için beklediği gol sayısı. Top. = ikisinin toplamı.</dd>
<dt>1: 39% · X: 27% · 2: 34%</dt><dd>Ev kazanır / berabere / deplasman kazanır olasılığı. Çubuk aynı şeyin çizimi.</dd>
<dt>Elo 1677</dt><dd>ClubElo takım gücü puanı; 100 puan fark ≈ ev sahibi lehine belirgin üstünlük.</dd>
<dt>PRO gösteriliyor · Motor 1 … · Piyasa …</dt><dd>Ana çubuk PRO'yu gösterir (yoksa Motor 1). Diğerleri karşılaştırma. Piyasa = bahis oranlarından marj çıkarılmış olasılık.</dd>
<dt>2.5 Üst / KG Var / Korner rozeti</dt><dd>Toplam 3+ gol, iki takım da gol atar, beklenen korner. %58 ve üstü yeşil yanar.</dd>
<dt>Olası skorlar</dt><dd>En olası 5-6 skor ve olasılığı. En olası skor bile genelde %10-13'tür.</dd>
<dt>1/1: 26% · 0/X…</dt><dd>İlk yarı / maç sonu. 1 = ev, 0 veya X = beraberlik, 2 = deplasman. "0/1": ilk yarı berabere, maçı ev kazanır.</dd>
<dt>İlk 11 satırı</dt><dd>Hücum gücü: sahadaki 11'in gol+asist katkısı / düzenli 11'inki (1.00 = tam kadro). xG katkısı: aynısı Understat npxG+xA ile (5 büyük lig; şansa daha az bağlı). Reyting: sahadaki 11'in ortalama maç reytingi (API-Football) ve düzenli 11'inki. Faul eğilimi: sahadakilerin 90 dk başına faulü / düzenli 11'inki; 1'in üstü daha sert bir 11. Bu ölçüler henüz tahmine katılmıyor; yeterli maç birikince karnede test edilecek.</dd>
<dt>Hakem ×0.93 kart</dt><dd>Hakemin geçmiş maçlarında kart ortalamasının lig ortalamasına oranı (az maçı olan hakem 1'e çekilir).</dd>
<dt>Oran 1.98 / 3.81 / 3.70 (pinnacle, saat)</dt><dd>Kullanılan oran, kaynağı ve çekildiği an.</dd>
<dt>PRO / Motor 1 (kart başlığında)</dt><dd>Bütün kartı (çubuk, skorlar, İY/MS, toplamlar, pazarlar) seçilen motora göre gösterir.</dd>
<dt>Geçmiş isabet (PRO bu aralıkta)</dt><dd>Geriye dönük testte PRO bu yüzde aralığını söylediğinde gerçekte ne oldu. Yeşil: söylediğine yakın; kırmızı: 4 puandan fazla sapmış. Parantezde maç sayısı.</dd>
<dt>xG / pres ev / dep</dt><dd>Understat'tan (yalnız 5 büyük lig) son 10 maçın ortalaması. npxG: penaltısız beklenen gol (üretilen pozisyon kalitesi), npxGA: verilen. deep: rakip ceza sahasının önüne ulaşan pas. PPDA: rakibe bırakılan pas / savunma aksiyonu; düşük = yoğun pres. Tahmine yalnız geriye dönük testte kanıtlanırsa katılır.</dd>
<dt>Takvim ev / dep</dt><dd>Önceki maçtan bu yana kaç gün geçtiği, Avrupa/kupa maçından mı geldiği ve 4 gün içinde Avrupa maçı olup olmadığı (rotasyon riski). Tahmine yalnız geriye dönük testte kanıtlanırsa katılır.</dd>
<dt>Stil ev / dep</dt><dd>Takımın son 20 lig maçındaki şut payı (baskınlık), şut sayısı, isabet oranı, faul, çektiği faul ve korner ortalaması. Stil eşleşmesinin yalnız geriye dönük testte kanıtlanan pazarlara etkisi hesaba katılır; şu an gol.</dd>
<dt>Puan durumu</dt><dd>Maç öncesi sıra ve sezonun son 10 haftasında yarış durumu (üst sıra, düşme hattı, oynayacak şeyi yok). Yalnız geriye dönük testte tahmini iyileştirdiği kanıtlanan kısım hesaba katılır; şu an sarı kart.</dd>
<dt>Kart / faul / korner güveni</dt><dd>İyi / orta / düşük. Hakem açıklanmadıysa, hakemin geçmişi yoksa, hakem etkisi testte kanıtlanmadıysa, bir takımın kart geçmişi yoksa ya da kupa maçıysa düşer. Altındaki maddeler nedenini yazar; düşükse kart/faul yüzdelerine temkinli yaklaş.</dd>
<dt>Motor 1 değer sinyali</dt><dd>Motor 1 olasılığı oranın ima ettiğinden yüksek. Motor 1'in piyasayı yendiği Karne'de kanıtlanana kadar bahis gerekçesi değildir.</dd></dl>
<h3>Tüm iddaa pazarları</h3><dl>
<dt>en olası 1 49%</dt><dd>O pazardaki en yüksek olasılıklı seçenek.</dd>
<dt>denge 2.5: Üst 52% / Alt 48%</dt><dd>Çok çizgili Alt/Üst pazarlarında olasılığı %50'ye en yakın çizgi (en "kararsız" çizgi; bilgi verici olan bu).</dd>
<dt>1 ve 0 / 1 ve 2 / 0 ve 2</dt><dd>Çifte şans: 1X, 12, X2 (iddaa'da beraberlik 0 yazılır).</dd>
<dt>Handikap (0:1)</dt><dd>Deplasmana 1 gol avans verilerek oynanır; (1:0) ev sahibine avans.</dd>
<dt>Mavi çerçeve / yeşil / ✓ ✗</dt><dd>Mavi: modelin favori seçeneği. Geçmişte yeşil: gerçekleşen seçenek; ✓ favori tuttu, ✗ tutmadı.</dd>
<dt>PRO / Motor 1 düğmesi</dt><dd>Pazar dökümünü hangi motorun hesapladığı. Motor 1 korner/kart pazarlarında ev-deplasman payı yaklaşık bölünür.</dd>
<dt>favori seçenek tuttu 56/82</dt><dd>O maçtaki pazarların kaçında modelin favorisi gerçekleşti. Pazarlar birbirine bağlı olduğu için tek maçta yanıltıcıdır.</dd></dl>
<h3>Üst satır</h3><dl>
<dt>Odds API kalan 484</dt><dd>Bu ay kalan oran kredisi (ayın 1'inde 500'e döner).</dd>
<dt>API-Football 10/100</dt><dd>Bugün kullanılan ilk 11/hakem isteği (günlük sınır 100, gece 03:00'te sıfırlanır).</dd></dl></div>`;
function render(keepOpen){const open=keepOpen?[...document.querySelectorAll('.card.open')].map(c=>c.id):[];
 document.querySelectorAll('[data-t]').forEach(b=>b.classList.toggle('on',b.dataset.t===tab));
 if(tab==='rep'){document.getElementById('filters').innerHTML='';document.getElementById('main').innerHTML=`<pre style="margin-top:14px">${esc(D.report)}</pre>`;return}
 if(tab==='help'){document.getElementById('filters').innerHTML='';document.getElementById('main').innerHTML=HELP;return}
 filters(tab==='today'?D.today:histRows());document.getElementById('main').innerHTML=tab==='today'?renderToday():renderHist();
 open.forEach(id=>{const e=document.getElementById(id);if(e)e.classList.add('open')})}
document.querySelectorAll('[data-t]').forEach(b=>b.onclick=()=>{tab=b.dataset.t;lg='';flt='';render()});
document.getElementById('q').oninput=e=>{q=e.target.value;render(true)};
const fresh=()=>location.replace(location.pathname+'?t='+Date.now());document.getElementById('rf').onclick=fresh;
const loadedAt=Date.now();document.addEventListener('visibilitychange',()=>{if(document.visibilityState==='visible'&&Date.now()-loadedAt>60e3)fresh()});
setTimeout(fresh,5*60*1000);render();
if('serviceWorker' in navigator&&location.protocol.startsWith('http'))navigator.serviceWorker.register('sw.js');
</script></body></html>"""

if __name__ == "__main__":
    main()
