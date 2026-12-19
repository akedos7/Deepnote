"""
grade_results.py  -  Sonuc toplama + puanlama (modelin gercek isabeti)

Ne yapar?
  1) history/predictions_log.jsonl icindeki, bitmis ama sonucu girilmemis
     maclarin sonuclarini toplar:
       - Lig maclari: football-data.co.uk sezon CSV'si (skor, ilk yari, korner, kart).
       - Diger maclar (UEFA, kupalar): The Odds API /scores (sadece skor,
         lig basina 2 kredi, en fazla son 3 gun).
     Sonuclar history/results.json'a yazilir.
  2) Puanlar: pazar bazinda Brier + log-loss, modeli kapanis-oncesi piyasayla
     ayni maclarda karsilastirir, kalibrasyon tablosu ve "DEGER" sinyallerinin
     gercek getirisini cikarir.
     -> history/grade_report.txt ve history/graded_matches.csv (Excel'de acilir)

Kullanim:
  python grade_results.py              (topla + raporla)
  python grade_results.py --auto       (son calismadan 12 saat gecmediyse hicbir sey yapmaz;
                                         run_cycle bunu her dongude cagirir)
  python grade_results.py --no-net     (indirme yok, sadece eldeki sonuclarla rapor)
  python grade_results.py --include-cup-et   (ulusal kupa maclarini da puanla, asagidaki nota bak)

Not: Odds API /scores'un uzatma dahil skoru verip vermedigini kesin bilmiyoruz.
Copa del Rey / EFL Cup / DFB-Pokal / Coupe de France tek mac eleme oldugu icin
bu maclar varsayilan olarak puanlamadan HARIC tutulur (sonuc yine kaydedilir).
"""
import argparse
import csv
import io
import json
import math
import os
import re
import sys
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
HIST_DIR = BASE_DIR / "history"
LOG_FILE = HIST_DIR / "predictions_log.jsonl"
RESULTS_FILE = HIST_DIR / "results.json"
STATE_FILE = HIST_DIR / "grade_state.json"
REPORT_FILE = HIST_DIR / "grade_report.txt"
CSV_FILE = HIST_DIR / "graded_matches.csv"
FD_CACHE = HIST_DIR / "fd_cache"
TRT = timezone(timedelta(hours=3))

FD_CODES = {"TSL": "T1", "EPL": "E0", "ELC": "E1", "ENG1": "E2", "ENG2": "E3", "LL": "SP1", "LL2": "SP2",
            "BL1": "D1", "BL2": "D2", "SA": "I1", "SB": "I2", "FL1": "F1"}
NATIONAL_CUPS = {"EFLC", "CDR", "DFBP", "CDF"}
UEFA = {"UCL", "UEL", "UECL"}
FINISH_AFTER_MIN = 150        # baslamadan 150 dk sonra bitmis say
SCORES_MAX_DAYS = 3           # Odds API /scores en fazla 3 gun geriye bakar
AUTO_EVERY_H = 12
EPS = 1e-6

# (anahtar, Turkce ad, olay fonksiyonu) - olay None donerse veri yok demektir
BINARY_MARKETS = [
    ("o15", "1.5 Ust", lambda r: r["hg"] + r["ag"] > 1.5),
    ("o25", "2.5 Ust", lambda r: r["hg"] + r["ag"] > 2.5),
    ("o35", "3.5 Ust", lambda r: r["hg"] + r["ag"] > 3.5),
    ("btts", "KG Var", lambda r: r["hg"] > 0 and r["ag"] > 0),
    ("c95", "Korner 9.5 Ust", lambda r: None if r.get("hc") is None else r["hc"] + r["ac"] > 9.5),
    ("k45", "Kart 4.5 Ust", lambda r: None if r.get("hy") is None else
        (r["hy"] + r["ay"] + (r.get("hr") or 0) + (r.get("ar") or 0)) > 4.5),
    ("c85", "Korner 8.5 Ust", lambda r: None if r.get("hc") is None else r["hc"] + r["ac"] > 8.5),
    ("c105", "Korner 10.5 Ust", lambda r: None if r.get("hc") is None else r["hc"] + r["ac"] > 10.5),
    ("y35", "Sari 3.5 Ust", lambda r: None if r.get("hy") is None else r["hy"] + r["ay"] > 3.5),
    ("y45", "Sari 4.5 Ust", lambda r: None if r.get("hy") is None else r["hy"] + r["ay"] > 4.5),
    ("red", "Kirmizi var", lambda r: None if r.get("hr") is None else (r["hr"] + r["ar"]) > 0),
]


# ----------------------------------------------------------------- yardimcilar
def load_dotenv(path):
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and not os.getenv(k):
            os.environ[k] = v


def parse_utc(s):
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return None


def read_json(path, default):
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except ValueError:
        return default


def write_json_atomic(path, payload):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def http_get(url, timeout=25):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, dict(r.headers.items()), r.read(), None
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), None, e.read().decode("utf-8", "ignore")[:200]
    except Exception as e:
        return None, {}, None, str(e)


STRIP = {"fc", "cf", "sc", "ac", "afc", "bc", "fk", "sk", "kf", "pfc", "aif", "cd", "ud", "rc", "rcd",
         "sv", "vfb", "vfl", "tsg", "ssc", "as", "club", "de", "the", "and"}


