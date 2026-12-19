"""
pro_bridge.py  -  Ikinci motor: match_simulator_pro.py'yi gunluk akisa baglar

Ne yapar?
  matches_today.json'daki maclari match_simulator_pro motoruyla hesaplar ve
  predictions_pro.json'a yazar. sim_engine'e (1. motor) dokunmaz; iki motor yan yana
  calisir, tahmin defteri ikisini de kaydeder, grade_results hangisinin daha isabetli
  oldugunu olcer.

PRO motorun farki:
  - Gol: Dixon-Coles (3 sezon, zaman agirlikli, rakip duzeltmeli, rho fit) + ClubElo %20
  - Korner / sari kart / faul: takim katsayilari + Negatif Binom, kucuk ornek K=30 ile buzulur
  - Hakem carpani (gecmis veri yalniz Premier League'de) + kirmizi kart olasiligi
  - Kupa maclari: gol ClubElo'dan, korner/kart takimin kendi liginden
  - Piyasa orani KULLANMAZ (bagimsiz model) -> piyasayla dairesel karsilastirma yok

Kapsam: Super Lig, 5 buyuk lig, Eredivisie, Portekiz, ikinci ligler (Championship, League One,
League Two, Segunda, 2. Bundesliga, Serie B, Ligue 2), 3. Liga, UEFA ve ulusal kupalar.
  - Ingiltere alt ligleri: football-data'da korner/kart var -> tam model.
  - Segunda / 2. Bundesliga / Serie B / Ligue 2: football-data'da korner/kart istatistigi yok
    -> gol modeli tam, korner/kart pazarlari bos kalir.
  - 3. Liga ve ulusal kupalar: gecmis lig verisi yok -> gol ClubElo'dan, korner/kart takimin
    kendi liginden (bulunursa) ya da havuz ortalamasindan.
Her mac icin iddaa bultenindeki pazarlar da hesaplanir (iddaa_markets.py).

Hesap yalnizca gerektiginde yapilir: yeni gun, yeni mac ya da hakem degisince.
Elo: sim_engine'in indirdigi local_data/clubelo_*.csv (ag istegi yok).
"""
import hashlib
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np

BASE_DIR = Path(__file__).resolve().parent
os.chdir(BASE_DIR)                       # pro motor cache/, local_data/ yollarini goreli kullanir
sys.path.insert(0, str(BASE_DIR))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

TRT = timezone(timedelta(hours=3))
OUT = BASE_DIR / "predictions_pro.json"
# Deepnote yarisma kodu -> match_simulator_pro kodu
CODE_MAP = {"TSL": "T1", "EPL": "E0", "LL": "SP1", "SA": "I1", "BL1": "D1", "FL1": "F1",
            "ERE": "N1", "PPL": "P1", "UCL": "CL", "UEL": "EL", "UECL": "ECL",
            "ELC": "E1", "ENG1": "E2", "ENG2": "E3", "LL2": "SP2", "BL2": "D2", "SB": "I2", "FL2": "F2",
            "BL3": "BL3", "CDR": "CDR", "EFLC": "EFLC", "DFBP": "DFBP", "CDF": "CDF"}
EXTRA_DOMESTIC = {"E1": ("Championship", 40), "E2": ("League One", 41), "E3": ("League Two", 42),
                  "SP2": ("Segunda", 141), "D2": ("2. Bundesliga", 79), "I2": ("Serie B", 136), "F2": ("Ligue 2", 62)}
CUP_NAMES = {"BL3": "3. Liga", "CDR": "Copa del Rey", "EFLC": "EFL Cup", "DFBP": "DFB-Pokal", "CDF": "Coupe de France"}


def read_json(p, default):
    try:
        return json.loads(Path(p).read_text(encoding="utf-8-sig")) if Path(p).exists() else default
    except ValueError:
        return default


def write_json_atomic(path, payload):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


BRIDGE_VERSION = 8          # hesap yontemi degisince eski tahminler yeniden hesaplanir


def signature(m):
    raw = f"{BRIDGE_VERSION}|{m['match_id']}|{m['kickoff_utc']}|{m.get('referee') or ''}|{m.get('lineup_status') or ''}"
    return hashlib.sha1(raw.encode()).hexdigest()[:12]


def load_elo_local(msp):
    import csv
    import io
    files = sorted((BASE_DIR / "local_data").glob("clubelo_*.csv"), reverse=True)
    for f in files + [BASE_DIR / "local_data" / "elo.csv"]:
        if f.exists() and f.stat().st_size > 200:
            rows = csv.DictReader(io.StringIO(f.read_text(encoding="utf-8-sig", errors="replace")))
            elo = {}
            for r in rows:
                try:
                    elo[r["Club"].strip()] = float(r["Elo"])
                except (KeyError, TypeError, ValueError):
                    continue
            if elo:
                return elo, f.name
    return msp.load_elo(), "ClubElo (ag)"


def add_sim_engine_aliases(elo_map, todo, now):
    """Odds API takim adlarini sim_engine'in (gercek veride 0 eksikle calisan) eslestirmesiyle
    ClubElo puanina baglar ve elo_map'e o adla ekler. Ornek: Red Star Belgrade -> Crvena Zvezda."""
    try:
        import sim_engine as se
    except Exception:
        return 0
    idx = se.load_clubelo_map(now.astimezone(TRT).date().isoformat(), allow_net=False)
    aliases = se.load_clubelo_aliases()
    n = 0
    for m in todo:
        for t in (m["home_team"], m["away_team"]):
            if t in elo_map:
                continue
            val, _ = se.fuzzy_lookup(t, idx, extra_aliases=aliases)
            if val is not None:
                elo_map[t] = val
                n += 1
    return n


