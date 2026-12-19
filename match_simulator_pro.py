#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
match_simulator_pro.py  -  Futbol mac simulasyon ve olasilik motoru

Bu program bahis orani KARSILASTIRMAZ. Her mac icin gecmis veriden olasilik uretir:
  * Gol pazarlari  : Dixon-Coles (zaman agirlikli) + ClubElo harmani -> skor matrisi
                     MS, Cifte Sans, Alt/Ust, KG, takim golu, gol araligi, tek/cift,
                     handikap, MS+Alt/Ust, MS+KG, Ilk Yari, IY/MS, en olasi skorlar
  * Korner         : takim hucum/savunma korner katsayilari + Negatif Binom
  * Kart / Faul    : takim egilimi x HAKEM carpani + Negatif Binom, kirmizi kart olasiligi
  * Oyuncu golu    : (opsiyonel, API-Football) takimin beklenen golunun oyunculara dagilimi

KULLANIM
  python match_simulator_pro.py scan --days 4
  python match_simulator_pro.py scan --days 7 --only E0,SP1,T1,CL --players
  python match_simulator_pro.py match --comp E0 --home "Arsenal" --away "Chelsea" --referee "M Oliver"
  python match_simulator_pro.py backtest --only E0,SP1

ORTAM DEGISKENLERI (hepsi opsiyonel)
  ODDS_API_KEY     Kupa (UCL/UEL/UECL) fikstur listesi icin (the-odds-api.com, /events ucretsiz)
  APIFOOTBALL_KEY  Hakem atamasi, oyuncu golu ve sakatlik icin (api-football.com)