def norm(name):
    s = unicodedata.normalize("NFKD", str(name or "")).encode("ascii", "ignore").decode().lower()
    toks = [t for t in re.sub(r"[^a-z0-9]+", " ", s).split() if t not in STRIP]
    return " ".join(toks)


def name_sim(a, b):
    a, b = norm(a), norm(b)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    sc = SequenceMatcher(None, a, b).ratio()
    ta, tb = set(a.split()), set(b.split())
    if ta and tb and (ta <= tb or tb <= ta):
        sc = max(sc, 0.9)
    elif {t for t in ta if len(t) >= 4} & {t for t in tb if len(t) >= 4}:
        sc = max(sc, 0.75)
    return sc


def season_code(dt):
    y = dt.year % 100
    return f"{y:02d}{(y + 1) % 100:02d}" if dt.month >= 7 else f"{(y - 1) % 100:02d}{y:02d}"


def load_log():
    recs = {}
    if LOG_FILE.exists():
        for ln in LOG_FILE.read_text(encoding="utf-8").splitlines():
            try:
                r = json.loads(ln)
            except ValueError:
                continue
            recs.setdefault(r["match_id"], r)       # ilk kayit gecerli (defter degistirilemez)
    return list(recs.values())


# ------------------------------------------------------------ football-data CSV
def fd_rows(code, season, allow_net):
    FD_CACHE.mkdir(parents=True, exist_ok=True)
    path = FD_CACHE / f"{code}_{season}.csv"
    fresh = path.exists() and (datetime.now().timestamp() - path.stat().st_mtime) < 6 * 3600
    raw = None
    if allow_net and not fresh:
        st, _, body, err = http_get(f"https://www.football-data.co.uk/mmz4281/{season}/{code}.csv")
        if body and not body.lstrip()[:1] == b"<" and b"HomeTeam" in body[:800]:
            path.write_bytes(body)
            raw = body
        else:
            print(f"  [FD] {code} {season}: indirilemedi (status={st} {err or 'HTML/bos yanit'})")
    if raw is None and path.exists():
        raw = path.read_bytes()
    if not raw:
        return []
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    rows = []
    for r in csv.DictReader(io.StringIO(raw.decode("latin-1"))):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        d = None
        for fmt in ("%d/%m/%Y", "%d/%m/%y"):
            try:
                d = datetime.strptime(r.get("Date", ""), fmt).date()
                break
            except ValueError:
                continue
        if d is None or r.get("FTHG", "") == "" or r.get("FTAG", "") == "":
            continue
        num = lambda k: float(r[k]) if r.get(k, "") not in ("",) and _isnum(r[k]) else None
        rows.append({"date": d, "home": r.get("HomeTeam", ""), "away": r.get("AwayTeam", ""),
                     "hg": int(float(r["FTHG"])), "ag": int(float(r["FTAG"])),
                     "hthg": num("HTHG"), "htag": num("HTAG"),
                     "hc": num("HC"), "ac": num("AC"), "hy": num("HY"), "ay": num("AY"),
                     "hr": num("HR"), "ar": num("AR"), "referee": r.get("Referee") or None,
                     "hsh": num("HS"), "ash": num("AS"), "hst": num("HST"), "ast": num("AST"), "hf": num("HF"), "af": num("AF")})
    return rows


def _isnum(s):
    try:
        float(s)
        return True
    except ValueError:
        return False


def match_fd(rec, rows):
    ko = parse_utc(rec["kickoff_utc"])
    cands = [r for r in rows if abs((r["date"] - ko.date()).days) <= 1]
    best, best_sc, second = None, 0.0, 0.0
    for r in cands:
        sh, sa = name_sim(rec["home"], r["home"]), name_sim(rec["away"], r["away"])
        if max(sh, sa) < 0.75 or min(sh, sa) < 0.3:
            continue
        sc = sh + sa
        if sc > best_sc:
            best, best_sc, second = r, sc, best_sc
        elif sc > second:
            second = sc
    if best is None or best_sc - second < 0.15:
        return None
    return best


# ------------------------------------------------------------- Odds API /scores
def fetch_scores(sport_key, api_key):
    url = (f"https://api.the-odds-api.com/v4/sports/{sport_key}/scores/"
           f"?apiKey={api_key}&daysFrom={SCORES_MAX_DAYS}&dateFormat=iso")
    st, hd, body, err = http_get(url)
    used = next((v for k, v in hd.items() if k.lower() == "x-requests-last"), "?")
    left = next((v for k, v in hd.items() if k.lower() == "x-requests-remaining"), "?")
    if body is None:
        print(f"  [SCORES] {sport_key}: HATA status={st} {err}")
        return [], used, left
    try:
        data = json.loads(body.decode("utf-8"))
    except ValueError:
        print(f"  [SCORES] {sport_key}: JSON degil")
        return [], used, left
    return (data if isinstance(data, list) else []), used, left


def parse_score_event(ev):
    if not ev.get("completed") or not ev.get("scores"):
        return None
    by = {}
    for s in ev["scores"]:
        try:
            by[s.get("name")] = int(float(s.get("score")))
        except (TypeError, ValueError):
            return None
    hg, ag = by.get(ev.get("home_team")), by.get(ev.get("away_team"))
    if hg is None or ag is None:
        return None
    return {"hg": hg, "ag": ag}