# ---------------------------------------------------------------------------
# Gecmis lig verisi: kalici yerel kopya + yedek kaynaklar
# ---------------------------------------------------------------------------
LOCAL = BASE_DIR / "local_data"
LEAGUE_COUNTRY = {"E0": "ENG", "E1": "ENG", "E2": "ENG", "E3": "ENG", "SP1": "ESP", "SP2": "ESP",
                  "I1": "ITA", "I2": "ITA", "D1": "GER", "D2": "GER", "F1": "FRA", "F2": "FRA",
                  "N1": "NED", "P1": "POR", "T1": "TUR"}
CUP_COUNTRY = {"CDR": "ESP", "EFLC": "ENG", "DFBP": "GER", "CDF": "FRA", "BL3": "GER"}
FD_UA = "Mozilla/5.0 (compatible; MatchSim/1.0)"
CUR_MAX_AGE_H = 12          # bu sezon dosyasi 12 saatte bir tazelenir; eski sezonlar bir kez indirilir
ENV_K = 10.0                # gol ortami icin buzulme (sanal mac)
ENV_N = 38                  # takimin son kac lig maci


def _is_csv(b):
    return bool(b) and b"HomeTeam" in b[:600] and b.count(b"\n") > 20


class FdFetcher:
    """football-data.co.uk indirici. Ust uste 3 hata -> bu calismada ag denemesi kapanir
    (eskiden her dosya 3 deneme x 40 sn bekliyordu)."""
    def __init__(self):
        self.fails, self.down, self.n_ok, self.n_fail = 0, False, 0, 0

    def get(self, url):
        if self.down:
            return None
        import urllib.request
        data = None
        try:
            req = urllib.request.Request(url, headers={"User-Agent": FD_UA})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = r.read()
        except Exception:
            try:
                import requests
                r = requests.get(url, headers={"User-Agent": FD_UA}, timeout=20)
                data = r.content if r.ok else None
            except Exception:
                data = None
        time.sleep(1.0)
        if _is_csv(data):
            self.fails, self.n_ok = 0, self.n_ok + 1
            return data
        self.fails += 1
        self.n_fail += 1
        if self.fails >= 3:
            self.down = True
        return None


def _write_bytes_atomic(path, data):
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def _first_date(data):
    """CSV'nin ilk mac tarihi (sezon dogrulamasi icin)."""
    try:
        line = data.decode("utf-8-sig", errors="replace").splitlines()[1]
        d = line.split(",")[1]
        dd, mm, yy = d.split("/")
        yy = int(yy) + (2000 if len(yy) == 2 else 0)
        return datetime(yy, int(mm), int(dd))
    except Exception:
        return None


def ensure_history(msp, code, fetcher, report):
    """local_data/<KOD>_<SEZON>.csv dosyalarini hazirlar. Sira: taze yerel dosya -> indirme ->
    pro motorun eski onbellegi -> (bu sezon icin) sim_engine'in fd_<LIG>.csv kopyasi -> eski yerel dosya."""
    LOCAL.mkdir(exist_ok=True)
    cur = msp.season_codes(1)[0]
    rev = [k for k, v in CODE_MAP.items() if v == code]
    for sc in msp.season_codes(5):                  # 3 sezon canli model, 5 sezon geriye donuk test
        target = LOCAL / f"{code}_{sc}.csv"
        is_cur = sc == cur
        age_h = (time.time() - target.stat().st_mtime) / 3600 if target.exists() else None
        if target.exists() and (not is_cur or age_h < CUR_MAX_AGE_H):
            continue
        url = f"https://www.football-data.co.uk/mmz4281/{sc}/{code}.csv"
        data = fetcher.get(url)
        src = "indirildi"
        if not data:
            cands = []
            cf = Path("cache") / hashlib.md5((url + json.dumps({}, sort_keys=True)).encode()).hexdigest()
            if cf.exists():
                cands.append((cf.stat().st_mtime, cf.read_bytes(), "pro onbellek"))
            if is_cur:
                start = datetime(msp.season_start_year(), 7, 1)
                for comp in rev:
                    sf = LOCAL / f"fd_{comp}.csv"
                    if sf.exists():
                        b = sf.read_bytes()
                        fd = _first_date(b)
                        if fd and fd >= start:
                            cands.append((sf.stat().st_mtime, b, f"sim_engine fd_{comp}.csv"))
            cands = [c for c in cands if _is_csv(c[1]) and (not target.exists() or c[0] > target.stat().st_mtime)]
            if cands:
                _, data, src = max(cands, key=lambda c: c[0])
        if data:
            _write_bytes_atomic(target, data)
            report.append(f"{code} {sc}: {src}")
        elif target.exists():
            report.append(f"{code} {sc}: AG YOK, {age_h:.0f} saatlik yerel kopya kullanildi")
        else:
            report.append(f"{code} {sc}: YOK (indirilemedi, yerel kopya yok)")