"""
import os, re, sys, math, json, time, hashlib, difflib, argparse, unicodedata
import datetime as dt
from io import StringIO
from pathlib import Path

import numpy as np
import pandas as pd
import requests
from scipy.optimize import minimize, brentq
from scipy.special import gammaln
from scipy.stats import poisson, nbinom
from openpyxl import Workbook
from openpyxl.formatting.rule import ColorScaleRule
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass

# =============================================================================
# 1) AYARLAR
# =============================================================================
ODDS_API_KEY = os.environ.get("ODDS_API_KEY", "")
APIFOOTBALL_KEY = os.environ.get("APIFOOTBALL_KEY", "")

TIMEOUT = 40
VERIFY_SSL = True              # --insecure ile False olur (varsayilan GUVENLI)
TSI = dt.timezone(dt.timedelta(hours=3))

HALF_LIFE_GOALS = 300          # Dixon-Coles yari omru (gun)
HALF_LIFE_RATES = 250          # korner/kart katsayilari yari omru (gun)
SHRINK_K = 30.0                # takim katsayilarini ortalamaya ceken "sanal mac" sayisi (8 lig backtest: K=5 -> %-0.3 skill, K=30 -> %+0.6 korner / %+1.3 kart)
RIDGE = 1.0
W_DC, W_ELO = 0.80, 0.20       # alan ici gol matrisi harmani
XG_WEIGHT = 0.5                # DC egitiminde gol ile sut-bazli xG vekilinin harmani (8 lig backtest: 1X2 -0.005, O/U2.5 -0.009 log-loss)
HFA_ELO = 70
ELO_GOAL_SCALE = 270
CUP_AVG_GOALS = 2.75
HT_RATIO_DEFAULT = 0.44        # ilk yari gollerinin toplam goldeki payi
REF_K = 8.0                    # hakem icin sanal mac sayisi (az maci olan hakemi ortalamaya ceker)

# football-data.co.uk kodu -> ad, The Odds API sport key, API-Football lig id
DOMESTIC = {
    "E0":  dict(name="Premier League", apif=39),
    "SP1": dict(name="La Liga", apif=140),
    "I1":  dict(name="Serie A", apif=135),
    "D1":  dict(name="Bundesliga", apif=78),
    "F1":  dict(name="Ligue 1", apif=61),
    "N1":  dict(name="Eredivisie", apif=88),
    "P1":  dict(name="Liga Portugal", apif=94),
    "T1":  dict(name="Süper Lig", apif=203),
}
CUPS = {
    "CL":  dict(name="Şampiyonlar Ligi", odds="soccer_uefa_champs_league", apif=2),
    "EL":  dict(name="Avrupa Ligi", odds="soccer_uefa_europa_league", apif=3),
    "ECL": dict(name="Konferans Ligi", odds="soccer_uefa_europa_conference_league", apif=848),
}
ODDS_KEYS = {
    "E0": "soccer_epl", "SP1": "soccer_spain_la_liga", "I1": "soccer_italy_serie_a",
    "D1": "soccer_germany_bundesliga", "F1": "soccer_france_ligue_one",
    "N1": "soccer_netherlands_eredivisie", "P1": "soccer_portugal_primeira_liga",
    "T1": "soccer_turkey_super_league",
}
for _c, _k in ODDS_KEYS.items():
    DOMESTIC[_c]["odds"] = _k
STATS = {"corners": ("HC", "AC"), "yellow": ("HY", "AY"), "fouls": ("HF", "AF"), "shots": ("HS", "AS"), "sot": ("HST", "AST")}
KEEP_COLS = {"Date", "HomeTeam", "AwayTeam", "Referee", "FTHG", "FTAG", "HTHG", "HTAG", "HS", "AS", "HST", "AST",
             "HF", "AF", "HC", "AC", "HY", "AY", "HR", "AR"}
NUM_COLS = ["FTHG", "FTAG", "HTHG", "HTAG", "HS", "AS", "HST", "AST", "HF", "AF", "HC", "AC", "HY", "AY", "HR", "AR"]

GOAL_LINES = (0.5, 1.5, 2.5, 3.5, 4.5)
TEAM_GOAL_LINES = (0.5, 1.5, 2.5)
CORNER_LINES = (7.5, 8.5, 9.5, 10.5, 11.5, 12.5)
TEAM_CORNER_LINES = (2.5, 3.5, 4.5, 5.5, 6.5)
YELLOW_LINES = (1.5, 2.5, 3.5, 4.5, 5.5, 6.5)
TEAM_YELLOW_LINES = (0.5, 1.5, 2.5)
FOUL_LINES = (20.5, 22.5, 24.5, 26.5, 28.5)

CACHE = Path("cache")
EXTRA_DIR = Path("extra_data")
LOCAL_DIR = Path("local_data")   # elle indirilen CSV'ler: E0_2526.csv, fixtures.csv ...
WARN = []
LAST_REMAINING = {"v": None}


def warn(msg):
    if msg not in WARN:
        WARN.append(msg)


# =============================================================================
# 2) HTTP + ONBELLEK
# =============================================================================
UA = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
                    "Chrome/124.0 Safari/537.36",
      "Accept": "text/csv,text/plain,application/json,*/*;q=0.8"}


def http_get(url, params=None, headers=None, ttl=720, expect=None):
    """Onbellekli GET. expect='csv'|'json' iken HTML/engelleme sayfasi donerse HATA verir ve onbellege YAZMAZ."""
    CACHE.mkdir(exist_ok=True)
    p = {k: v for k, v in (params or {}).items() if k != "apiKey"}
    f = CACHE / hashlib.md5((url + json.dumps(p, sort_keys=True)).encode()).hexdigest()
    bad = lambda b: expect in ("csv", "json") and b.lstrip()[:1] == b"<"
    if ttl and f.exists() and (time.time() - f.stat().st_mtime) < ttl * 60:
        cached = f.read_bytes()
        if not bad(cached):
            return cached
    hdr = dict(UA)
    hdr.update(headers or {})
    last = None
    for attempt in range(3):
        try:
            r = requests.get(url, params=params, headers=hdr, timeout=TIMEOUT, verify=VERIFY_SSL)
            if r.status_code >= 500:
                raise requests.exceptions.ConnectionError(f"HTTP {r.status_code}")
            r.raise_for_status()
            if bad(r.content):
                raise RuntimeError(f"Veri yerine HTML sayfasi dondu ({url}). Site/ISS engeli veya bot korumasi olabilir. "
                                   f"'diag' modunu calistir ya da dosyayi tarayicidan indirip local_data/ klasorune koy.")
            if "x-requests-remaining" in r.headers:
                LAST_REMAINING["v"] = r.headers["x-requests-remaining"]
            f.write_bytes(r.content)
            return r.content
        except requests.exceptions.SSLError as e:
            raise RuntimeError("SSL dogrulama hatasi (kurumsal proxy/antivirus olabilir). "
                               "Once 'diag' modunu calistir; --insecure engelleme sayfasini gizleyebilir.") from e
        except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as e:
            last = e
            time.sleep(2 * (attempt + 1))
    if f.exists() and not bad(f.read_bytes()):
        warn(f"Ag hatasi, eski onbellek kullanildi: {url}")
        return f.read_bytes()
    raise RuntimeError(f"Baglanti hatasi: {url} ({last})")


# =============================================================================
# 3) TAKIM / HAKEM ISIM ESLESTIRME
# =============================================================================
STOP = {"fc", "cf", "afc", "sc", "ac", "as", "ss", "ssc", "fk", "sk", "sv", "fsv", "vfl", "vfb", "tsg",
        "bsc", "rcd", "ud", "cd", "sd", "ca", "club", "de", "calcio", "the", "sl", "jk", "og"}
ALIAS = {
    "mancity": "manchestercity", "manutd": "manchesterunited", "manunited": "manchesterunited",
    "tottenham": "tottenhamhotspur", "spurs": "tottenhamhotspur", "newcastle": "newcastleunited",
    "wolves": "wolverhamptonwanderers", "nottmforest": "nottinghamforest", "brighton": "brightonhovealbion",
    "westham": "westhamunited", "leeds": "leedsunited", "leicester": "leicestercity",
    "athmadrid": "atleticomadrid", "atletico": "atleticomadrid", "athbilbao": "athleticbilbao",
    "athleticclub": "athleticbilbao", "betis": "realbetis", "sociedad": "realsociedad",
    "vallecano": "rayovallecano", "celta": "celtavigo", "espanol": "espanyol",
    "intermilan": "inter", "internazionale": "inter",
    "dortmund": "borussiadortmund", "leverkusen": "bayerleverkusen", "mgladbach": "borussiamonchengladbach",
    "monchengladbach": "borussiamonchengladbach", "bayern": "bayernmunich", "bayernmunchen": "bayernmunich",
    "leipzig": "rbleipzig", "frankfurt": "eintrachtfrankfurt", "einfrankfurt": "eintrachtfrankfurt",
    "psg": "parissaintgermain", "parissg": "parissaintgermain", "olympiquemarseille": "marseille",
    "olympiquelyon": "lyon", "psv": "psveindhoven", "sportinglisbon": "sportingcp", "sporting": "sportingcp",
    "sportingbraga": "braga", "buyuksehyr": "istanbulbasaksehir", "basaksehir": "istanbulbasaksehir",
}
ALIAS_EXTRA = {
    # Uyarilar sayfasinda eslesmeyen takim gorursen buraya ekle: "normallesmis_ad": "hedef_ad"
}
ALIAS.update(ALIAS_EXTRA)


def fold(s):
    """Aksan/Turkce karakter temizle, kucuk harfe cevir."""
    s = str(s).replace("ı", "i").replace("İ", "I").replace("ß", "ss")
    s = unicodedata.normalize("NFKD", s)
    return "".join(c for c in s if not unicodedata.combining(c)).lower()


def norm(s):
    s = fold(s).replace("'", "").replace("`", "").replace("-", " ")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    toks = [t for t in s.split() if t not in STOP and not t.isdigit()]
    return "".join(toks) if toks else s.replace(" ", "")


def canon(s):
    n = norm(s)
    return ALIAS.get(n, n)


class Resolver:
    def __init__(self, names):
        self.map = {canon(n): n for n in names}
        self.keys = list(self.map)

    def find(self, name):
        if not name:
            return None
        c = canon(name)
        if c in self.map:
            return self.map[c]
        m = difflib.get_close_matches(c, self.keys, n=1, cutoff=0.82)
        if m:
            return self.map[m[0]]
        if len(c) >= 6:
            for k in self.keys:
                if len(k) >= 6 and (c in k or k in c):
                    return self.map[k]
        return None


def _toks(name):
    return re.findall(r"[a-z]+", fold(name))


# =============================================================================
# 4) VERI: GECMIS, FIKSTUR, ELO
# =============================================================================
def season_start_year(today=None):
    t = today or dt.date.today()
    return t.year if t.month >= 7 else t.year - 1


def season_codes(n):
    y = season_start_year()
    return [f"{(y - i) % 100:02d}{(y - i + 1) % 100:02d}" for i in range(n)]


def parse_dates(s):
    try:
        return pd.to_datetime(s, dayfirst=True, format="mixed", errors="coerce")
    except (ValueError, TypeError):
        return pd.to_datetime(s, dayfirst=True, errors="coerce")


def load_history(code, n_seasons=3):
    """football-data.co.uk: skor, ilk yari, sut, faul, korner, kart, hakem (ligde varsa)."""
    frames = []
    for sc in season_codes(n_seasons):
        url = f"https://www.football-data.co.uk/mmz4281/{sc}/{code}.csv"
        lf = next((q for q in (LOCAL_DIR / f"{code}_{sc}.csv", LOCAL_DIR / f"{sc}_{code}.csv") if q.exists()), None)
        try:
            raw = lf.read_bytes() if lf else http_get(url, ttl=720, expect="csv")
            df = pd.read_csv(StringIO(decode_csv(raw)), on_bad_lines="skip",
                             usecols=lambda c: str(c).strip().lstrip("\ufeff") in KEEP_COLS)
        except Exception as e:
            warn(f"Gecmis veri alinamadi: {code} {sc} ({e})")
            continue
        df.columns = [str(c).strip().lstrip("\ufeff") for c in df.columns]
        if "HomeTeam" not in df.columns:
            warn(f"{code} {sc}: beklenen kolonlar yok (HomeTeam). Ilk kolonlar: {list(df.columns)[:6]}")
            continue
        df["Date"] = parse_dates(df["Date"])
        for c in NUM_COLS:
            df[c] = pd.to_numeric(df[c], errors="coerce") if c in df.columns else np.nan
        if "Referee" in df.columns:
            df["Referee"] = (df["Referee"].astype(str).str.strip()
                             .replace({"nan": np.nan, "": np.nan, "None": np.nan}))
        else:
            df["Referee"] = np.nan
        df = df.dropna(subset=["HomeTeam", "AwayTeam", "FTHG", "FTAG", "Date"])
        df["season"] = sc
        frames.append(df[["Date", "HomeTeam", "AwayTeam", "Referee", "season"] + NUM_COLS])
    if not frames:
        return pd.DataFrame()
    out = pd.concat(frames, ignore_index=True)
    out = merge_extra(code, out)
    return out.sort_values("Date").reset_index(drop=True)


def merge_extra(code, df):
    """extra_data/<KOD>.csv varsa (ornek T1.csv) onu oncelikli olarak birlestirir.
    Kolonlar: Date,HomeTeam,AwayTeam,FTHG,FTAG ve istege bagli HC,AC,HY,AY,HR,AR,HF,AF,HTHG,HTAG,Referee"""
    f = EXTRA_DIR / f"{code}.csv"
    if not f.exists():
        return df
    try:
        ex = pd.read_csv(f)
        ex["Date"] = parse_dates(ex["Date"])
        for c in NUM_COLS:
            ex[c] = pd.to_numeric(ex[c], errors="coerce") if c in ex.columns else np.nan
        if "Referee" not in ex.columns:
            ex["Referee"] = np.nan
        ex = ex.dropna(subset=["HomeTeam", "AwayTeam", "FTHG", "FTAG", "Date"])
        ex["season"] = ex["Date"].apply(lambda d: f"{(d.year if d.month >= 7 else d.year - 1) % 100:02d}"
                                                  f"{((d.year if d.month >= 7 else d.year - 1) + 1) % 100:02d}")
        ex = ex[df.columns]
        key = ["Date", "HomeTeam", "AwayTeam"]
        merged = pd.concat([ex, df], ignore_index=True).drop_duplicates(subset=key, keep="first")
        print(f"[{code}] extra_data/{code}.csv birlestirildi ({len(ex)} satir)")
        return merged
    except Exception as e:
        warn(f"extra_data/{code}.csv okunamadi: {e}")
        return df


def load_elo():
    """ClubElo gunluk dosyasi. Bugunun dosyasi henuz uretilmemis olabilir (502), bu yuzden 7 gun geriye dogru dener.
    Elle indirdigin dosya varsa (local_data/elo.csv) once onu kullanir."""
    lf = LOCAL_DIR / "elo.csv"
    last = None
    if lf.exists():
        try:
            df = pd.read_csv(StringIO(lf.read_bytes().decode("utf-8-sig")))
            return {r.Club: float(r.Elo) for r in df.itertuples()}
        except Exception as e:
            warn(f"local_data/elo.csv okunamadi: {e}")
    for back in range(3):
        day = (dt.date.today() - dt.timedelta(days=back)).isoformat()
        try:
            raw = http_get(f"http://api.clubelo.com/{day}", ttl=720, expect="csv")
            df = pd.read_csv(StringIO(raw.decode("utf-8-sig")))
            if back:
                warn(f"ClubElo bugunun dosyasi yok; {day} tarihli reyting kullanildi")
            return {r.Club: float(r.Elo) for r in df.itertuples()}
        except Exception as e:
            last = e
    warn(f"ClubElo son 3 gunde alinamadi, kupa maclari hesaplanamaz ({last}). "
         f"Tarayicidan http://api.clubelo.com/{dt.date.today().isoformat()} adresini indirip local_data/elo.csv olarak koy.")
    return {}


def london_to_tsi(ts):
    try:
        from zoneinfo import ZoneInfo
        loc = ts.dt.tz_localize(ZoneInfo("Europe/London"), ambiguous="NaT", nonexistent="shift_forward")
        return loc.dt.tz_convert(TSI)
    except Exception:
        return (ts + pd.Timedelta(hours=2)).dt.tz_localize(TSI)


def decode_csv(raw):
    """football-data dosyalari bazen UTF-8 BOM ile baslar; latin-1 ile okununca ilk kolon 'ï»¿Div' olur."""
    return raw.lstrip(b"\xef\xbb\xbf").decode("latin-1")


def fetch_odds_events(code, c, t0, t1):
    """The Odds API /events: fikstur listesi (kredi harcamaz, oran icermez)."""
    f = lambda t: t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    raw = http_get(f"https://api.the-odds-api.com/v4/sports/{c['odds']}/events",
                   params=dict(apiKey=ODDS_API_KEY, dateFormat="iso", commenceTimeFrom=f(t0), commenceTimeTo=f(t1)),
                   ttl=30, expect="json")
    return [dict(code=code, comp=c["name"], when=pd.Timestamp(ev["commence_time"]).tz_convert(TSI),
                 home=ev["home_team"], away=ev["away_team"]) for ev in json.loads(raw)]


def fetch_fd_fixtures(codes, t0, t1):
    """Ic lig fiksturu. 1) football-data.co.uk/fixtures.csv  2) olmazsa/eksikse The Odds API (anahtar varsa)."""
    if not codes:
        return []
    out, csv_failed = [], False
    try:
        lfx = LOCAL_DIR / "fixtures.csv"
        raw = lfx.read_bytes() if lfx.exists() else http_get("https://www.football-data.co.uk/fixtures.csv", ttl=15, expect="csv")
        text = decode_csv(raw)
        df = pd.read_csv(StringIO(text), on_bad_lines="skip")
        df.columns = [str(c).strip().lstrip("\ufeff") for c in df.columns]
        if not {"Div", "Date", "HomeTeam", "AwayTeam"} <= set(df.columns):
            raise ValueError(f"beklenen kolonlar yok. Kolonlar: {list(df.columns)[:8]} | Ilk karakterler: {text[:120]!r}")
        df = df[df["Div"].isin(codes)].copy()
        if not df.empty:
            tm = df["Time"].fillna("15:00").astype(str) if "Time" in df.columns else "15:00"
            df["when"] = london_to_tsi(parse_dates(df["Date"].astype(str) + " " + tm))
            df = df.dropna(subset=["when", "HomeTeam", "AwayTeam"])
            df = df[(df["when"] >= t0) & (df["when"] <= t1)]
            out = [dict(code=r.Div, comp=DOMESTIC[r.Div]["name"], when=r.when, home=r.HomeTeam, away=r.AwayTeam,
                        ref=(getattr(r, "Referee", None) if isinstance(getattr(r, "Referee", None), str) else None))
                   for r in df.itertuples()]
    except Exception as e:
        csv_failed = True
        warn(f"fixtures.csv kullanilamadi: {e}")
    got = {f["code"] for f in out}
    missing = [c for c in codes if c not in got]
    if missing and ODDS_API_KEY:
        for code in missing:
            try:
                out += fetch_odds_events(code, DOMESTIC[code], t0, t1)
            except Exception as e:
                warn(f"{DOMESTIC[code]['name']} fiksturu (Odds API) alinamadi: {e}")
    elif missing and csv_failed:
        warn("Ic lig fiksturu alinamadi ve ODDS_API_KEY yok. Anahtar tanimla ya da --fixtures-file kullan.")
    return out


def fetch_cup_fixtures(codes, t0, t1):
    """Kupa fiksturu: The Odds API /events."""
    out = []
    if not codes:
        return out
    if not ODDS_API_KEY:
        warn("ODDS_API_KEY yok: kupa (UCL/UEL/UECL) fiksturu cekilemedi. --fixtures-file ile elle verebilirsin.")
        return out
    for code in codes:
        try:
            out += fetch_odds_events(code, CUPS[code], t0, t1)
        except Exception as e:
            warn(f"{CUPS[code]['name']} fiksturu alinamadi ({e})")
    return out


def devig(odds):
    """Bahis marjini cikar (power yontemi: favori-uzun vade yanliligini daha iyi ele alir)."""
    q = np.array([1.0 / o for o in odds], float)
    if q.sum() <= 1.0000001:
        return list(q / q.sum())
    try:
        k = brentq(lambda k: (q ** k).sum() - 1.0, 1.0, 30.0)
        return list(q ** k)
    except Exception:
        return list(q / q.sum())


def market_probs(ev):
    """Odds API etkinliginden 1X2 ve 2.5 Ust olasiligi (marjsiz). Pinnacle varsa o, yoksa kitapcilarin ortalamasi."""
    home, away = ev["home_team"], ev["away_team"]
    h2h, tot, pin_h, pin_t = [], [], None, None
    for b in ev.get("bookmakers", []):
        d = {}
        for mk in b.get("markets", []):
            if mk["key"] == "h2h":
                for o in mk["outcomes"]:
                    if o["name"] == home: d["1"] = o["price"]
                    elif o["name"] == away: d["2"] = o["price"]
                    elif str(o["name"]).lower() == "draw": d["X"] = o["price"]
            elif mk["key"] == "totals":
                for o in mk["outcomes"]:
                    if abs(float(o.get("point", 0)) - 2.5) < 1e-9:
                        d["O" if str(o["name"]).lower() == "over" else "U"] = o["price"]
        if all(k in d for k in "1X2"):
            pr = devig([d["1"], d["X"], d["2"]])
            h2h.append(pr)
            if b.get("key") == "pinnacle": pin_h = pr
        if "O" in d and "U" in d:
            pr = devig([d["O"], d["U"]])[0]
            tot.append(pr)
            if b.get("key") == "pinnacle": pin_t = pr
    if not h2h:
        return None
    p = np.array(pin_h if pin_h is not None else np.mean(h2h, axis=0), float)
    pov = pin_t if pin_t is not None else (float(np.mean(tot)) if tot else None)
    return dict(p=list(p / p.sum()), pov=pov, n=len(h2h))


def market_matrix(mp):
    """Piyasanin 1X2 (+2.5 Ust) olasiliklarini ureten Poisson/Dixon-Coles skor matrisi (lam, mu cozumu)."""
    target, pov = np.array(mp["p"]), mp["pov"]

    def probs(lam, mu):
        M = matrix_from_lams(lam, mu, rho=-0.05)
        g = np.arange(M.shape[0])
        H, A = np.meshgrid(g, g, indexing="ij")
        return M[H > A].sum(), M[H == A].sum(), M[H < A].sum(), M[H + A >= 3].sum()

    def loss(x):
        lam, mu = np.exp(x)
        p1, px, p2, po = probs(lam, mu)
        e = (p1 - target[0]) ** 2 + (px - target[1]) ** 2 + (p2 - target[2]) ** 2
        return e + ((po - pov) ** 2 if pov is not None else 0.01 * (lam + mu - CUP_AVG_GOALS) ** 2)

    res = minimize(loss, np.log([1.4, 1.1]), method="Nelder-Mead", options=dict(xatol=1e-4, fatol=1e-10, maxiter=300))
    lam, mu = np.exp(res.x)
    return matrix_from_lams(lam, mu, rho=-0.05)


def fetch_cup_odds(codes, t0, t1):
    """Kupa maclari icin piyasa-turevli guc: The Odds API h2h+totals. Maliyet ~2 kredi / turnuva / tarama."""
    out = {}
    if not ODDS_API_KEY:
        warn("ODDS_API_KEY yok: kupa maclari icin piyasa-turevli yedek kullanilamaz")
        return out
    f = lambda t: t.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    for code in codes:
        c = CUPS[code]
        try:
            raw = http_get(f"https://api.the-odds-api.com/v4/sports/{c['odds']}/odds",
                           params=dict(apiKey=ODDS_API_KEY, regions="eu", markets="h2h,totals", oddsFormat="decimal",
                                       dateFormat="iso", commenceTimeFrom=f(t0), commenceTimeTo=f(t1)),
                           ttl=20, expect="json")
            for ev in json.loads(raw):
                mp = market_probs(ev)
                if mp:
                    out[(canon(ev["home_team"]), canon(ev["away_team"]))] = mp
        except Exception as e:
            warn(f"{c['name']} oranlari alinamadi ({e})")
    return out


def read_fixtures_file(path, t0, t1):
    """CSV: Comp,Date,Home,Away   (Date: 2026-10-21 22:00, TSI). Comp = E0/T1/CL ..."""
    df = pd.read_csv(path)
    out = []
    for r in df.itertuples():
        code = str(r.Comp).strip()
        name = (DOMESTIC.get(code) or CUPS.get(code) or {}).get("name")
        if not name:
            warn(f"fixtures-file: bilinmeyen Comp '{code}'")
            continue
        when = pd.Timestamp(r.Date)
        when = when.tz_localize(TSI) if when.tzinfo is None else when.tz_convert(TSI)
        out.append(dict(code=code, comp=name, when=when, home=str(r.Home), away=str(r.Away)))
    return out


# --- API-Football (opsiyonel): hakem, sakatlik, golculer -----------------------
def apif_get(path, params):
    raw = http_get(f"https://v3.football.api-sports.io/{path}", params=params,
                   headers={"x-apisports-key": APIFOOTBALL_KEY}, ttl=360, expect="json")
    j = json.loads(raw)
    if j.get("errors"):
        warn(f"API-Football {path} {params}: {j['errors']}")
        return []
    return j.get("response", [])


def apif_referees(codes, t0, t1):
    """Fikstur hakemleri (genelde mactan 1-2 gun once atanir). {(canon_ev, canon_dep): hakem}"""
    out = {}
    if not APIFOOTBALL_KEY:
        return out
    season = season_start_year()
    for code in codes:
        lid = (DOMESTIC.get(code) or CUPS.get(code))["apif"]
        try:
            resp = apif_get("fixtures", dict(league=lid, season=season,
                                             **{"from": t0.strftime("%Y-%m-%d"), "to": t1.strftime("%Y-%m-%d")}))
        except Exception as e:
            warn(f"API-Football hakem listesi alinamadi ({code}): {e}")
            continue
        for it in resp:
            ref = (it.get("fixture") or {}).get("referee")
            if ref:
                ref = ref.split(",")[0].strip()
                out[(canon(it["teams"]["home"]["name"]), canon(it["teams"]["away"]["name"]))] = ref
    return out


def load_referee_csv(path="referees.csv"):
    """referees.csv: Home,Away,Referee  (elle atama; API verisini ezer)"""
    out = {}
    p = Path(path)
    if not p.exists():
        return out
    try:
        df = pd.read_csv(p)
        for r in df.itertuples():
            if isinstance(r.Referee, str) and r.Referee.strip():
                out[(canon(r.Home), canon(r.Away))] = r.Referee.strip()
    except Exception as e:
        warn(f"referees.csv okunamadi: {e}")
    return out


def apif_injuries(codes, t0, t1):
    """{takim: {oyuncu(fold): tip}}  tip: 'Missing Fixture' / 'Questionable'"""
    out = {}
    if not APIFOOTBALL_KEY:
        return out
    season = season_start_year()
    for code in codes:
        lid = (DOMESTIC.get(code) or CUPS.get(code))["apif"]
        try:
            resp = apif_get("injuries", dict(league=lid, season=season))
        except Exception as e:
            warn(f"Sakatlik alinamadi ({code}): {e}")
            continue
        for it in resp:
            try:
                d = pd.Timestamp(it["fixture"]["date"])
                d = d.tz_localize("UTC") if d.tzinfo is None else d
                if not (t0 <= d <= t1):
                    continue
            except Exception:
                continue
            team = it["team"]["name"]
            out.setdefault(team, {})[fold(it["player"]["name"])] = it["player"].get("type", "")
    return out


def apif_topscorers(lid, season):
    out = []
    for it in apif_get("players/topscorers", dict(league=lid, season=season)):
        try:
            st = it["statistics"][0]
            out.append(dict(name=it["player"]["name"], team=st["team"]["name"],
                            goals=(st["goals"].get("total") or 0),
                            pen=((st.get("penalty") or {}).get("scored") or 0),
                            apps=((st.get("games") or {}).get("appearences") or 0)))
        except Exception:
            continue
    return out


# =============================================================================
# 5) GOL MODELI: DIXON-COLES + ELO
# =============================================================================
def matrix_from_lams(lam, mu, rho=0.0, maxg=10):
    g = np.arange(maxg + 1)
    M = np.outer(poisson.pmf(g, lam), poisson.pmf(g, mu))
    M[0, 0] *= max(1 - lam * mu * rho, 1e-6)
    M[0, 1] *= max(1 + lam * rho, 1e-6)
    M[1, 0] *= max(1 + mu * rho, 1e-6)
    M[1, 1] *= max(1 - rho, 1e-6)
    return M / M.sum()


def elo_matrix(elo_h, elo_a, avg_goals=CUP_AVG_GOALS):
    gd = (elo_h + HFA_ELO - elo_a) / ELO_GOAL_SCALE
    lam = max(0.2, (avg_goals + gd) / 2)
    mu = max(0.2, (avg_goals - gd) / 2)
    return matrix_from_lams(lam, mu, rho=-0.05)


class DixonColes:
    def __init__(self, half_life=HALF_LIFE_GOALS):
        self.hl = half_life

    def fit(self, df, ref_date=None, xg_weight=XG_WEIGHT):
        df = df.dropna(subset=["HomeTeam", "AwayTeam", "FTHG", "FTAG", "Date"])
        if len(df) < 150:
            return None
        teams = sorted(set(df.HomeTeam) | set(df.AwayTeam))
        n = len(teams)
        idx = {t: i for i, t in enumerate(teams)}
        hi = df.HomeTeam.map(idx).values
        ai = df.AwayTeam.map(idx).values
        x = df.FTHG.values.astype(float)
        y = df.FTAG.values.astype(float)
        xf, yf = x, y          # uyum hedefi: gol ile sut-bazli xG vekilinin harmani (dusuk-skor duzeltmesi gercek skorda kalir)
        if xg_weight > 0 and {"HS", "AS", "HST", "AST"} <= set(df.columns):
            ok = df.dropna(subset=["HS", "AS", "HST", "AST"])
            if len(ok) >= 100:
                X = np.vstack([np.c_[ok.HST, ok.HS - ok.HST], np.c_[ok.AST, ok.AS - ok.AST]])
                coef = np.clip(np.linalg.lstsq(X, np.r_[ok.FTHG, ok.FTAG], rcond=None)[0], 0, None)
                hs, hst = df.HS.fillna(0).values, df.HST.fillna(0).values
                as_, ast = df.AS.fillna(0).values, df.AST.fillna(0).values
                xgh = np.where((df.HS.notna() & df.HST.notna()).values, coef[0] * hst + coef[1] * (hs - hst), x)
                xga = np.where((df.AS.notna() & df.AST.notna()).values, coef[0] * ast + coef[1] * (as_ - ast), y)
                xf = (1 - xg_weight) * x + xg_weight * xgh
                yf = (1 - xg_weight) * y + xg_weight * xga
        ref = ref_date if ref_date is not None else df.Date.max()
        age = (ref - df.Date).dt.days.clip(lower=0).values
        w = np.exp(-math.log(2) / self.hl * age)
        m00 = (x == 0) & (y == 0); m01 = (x == 0) & (y == 1)
        m10 = (x == 1) & (y == 0); m11 = (x == 1) & (y == 1)
        gx = gammaln(x + 1) + gammaln(y + 1)

        def nll(p):
            att = p[:n]; dfn = p[n:2 * n]; h = p[2 * n]; rho = p[2 * n + 1]
            l_lam = att[hi] + dfn[ai] + h
            l_mu = att[ai] + dfn[hi]
            lam = np.exp(l_lam); mu = np.exp(l_mu)
            tau = np.ones_like(lam)
            tau[m00] = 1 - lam[m00] * mu[m00] * rho
            tau[m01] = 1 + lam[m01] * rho
            tau[m10] = 1 + mu[m10] * rho
            tau[m11] = 1 - rho
            ll = np.log(np.clip(tau, 1e-6, None)) + xf * l_lam - lam + yf * l_mu - mu - gx
            pen = 1e3 * att.mean() ** 2 + RIDGE * ((att ** 2).sum() + ((dfn - dfn.mean()) ** 2).sum())
            return -(w * ll).sum() + pen

        p0 = np.concatenate([np.zeros(n), np.full(n, 0.1), [0.2, -0.05]])
        bounds = [(-3, 3)] * (2 * n) + [(-0.5, 1.0), (-0.3, 0.3)]
        p = minimize(nll, p0, method="L-BFGS-B", bounds=bounds, options={"maxiter": 300}).x
        self.teams, self.idx = teams, idx
        self.att, self.dfn = p[:n], p[n:2 * n]
        self.h, self.rho = p[2 * n], p[2 * n + 1]
        self.resolver = Resolver(teams)
        low = np.argsort(self.att - self.dfn)[: max(3, n // 3)]   # en zayif ucte biri
        self.new_att, self.new_dfn = float(self.att[low].mean()), float(self.dfn[low].mean())
        return self

    def matrix(self, home, away, allow_new=False):
        """allow_new=True: gecmiste olmayan takim icin alt-3'luk ortalama gucu varsayilir (dusuk guven)."""
        if not allow_new and (home not in self.idx or away not in self.idx):
            return None
        ah, dh = (self.att[self.idx[home]], self.dfn[self.idx[home]]) if home in self.idx else (self.new_att, self.new_dfn)
        aa, da = (self.att[self.idx[away]], self.dfn[self.idx[away]]) if away in self.idx else (self.new_att, self.new_dfn)
        lam = math.exp(ah + da + self.h)
        mu = math.exp(aa + dh)
        return matrix_from_lams(lam, mu, self.rho)