# ------------------------------------------------------------------- toplama
def collect(recs, results, allow_net, now, include_cup_et=False):
    pending = [r for r in recs if r["match_id"] not in results
               and (now - parse_utc(r["kickoff_utc"])).total_seconds() / 60 > FINISH_AFTER_MIN]
    if not pending:
        print("Sonucu beklenen mac yok.")
        return 0
    print(f"Sonucu beklenen mac: {len(pending)}")
    added = 0

    # 1) football-data
    by_lg = {}
    for r in pending:
        if r.get("competition") in FD_CODES:
            by_lg.setdefault((FD_CODES[r["competition"]], season_code(parse_utc(r["kickoff_utc"]))), []).append(r)
    for (code, season), items in by_lg.items():
        rows = fd_rows(code, season, allow_net)
        hit = 0
        for r in items:
            m = match_fd(r, rows)
            if m:
                res = {k: m.get(k) for k in ("hg", "ag", "hthg", "htag", "hc", "ac", "hy", "ay", "hr", "ar", "referee", "hsh", "ash", "hst", "ast", "hf", "af")}
                res.update(source="football-data", matched_as=f"{m['home']} - {m['away']}",
                           graded_at_utc=now.isoformat().replace("+00:00", "Z"))
                results[r["match_id"]] = res
                hit += 1
        added += hit
        print(f"  [FD] {code} {season}: {hit}/{len(items)} mac eslesti "
              f"(football-data genelde 1-3 gun gecikmeli guncellenir)")

    # 1b) API-Football mac sonu ozeti (fetch_lineups yazar; kredi harcamaz, ilk yari + korner/kart da var)
    afres = read_json(BASE_DIR / "history" / "af_results.json", {})
    hit = 0
    for r in pending:
        a = afres.get(r["match_id"])
        if r["match_id"] in results or not a or a.get("hg") is None:
            continue
        res = {k: a.get(k) for k in ("hg", "ag", "hthg", "htag", "hc", "ac", "hy", "ay", "hr", "ar", "hsh", "ash", "hst", "ast", "hf", "af", "gm", "hy1", "ay1")}
        res.update(source="api_football", graded_at_utc=now.isoformat().replace("+00:00", "Z"))
        results[r["match_id"]] = res
        hit += 1
    if hit:
        added += hit
        print(f"  [AF] {hit} mac API-Football mac sonu verisinden puanlandi")

    # 2) Odds API /scores (geri kalanlar)
    rest = [r for r in pending if r["match_id"] not in results]
    api_key = os.getenv("ODDS_API_KEY", "").strip()
    recent = [r for r in rest if (now - parse_utc(r["kickoff_utc"])).days < SCORES_MAX_DAYS and r.get("sport_key")
              and (include_cup_et or r.get("competition") not in NATIONAL_CUPS)]   # puanlanmayacaksa kredi harcama
    if recent and allow_net and api_key:
        for sk in sorted({r["sport_key"] for r in recent}):
            # Kredi tasarrufu: bu turnuvada hala oynanan/oynanacak (defterde, bitmemis) mac varsa bekle;
            # tek cagriyla hepsini al. En eski bekleyen 2 gunu gectiyse yine de cek (3 gun siniri).
            unfinished = [r for r in recs if r.get("sport_key") == sk and r["match_id"] not in results
                          and 0 <= -(now - parse_utc(r["kickoff_utc"])).total_seconds() / 60 + FINISH_AFTER_MIN]
            oldest_h = max((now - parse_utc(r["kickoff_utc"])).total_seconds() / 3600
                           for r in recent if r["sport_key"] == sk)
            if unfinished and oldest_h < 48:
                print(f"  [SCORES] {sk}: {len(unfinished)} mac henuz bitmedi, sonraki calismada tek seferde alinacak")
                continue
            data, used, left = fetch_scores(sk, api_key)
            by_id = {ev.get("id"): ev for ev in data}
            hit = 0
            for r in (x for x in recent if x["sport_key"] == sk):
                ev = by_id.get(r.get("odds_event_id"))
                if ev is None:
                    ev = next((e for e in data if name_sim(e.get("home_team"), r["home"]) > 0.9
                               and name_sim(e.get("away_team"), r["away"]) > 0.9), None)
                sc = parse_score_event(ev) if ev else None
                if sc:
                    sc.update(source="odds_api_scores", graded_at_utc=now.isoformat().replace("+00:00", "Z"))
                    results[r["match_id"]] = sc
                    hit += 1
            added += hit
            print(f"  [SCORES] {sk}: {hit} sonuc | maliyet {used} | kalan kredi {left}")
    elif recent and not api_key:
        print("  [SCORES] ODDS_API_KEY yok, kupa/UEFA sonuclari alinamadi.")

    stale = [r for r in pending if r["match_id"] not in results
             and (now - parse_utc(r["kickoff_utc"])).days >= SCORES_MAX_DAYS and r.get("competition") not in FD_CODES]
    if stale:
        print(f"  UYARI: {len(stale)} mac 3 gunden eski ve ligi football-data'da yok; sonuc artik otomatik alinamaz.")
        print("         Elle eklemek icin history/manual_results.csv kullan (match_id,hg,ag).")
    return added