def fill_referees(df, code):
    """football-data'da hakem kolonu olmayan liglere fetch_history.py'nin eslestirdigi hakem adlarini ekler."""
    f = LOCAL / f"referees_{code}.csv"
    if df is None or df.empty or not f.exists():
        return df, 0
    import pandas as pd
    try:
        r = pd.read_csv(f, dtype=str).dropna(subset=["Referee"])
    except Exception:
        return df, 0
    if r.empty:
        return df, 0
    r["Date"] = pd.to_datetime(r["Date"], dayfirst=True, errors="coerce")
    look = {(d.date(), h, a): ref for d, h, a, ref in zip(r.Date, r.HomeTeam, r.AwayTeam, r.Referee) if pd.notna(d)}
    df["Referee"] = df["Referee"].astype(object)
    miss = df["Referee"].isna()
    vals = [look.get((d.date(), h, a)) for d, h, a in zip(df.Date[miss], df.HomeTeam[miss], df.AwayTeam[miss])]
    df.loc[miss, "Referee"] = vals
    return df, int(sum(1 for v in vals if v))


def referee_policy():
    """Geriye donuk test hakem carpaninin sari karti IYILESTIRDIGINI gosterdiyse uygula, yoksa bilgi olarak goster."""
    sm = read_json(BASE_DIR / "history" / "backtest_summary.json", {})
    ref = sm.get("referee") or {}
    proven = any(k.startswith("Sarı") and str(v).startswith("HAKEMLİ") for k, v in ref.items())
    return proven, bool(sm)


def patch_referee(msp, apply):
    orig = msp.referee_mod

    def referee_mod(code, ref_name, ctx):
        m = orig(code, ref_name, ctx)
        m = dict(m)
        m["raw_cards"], m["raw_fouls"] = m.get("cards", 1.0), m.get("fouls", 1.0)
        if not apply:
            m["cards"], m["fouls"] = 1.0, 1.0
        return m
    msp.referee_mod = referee_mod
    return orig


def cautions(msp, ctx, code, m, S, ref_apply, bt_done, orig_ref_mod):
    """Kart/faul/korner tahminlerinde temkin gerektiren durumlar (panelde not olarak gosterilir)."""
    out = []
    ref_q = ctx.referees.get((msp.canon(m["home_team"]), msp.canon(m["away_team"])))
    raw = orig_ref_mod(code, ref_q, ctx) if ref_q else {"name": None, "n": 0, "cards": 1.0}
    if not ref_q:
        out.append("Hakem henüz açıklanmadı")
    elif not raw.get("name"):
        out.append(f"Hakem {ref_q}: geçmiş veride yok, kart eğilimi bilinmiyor")
    else:
        tag = "tahmine katıldı" if ref_apply else "yalnız bilgi, tahmine katılmadı"
        out.append(f"Hakem kart eğilimi ×{raw['cards']:.2f} ({raw['n']} maç; {tag})")
    if not ref_apply:
        out.append("Geçmiş testte hakem etkisi sarı kart tahminini iyileştirmedi" if bt_done
                   else "Hakem etkisi henüz test edilmedi")
    note = S.get("note") or ""
    if "Kart: bir takımın" in note or "Kart verisi yok" in note:
        out.append("Bir takımın kart geçmişi yok (lig ortalaması kullanıldı)")
    if "Korner: bir takımın" in note or "Korner verisi yok" in note:
        out.append("Bir takımın korner geçmişi yok (lig ortalaması kullanıldı)")
    if code not in ctx.leagues:
        out.append("Kupa maçı: kart/korner oranları takımların lig maçlarından; kupada farklı olabilir")
    lu = m.get("lineups") or {}
    if m.get("lineup_status") != "done":
        out.append("İlk 11 açıklanmadı / çekilemedi")
    elif not all((lu.get(s) or {}).get("ok") for s in ("home", "away")):
        out.append("İlk 11 var ama oyuncu verisi yetersiz (eksik oyuncu etkisi ölçülemedi)")
    out.append("İlk 11 kart/faul tahminine katılmaz (etkisi henüz kanıtlanmadı)")
    level = "düşük" if (not raw.get("name") or code not in ctx.leagues) else ("orta" if not ref_apply else "iyi")
    return out, level


def context_policy():
    """Geriye donuk test puan durumu/motivasyonun hangi tahmini iyilestirdigini soyler; yalniz o kisim uygulanir."""
    sm = read_json(BASE_DIR / "history" / "backtest_summary.json", {}).get("context") or {}
    out = {}
    for kind in ("goals", "yellow"):
        c = sm.get(kind) or {}
        if str(c.get("verdict", "")).startswith("BAĞLAMLI") and c.get("beta"):
            out[kind] = c["beta"]
    return out


def patch_context(msp, ctx, policy, feats):
    """feats: {(canon ev, canon dep): (xh, xa)}. Kanitlanan etkiyi sari kart (ve kanitlanirsa gol) beklentisine uygular."""
    import math
    orig_rl, orig_gm = msp.rate_lams, msp.goal_matrix

    def mult(kind, home, away):
        b = policy.get(kind)
        x = feats.get((msp.canon(home), msp.canon(away)))
        if not b or not x:
            return 1.0, 1.0
        return (math.exp(sum(bi * xi for bi, xi in zip(b, x[0]))), math.exp(sum(bi * xi for bi, xi in zip(b, x[1]))))

    def rate_lams(stat, code, home, away, ctx_):
        r = orig_rl(stat, code, home, away, ctx_)
        if r and stat == "yellow":
            fh, fa = mult("yellow", home, away)
            if (fh, fa) != (1.0, 1.0):
                r = dict(r, lh=r["lh"] * fh, la=r["la"] * fa)
        return r

    def goal_matrix(code, home, away, ctx_):
        M, src = orig_gm(code, home, away, ctx_)
        fh, fa = mult("goals", home, away)
        if M is None or (fh, fa) == (1.0, 1.0):
            return M, src
        g = np.arange(M.shape[0])
        lh, la = float((M.sum(axis=1) * g).sum()), float((M.sum(axis=0) * g).sum())
        return msp.matrix_from_lams(lh * fh, la * fa, rho=-0.05, maxg=M.shape[0] - 1), (src or "") + " + puan durumu"

    msp.rate_lams, msp.goal_matrix = rate_lams, goal_matrix