# =============================================================================
# 6) KORNER / KART / FAUL MODELI (carpimsal katsayi + Negatif Binom)
# =============================================================================
class RateModel:
    """beklenen_ev  = lig_ev_ort  * hucum[ev]  * savunma[dep]
       beklenen_dep = lig_dep_ort * hucum[dep] * savunma[ev]
    Katsayilar rakip duzeltmeli (6 tur), zaman agirlikli, SHRINK_K sanal mac ile 1.0'a cekilir.
    'savunma' = rakibin bu takima karsi urettigi deger (korner icin: verdigi korner izni)."""

    def __init__(self, df, hcol, acol, half_life=HALF_LIFE_RATES, K=SHRINK_K, ref_date=None):
        d = df.dropna(subset=[hcol, acol, "Date"])
        self.ok = len(d) >= 100
        if not self.ok:
            return
        teams = sorted(set(d.HomeTeam) | set(d.AwayTeam))
        n = len(teams)
        idx = {t: i for i, t in enumerate(teams)}
        hi = d.HomeTeam.map(idx).values
        ai = d.AwayTeam.map(idx).values
        xh = d[hcol].values.astype(float)
        xa = d[acol].values.astype(float)
        ref = ref_date if ref_date is not None else d.Date.max()
        age = (ref - d.Date).dt.days.clip(lower=0).values
        w = np.exp(-math.log(2) / half_life * age)
        mh = float((w * xh).sum() / w.sum())
        ma = float((w * xa).sum() / w.sum())
        mh, ma = max(mh, 1e-3), max(ma, 1e-3)
        att, dfn = np.ones(n), np.ones(n)
        den = np.zeros(n)
        np.add.at(den, hi, w)
        np.add.at(den, ai, w)
        for _ in range(6):
            num = np.zeros(n)
            np.add.at(num, hi, w * xh / (mh * dfn[ai]))
            np.add.at(num, ai, w * xa / (ma * dfn[hi]))
            att = (num + K) / (den + K)
            num = np.zeros(n)
            np.add.at(num, hi, w * xa / (ma * att[ai]))
            np.add.at(num, ai, w * xh / (mh * att[hi]))
            dfn = (num + K) / (den + K)
        mu_h = mh * att[hi] * dfn[ai]
        mu_a = ma * att[ai] * dfn[hi]
        num = (w * ((xh - mu_h) ** 2 - mu_h)).sum() + (w * ((xa - mu_a) ** 2 - mu_a)).sum()
        dd = (w * mu_h ** 2).sum() + (w * mu_a ** 2).sum()
        inv_r = num / dd if dd > 0 else 0.0
        self.r = float(np.clip(1.0 / inv_r if inv_r > 1 / 200 else 200.0, 3.0, 200.0))
        self.mh, self.ma = mh, ma
        self.att = dict(zip(teams, att))
        self.dfn = dict(zip(teams, dfn))
        self.resolver = Resolver(teams)

    def find(self, name):
        return self.resolver.find(name) if self.ok else None

    def lams(self, home, away):
        hn, an = self.find(home), self.find(away)
        ah, dh = (self.att[hn], self.dfn[hn]) if hn else (1.0, 1.0)
        aa, da = (self.att[an], self.dfn[an]) if an else (1.0, 1.0)
        return self.mh * ah * da, self.ma * aa * dh, bool(hn), bool(an)