def enrich_from_af(results):
    """Odds API /scores yalniz skor verir; eksik ilk yari / korner / kart alanlarini API-Football ozetinden doldur."""
    afres = read_json(BASE_DIR / "history" / "af_results.json", {})
    n = 0
    for mid, a in afres.items():
        r = results.get(mid)
        if not r or a.get("hg") is None or (r.get("hg"), r.get("ag")) != (a["hg"], a["ag"]):
            continue
        ch = False
        for k in ("hthg", "htag", "hc", "ac", "hy", "ay", "hr", "ar", "hsh", "ash", "hst", "ast", "hf", "af", "gm", "hy1", "ay1"):
            if r.get(k) is None and a.get(k) is not None:
                r[k] = a[k]
                ch = True
        if ch:
            r["enriched"] = "api_football"
            n += 1
    return n


def merge_manual(results):
    p = HIST_DIR / "manual_results.csv"
    if not p.exists():
        return
    for r in csv.DictReader(io.StringIO(p.read_text(encoding="utf-8-sig"))):
        try:
            results[r["match_id"].strip()] = {"hg": int(r["hg"]), "ag": int(r["ag"]), "source": "manual"}
        except (KeyError, ValueError):
            continue


# ------------------------------------------------------------------ puanlama
def ll_bin(p, y):
    p = min(1 - EPS, max(EPS, p))
    return -math.log(p if y else 1 - p)


def brier_bin(p, y):
    return (p - (1.0 if y else 0.0)) ** 2


def mean_se(xs):
    n = len(xs)
    if n == 0:
        return None, None
    m = sum(xs) / n
    if n < 2:
        return m, None
    v = sum((x - m) ** 2 for x in xs) / (n - 1)
    return m, math.sqrt(v / n)


def norm3(d):
    if not d or any(not isinstance(d.get(k), (int, float)) for k in ("1", "X", "2")):
        return None
    s = d["1"] + d["X"] + d["2"]
    return {k: d[k] / s for k in ("1", "X", "2")} if s > 0 else None


def verdict(diffs, n_min):
    m, se = mean_se(diffs)
    if m is None:
        return "-"
    if len(diffs) < n_min:
        return f"yetersiz veri (n={len(diffs)}, en az {n_min})"
    if se is None:
        return "-"
    lo, hi = m - 1.96 * se, m + 1.96 * se
    if hi < 0:
        return f"MODEL DAHA IYI (fark {m:+.4f}, %95 aralik {lo:+.4f}..{hi:+.4f})"
    if lo > 0:
        return f"PIYASA DAHA IYI (fark {m:+.4f}, %95 aralik {lo:+.4f}..{hi:+.4f})"
    return f"anlamli fark yok (fark {m:+.4f}, %95 aralik {lo:+.4f}..{hi:+.4f})"