def style_policy():
    sm = read_json(BASE_DIR / "history" / "backtest_summary.json", {}).get("style") or {}
    return {k: v for k, v in sm.items() if str(v.get("verdict", "")).startswith("STİLLİ") and v.get("beta")}


def patch_style(msp, policy, vecs, tag="stil"):
    """vecs: {(canon ev, canon dep): (ev_ham_vektor, dep_ham_vektor)}. Kanitlanan pazarlara stil eslesmesi carpani."""
    import math
    import style_features as sf
    orig_rl, orig_gm = msp.rate_lams, msp.goal_matrix
    stat_kind = {"corners": "corners", "yellow": "yellow", "fouls": "fouls"}

    def mult(kind, home, away):
        pol, v = policy.get(kind), vecs.get((msp.canon(home), msp.canon(away)))
        if not pol or not v or not v[0] or not v[1]:
            return 1.0, 1.0
        f = lambda raw: math.exp(sum(b * x for b, x in zip(pol["beta"], sf.standardize(raw, pol["mu"], pol["sd"]))))
        return f(v[0]), f(v[1])

    def rate_lams(stat, code, home, away, ctx_):
        r = orig_rl(stat, code, home, away, ctx_)
        k = stat_kind.get(stat)
        if r and k:
            fh, fa = mult(k, home, away)
            if (fh, fa) != (1.0, 1.0):
                r = dict(r, lh=r["lh"] * fh, la=r["la"] * fa)
        return r

    def goal_matrix(code, home, away, ctx_):
        M, src = orig_gm(code, home, away, ctx_)
        fh, fa = mult("goals", home, away)
        if M is None or (fh, fa) == (1.0, 1.0):
            return M, src
        g = np.arange(M.shape[0])
        lh, la = float((M.sum(axis=1) * g).sum()), float((M.sum(axis=0) * g).sum())
        return msp.matrix_from_lams(lh * fh, la * fa, rho=-0.05, maxg=M.shape[0] - 1), (src or "") + f" + {tag}"

    msp.rate_lams, msp.goal_matrix = rate_lams, goal_matrix


def understat_policy():
    sm = read_json(BASE_DIR / "history" / "backtest_summary.json", {}).get("understat") or {}
    return {k: v for k, v in sm.items() if str(v.get("verdict", "")).startswith("UNDERSTATLI") and v.get("beta")}


def fatigue_policy():
    sm = read_json(BASE_DIR / "history" / "backtest_summary.json", {}).get("fatigue") or {}
    return {k: v["beta"] for k, v in sm.items() if str(v.get("verdict", "")).startswith("YORGUNLUKLU") and v.get("beta")}


def patch_multipliers(msp, policy, vecs, tag):
    """Genel: policy {pazar: beta}, vecs {(ev, dep): (x_ev, x_dep)} -> gol matrisi / korner-kart-faul beklentisi carpani."""
    import math
    orig_rl, orig_gm = msp.rate_lams, msp.goal_matrix

    def mult(kind, home, away):
        b, v = policy.get(kind), vecs.get((msp.canon(home), msp.canon(away)))
        if not b or not v:
            return 1.0, 1.0
        return (math.exp(sum(bi * xi for bi, xi in zip(b, v[0]))), math.exp(sum(bi * xi for bi, xi in zip(b, v[1]))))

    def rate_lams(stat, code, home, away, ctx_):
        r = orig_rl(stat, code, home, away, ctx_)
        if r and stat in ("corners", "yellow", "fouls"):
            fh, fa = mult(stat, home, away)
            if (fh, fa) != (1.0, 1.0):
                r = dict(r, lh=r["lh"] * fh, la=r["la"] * fa)
        return r

    def goal_matrix(code, home, away, ctx_):
        M, src = orig_gm(code, home, away, ctx_)
        fh, fa = mult("goals", home, away)
        if M is None or (fh, fa) == (1.0, 1.0):
            return M, src
        g = np.arange(M.shape[0])
        lh, la = float((M.sum(axis=1) * g).sum()), float((M.sum(axis=0) * g).sum())
        return msp.matrix_from_lams(lh * fh, la * fa, rho=-0.05, maxg=M.shape[0] - 1), (src or "") + f" + {tag}"

    msp.rate_lams, msp.goal_matrix = rate_lams, goal_matrix


def install_guards(msp, fetcher):
    """Ag kapaliysa pro motorun football-data istekleri beklemeden hata versin."""
    orig = msp.http_get

    def guarded(url, *a, **k):
        if fetcher.down and "football-data.co.uk" in str(url):
            raise RuntimeError("football-data bu calismada erisilemiyor")
        return orig(url, *a, **k)
    msp.http_get = guarded