def fit_rate_model(df, hcol, acol, ref_date=None):
    if hcol not in df.columns or df[[hcol, acol]].notna().all(axis=1).sum() < 100:
        return None
    rm = RateModel(df, hcol, acol, ref_date=ref_date)
    return rm if rm.ok else None


class RefereeModel:
    """Hakemin maç basi sari kart/faul ortalamasinin lig ortalamasina orani (kucuk orneklem icin shrinkage)."""

    def __init__(self, df, K=REF_K):
        d = df.dropna(subset=["Referee", "HY", "AY"])
        self.ok = len(d) >= 100
        if not self.ok:
            return
        self.K = K
        d = d.assign(cards=d.HY + d.AY)
        self.avg_c = float(d.cards.mean())
        g = d.groupby("Referee").cards.agg(["count", "sum"])
        self.cards = {n: (int(r["count"]), float(r["sum"])) for n, r in g.iterrows()}
        f = df.dropna(subset=["Referee", "HF", "AF"])
        self.fouls, self.avg_f = {}, None
        if len(f) >= 100:
            f = f.assign(fo=f.HF + f.AF)
            self.avg_f = float(f.fo.mean())
            gf = f.groupby("Referee").fo.agg(["count", "sum"])
            self.fouls = {n: (int(r["count"]), float(r["sum"])) for n, r in gf.iterrows()}
        self.names = list(self.cards)

    def find(self, query):
        if not self.ok or not query:
            return None
        qt = _toks(query)
        if not qt:
            return None
        cands = [n for n in self.names if _toks(n) and _toks(n)[-1] == qt[-1]]
        if len(cands) > 1:
            c2 = [n for n in cands if _toks(n)[0][0] == qt[0][0]]
            cands = c2 or cands
        if len(cands) == 1:
            return cands[0]
        m = difflib.get_close_matches(fold(query), [fold(n) for n in self.names], n=1, cutoff=0.8)
        if m:
            return next(n for n in self.names if fold(n) == m[0])
        return None

    def mod(self, query):
        name = self.find(query)
        if not name:
            return dict(name=None, n=0, cards=1.0, fouls=1.0)
        n, s = self.cards[name]
        cm = (s + self.K * self.avg_c) / ((n + self.K) * self.avg_c)
        fm = 1.0
        if self.avg_f and name in self.fouls:
            nf, sf = self.fouls[name]
            fm = (sf + self.K * self.avg_f) / ((nf + self.K) * self.avg_f)
        return dict(name=name, n=n, cards=float(np.clip(cm, 0.7, 1.4)), fouls=float(np.clip(fm, 0.8, 1.25)))


# =============================================================================
# 7) OLASILIK PAZARLARI
# =============================================================================
def pmf_nb(mu, r, n):
    mu = max(mu, 1e-6)
    pm = nbinom.pmf(np.arange(n + 1), r, r / (r + mu))
    return pm / pm.sum()


def over(pm, line):
    return float(pm[int(math.floor(line)) + 1:].sum())