def evaluate(recs, results, include_cup_et, n_min, now):
    graded, excluded = [], 0
    for r in recs:
        res = results.get(r["match_id"])
        if not res:
            continue
        if r.get("competition") in NATIONAL_CUPS and res.get("source") == "odds_api_scores" and not include_cup_et:
            excluded += 1
            continue
        graded.append((r, res))

    L = []
    w = L.append
    w("=" * 78)
    w(f"TAHMIN KARNESI  ({now.astimezone(TRT).strftime('%d.%m.%Y %H:%M')} TRT)")
    w("=" * 78)
    w(f"Defterdeki mac: {len(recs)} | Sonucu olan: {sum(1 for r in recs if r['match_id'] in results)}"
      f" | Puanlanan: {len(graded)} | Haric (ulusal kupa, uzatma riski): {excluded}")
    w("Olcu: log-loss ve Brier -> DUSUK = IYI. 'Fark' = model - piyasa (negatifse model daha iyi).")
    w(f"Karar icin en az {n_min} mac ve %95 guven araligi sifiri dislamali.")
    if not graded:
        w("\nHenuz puanlanacak mac yok. Birkac gun sonra tekrar calistir.")
        return "\n".join(L), [], None

    # ---- 1X2
    SRC = ("model", "pure", "pro", "market")
    names = {"model": "Motor 1: sim_engine", "pure": "Motor 1 saf (piyasasiz)",
             "pro": "Motor 2: PRO (piyasasiz)", "market": "Piyasa (marjsiz)"}
    w("\n--- MAC SONUCU (1X2) ---")
    rows_1x2 = {k: [] for k in SRC}
    pair = {}                                   # (a, b) -> ayni maclardaki log-loss farklari
    hits = {k: [0, 0] for k in SRC}
    by_group = {}
    for r, res in graded:
        y = "1" if res["hg"] > res["ag"] else ("X" if res["hg"] == res["ag"] else "2")
        P = {k: norm3(r.get(k)) for k in SRC}
        LLs = {k: -math.log(max(EPS, p[y])) for k, p in P.items() if p}
        for k, p in P.items():
            if p:
                rows_1x2[k].append((LLs[k], sum((p[j] - (1.0 if j == y else 0.0)) ** 2 for j in p)))
                hits[k][0] += max(p, key=p.get) == y
                hits[k][1] += 1
        for a_, b_ in (("model", "market"), ("pure", "market"), ("pro", "market"), ("pro", "model")):
            if a_ in LLs and b_ in LLs:
                pair.setdefault((a_, b_), []).append(LLs[a_] - LLs[b_])
        if "model" in LLs and "market" in LLs:
            g = "UEFA" if r["competition"] in UEFA else ("Ulusal kupa" if r["competition"] in NATIONAL_CUPS else "Lig")
            by_group.setdefault(g, []).append(LLs["model"] - LLs["market"])
    w(f"{'Kaynak':<26}{'n':>5}{'log-loss':>11}{'Brier':>9}{'favori tuttu':>14}")
    for k in SRC:
        xs = rows_1x2[k]
        if xs:
            w(f"{names[k]:<26}{len(xs):>5}{sum(a for a, _ in xs)/len(xs):>11.4f}{sum(b for _, b in xs)/len(xs):>9.4f}"
              f"{hits[k][0]/hits[k][1]*100:>13.1f}%")
    lab = {("model", "market"): "Motor 1 vs piyasa", ("pure", "market"): "Motor 1 saf vs piyasa",
           ("pro", "market"): "PRO vs piyasa", ("pro", "model"): "PRO vs Motor 1"}
    for key, ds in pair.items():
        w(f"{lab[key]:<22}: {verdict(ds, n_min)}")
    w("(PRO vs Motor 1: negatif fark PRO daha iyi demek. Not: Motor 1 piyasa oranini %35-50 karistirir,")
    w(" PRO hic kullanmaz; adil kiyas icin 'PRO vs Motor 1 saf' satirina da bak.)")
    if ("pure", "market") in pair and ("pro", "market") in pair:
        pp = []
        for r, res in graded:
            y = "1" if res["hg"] > res["ag"] else ("X" if res["hg"] == res["ag"] else "2")
            a_, b_ = norm3(r.get("pro")), norm3(r.get("pure"))
            if a_ and b_:
                pp.append(-math.log(max(EPS, a_[y])) + math.log(max(EPS, b_[y])))
        if pp:
            w(f"{'PRO vs Motor 1 saf':<22}: {verdict(pp, n_min)}")
    for g, ds in sorted(by_group.items()):
        m, _ = mean_se(ds)
        w(f"   Motor 1 - piyasa, {g:<12} n={len(ds):<4} ortalama fark {m:+.4f}")

    # ---- ikili pazarlar
    w("\n--- GOL / KORNER / KART PAZARLARI (log-loss, dusuk = iyi) ---")
    w(f"{'Pazar':<16}{'n':>5}{'Motor1':>9}{'M1 saf':>9}{'PRO':>9}{'Taban':>9}{'Piyasa':>9}  Not")
    for key, label, fn in BINARY_MARKETS:
        ys, LM = [], {k: [] for k in SRC}
        d_mkt, d_pro_mkt = [], []
        for r, res in graded:
            y = fn(res)
            ps = {k: (r.get(k) or {}).get(key) for k in SRC}
            if y is None or all(ps[k] is None for k in ("model", "pro")):
                continue
            ys.append(y)
            for k, pv in ps.items():
                if pv is not None:
                    LM[k].append(ll_bin(pv, y))
            if ps["model"] is not None and ps["market"] is not None:
                d_mkt.append(ll_bin(ps["model"], y) - ll_bin(ps["market"], y))
            if ps["pro"] is not None and ps["market"] is not None:
                d_pro_mkt.append(ll_bin(ps["pro"], y) - ll_bin(ps["market"], y))
        if not ys:
            continue
        base = sum(ys) / len(ys)          # sabit oran (gercekte gorulen siklik) - iyimser taban
        base_ll = sum(ll_bin(base, y) for y in ys) / len(ys)
        avg = lambda xs: f"{sum(xs)/len(xs):.4f}" if xs else "-"
        if d_pro_mkt or d_mkt:
            note = "PRO: " + verdict(d_pro_mkt, n_min) if d_pro_mkt else "M1: " + verdict(d_mkt, n_min)
        elif len(ys) < n_min:
            note = f"yetersiz veri (n={len(ys)})"
        else:
            best = min((k for k in ("model", "pro") if LM[k]), key=lambda k: sum(LM[k]) / len(LM[k]))
            note = f"en iyi: {'PRO' if best == 'pro' else 'Motor 1'}; " + (
                "tabandan iyi" if sum(LM[best]) / len(LM[best]) < base_ll else "tabandan KOTU (bilgi tasimiyor)")
        w(f"{label:<16}{len(ys):>5}{avg(LM['model']):>9}{avg(LM['pure']):>9}{avg(LM['pro']):>9}{base_ll:>9.4f}"
          f"{avg(LM['market']):>9}  {note}")
    w("Taban = her maca ayni olasiligi (orneklemdeki gercek siklik) veren saf tahmin. Bir motor bunu")
    w("gecemiyorsa o pazarda bilgi tasimiyor demektir. 'Kart 4.5' = sari+kirmizi adedi (Motor 1);")
    w("'Sari 4.5' = yalniz sari kart (PRO). Kirmizi kart: PRO'nun 'kirmizi var' olasiligi.")

    # ---- kalibrasyon
    w("\n--- KALIBRASYON (model %X dediginde gercekte ne oldu?) ---")
    bins = [[0, 0.0, 0] for _ in range(10)]
    for r, res in graded:
        mdl = r.get("model") or {}
        y3 = "1" if res["hg"] > res["ag"] else ("X" if res["hg"] == res["ag"] else "2")
        evs = [(mdl.get(k), y3 == k) for k in ("1", "X", "2")]
        evs += [(mdl.get(k), fn(res)) for k, _, fn in BINARY_MARKETS[:4]]
        for p, y in evs:
            if p is None or y is None:
                continue
            b = min(9, int(p * 10))
            bins[b][0] += 1
            bins[b][1] += p
            bins[b][2] += 1 if y else 0
    w(f"{'Aralik':<10}{'n':>6}{'Tahmin':>9}{'Gercek':>9}")
    for i, (n, sp, sy) in enumerate(bins):
        if n:
            flag = "  <- kucuk orneklem" if n < 30 else ""
            w(f"%{i*10:>2}-{i*10+10:<5}{n:>6}{sp/n*100:>8.1f}%{sy/n*100:>8.1f}%{flag}")
    w("(1X2 + 1.5/2.5/3.5 Ust + KG birlikte. Iyi kalibre modelde iki sutun birbirine yakin olur.)")

    # ---- deger sinyalleri
    w("\n--- 'DEGER' SINYALLERI (1 birim sabit bahis, kaydedilen oranla) ---")
    picks = []
    for r, res in graded:
        vp = r.get("value_pick")
        if not vp or not vp.get("odds"):
            continue
        y3 = "1" if res["hg"] > res["ag"] else ("X" if res["hg"] == res["ag"] else "2")
        won = vp["market"].split()[-1] == y3
        picks.append((vp.get("ev_pct") or 0.0, won, float(vp["odds"])))
    if picks:
        for lo, hi, lab in ((0, 5, "EV 0-5%"), (5, 15, "EV 5-15%"), (15, 1e9, "EV 15%+"), (0, 1e9, "TUMU")):
            sub = [p for p in picks if lo <= p[0] < hi]
            if not sub:
                continue
            profit = sum((o - 1) if wn else -1 for _, wn, o in sub)
            exp_hit = sum(1 / o for _, _, o in sub) / len(sub)
            w(f"{lab:<10} n={len(sub):<4} tutan %{sum(wn for _, wn, _ in sub)/len(sub)*100:>5.1f}"
              f" (oranin ima ettigi ~%{exp_hit*100:.1f}) | getiri {profit/len(sub)*100:+.1f}%")
        w("Kucuk orneklemde getiri cok oynaktir; 200-300 sinyalden once sonuc cikarma.")
    else:
        w("Henuz deger sinyali yok.")

    # ---- kaynaga gore
    w("\n--- VERI KAYNAGINA GORE (1X2 model log-loss) ---")
    by_conf = {}
    for r, res in graded:
        p = norm3(r.get("model"))
        if not p:
            continue
        y = "1" if res["hg"] > res["ag"] else ("X" if res["hg"] == res["ag"] else "2")
        by_conf.setdefault(r.get("confidence") or "?", []).append(-math.log(max(EPS, p[y])))
    for c, xs in sorted(by_conf.items()):
        w(f"   {c:<20} n={len(xs):<4} log-loss {sum(xs)/len(xs):.4f}")
    w("('confidence' etiketi veri kaynagini gosterir; burada gercekten isabetle iliskili mi ona bakiliyor.)")
    # ---- oran tazeligi
    fr = {True: [], False: []}
    for r, res in graded:
        p = norm3(r.get("model"))
        if p:
            y = "1" if res["hg"] > res["ag"] else ("X" if res["hg"] == res["ag"] else "2")
            fr[bool(r.get("odds_fresh"))].append(-math.log(max(EPS, p[y])))
    if fr[True] or fr[False]:
        w("\n--- ORAN TAZELIGINE GORE (1X2 model log-loss) ---")
        for k, lab in ((True, "Ilk 11 sonrasi oranla"), (False, "Toplu (eski) oranla")):
            if fr[k]:
                w(f"   {lab:<22} n={len(fr[k]):<4} log-loss {sum(fr[k])/len(fr[k]):.4f}")

    # ---- iddaa pazarlari (PRO)
    w("\n--- IDDAA PAZARLARI (PRO motor; her secenek ayri sayilir) ---")
    try:
        import iddaa_markets as im
        cat = im.catalog()
    except Exception:
        im, cat = None, {}
    groups = {}
    freq = {}
    rows_i = []
    for r, res in graded:
        per_g = {}
        for mid, p in (r.get("pro_iddaa") or {}).items():
            y = im.settle(mid, res) if im else None
            if y is None:
                continue
            g = (cat.get(mid) or (mid.split("_")[0], "", 0))[0]
            rows_i.append((g, mid, p, y))
            ln = re.search(r"_(\d+\.5)_[OU]$", mid)          # Alt/Ust: her cizgi kendi favorisi
            per_g.setdefault((g, ln.group(1) if ln else ""), []).append((p, y))
            f = freq.setdefault(mid, [0, 0])
            f[0] += 1
            f[1] += 1 if y else 0
        for (g, _ln), opts in per_g.items():     # gruptaki (cizgideki) en olasi secenek tuttu mu
            pf, yf = max(opts, key=lambda x: x[0])
            G = groups.setdefault(g, {"n": 0, "m": 0, "fp": 0.0, "fy": 0, "ll": 0.0, "llb": 0.0})
            G["m"] += 1
            G["fp"] += pf
            G["fy"] += 1 if yf else 0
    for g, mid, p, y in rows_i:
        base = freq[mid][1] / freq[mid][0]
        G = groups[g]
        G["n"] += 1
        G["ll"] += ll_bin(p, y)
        G["llb"] += ll_bin(base, y)
    if not groups:
        w("Henuz sonuclanmis iddaa pazari yok.")
    else:
        w(f"{'Pazar grubu':<44}{'mac':>5}{'favori bekl.':>13}{'favori tuttu':>13}{'LL':>8}{'taban':>8}  durum")
        for g, G in sorted(groups.items(), key=lambda x: -x[1]["m"]):
            m_ = G["m"]
            st = "yetersiz" if m_ < n_min else ("bilgi tasiyor" if G["ll"] < G["llb"] else "tabandan KOTU")
            w(f"{g[:43]:<44}{m_:>5}{G['fp']/m_*100:>12.1f}%{G['fy']/m_*100:>12.1f}%{G['ll']/G['n']:>8.4f}"
              f"{G['llb']/G['n']:>8.4f}  {st}")
        w("favori bekl. = modelin gruptaki en olasi secenege verdigi ortalama olasilik; favori tuttu = gercekte")
        w("ne siklikla tuttu. Ikisi yakinsa o grup iyi kalibre. 'taban' = her secenege orneklemdeki gercek sikligini veren")
        w("tahmin (iyimser). Ilk golu atan, n'inci korner, 1. yari korner ve dakika pazarlari olay sirasi/")
        w("ilk yari korner verisi olmadigi icin puanlanamaz; dashboard'da gosterilir ama burada yoktur.")

    # ---- ilk 11 etkisi
    fit = fit_lineup(graded)
    w("\n--- ILK 11 ETKISI (saf model gol beklentisine katki) ---")
    if fit is None:
        w("Henuz ilk 11 olculu yeterli mac yok (API-Football anahtari ve oyuncu veritabani gerekli).")
    else:
        w(f"n = {fit['n']} takim-mac | hucum katsayisi {fit['b_att']:+.3f} (SE {fit['se_att']:.3f})"
          f" | defans katsayisi {fit['b_def']:+.3f} (SE {fit['se_def']:.3f})")
        w(f"Ornek: sahadaki 11'in hucum gucu %20 dusukse (att_ratio 0.8) gol beklentisi x{math.exp(fit['b_att']*math.log(0.8)):.3f}")
        w(f"Karar: {fit['verdict']}")
    return "\n".join(L), graded, fit