def load_elo_country():
    import csv
    import io
    files = sorted(LOCAL.glob("clubelo_*.csv"), reverse=True)
    for f in files:
        if f.stat().st_size > 200:
            out = {}
            for r in csv.DictReader(io.StringIO(f.read_text(encoding="utf-8-sig", errors="replace"))):
                if r.get("Club") and r.get("Country"):
                    out[r["Club"].strip()] = r["Country"].strip()
            if out:
                return out
    return {}


class CupHelper:
    """Kupa maclari icin takimin KENDI LIGINDEN bilgi: gol ortami ve korner/kart eslesmesi.
    Eslesme yalniz ClubElo ulkesi lig ulkesiyle ayniysa kabul edilir
    (ornek: 'Inter Club d'Escaldes' Serie A'daki Inter'e baglanmaz)."""
    def __init__(self, msp, ctx, countries):
        self.msp, self.ctx, self.countries = msp, ctx, countries
        self.cache = {}
        self.cres = msp.Resolver(list(countries)) if countries else None
        self.se_idx, self.se_alias = None, None
        try:                                     # sim_engine'in (gercek veride eksiksiz) ad eslestirmesi
            import sim_engine as se
            self.se = se
            self.se_idx = {}
            for k, v in countries.items():
                self.se_idx[se.normalize_name(k)] = v
                self.se_idx.setdefault(se.canonical_tokens(k), v)
            self.se_alias = se.load_clubelo_aliases()
        except Exception:
            self.se = None

    def country(self, team):
        if not self.countries:
            return None
        r = self.ctx.elo_res.find(team) if self.ctx.elo_res else None
        c = self.countries.get(r) if r else None
        if not c and self.cres:
            r2 = self.cres.find(team)
            c = self.countries.get(r2) if r2 else None
        if not c and self.se and self.se_idx:
            try:
                c, _ = self.se.fuzzy_lookup(team, self.se_idx, extra_aliases=self.se_alias)
            except Exception:
                c = None
        return c

    def league_of(self, team):
        if team in self.cache:
            return self.cache[team]
        c = self.country(team)
        hit = None
        if c:
            for code, L in self.ctx.leagues.items():
                if LEAGUE_COUNTRY.get(code) != c:
                    continue
                n = L.names.find(team)
                if n:
                    hit = (code, n)
                    break
        self.cache[team] = hit
        return hit

    def env(self, team):
        hit = self.league_of(team)
        if not hit:
            return None
        code, n = hit
        df = self.ctx.leagues[code].df
        t = df[(df.HomeTeam == n) | (df.AwayTeam == n)].tail(ENV_N)
        if t.empty:
            return None
        lg = float((df.FTHG + df.FTAG).tail(600).mean())
        tot = float((t.FTHG + t.FTAG).sum())
        k = len(t)
        return ((tot + ENV_K * lg) / (k + ENV_K)) / lg if lg > 0 else None


def patch_cup_logic(msp, helper):
    """1) Kupada gol toplami artik sabit degil: Elo farki + iki takimin kendi ligindeki gol ortami.
       2) Kupada korner/kart katsayisi yalniz ayni ulkenin liginden alinir."""
    orig_gm, orig_rl = msp.goal_matrix, msp.rate_lams

    def goal_matrix(code, home, away, ctx):
        M, src = orig_gm(code, home, away, ctx)
        if M is None or code in ctx.leagues or not (src or "").startswith("Elo"):
            return M, src
        eh, ea = ctx.elo_res.find(home), ctx.elo_res.find(away)
        envs = [e for e in (helper.env(home), helper.env(away)) if e]
        if not (eh and ea) or not envs:
            return M, src
        f = float(np.prod(envs)) ** (1 / len(envs)) if len(envs) == 2 else envs[0] ** 0.5
        f = min(max(f, 0.8), 1.25)
        return msp.elo_matrix(ctx.elo_map[eh], ctx.elo_map[ea], msp.CUP_AVG_GOALS * f), \
            f"Elo (kupa) + lig gol ortami x{f:.2f}"

    def rate_lams(stat, code, home, away, ctx):
        if code in ctx.leagues:
            return orig_rl(stat, code, home, away, ctx)
        base = ctx.pool_base.get(stat)
        if not base:
            return None

        def look(team):
            hit = helper.league_of(team)
            rm = ctx.leagues[hit[0]].rates.get(stat) if hit else None
            n = rm.find(team) if rm else None
            if n:
                return rm.att[n], rm.dfn[n], rm.r, True
            return 1.0, 1.0, None, False
        ah, dh, rh, fh = look(home)
        aa, da, ra, fa = look(away)
        rs = [x for x in (rh, ra) if x]
        return dict(lh=base[0] * ah * da, la=base[1] * aa * dh, r=float(np.mean(rs)) if rs else base[2], fh=fh, fa=fa)

    msp.goal_matrix, msp.rate_lams = goal_matrix, rate_lams


def flat(S, mk):
    g = lambda grp, name: mk.get((grp, name))
    out = {"1": S.get("p1"), "X": S.get("px"), "2": S.get("p2"), "o15": S.get("o15"), "o25": S.get("o25"),
           "o35": S.get("o35"), "btts": S.get("btts"), "ht1": S.get("ht1"), "htX": S.get("htx"), "ht2": S.get("ht2"),
           "c85": S.get("c85"), "c95": S.get("c95"), "c105": S.get("c105"), "y35": S.get("y35"), "y45": S.get("y45"),
           "red": S.get("red"), "dc1X": S.get("p1x"), "dcX2": S.get("px2")}
    return {k: round(float(v), 4) for k, v in out.items() if v is not None}