def goal_markets(M):
    g = np.arange(M.shape[0])
    H, A = np.meshgrid(g, g, indexing="ij")
    T, D = H + A, H - A
    mk = {}

    def put(grp, name, mask):
        mk[(grp, name)] = float(M[mask].sum())

    put("Maç Sonucu", "MS 1", D > 0); put("Maç Sonucu", "MS X", D == 0); put("Maç Sonucu", "MS 2", D < 0)
    p1, px, p2 = mk[("Maç Sonucu", "MS 1")], mk[("Maç Sonucu", "MS X")], mk[("Maç Sonucu", "MS 2")]
    mk[("Çifte Şans", "1X")], mk[("Çifte Şans", "12")], mk[("Çifte Şans", "X2")] = p1 + px, p1 + p2, px + p2
    mk[("Beraberlikte İade", "İade 1")] = p1 / (p1 + p2)
    mk[("Beraberlikte İade", "İade 2")] = p2 / (p1 + p2)
    for L in GOAL_LINES:
        u = float(M[T < L].sum())
        mk[("Gol Alt/Üst", f"{L} Üst")], mk[("Gol Alt/Üst", f"{L} Alt")] = 1 - u, u
    btts = float(M[(H > 0) & (A > 0)].sum())
    mk[("Karşılıklı Gol", "KG Var")], mk[("Karşılıklı Gol", "KG Yok")] = btts, 1 - btts
    for L in TEAM_GOAL_LINES:
        for lab, X in (("Ev", H), ("Dep", A)):
            o = float(M[X > L].sum())
            mk[("Takım Golü", f"{lab} {L} Üst")], mk[("Takım Golü", f"{lab} {L} Alt")] = o, 1 - o
    put("Toplam Gol Aralığı", "0-1 gol", T <= 1); put("Toplam Gol Aralığı", "2-3 gol", (T >= 2) & (T <= 3))
    put("Toplam Gol Aralığı", "4-5 gol", (T >= 4) & (T <= 5)); put("Toplam Gol Aralığı", "6+ gol", T >= 6)
    put("Tek/Çift", "Tek", T % 2 == 1); put("Tek/Çift", "Çift", T % 2 == 0)
    put("Handikaplı MS", "(-1) 1", D >= 2); put("Handikaplı MS", "(-1) X", D == 1); put("Handikaplı MS", "(-1) 2", D <= 0)
    put("Handikaplı MS", "(+1) 1", D >= 0); put("Handikaplı MS", "(+1) X", D == -1); put("Handikaplı MS", "(+1) 2", D <= -2)
    res = {"1": D > 0, "X": D == 0, "2": D < 0}
    for k, m in res.items():
        put("MS + 2.5", f"{k} & Üst", m & (T >= 3)); put("MS + 2.5", f"{k} & Alt", m & (T < 3))
        put("MS + KG", f"{k} & Var", m & (H > 0) & (A > 0)); put("MS + KG", f"{k} & Yok", m & ((H == 0) | (A == 0)))
    bt = (H > 0) & (A > 0)
    put("KG + 2.5", "Var & Üst", bt & (T >= 3)); put("KG + 2.5", "Var & Alt", bt & (T < 3))
    put("KG + 2.5", "Yok & Üst", ~bt & (T >= 3)); put("KG + 2.5", "Yok & Alt", ~bt & (T < 3))
    return mk


def top_scores(M, k=5):
    order = np.argsort(M.ravel())[::-1][:k]
    return ", ".join(f"{i // M.shape[1]}-{i % M.shape[1]} (%{M.ravel()[i] * 100:.1f})" for i in order)


def half_markets(lam_h, lam_a, ratio, n=8):
    """Iki yarinin bagimsiz Poisson oldugu yaklasim: Ilk Yari ve IY/MS. (DC matrisiyle birebir tutmaz.)"""
    g = np.arange(n + 1)
    p1h, p1a = poisson.pmf(g, lam_h * ratio), poisson.pmf(g, lam_a * ratio)
    p2h, p2a = poisson.pmf(g, lam_h * (1 - ratio)), poisson.pmf(g, lam_a * (1 - ratio))
    J1, J2 = np.outer(p1h, p1a), np.outer(p2h, p2a)
    J1, J2 = J1 / J1.sum(), J2 / J2.sum()
    I, J = np.meshgrid(g, g, indexing="ij")
    d1, q1 = (I - J).ravel(), J1.ravel()
    d2, q2 = (I - J).ravel(), J2.ravel()
    mk = {}
    ht = {"1": d1 > 0, "X": d1 == 0, "2": d1 < 0}
    for k, m in ht.items():
        mk[("İlk Yarı Sonucu", f"İY {k}")] = float(q1[m].sum())
    T1 = (I + J).ravel()
    for L in (0.5, 1.5, 2.5):
        o = float(q1[T1 > L].sum())
        mk[("İlk Yarı Gol", f"İY {L} Üst")], mk[("İlk Yarı Gol", f"İY {L} Alt")] = o, 1 - o
    S = d1[:, None] + d2[None, :]
    P = q1[:, None] * q2[None, :]
    for hk, hm in ht.items():
        sub = P[hm]
        s_sub = S[hm]
        mk[("İY/MS", f"{hk}/1")] = float(sub[s_sub > 0].sum())
        mk[("İY/MS", f"{hk}/X")] = float(sub[s_sub == 0].sum())
        mk[("İY/MS", f"{hk}/2")] = float(sub[s_sub < 0].sum())
    return mk


def count_markets(grp, ph, pa, total_lines, team_lines, cmp_names=None):
    """Iki takimin bagimsiz sayim dagilimlarindan toplam/takim Alt-Ust (+ istege bagli 'daha cok' pazari)."""
    mk = {}
    pt = np.convolve(ph, pa)
    for L in total_lines:
        o = over(pt, L)
        mk[(grp, f"Toplam {L} Üst")], mk[(grp, f"Toplam {L} Alt")] = o, 1 - o
    for L in team_lines:
        for lab, pm in (("Ev", ph), ("Dep", pa)):
            o = over(pm, L)
            mk[(grp, f"{lab} {L} Üst")], mk[(grp, f"{lab} {L} Alt")] = o, 1 - o
    if cmp_names:
        J = np.outer(ph, pa)
        mk[(grp, cmp_names[0])] = float(np.tril(J, -1).sum())
        mk[(grp, cmp_names[1])] = float(np.trace(J))
        mk[(grp, cmp_names[2])] = float(np.triu(J, 1).sum())
    return mk, pt


# =============================================================================
# 8) LIG VERISI + BAGLAM
# =============================================================================
class LeagueData:
    def __init__(self, code, df, need_dc=True):
        self.code, self.name, self.df = code, DOMESTIC[code]["name"], df
        self.dc = DixonColes().fit(df) if need_dc else None
        self.names = Resolver(sorted(set(df.HomeTeam) | set(df.AwayTeam)))
        self.avg_goals = float((df.FTHG + df.FTAG).tail(600).mean())
        ok = df.dropna(subset=["HTHG", "HTAG"])
        tot = float((ok.FTHG + ok.FTAG).sum())
        self.ht_ratio = float((ok.HTHG + ok.HTAG).sum() / tot) if len(ok) >= 100 and tot > 0 else HT_RATIO_DEFAULT
        self.rates = {}
        for stat, (h, a) in STATS.items():
            rm = fit_rate_model(df, h, a)
            if rm:
                self.rates[stat] = rm
        self.ref = RefereeModel(df)
        if not self.ref.ok:
            self.ref = None
        rd = df.dropna(subset=["HR", "AR"]).tail(600)
        self.red = (float(rd.HR.mean()), float(rd.AR.mean())) if len(rd) >= 100 else None
        cur = df[df.season == season_codes(1)[0]]
        sg = {}
        for r in cur.itertuples():
            sg[r.HomeTeam] = sg.get(r.HomeTeam, 0) + r.FTHG
            sg[r.AwayTeam] = sg.get(r.AwayTeam, 0) + r.FTAG
        self.season_goals = sg

    def availability(self):
        have = [k for k in ("corners", "yellow", "fouls") if k in self.rates]
        return dict(maç=len(self.df), korner="korner" if "corners" in have else "-",
                    kart="kart" if "yellow" in have else "-", faul="faul" if "fouls" in have else "-",
                    hakem="var" if self.ref else "-", kirmizi="var" if self.red else "-")


class Ctx:
    def __init__(self):
        self.leagues, self.elo_map, self.elo_res = {}, {}, None
        self.referees, self.pool_base = {}, {}
        self.player_pool, self.pool_res = {}, None
        self.injuries, self.inj_res = {}, None
        self.market, self.cup_source = {}, "auto"

    def compute_pool_base(self):
        for stat in STATS:
            items = [(L.rates[stat].mh, L.rates[stat].ma, L.rates[stat].r) for L in self.leagues.values() if stat in L.rates]
            if items:
                self.pool_base[stat] = tuple(float(np.mean([i[k] for i in items])) for k in range(3))

    def build_player_pool(self):
        season = season_start_year()
        for code, L in self.leagues.items():
            for p in apif_topscorers(DOMESTIC[code]["apif"], season):
                tn = L.names.find(p["team"])
                tg = L.season_goals.get(tn) if tn else None
                if not tg:
                    continue
                e = self.player_pool.setdefault(tn, dict(team_goals=tg, players=[]))
                e["players"].append(p)
        self.pool_res = Resolver(list(self.player_pool)) if self.player_pool else None

    def set_injuries(self, inj):
        self.injuries = inj
        self.inj_res = Resolver(list(inj)) if inj else None


# =============================================================================
# 9) TEK MAC SIMULASYONU
# =============================================================================
def goal_matrix(code, home, away, ctx):
    L = ctx.leagues.get(code)
    Mdc = Me = None
    new_teams = []
    mp = ctx.market.get((canon(home), canon(away))) if code in CUPS else None
    if mp and ctx.cup_source == "market":
        return market_matrix(mp), f"Piyasa-türevli ({mp['n']} kitapçı)"
    if L and L.dc:
        hn, an = L.dc.resolver.find(home), L.dc.resolver.find(away)
        new_teams = [t for t, n_ in ((home, hn), (away, an)) if not n_]
        if new_teams and not (hn or an):
            warn(f"İki takımın da geçmişi yok, maç atlandı: {home} - {away}")
        else:
            if new_teams:
                warn(f"Geçmişi olmayan takım (alt-3'lük ortalaması varsayıldı, düşük güven): {', '.join(new_teams)} [{L.name}]")
            Mdc = L.dc.matrix(hn or home, an or away, allow_new=True)
    if ctx.elo_res:
        eh, ea = ctx.elo_res.find(home), ctx.elo_res.find(away)
        if eh and ea:
            Me = elo_matrix(ctx.elo_map[eh], ctx.elo_map[ea], L.avg_goals if L else CUP_AVG_GOALS)
        else:
            warn(f"ClubElo'da eşleşmeyen takım: {home if not eh else away}")
    tag = f" | YENİ TAKIM varsayımı: {', '.join(new_teams)}" if new_teams else ""
    if Mdc is not None and Me is not None:
        return W_DC * Mdc + W_ELO * Me, f"Dixon-Coles %{int(W_DC * 100)} + Elo %{int(W_ELO * 100)}{tag}"
    if Mdc is not None:
        return Mdc, "Dixon-Coles" + tag
    if Me is not None:
        return Me, "Elo (kupa/yedek)"
    if mp and ctx.cup_source != "elo":
        return market_matrix(mp), f"Piyasa-türevli ({mp['n']} kitapçı; ClubElo yok)"
    if code in CUPS:
        warn(f"Kupa maçı hesaplanamadı (Elo yok, piyasa oranı yok): {home} - {away}")
    return None, None