def fit_lineup(graded, min_obs=300):
    """Poisson regresyonu: gol ~ saf_lambda * exp(b_att*ln(att_ratio) + b_def*(1-rakip def_share))."""
    obs = []
    for r, res in graded:
        lu, lam = r.get("lineups") or {}, r.get("lambdas") or {}
        h, a = lu.get("home") or {}, lu.get("away") or {}
        if not (h.get("ok") and a.get("ok")) or min(h.get("coverage", 0), a.get("coverage", 0)) < 0.6:
            continue
        if lam.get("pure_home") is None or lam.get("pure_away") is None:
            continue
        obs.append((res["hg"], lam["pure_home"], math.log(h["att_ratio"]), 1 - a["def_share"]))
        obs.append((res["ag"], lam["pure_away"], math.log(a["att_ratio"]), 1 - h["def_share"]))
    if len(obs) < 20:
        return None
    b = [0.0, 0.0]
    for _ in range(25):
        g = [0.0, 0.0]
        H = [[0.0, 0.0], [0.0, 0.0]]
        for y, l0, x1, x2 in obs:
            lam = l0 * math.exp(b[0] * x1 + b[1] * x2)
            xs = (x1, x2)
            for i in range(2):
                g[i] += xs[i] * (y - lam)
                for j in range(2):
                    H[i][j] -= xs[i] * xs[j] * lam
        det = H[0][0] * H[1][1] - H[0][1] * H[1][0]
        if abs(det) < 1e-9:
            return None
        inv = [[H[1][1] / det, -H[0][1] / det], [-H[1][0] / det, H[0][0] / det]]
        step = [inv[0][0] * g[0] + inv[0][1] * g[1], inv[1][0] * g[0] + inv[1][1] * g[1]]
        b = [b[0] - step[0], b[1] - step[1]]
        if max(abs(step[0]), abs(step[1])) < 1e-7:
            break
    se = [math.sqrt(max(0.0, -inv[0][0])), math.sqrt(max(0.0, -inv[1][1]))]
    z = [b[i] / se[i] if se[i] > 0 else 0.0 for i in range(2)]
    ok = len(obs) >= min_obs and (abs(z[0]) > 2 or abs(z[1]) > 2)
    if len(obs) < min_obs:
        verdict = f"yetersiz veri ({len(obs)}/{min_obs} takim-mac); model degismiyor"
    elif ok:
        verdict = "ANLAMLI. 'python grade_results.py --apply-lineup' ile modele eklenebilir."
    else:
        verdict = "anlamli degil; ilk 11 bilgisi saf modele bir sey katmiyor gibi (oranlar zaten iceriyor olabilir)"
    return {"n": len(obs), "b_att": b[0], "b_def": b[1], "se_att": se[0], "se_def": se[1],
            "z_att": z[0], "z_def": z[1], "significant": ok, "verdict": verdict}