def main():
    t0 = time.time()
    now = datetime.now(timezone.utc)
    data = read_json(BASE_DIR / "matches_today.json", {})
    matches = [m for m in data.get("matches", []) if m.get("competition") in CODE_MAP]
    prev = read_json(OUT, {})
    prev_by = {p["match_id"]: p for p in prev.get("predictions", [])} if prev.get("date_trt") == data.get("date_trt") else {}
    prev_skip = set(prev.get("skipped_sigs", [])) if prev.get("date_trt") == data.get("date_trt") else set()
    # baslamis maclar da ekran icin hesaplanir; deftere yalniz mac ONCESI hesaplananlar yazilir
    def stale_degraded(p):
        if not p or not p.get("degraded"):
            return False
        t = datetime.fromisoformat(p["simulated_at_utc"].replace("Z", "+00:00"))
        return (now - t).total_seconds() > 3600       # lig verisi eksikti: saatte bir yeniden dene
    todo = [m for m in matches if ((prev_by.get(m["match_id"]) or {}).get("sig") != signature(m)
                                   or stale_degraded(prev_by.get(m["match_id"])))
            and signature(m) not in prev_skip]
    print(f"=== PRO MOTOR ({now.astimezone(TRT).strftime('%d.%m.%Y %H:%M')} TRT) ===")
    if not todo:
        print(f"Yeni/degisen mac yok ({len(prev_by)} tahmin guncel), hesap atlandi.")
        return

    import match_simulator_pro as msp
    import iddaa_markets as im
    for c, (nm, af) in EXTRA_DOMESTIC.items():
        msp.DOMESTIC.setdefault(c, {"name": nm, "apif": af})
    codes = sorted({CODE_MAP[m["competition"]] for m in todo})
    dom_today = [c for c in codes if c in msp.DOMESTIC]
    msp.TIMEOUT = 15                             # site yanit vermezse dongu 5 dk sinirina dayanmasin
    ctx = msp.Ctx()
    # 8 ana lig her zaman (kupa maclarinda takimlarin korner/kart katsayilari buradan gelir);
    # alt ligler yalniz o gun maci varsa yuklenir
    load_codes = [c for c in msp.DOMESTIC if c not in EXTRA_DOMESTIC or c in codes]
    fetcher, report = FdFetcher(), []
    for code in load_codes:
        ensure_history(msp, code, fetcher, report)
    install_guards(msp, fetcher)
    if fetcher.n_ok or fetcher.n_fail:
        print(f"football-data: indirilen {fetcher.n_ok}, hata {fetcher.n_fail}"
              + (" -> site bu calismada erisilemedi, yerel kopyalar kullanildi" if fetcher.down else ""))
    for line in report:
        if "YOK" in line or "AG YOK" in line or "sim_engine" in line or "onbellek" in line:
            print("  veri:", line)
    for code in load_codes:
        df = msp.load_history(code, 3)
        if df.empty:
            continue
        df, n_ref = fill_referees(df, code)
        ctx.leagues[code] = msp.LeagueData(code, df, need_dc=code in dom_today)
    ctx.compute_pool_base()
    ctx.elo_map, elo_src = load_elo_local(msp)
    added = add_sim_engine_aliases(ctx.elo_map, todo, now)
    ctx.elo_res = msp.Resolver(list(ctx.elo_map)) if ctx.elo_map else None
    ctx.cup_source = "elo"
    ref_apply, bt_done = referee_policy()
    orig_ref_mod = patch_referee(msp, ref_apply)
    print(f"Hakem carpani: {'UYGULANIYOR (geriye donuk test kanitladi)' if ref_apply else 'yalniz bilgi (test kanitlamadi)' if bt_done else 'yalniz bilgi (test henuz yok)'}")
    helper = CupHelper(msp, ctx, load_elo_country())
    import context_features as cf
    policy = context_policy()
    standing, feats = {}, {}
    for m in todo:
        code = CODE_MAP[m["competition"]]
        L = ctx.leagues.get(code)
        if not L:
            continue
        hn, an = L.names.find(m["home_team"]), L.names.find(m["away_team"])
        if not (hn and an):
            continue
        try:
            fh, fa = cf.current_features(L.df, hn, an, m["kickoff_utc"][:10])
        except Exception:
            continue
        if fh and fa:
            feats[(msp.canon(m["home_team"]), msp.canon(m["away_team"]))] = (cf.side_x(fh, fa), cf.side_x(fa, fh))
            standing[m["match_id"]] = {"home": cf.describe(fh), "away": cf.describe(fa),
                                       "late": bool(cf.side_x(fh, fa)[0] or cf.side_x(fa, fh)[0])}
    import style_features as sf
    spol = style_policy()
    svecs, sdesc = {}, {}
    for m in todo:
        L = ctx.leagues.get(CODE_MAP[m["competition"]])
        if not L:
            continue
        hn, an = L.names.find(m["home_team"]), L.names.find(m["away_team"])
        if not (hn and an):
            continue
        try:
            ph, pa = sf.current_profiles(L.df, hn, an, m["kickoff_utc"][:10])
        except Exception:
            continue
        svecs[(msp.canon(m["home_team"]), msp.canon(m["away_team"]))] = (sf.side_vec(ph, pa), sf.side_vec(pa, ph))
        sdesc[m["match_id"]] = {"home": sf.describe(ph), "away": sf.describe(pa)}
    names = {"goals": "gol", "corners": "korner", "yellow": "sari kart", "fouls": "faul"}
    print("Stil eslesmesi: " + (", ".join(names[k] for k in spol) + " (geriye donuk test kanitladi)" if spol
                                else "yalniz bilgi (test kanitlamadi)"))
    import understat_features as uf
    upol = understat_policy()
    uvecs, udesc, ustore = {}, {}, {}
    for m in todo:
        code = CODE_MAP[m["competition"]]
        L = ctx.leagues.get(code)
        if not L or not list((BASE_DIR / "local_data").glob(f"understat_{code}_*.json")):
            continue
        hn, an = L.names.find(m["home_team"]), L.names.find(m["away_team"])
        if not (hn and an):
            continue
        if code not in ustore:
            ustore[code] = uf.Understat(code)
        day = m["kickoff_utc"][:10]
        ph, pa = ustore[code].profile(hn, day), ustore[code].profile(an, day)
        if ph and pa:
            uvecs[(msp.canon(m["home_team"]), msp.canon(m["away_team"]))] = (uf.side_vec(ph, pa), uf.side_vec(pa, ph))
        udesc[m["match_id"]] = {"home": uf.describe(ph), "away": uf.describe(pa)}
    print("Understat (xG/pres): " + (", ".join(names[k] for k in upol) + " (geriye donuk test kanitladi)" if upol
                                     else f"yalniz bilgi ({len(udesc)} macta veri var)"))
    import fatigue_features as ff
    fpol = fatigue_policy()
    cups, _ = ff.cup_dates()
    fvecs, fdesc, scheds = {}, {}, {}
    for m in todo:
        code = CODE_MAP[m["competition"]]
        L = ctx.leagues.get(code)
        if not L:
            continue
        hn, an = L.names.find(m["home_team"]), L.names.find(m["away_team"])
        if not (hn and an):
            continue
        if code not in scheds:
            scheds[code] = ff.Schedule(L.df, code, cups)
        day = datetime.fromisoformat(m["kickoff_utc"].replace("Z", "+00:00")).astimezone(TRT).date()
        ih, ia = scheds[code].info(hn, day), scheds[code].info(an, day)
        fvecs[(msp.canon(m["home_team"]), msp.canon(m["away_team"]))] = (ff.side_x(ih, ia), ff.side_x(ia, ih))
        fdesc[m["match_id"]] = {"home": ff.describe(ih), "away": ff.describe(ia)}
    print("Yorgunluk/rotasyon: " + (", ".join(names[k] for k in fpol) + " (geriye donuk test kanitladi)" if fpol
                                    else "yalniz bilgi (test kanitlamadi)"))
    print("Puan durumu etkisi: " + (", ".join({"goals": "gol", "yellow": "sari kart"}[k] for k in policy) + " (geriye donuk test kanitladi)"
                                    if policy else "yalniz bilgi (test kanitlamadi)"))
    patch_cup_logic(msp, helper)
    patch_context(msp, ctx, policy, feats)
    patch_style(msp, spol, svecs)
    patch_multipliers(msp, fpol, fvecs, "yorgunluk")
    patch_style(msp, upol, uvecs, "Understat")
    for m in todo:
        if m.get("referee"):
            ctx.referees[(msp.canon(m["home_team"]), msp.canon(m["away_team"]))] = m["referee"]
    print(f"Lig verisi: {', '.join(f'{c}:{len(L.df)}' for c, L in ctx.leagues.items())} | Elo: {len(ctx.elo_map)} ({elo_src})")

    out = dict(prev_by)
    skipped, skip_sigs = [], set(prev_skip)
    for m in todo:
        code = CODE_MAP[m["competition"]]
        when = datetime.fromisoformat(m["kickoff_utc"].replace("Z", "+00:00")).astimezone(TRT).replace(tzinfo=None)
        comp = (msp.DOMESTIC.get(code) or msp.CUPS.get(code) or {}).get("name") or CUP_NAMES.get(code, code)
        fx = {"code": code, "home": m["home_team"], "away": m["away_team"], "when": when, "comp": comp}
        try:
            r = msp.simulate(fx, ctx)
        except Exception as e:                                   # tek mac hatasi tum akisi durdurmasin
            skipped.append(f"{m['home_team']} - {m['away_team']}: {e}")
            skip_sigs.add(signature(m))
            continue
        if not r:
            skipped.append(f"{m['home_team']} - {m['away_team']}: model kurulamadi")
            skip_sigs.add(signature(m))
            continue
        S, mk = r["summary"], r["markets"]
        iddaa = iddaa_for(msp, im, ctx, code, m, S)
        caut, card_conf = cautions(msp, ctx, code, m, S, ref_apply, bt_done, orig_ref_mod)
        if code in msp.DOMESTIC:
            degraded = code not in ctx.leagues
        else:
            degraded = not ctx.leagues
        if degraded:
            data_level = "yalniz Elo - lig verisi yuklenemedi"
        elif code in ctx.leagues:
            data_level = "tam"
        else:
            known = [t for t in (m["home_team"], m["away_team"]) if helper.league_of(t)]
            data_level = "kupa: iki takim da lig verisinde" if len(known) == 2 else \
                ("kupa: bir takim lig verisinde" if known else "kupa: yalniz Elo")
        out[m["match_id"]] = {
            "match_id": m["match_id"], "engine": "pro", "sig": signature(m),
            "competition": m["competition"], "kickoff_utc": m["kickoff_utc"], "kickoff_time_trt": m.get("kickoff_time_trt"),
            "home_team": m["home_team"], "away_team": m["away_team"],
            "simulated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
            "model_source": S.get("src"), "note": S.get("note"),
            "degraded": degraded, "data_level": data_level,
            "caution": caut, "card_conf": card_conf,
            "standing": standing.get(m["match_id"]),
            "ctx_applied": [k for k in policy if (standing.get(m["match_id"]) or {}).get("late")],
            "style": sdesc.get(m["match_id"]),
            "fatigue": fdesc.get(m["match_id"]),
            "understat": udesc.get(m["match_id"]),
            "understat_applied": [k for k in upol if (msp.canon(m["home_team"]), msp.canon(m["away_team"])) in uvecs],
            "fatigue_applied": [k for k in fpol if (msp.canon(m["home_team"]), msp.canon(m["away_team"])) in fvecs],
            "style_applied": [k for k in spol if svecs.get((msp.canon(m["home_team"]), msp.canon(m["away_team"])), (None, None))[0]],
            "lambdas": {"home": round(S["xg_h"], 3), "away": round(S["xg_a"], 3),
                        "corners_h": _r(S.get("c_h")), "corners_a": _r(S.get("c_a")), "corners_t": _r(S.get("c_t")),
                        "yellow_h": _r(S.get("y_h")), "yellow_a": _r(S.get("y_a")), "yellow_t": _r(S.get("y_t")),
                        "fouls_t": _r(S.get("f_t"))},
            "referee": S.get("ref"), "referee_card_mult": _r(S.get("ref_mod")),
            "top_scores": S.get("top"),
            "p": flat(S, mk),
            "markets": {f"{g}|{n}": round(float(v), 4) for (g, n), v in mk.items() if v is not None},
            "iddaa": iddaa,
        }
    write_json_atomic(OUT, {"generated_at_utc": now.isoformat().replace("+00:00", "Z"),
                            "date_trt": data.get("date_trt"), "engine": "match_simulator_pro",
                            "predictions": list(out.values()), "skipped": skipped, "skipped_sigs": sorted(skip_sigs),
                            "warnings": list(dict.fromkeys(msp.WARN))[-30:]})
    print(f"Hesaplanan: {len(todo) - len(skipped)} | Atlanan: {len(skipped)} | Toplam: {len(out)} -> {OUT.name}"
          f" | sure {time.time() - t0:.0f} sn")
    for p in sorted(out.values(), key=lambda x: x["kickoff_utc"]):
        q = p["p"]
        print(f"  {p.get('kickoff_time_trt')} | {p['competition']:<4} | {p['home_team']} - {p['away_team']} | "
              f"xG {p['lambdas']['home']:.2f}-{p['lambdas']['away']:.2f} | 1X2 {q.get('1', 0)*100:.0f}/{q.get('X', 0)*100:.0f}/"
              f"{q.get('2', 0)*100:.0f}% | 2.5U {q.get('o25', 0)*100:.0f}% | korner {p['lambdas']['corners_t'] or '-'}"
              f" | hakem {p['referee']} x{p['referee_card_mult'] or 1.0} | veri: {p.get('data_level', '-')}")
    for s in skipped:
        print("  - ATLANDI:", s)
    for w in list(dict.fromkeys(msp.WARN))[-8:]:
        print("  UYARI:", w)