def rate_lams(stat, code, home, away, ctx):
    if code in ctx.leagues:
        rm = ctx.leagues[code].rates.get(stat)
        if rm is None:
            return None
        lh, la, fh, fa = rm.lams(home, away)
        return dict(lh=lh, la=la, r=rm.r, fh=fh, fa=fa)
    base = ctx.pool_base.get(stat)
    if not base:
        return None

    def look(team):
        for L in ctx.leagues.values():
            rm = L.rates.get(stat)
            n = rm.find(team) if rm else None
            if n:
                return rm.att[n], rm.dfn[n], rm.r, True
        return 1.0, 1.0, None, False

    ah, dh, rh, fh = look(home)
    aa, da, ra, fa = look(away)
    rs = [x for x in (rh, ra) if x]
    return dict(lh=base[0] * ah * da, la=base[1] * aa * dh, r=float(np.mean(rs)) if rs else base[2], fh=fh, fa=fa)


def referee_mod(code, ref_name, ctx):
    """Hakem carpani. Kupa maclarinda hakem ic lig verisinden bulunursa etkisi yariya (karekok) indirilir."""
    if not ref_name:
        return dict(name=None, n=0, cards=1.0, fouls=1.0)
    if code in ctx.leagues:
        L = ctx.leagues[code]
        return L.ref.mod(ref_name) if L.ref else dict(name=None, n=0, cards=1.0, fouls=1.0)
    for L in ctx.leagues.values():
        if L.ref:
            m = L.ref.mod(ref_name)
            if m["name"]:
                m["cards"], m["fouls"] = math.sqrt(m["cards"]), math.sqrt(m["fouls"])
                return m
    return dict(name=None, n=0, cards=1.0, fouls=1.0)


def player_rows(fx, lam_h, lam_a, ctx):
    rows = []
    if not ctx.pool_res:
        return rows
    for side, team, lam in (("Ev", fx["home"], lam_h), ("Dep", fx["away"], lam_a)):
        key = ctx.pool_res.find(team)
        if not key:
            continue
        ent = ctx.player_pool[key]
        inj = {}
        if ctx.inj_res:
            ik = ctx.inj_res.find(team)
            inj = ctx.injuries.get(ik, {}) if ik else {}
        for p in ent["players"]:
            share = min(0.6, p["goals"] / (ent["team_goals"] + 1.0))
            status = inj.get(fold(p["name"]))
            factor, note = 1.0, ""
            if status == "Missing Fixture":
                factor, note = 0.0, "Sakat/cezalı (oynamıyor varsayıldı)"
            elif status:
                factor, note = 0.6, "Şüpheli (olasılık %40 azaltıldı)"
            if p["pen"] >= 1:
                note = (note + "; " if note else "") + "Penaltı golü var"
            li = lam * share * factor
            pr = 1 - math.exp(-li)
            rows.append(dict(date=fx["when"].strftime("%d.%m %H:%M"), comp=fx["comp"], match=f"{fx['home']} - {fx['away']}",
                             side=side, team=team, player=p["name"], goals=p["goals"], share=share, lam=li,
                             p=pr, note=note))
    return rows


def simulate(fx, ctx):
    code, home, away = fx["code"], fx["home"], fx["away"]
    L = ctx.leagues.get(code)
    M, src = goal_matrix(code, home, away, ctx)
    if M is None:
        warn(f"Gol modeli kurulamadı, maç atlandı: {home} - {away}")
        return None
    g = np.arange(M.shape[0])
    lam_h = float((M.sum(axis=1) * g).sum())
    lam_a = float((M.sum(axis=0) * g).sum())
    mk = goal_markets(M)
    mk.update(half_markets(lam_h, lam_a, L.ht_ratio if L else HT_RATIO_DEFAULT))
    notes, S = [], {}

    # hakem
    ref_q = ctx.referees.get((canon(home), canon(away)))
    rm_ = referee_mod(code, ref_q, ctx)
    if ref_q and not rm_["name"]:
        notes.append(f"Hakem '{ref_q}' geçmiş veride bulunamadı (çarpan 1.0)")
    if not ref_q:
        notes.append("Hakem atanmadı/girilmedi (çarpan 1.0)")

    # korner
    cl = rate_lams("corners", code, home, away, ctx)
    if cl:
        ph, pa = pmf_nb(cl["lh"], cl["r"], 30), pmf_nb(cl["la"], cl["r"], 30)
        cm, _ = count_markets("Korner", ph, pa, CORNER_LINES, TEAM_CORNER_LINES, ("Korner Ev çok", "Korner eşit", "Korner Dep çok"))
        mk.update(cm)
        S.update(c_h=cl["lh"], c_a=cl["la"], c_t=cl["lh"] + cl["la"])
        if not (cl["fh"] and cl["fa"]):
            notes.append("Korner: bir takımın geçmiş verisi yok (lig ortalaması)")
    else:
        notes.append("Korner verisi yok")

    # sari kart (+ hakem carpani), kirmizi, faul
    yl = rate_lams("yellow", code, home, away, ctx)
    if yl:
        lh, la = yl["lh"] * rm_["cards"], yl["la"] * rm_["cards"]
        ph, pa = pmf_nb(lh, yl["r"], 15), pmf_nb(la, yl["r"], 15)
        cm, _ = count_markets("Sarı Kart", ph, pa, YELLOW_LINES, TEAM_YELLOW_LINES, ("Sarı Ev çok", "Sarı eşit", "Sarı Dep çok"))
        mk.update(cm)
        S.update(y_h=lh, y_a=la, y_t=lh + la)
        if not (yl["fh"] and yl["fa"]):
            notes.append("Kart: bir takımın geçmiş verisi yok (lig ortalaması)")
        if code in ctx.leagues and ctx.leagues[code].red:
            rh, ra = ctx.leagues[code].red
            f = math.sqrt(rm_["cards"])
            lr = (rh + ra) * f
            mk[("Kırmızı Kart", "Kırmızı var")], mk[("Kırmızı Kart", "Kırmızı yok")] = 1 - math.exp(-lr), math.exp(-lr)
            mk[("Kırmızı Kart", "Ev kırmızı")] = 1 - math.exp(-rh * f)
            mk[("Kırmızı Kart", "Dep kırmızı")] = 1 - math.exp(-ra * f)
            S["red"] = 1 - math.exp(-lr)
    else:
        notes.append("Kart verisi yok (extra_data/<KOD>.csv ile ekleyebilirsin)")
    fl = rate_lams("fouls", code, home, away, ctx)
    if fl:
        ph, pa = pmf_nb(fl["lh"] * rm_["fouls"], fl["r"], 45), pmf_nb(fl["la"] * rm_["fouls"], fl["r"], 45)
        fm, _ = count_markets("Faul", ph, pa, FOUL_LINES, ())
        mk.update(fm)
        S["f_t"] = (fl["lh"] + fl["la"]) * rm_["fouls"]

    G = lambda grp, name: mk.get((grp, name))
    S.update(date=fx["when"].strftime("%d.%m %H:%M"), comp=fx["comp"], match=f"{home} - {away}", xg_h=lam_h, xg_a=lam_a,
             p1=G("Maç Sonucu", "MS 1"), px=G("Maç Sonucu", "MS X"), p2=G("Maç Sonucu", "MS 2"),
             p1x=G("Çifte Şans", "1X"), p12=G("Çifte Şans", "12"), px2=G("Çifte Şans", "X2"),
             o15=G("Gol Alt/Üst", "1.5 Üst"), o25=G("Gol Alt/Üst", "2.5 Üst"), u25=G("Gol Alt/Üst", "2.5 Alt"),
             o35=G("Gol Alt/Üst", "3.5 Üst"), btts=G("Karşılıklı Gol", "KG Var"), nobtts=G("Karşılıklı Gol", "KG Yok"),
             ht1=G("İlk Yarı Sonucu", "İY 1"), htx=G("İlk Yarı Sonucu", "İY X"), ht2=G("İlk Yarı Sonucu", "İY 2"),
             c85=G("Korner", "Toplam 8.5 Üst"), c95=G("Korner", "Toplam 9.5 Üst"), c105=G("Korner", "Toplam 10.5 Üst"),
             y35=G("Sarı Kart", "Toplam 3.5 Üst"), y45=G("Sarı Kart", "Toplam 4.5 Üst"),
             ref=rm_["name"] or ref_q or "-", ref_mod=rm_["cards"] if rm_["name"] else None,
             top=top_scores(M), src=src, note=" | ".join(notes))
    players = player_rows(fx, lam_h, lam_a, ctx) if ctx.pool_res else []
    return dict(summary=S, markets=mk, players=players, fx=fx)


# =============================================================================
# 10) EXCEL
# =============================================================================
SUMMARY_COLS = [
    ("Tarih (TSI)", "date", None, 12), ("Turnuva", "comp", None, 16), ("Maç", "match", None, 36),
    ("Ev xG", "xg_h", "0.00", 7), ("Dep xG", "xg_a", "0.00", 7),
    ("MS 1", "p1", "pct", 8), ("MS X", "px", "pct", 8), ("MS 2", "p2", "pct", 8),
    ("ÇŞ 1X", "p1x", "pct", 8), ("ÇŞ 12", "p12", "pct", 8), ("ÇŞ X2", "px2", "pct", 8),
    ("1.5 Üst", "o15", "pct", 8), ("2.5 Üst", "o25", "pct", 8), ("2.5 Alt", "u25", "pct", 8), ("3.5 Üst", "o35", "pct", 8),
    ("KG Var", "btts", "pct", 8), ("KG Yok", "nobtts", "pct", 8),
    ("İY 1", "ht1", "pct", 8), ("İY X", "htx", "pct", 8), ("İY 2", "ht2", "pct", 8),
    ("Ev korner", "c_h", "0.0", 8), ("Dep korner", "c_a", "0.0", 8), ("Top. korner", "c_t", "0.0", 8),
    ("Korner 8.5 Üst", "c85", "pct", 9), ("Korner 9.5 Üst", "c95", "pct", 9), ("Korner 10.5 Üst", "c105", "pct", 9),
    ("Ev sarı", "y_h", "0.00", 7), ("Dep sarı", "y_a", "0.00", 7), ("Top. sarı", "y_t", "0.00", 7),
    ("Sarı 3.5 Üst", "y35", "pct", 9), ("Sarı 4.5 Üst", "y45", "pct", 9), ("Kırmızı ≥1", "red", "pct", 9),
    ("Top. faul", "f_t", "0.0", 8),
    ("Hakem", "ref", None, 18), ("Hakem kart çarpanı", "ref_mod", "0.00", 10),
    ("En olası skorlar", "top", None, 46), ("Model", "src", None, 24), ("Veri notu", "note", None, 60),
]


def _header(ws, labels):
    ws.append(labels)
    fill = PatternFill("solid", fgColor="1F3864")
    for c in ws[1]:
        c.font = Font(bold=True, color="FFFFFF")
        c.fill = fill
        c.alignment = Alignment(wrap_text=True, vertical="center")
    ws.row_dimensions[1].height = 34