def write_csv(graded):
    cols = ["match_id", "competition", "kickoff_utc", "home", "away", "hg", "ag", "result_source",
            "model_1", "model_X", "model_2", "market_1", "market_X", "market_2", "pure_1", "pure_X", "pure_2",
            "model_o25", "model_btts", "pro_1", "pro_X", "pro_2", "pro_o25", "pro_btts", "pro_c95", "pro_y45",
            "hc", "ac", "hy", "ay", "hr", "ar", "referee", "value_pick", "value_odds", "value_ev", "confidence", "lead_min_log", "late_log"]
    with CSV_FILE.open("w", encoding="utf-8-sig", newline="") as f:
        wr = csv.writer(f, delimiter=";")
        wr.writerow(cols)
        for r, res in graded:
            g = lambda s, k: (r.get(s) or {}).get(k)
            vp = r.get("value_pick") or {}
            wr.writerow([r["match_id"], r["competition"], r["kickoff_utc"], r["home"], r["away"],
                         res["hg"], res["ag"], res.get("source"),
                         g("model", "1"), g("model", "X"), g("model", "2"),
                         g("market", "1"), g("market", "X"), g("market", "2"),
                         g("pure", "1"), g("pure", "X"), g("pure", "2"),
                         g("model", "o25"), g("model", "btts"),
                         g("pro", "1"), g("pro", "X"), g("pro", "2"), g("pro", "o25"), g("pro", "btts"),
                         g("pro", "c95"), g("pro", "y45"),
                         res.get("hc"), res.get("ac"), res.get("hy"), res.get("ay"), res.get("hr"), res.get("ar"),
                         r.get("referee"),
                         vp.get("market"), vp.get("odds"), vp.get("ev_pct"),
                         r.get("confidence"), r.get("lead_min_log"), r.get("late_log")])