def iddaa_for(msp, im, ctx, code, m, S):
    """PRO'nun skor matrisi + korner/kart dagilimlarindan iddaa pazarlari."""
    try:
        M, _ = msp.goal_matrix(code, m["home_team"], m["away_team"], ctx)
        if M is None:
            return []
        L = ctx.leagues.get(code)
        ht = L.ht_ratio if L else msp.HT_RATIO_DEFAULT
        cl = msp.rate_lams("corners", code, m["home_team"], m["away_team"], ctx)
        yl = msp.rate_lams("yellow", code, m["home_team"], m["away_team"], ctx)
        corners = (S["c_h"], S["c_a"], cl["r"]) if cl and S.get("c_h") is not None else None
        yellow = (S["y_h"], S["y_a"], yl["r"]) if yl and S.get("y_h") is not None else None
        red = None
        if L and L.red:
            rm_ = msp.referee_mod(code, ctx.referees.get((msp.canon(m["home_team"]), msp.canon(m["away_team"]))), ctx)
            f = rm_["cards"] ** 0.5
            red = (L.red[0] * f, L.red[1] * f)
        rm_f = msp.referee_mod(code, ctx.referees.get((msp.canon(m["home_team"]), msp.canon(m["away_team"]))), ctx)
        extra = {}
        for stat, key in (("shots", "shots"), ("sot", "sot"), ("fouls", "fouls")):
            q = msp.rate_lams(stat, code, m["home_team"], m["away_team"], ctx)
            if q and q.get("r"):
                f = rm_f["fouls"] if stat == "fouls" else 1.0
                extra[key] = (q["lh"] * f, q["la"] * f, q["r"])
        return im.compute(M.tolist() if hasattr(M, "tolist") else M, ht, corners, yellow, red, **extra)
    except Exception as e:                       # iddaa pazarlari olmasa da ana tahmin kalsin
        print(f"  UYARI iddaa pazarlari: {m['home_team']} - {m['away_team']}: {e}")
        return []


def _r(v, n=2):
    return None if v is None else round(float(v), n)


if __name__ == "__main__":
    main()