def write_excel(results, fname, extra_notes):
    wb = Workbook()
    ws = wb.active
    ws.title = "Özet"
    _header(ws, [c[0] for c in SUMMARY_COLS])
    for r in sorted(results, key=lambda r: (r["fx"]["when"], r["summary"]["match"])):
        ws.append([r["summary"].get(c[1]) for c in SUMMARY_COLS])
    for j, (_, _, fmt, w) in enumerate(SUMMARY_COLS, start=1):
        ws.column_dimensions[get_column_letter(j)].width = w
        if fmt:
            for i in range(2, ws.max_row + 1):
                ws.cell(i, j).number_format = "0.0%" if fmt == "pct" else fmt
        if fmt == "pct" and ws.max_row > 1:
            ws.conditional_formatting.add(f"{get_column_letter(j)}2:{get_column_letter(j)}{ws.max_row}",
                                          ColorScaleRule(start_type="num", start_value=0, start_color="FFFFFF",
                                                         end_type="num", end_value=1, end_color="63BE7B"))
    ws.freeze_panes = "D2"
    ws.auto_filter.ref = ws.dimensions

    wl = wb.create_sheet("Tüm Pazarlar")
    _header(wl, ["Tarih (TSI)", "Turnuva", "Maç", "Grup", "Pazar", "Olasılık", "Adil oran"])
    for r in sorted(results, key=lambda r: (r["fx"]["when"], r["summary"]["match"])):
        s = r["summary"]
        for (grp, name), p in r["markets"].items():
            wl.append([s["date"], s["comp"], s["match"], grp, name, p, round(1 / p, 2) if p > 0.0005 else None])
    for j, w in enumerate([12, 16, 36, 20, 22, 10, 10], start=1):
        wl.column_dimensions[get_column_letter(j)].width = w
    for i in range(2, wl.max_row + 1):
        wl.cell(i, 6).number_format = "0.0%"
    wl.freeze_panes = "A2"
    wl.auto_filter.ref = wl.dimensions

    pl = [p for r in results for p in r["players"]]
    if pl:
        wp = wb.create_sheet("Oyuncu Golü")
        _header(wp, ["Tarih (TSI)", "Turnuva", "Maç", "Taraf", "Takım", "Oyuncu", "Sezon golü", "Takım gol payı",
                     "Beklenen gol", "Gol atar %", "Adil oran", "Not"])
        for p in sorted(pl, key=lambda p: (p["match"], -p["p"])):
            wp.append([p["date"], p["comp"], p["match"], p["side"], p["team"], p["player"], p["goals"], p["share"],
                       p["lam"], p["p"], round(1 / p["p"], 2) if p["p"] > 0.001 else None, p["note"]])
        for j, w in enumerate([12, 16, 36, 7, 22, 22, 10, 11, 11, 10, 9, 44], start=1):
            wp.column_dimensions[get_column_letter(j)].width = w
        for i in range(2, wp.max_row + 1):
            wp.cell(i, 8).number_format = "0.0%"
            wp.cell(i, 9).number_format = "0.00"
            wp.cell(i, 10).number_format = "0.0%"
        wp.freeze_panes = "A2"
        wp.auto_filter.ref = wp.dimensions

    wn = wb.create_sheet("Notlar")
    wn.append(["Bilgi / veri kapsamı / uyarılar"])
    wn["A1"].font = Font(bold=True)
    for line in extra_notes:
        wn.append([line])
    wn.append([""])
    wn.append(["UYARILAR"])
    for w_ in sorted(set(WARN)):
        wn.append([w_])
    wn.column_dimensions["A"].width = 140
    wb.save(fname)


# =============================================================================
# 11) CALISTIRMA MODLARI
# =============================================================================
def select_codes(only):
    allc = list(DOMESTIC) + list(CUPS)
    if not only:
        return allc
    toks = [t.strip().lower() for t in only.split(",") if t.strip()]
    sel = []
    for c in allc:
        name = (DOMESTIC.get(c) or CUPS.get(c))["name"].lower()
        if any(t == c.lower() or t in fold(name) for t in toks):
            sel.append(c)
    return sel


def build_context(codes, need_dc_for, want_players):
    ctx = Ctx()
    dom = list(DOMESTIC)  # takim katsayilari icin hep tum ic ligleri yukle (kupa maclari da bunlari kullanir)
    for code in dom:
        print(f"[{DOMESTIC[code]['name']}] geçmiş veri yükleniyor"
              + (" ve Dixon-Coles eğitiliyor..." if code in need_dc_for else "..."))
        df = load_history(code, 3)
        if df.empty:
            continue
        L = LeagueData(code, df, need_dc=code in need_dc_for)
        if code in need_dc_for and L.dc is None:
            warn(f"{L.name}: DC kurulamadı (yeterli geçmiş veri yok)")
        ctx.leagues[code] = L
    ctx.compute_pool_base()
    ctx.elo_map = load_elo()
    ctx.elo_res = Resolver(list(ctx.elo_map)) if ctx.elo_map else None
    if want_players:
        if not APIFOOTBALL_KEY:
            warn("--players için APIFOOTBALL_KEY gerekli; oyuncu modülü atlandı")
        else:
            ctx.build_player_pool()
    return ctx


def availability_notes(ctx):
    notes = ["Veri kapsamı (football-data.co.uk):"]
    for code, L in ctx.leagues.items():
        a = L.availability()
        notes.append(f"  {L.name}: {a['maç']} maç | korner={a['korner']} kart={a['kart']} faul={a['faul']} "
                     f"hakem={a['hakem']} kırmızı={a['kirmizi']}")
    notes += [
        "Veri olmayan pazarlar boş bırakılır. Hakem geçmişi football-data'da yalnız Premier League için var; diğer liglerde hakem çarpanı 1.0 kalır.",
        "Backtest (2025-26, 8 lig, ~2600 maç): korner/kart takım modeli lig ortalamasından yalnız ~%0.6/%1.3 daha iyi; gol modeli (şut-xG harmanıyla) kapanış piyasasının 1X2'de ~0.019 log-loss gerisinde.",
        "Kupa maçları: ClubElo varsa Elo (Alt/Üst ve KG tüm maçlarda aynı çıkar), yoksa Odds API piyasa-türevli (her maça özgü; model değil piyasa görüşüdür). --cup-source ile seç.",
        "Bu yüzden yüzdeleri 'piyasadan üstün bilgi' değil 'kalibre referans olasılık' olarak oku. extra_data/<KOD>.csv ile kendi verini ekleyebilirsin.",
        "Gol modeli: Dixon-Coles (zaman ağırlıklı) + ClubElo. Kupa maçlarında yalnız Elo. Korner/kart: takım katsayıları + Negatif Binom.",
        "İY ve İY/MS: iki yarının bağımsız Poisson olduğu yaklaşım. Ev ve deplasman korner/kart sayıları bağımsız varsayılır.",
        "Kart pazarı = sarı kart sayısı. Bahis sitesi kırmızıyı 1 veya 2 puan sayabilir, kural sayfasını kontrol et.",
        "Oyuncu golü kaba bir yaklaşımdır: takımın beklenen golü x oyuncunun sezonluk takım gol payı (yalnız ligin ilk 20 golcüsü).",
    ]
    return notes


def run_scan(args):
    t0 = pd.Timestamp.now(tz=TSI).floor("min")
    t1 = t0 + pd.Timedelta(days=args.days)
    codes = select_codes(args.only)
    dom_sel = [c for c in codes if c in DOMESTIC]
    cup_sel = [c for c in codes if c in CUPS]
    print(f"Pencere (TSI): {t0:%d.%m %H:%M} -> {t1:%d.%m %H:%M} | seçili: {', '.join(codes)}")
    fixtures = fetch_fd_fixtures(dom_sel, t0, t1) + fetch_cup_fixtures(cup_sel, t0, t1)
    if args.fixtures_file:
        fixtures += read_fixtures_file(args.fixtures_file, t0, t1)
    if not fixtures:
        print("Pencerede maç bulunamadı (sezon arası/uluslararası ara olabilir ya da kaynak erişilemedi).")
        for w_ in WARN:
            print("UYARI:", w_)
        return
    print(f"{len(fixtures)} maç bulundu.")
    need_dc = set(dom_sel) | {f["code"] for f in fixtures if f["code"] in DOMESTIC}
    ctx = build_context(codes, need_dc, args.players)
    if cup_sel and not ctx.elo_map:
        print("\nUYARI: ClubElo yok -> kupa maclari piyasa-turevli yedekle (Odds API oranlari) hesaplanacak. ClubElo icin: local_data/elo.csv")
    if not ctx.leagues:
        print("\nGecmis veri HIC yuklenemedi, bu yuzden model kurulamaz (uydurma ortalamayla devam etmiyorum).")
        print("1) python match_simulator_pro.py diag   -> hangi kaynak neden engelleniyor goster")
        print("2) Tarayicidan indirip local_data/ klasorune koy, ornek: local_data/E0_2526.csv, E0_2425.csv ...")
        print("   Adres: https://www.football-data.co.uk/mmz4281/2526/E0.csv  (2526 = sezon, E0 = lig kodu)")
        print("3) cache/ klasorunu sil ve tekrar dene.")
        for w_ in sorted(set(WARN))[:6]:
            print("  UYARI:", w_[:200])
        return

    ctx.referees = {}
    for f_ in fixtures:
        if f_.get("ref"):
            ctx.referees[(canon(f_["home"]), canon(f_["away"]))] = f_["ref"]
    ctx.referees.update(apif_referees(sorted({f["code"] for f in fixtures}), t0, t1))
    ctx.referees.update(load_referee_csv(args.referees))
    if args.players and APIFOOTBALL_KEY:
        ctx.set_injuries(apif_injuries(sorted({f["code"] for f in fixtures}), t0, t1))

    ctx.cup_source = args.cup_source
    cup_codes = sorted({f["code"] for f in fixtures if f["code"] in CUPS})
    if cup_codes and args.cup_source != "elo" and (args.cup_source == "market" or not ctx.elo_map):
        ctx.market = fetch_cup_odds(cup_codes, t0, t1)
        print(f"Kupa güç kaynağı: piyasa-türevli ({len(ctx.market)} maç için oran bulundu)")

    results = []
    for fx in sorted(fixtures, key=lambda f: f["when"]):
        try:
            r = simulate(fx, ctx)
        except Exception as e:
            warn(f"Hata: {fx['home']} - {fx['away']}: {type(e).__name__}: {e}")
            continue
        if r:
            results.append(r)
            s = r["summary"]
            kor = f" Kor {s['c_t']:.1f}" if "c_t" in s else ""
            kar = f" Sarı {s['y_t']:.1f}" if "y_t" in s else ""
            print(f"  {s['date']} {s['match'][:34]:34s} 1/X/2 %{s['p1'] * 100:.0f}/%{s['px'] * 100:.0f}/%{s['p2'] * 100:.0f} "
                  f"2.5Ü %{s['o25'] * 100:.0f} KG %{s['btts'] * 100:.0f}{kor}{kar}")
    if not results:
        print("Hiçbir maç hesaplanamadı. Uyarılar:")
        for w_ in WARN:
            print("  -", w_)
        return
    fname = f"Mac_Analizi_{dt.datetime.now():%Y-%m-%d_%H%M}.xlsx"
    try:
        write_excel(results, fname, availability_notes(ctx))
    except PermissionError:
        sys.exit("Excel dosyası açık, kapatıp tekrar çalıştır.")
    tpl = pd.DataFrame([dict(Home=r["fx"]["home"], Away=r["fx"]["away"], Referee=r["summary"]["ref"] if r["summary"]["ref"] != "-" else "")
                        for r in results])
    tpl.to_csv("referees_template.csv", index=False, encoding="utf-8-sig")
    print(f"\nKaydedildi: {fname} ({len(results)} maç)")
    print("Hakemleri referees_template.csv'ye yazıp 'referees.csv' adıyla kaydedersen sonraki taramada kart modeline girer.")
    if WARN:
        print(f"{len(set(WARN))} uyarı -> Excel'de 'Notlar' sayfası")