def main():
    ap = argparse.ArgumentParser(description="Sonuclari toplar ve tahminleri puanlar.")
    ap.add_argument("--auto", action="store_true", help=f"Son calismadan {AUTO_EVERY_H} saat gecmediyse cik.")
    ap.add_argument("--no-net", action="store_true", help="Indirme yapma.")
    ap.add_argument("--include-cup-et", action="store_true", help="Ulusal kupa maclarini da puanla.")
    ap.add_argument("--min-n", type=int, default=150, help="Karar icin gereken en az mac (vars. 150).")
    ap.add_argument("--apply-lineup", action="store_true",
                    help="Ilk 11 katsayisi anlamliysa model_config.json'a yaz (sim_engine kullanir).")
    ap.add_argument("--now", default="", help="Test icin UTC zaman (ISO).")
    args = ap.parse_args()

    load_dotenv(BASE_DIR / ".env")
    HIST_DIR.mkdir(parents=True, exist_ok=True)
    now = parse_utc(args.now) if args.now else datetime.now(timezone.utc)
    state = read_json(STATE_FILE, {})
    if args.auto and state.get("last_run_utc"):
        age_h = (now - parse_utc(state["last_run_utc"])).total_seconds() / 3600
        if age_h < AUTO_EVERY_H:
            print(f"grade_results: son calisma {age_h:.1f} sa once, atlandi (--auto).")
            return

    recs = load_log()
    results = read_json(RESULTS_FILE, {})
    merge_manual(results)
    print(f"=== SONUC TOPLAMA ({now.astimezone(TRT).strftime('%d.%m.%Y %H:%M')} TRT) ===")
    added = collect(recs, results, not args.no_net, now, args.include_cup_et)
    n_en = enrich_from_af(results)
    if n_en:
        print(f"  [AF] {n_en} sonuca ilk yari / korner / kart eklendi")
    write_json_atomic(RESULTS_FILE, results)
    print(f"Yeni sonuc: {added} | Toplam sonuc: {len(results)} -> {RESULTS_FILE.name}")

    report, graded, fit = evaluate(recs, results, args.include_cup_et, args.min_n, now)
    if args.apply_lineup:
        cfg_path = BASE_DIR / "model_config.json"
        cfg = read_json(cfg_path, {})
        if fit and fit["significant"]:
            # yalnizca anlamli katsayilari, yarisina buzerek (asiri guvenme) yaz
            cfg["lineup_beta_att"] = round(0.5 * fit["b_att"], 4) if abs(fit["z_att"]) > 2 else 0.0
            cfg["lineup_beta_def"] = round(0.5 * fit["b_def"], 4) if abs(fit["z_def"]) > 2 else 0.0
            cfg["lineup_fit"] = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in fit.items()}
            cfg["lineup_fit"]["date"] = now.isoformat()
            write_json_atomic(cfg_path, cfg)
            report += f"\n\nmodel_config.json guncellendi: att={cfg['lineup_beta_att']} def={cfg['lineup_beta_def']}"
        else:
            report += "\n\n--apply-lineup: katsayi anlamli degil ya da veri yetersiz, model_config.json DEGISMEDI."
    REPORT_FILE.write_text(report + "\n", encoding="utf-8")
    write_csv(graded)
    state["last_run_utc"] = now.isoformat().replace("+00:00", "Z")
    write_json_atomic(STATE_FILE, state)
    print()
    print(report)
    print(f"\n-> {REPORT_FILE.name}, {CSV_FILE.name}")


if __name__ == "__main__":
    main()