def run_match(args):
    code = args.comp
    if code not in DOMESTIC and code not in CUPS:
        sys.exit(f"Bilinmeyen --comp. Seçenekler: {', '.join(list(DOMESTIC) + list(CUPS))}")
    ctx = build_context([code], {code} if code in DOMESTIC else set(), False)
    if args.referee:
        ctx.referees[(canon(args.home), canon(args.away))] = args.referee
    fx = dict(code=code, comp=(DOMESTIC.get(code) or CUPS.get(code))["name"], when=pd.Timestamp.now(tz=TSI),
              home=args.home, away=args.away)
    r = simulate(fx, ctx)
    if not r:
        sys.exit("Hesaplanamadı: " + "; ".join(WARN))
    print(f"\n{args.home} - {args.away}  [{r['summary']['src']}]  xG {r['summary']['xg_h']:.2f} - {r['summary']['xg_a']:.2f}")
    print("En olası skorlar:", r["summary"]["top"])
    grp_prev = None
    for (grp, name), p in r["markets"].items():
        if grp != grp_prev:
            print(f"\n== {grp}")
            grp_prev = grp
        print(f"  {name:22s} %{p * 100:5.1f}   adil oran {1 / p:7.2f}" if p > 0.0005 else f"  {name:22s} %{p * 100:5.1f}")
    if r["summary"]["note"]:
        print("\nNot:", r["summary"]["note"])


def backtest(args):
    """Yuruyen-pencere (28 gun) testi: model olasiligi ile 'sadece lig oranina bak' tabanini log-loss ile kiyaslar.
    Skill > 0 ise takim-bazli model, naif orandan daha iyi kalibre."""
    test_sc = season_codes(2)[1]
    codes = [c for c in select_codes(args.only) if c in DOMESTIC]
    print(f"Backtest sezonu: {test_sc}, her 28 günde yeniden eğitim\n")
    out = []

    def ll(y, p):
        p = np.clip(np.array(p), 1e-6, 1 - 1e-6)
        y = np.array(y)
        return float(-(y * np.log(p) + (1 - y) * np.log(1 - p)).mean())

    for code in codes:
        df = load_history(code, 4)
        if df.empty:
            continue
        test = df[df.season == test_sc].sort_values("Date")
        if test.empty:
            continue
        rec = {"Gol 2.5 Üst": ([], [], []), "Korner (medyan çizgi)": ([], [], []), "Sarı kart (medyan çizgi)": ([], [], [])}
        for s in pd.date_range(test.Date.min(), test.Date.max(), freq="28D"):
            train = df[df.Date < s]
            blk = test[(test.Date >= s) & (test.Date < s + pd.Timedelta(days=28))]
            dc = DixonColes().fit(train, ref_date=s)
            rms = {k: fit_rate_model(train, h, a, ref_date=s) for k, (h, a) in STATS.items() if k not in ("fouls", "shots", "sot")}
            tail = train.tail(760)
            base_g = float(((tail.FTHG + tail.FTAG) > 2.5).mean())
            lines = {}
            for k, (h, a) in (("corners", STATS["corners"]), ("yellow", STATS["yellow"])):
                tt = tail.dropna(subset=[h, a])
                if len(tt) >= 100:
                    tot = tt[h] + tt[a]
                    lines[k] = (math.floor(tot.median()) + 0.5, float((tot > math.floor(tot.median()) + 0.5).mean()))
            for r in blk.to_dict("records"):
                if dc is not None:
                    M = dc.matrix(r["HomeTeam"], r["AwayTeam"])
                    if M is not None:
                        g = np.arange(M.shape[0])
                        T = np.add.outer(g, g)
                        rec["Gol 2.5 Üst"][0].append(float(r["FTHG"] + r["FTAG"] > 2.5))
                        rec["Gol 2.5 Üst"][1].append(float(M[T >= 3].sum()))
                        rec["Gol 2.5 Üst"][2].append(base_g)
                for k, key in (("corners", "Korner (medyan çizgi)"), ("yellow", "Sarı kart (medyan çizgi)")):
                    rm = rms.get(k)
                    h, a = STATS[k]
                    if rm is None or k not in lines or pd.isna(r[h]) or pd.isna(r[a]):
                        continue
                    lh, la, _, _ = rm.lams(r["HomeTeam"], r["AwayTeam"])
                    pt = np.convolve(pmf_nb(lh, rm.r, 30), pmf_nb(la, rm.r, 30))
                    line, base = lines[k]
                    rec[key][0].append(float(r[h] + r[a] > line))
                    rec[key][1].append(over(pt, line))
                    rec[key][2].append(base)
        for key, (y, pm, pb) in rec.items():
            if len(y) >= 50:
                lm, lb = ll(y, pm), ll(y, pb)
                out.append(dict(Lig=DOMESTIC[code]["name"], Pazar=key, Maç=len(y), LogLoss_Model=round(lm, 4),
                                LogLoss_Naif=round(lb, 4), Skill_pct=round(100 * (1 - lm / lb), 2)))
    if not out:
        print("Backtest verisi oluşmadı.")
        return
    print(pd.DataFrame(out).to_string(index=False))
    print("\nYORUM: Skill_pct > 0 → takım bazlı model, 'her maça lig oranını ver' yönteminden daha iyi. "
          "≈0 veya negatif → o pazarda takım bilgisi ek değer üretmiyor.\n"
          "Bu test BAHİS SİTESİ oranına karşı değildir; korner/kart için ücretsiz kapanış oranı verisi yoktur.")


def diag(args):
    """Kaynaklara erisimi ayrintili test eder (SSL acik/kapali, DNS, yonlendirme, ilk karakterler)."""
    import socket
    from urllib.parse import urlparse
    tests = [("football-data gecmis CSV", "https://www.football-data.co.uk/mmz4281/2526/E0.csv"),
             ("football-data fikstur", "https://www.football-data.co.uk/fixtures.csv"),
             ("ClubElo", "http://api.clubelo.com/" + dt.date.today().isoformat()),
             ("The Odds API (anahtarsiz: 401 beklenir)", "https://api.the-odds-api.com/v4/sports/")]
    import urllib3
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    for label, url in tests:
        host = urlparse(url).hostname
        try:
            ip = socket.gethostbyname(host)
        except Exception as e:
            ip = f"DNS HATASI ({e})"
        print(f"\n== {label}\n   {url}\n   DNS: {host} -> {ip}")
        for verify in (True, False):
            try:
                r = requests.get(url, headers=UA, timeout=TIMEOUT, verify=verify, allow_redirects=True)
                body = r.content[:140].decode("latin-1", "replace").replace("\r", " ").replace("\n", " ")
                kind = "HTML (engel/koruma olabilir)" if r.content.lstrip()[:1] == b"<" else "veri gibi gorunuyor"
                print(f"   SSL dogrulama={'ACIK ' if verify else 'KAPALI'}: HTTP {r.status_code} | "
                      f"{r.headers.get('content-type', '?')} | {len(r.content)} bayt | son URL: {r.url} | {kind}")
                print(f"      ilk karakterler: {body!r}")
            except Exception as e:
                print(f"   SSL dogrulama={'ACIK ' if verify else 'KAPALI'}: HATA {type(e).__name__}: {str(e)[:160]}")
    print("\nYORUM: ACIK dogrulamada veri geliyorsa --insecure KULLANMA. Yalniz KAPALI iken 'HTML' geliyorsa "
          "bu bir engelleme/ara sayfadir. Tarayicida da acilmiyorsa VPN veya local_data/ ile elle indir.")


def main():
    global VERIFY_SSL, TIMEOUT
    ap = argparse.ArgumentParser(description="Futbol maç simülasyon ve olasılık motoru")
    ap.add_argument("mode", nargs="?", default="scan", choices=["scan", "match", "backtest", "diag"])
    ap.add_argument("--days", type=int, default=4, help="kaç günlük bülten (scan)")
    ap.add_argument("--only", default="", help="örn: E0,SP1,T1,CL  veya  premier,süper")
    ap.add_argument("--players", action="store_true", help="oyuncu golü modülü (APIFOOTBALL_KEY gerekir)")
    ap.add_argument("--referees", default="referees.csv", help="elle hakem listesi (Home,Away,Referee)")
    ap.add_argument("--fixtures-file", default="", help="elle fikstür CSV: Comp,Date,Home,Away")
    ap.add_argument("--comp", default="", help="match modu: E0, T1, CL ...")
    ap.add_argument("--home", default=""); ap.add_argument("--away", default=""); ap.add_argument("--referee", default="")
    ap.add_argument("--cup-source", default="auto", choices=["auto", "elo", "market"],
                    help="kupa guc kaynagi: auto = ClubElo, yoksa piyasa-turevli; market = hep piyasa; elo = yalniz Elo")
    ap.add_argument("--timeout", type=int, default=TIMEOUT)
    ap.add_argument("--insecure", action="store_true",
                    help="SSL doğrulamasını kapatır (yalnız kurumsal proxy/antivirüs yüzünden hata alıyorsan)")
    a = ap.parse_args()
    TIMEOUT = a.timeout
    if a.insecure:
        VERIFY_SSL = False
        import urllib3
        urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
        print("UYARI: SSL doğrulaması kapalı (--insecure).")
    if a.mode == "diag":
        diag(a)
    elif a.mode == "match":
        if not (a.comp and a.home and a.away):
            sys.exit("match modu: --comp --home --away gerekli")
        run_match(a)
    elif a.mode == "backtest":
        backtest(a)
    else:
        run_scan(a)


if __name__ == "__main__":
    main()
