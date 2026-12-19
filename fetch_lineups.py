"""
fetch_lineups.py  -  Ilk 11, hakem ve oyuncu veritabani (API-Football, ucretsiz plan: 100 istek/gun)

Her run_cycle dongusunde calisir, gunluk kotayi kendisi boler:
  1) ESLESTIRME (gunde 1-3 istek): /fixtures?date=bugun -> bizim maclari API-Football
     mac kimligine baglar, hakemi alir (hakem gec aciklanirsa gun icinde tekrar bakar).
  2) ILK 11 (mac basina 1 istek): baslamaya <=55 dk kala /fixtures/lineups.
     Once 1. oncelikli ligler; kota yeterse digerleri. Yayinlanmadiysa 3 kez dener.
  3) MAC SONRASI (mac basina 1 istek): ilk 11'i cekilmis maclar bittikten sonra
     /fixtures/players -> oyuncu dakika, gol, asist, reyting -> history/player_db.json
  4) BASLANGIC DOLDURMA (artan kota): oyuncu verisi zayif takimlar icin
     /players?team=..&season=.. (sezon toplamlari). Ilk hafta boyunca kendiliginden dolar.

Her takim icin ilk 11'den su olculer cikar (matches_today.json -> "lineups"):
  att_ratio        : sahadaki 11'in 90 dk basina gol+asist gucu / takimin duzenli 11'i (1.0 = tam kadro)
  missing_regulars : duzenli 11'den sahada olmayan oyuncu sayisi
  def_share        : duzenli kaleci + 4 defansin sahada olan dakika payi
  gk_changed       : duzenli kaleci yerine baskasi mi basliyor
  coverage         : sahadaki 11'den veritabaninda tanidigimiz oyuncu orani

Bu olculer simdilik MODELI DEGISTIRMEZ (katsayi 0). grade_results.py yeterli mac
birikince etkinin buyuklugunu veriden olcer; anlamliysa model_config.json'a
yazilan katsayiyla sim_engine bunu kullanir.

Kullanim:
  python fetch_lineups.py           (run_cycle cagirir)
  python fetch_lineups.py --check   (API-Football anahtarini ve sezon erisimini test et, 1-2 istek)
.env: APIFOOTBALL_KEY=...
"""
import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
from grade_results import name_sim, load_dotenv, parse_utc, read_json, write_json_atomic  # noqa: E402
from odds_budget import prio  # noqa: E402

HIST = BASE_DIR / "history"
LINEUP_DIR = HIST / "lineups"
PLAYER_DB = HIST / "player_db.json"
STATE_FILE = HIST / "af_state.json"
LINKS_FILE = HIST / "af_links.json"        # match_id -> API-Football mac kimligi (gece yarisini asan maclar icin kalici)
AF_RESULTS = HIST / "af_results.json"      # match_id -> 90 dk skor, ilk yari, korner, kart (grade_results kullanir)
FD_COMPS = {"TSL", "EPL", "ELC", "ENG1", "ENG2", "LL", "LL2", "SA", "SB", "BL1", "BL2", "FL1", "FL2", "DED", "PPL"}
RESULT_MAX_DAYS = 4
DONE_STATUS = {"FT", "AET", "PEN"}
API = "https://v3.football.api-sports.io"
TRT = timezone(timedelta(hours=3))
DAILY_LIMIT = 100
SAFETY = 5                 # gunluk kotadan hic dokunulmayan
LINEUP_OPEN_MIN = 55
LINEUP_CLOSE_MIN = 5
LINEUP_MAX_TRY = 3
FINISHED_AFTER_MIN = 150
MIN_MINUTES_RATE = 450     # 90 dk basina oran icin en az bu kadar dakika varsay (kucuk ornek sisirmesin)
MIN_INTERVAL_SEC = 6.5     # istekler arasi bekleme (ucretsiz planin dakikalik sinirina takilmamak icin)
MAX_PER_RUN = 30           # bir dongude en fazla istek (dongu 15 dk'da bir; gunluk 100 zaten bolunuyor)
MAX_RUN_SEC = 240          # run_cycle 300 sn'de keser; ondan once bitir


class AF:
    def __init__(self, key, state):
        self.key, self.state = key, state
        day = datetime.now(timezone.utc).date().isoformat()      # API-Football kotasi 00:00 UTC'de sifirlanir
        if state.get("day") != day:
            state.update(day=day, used=0, remaining=None)
        self.errors = []
        self.blocked, self.n_run, self.t0, self.last_call = False, 0, time.monotonic(), 0.0
        self.fail_streak = 0
        if state.get("exhausted_day") == day:         # gunluk kota bitti: 00:00 UTC'ye kadar istek yok
            self.blocked = True

    def left(self):
        if self.blocked or self.n_run >= MAX_PER_RUN or time.monotonic() - self.t0 > MAX_RUN_SEC:
            return 0
        rem = self.state.get("remaining")
        base = int(rem) if rem is not None else DAILY_LIMIT - int(self.state.get("used", 0))
        return max(0, base - SAFETY)

    blocked = False
    n_run = 0
    t0 = time.monotonic()
    last_call = 0.0

    _opener = None

    @classmethod
    def opener(cls):
        """AF_PROXY (ornek: http://kullanici:sifre@1.2.3.4:8899) varsa API-Football istekleri o sabit IP'den cikar.
        GitHub Actions'in paylasilan IP'leri API-Football'un kotuye kullanim korumasina takiliyor (19.12.2026 askiya alma)."""
        if cls._opener is None:
            px = (os.getenv("AF_PROXY") or "").strip()
            handlers = [urllib.request.ProxyHandler({"https": px, "http": px})] if px else []
            cls._opener = urllib.request.build_opener(*handlers)
        return cls._opener

    def _open(self, url):
        wait = MIN_INTERVAL_SEC - (time.monotonic() - self.last_call)
        if wait > 0 and self.sleep_ok:
            time.sleep(wait)
        self.last_call = time.monotonic()
        req = urllib.request.Request(url, headers={"x-apisports-key": self.key, "User-Agent": "Mozilla/5.0"})
        with self.opener().open(req, timeout=25) as r:
            return {k.lower(): v for k, v in r.headers.items()}, json.loads(r.read().decode("utf-8"))

    sleep_ok = True

    def _fail(self, msg):
        """Hata kaydi: durum dosyasina da yazilir (bulut kaydina bakmadan teshis icin). Ust uste 3 hata -> bu turda dur."""
        self.errors.append(msg)
        le = self.state.setdefault("last_errors", [])
        le.append(f"{datetime.now(timezone.utc).strftime('%d.%m %H:%M')}Z {msg}"[:300])
        del le[:-10]
        self.fail_streak += 1
        low = msg.lower()
        if ("request limit for the day" in low or ("requests" in low and "limit" in low and "minute" not in low)
                or "suspended" in low):                      # askiya alinmis hesap: gun boyu istek atma
            if "suspended" in low:
                self.state["suspended_at"] = datetime.now(timezone.utc).isoformat()
            self.state["exhausted_day"] = self.state.get("day")
            self.blocked = True
        if self.fail_streak >= 3:
            self.blocked = True

    def get(self, path, **params):
        if self.left() <= 0:
            return None
        url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
        try:
            try:
                hd, body = self._open(url)
            except urllib.error.HTTPError as e:
                if e.code != 429:
                    raise
                # dakikalik sinir: bir dakika bekle, bir kez daha dene; yine olmazsa bu turda birak
                self._fail(f"{path}: HTTP 429 (dakikalik sinir), 61 sn bekleniyor")
                if self.sleep_ok:
                    time.sleep(61)
                hd, body = self._open(url)
        except urllib.error.HTTPError as e:
            self._fail(f"{path}: HTTP {e.code}" + (" -> bu turda API-Football durduruldu" if e.code == 429 else ""))
            if e.code == 429:
                self.blocked = True
            return None
        except Exception as e:
            self._fail(f"{path}: {e}")
            return None
        self.n_run += 1
        self.state["used"] = int(self.state.get("used", 0)) + 1
        if hd.get("x-ratelimit-requests-remaining", "").isdigit():
            self.state["remaining"] = int(hd["x-ratelimit-requests-remaining"])
        errs = body.get("errors")
        if errs and (isinstance(errs, dict) and errs or isinstance(errs, list) and errs):
            self._fail(f"{path}: {errs}")
            return None
        self.fail_streak = 0
        return body


def season_of(dt):
    return dt.year if dt.month >= 7 else dt.year - 1


def pos1(p):
    p = (p or "").strip().upper()
    return p[:1] if p else "?"


# ------------------------------------------------------------- oyuncu veritabani
def db_load():
    return read_json(PLAYER_DB, {"players": {}, "teams": {}, "fixtures_done": []})


def player_totals(rec):
    """Sezon tabani (asof tarihine kadar) + o tarihten sonraki mac kayitlari."""
    base = rec.get("base") or {}
    asof = base.get("asof", "")
    t = {k: float(base.get(k, 0) or 0) for k in ("minutes", "starts", "apps", "goals", "assists")}
    rs, rn = float(base.get("rating_sum", 0) or 0), float(base.get("rating_n", 0) or 0)
    for fx in (rec.get("fx") or {}).values():
        if fx.get("date", "") <= asof:
            continue
        t["minutes"] += fx.get("min", 0)
        t["starts"] += 1 if fx.get("start") else 0
        t["apps"] += 1 if fx.get("min", 0) > 0 else 0
        t["goals"] += fx.get("g", 0)
        t["assists"] += fx.get("a", 0)
        if fx.get("r"):
            rs, rn = rs + fx["r"], rn + 1
    t["rating"] = rs / rn if rn else None
    t["rating_n"] = rn
    t["rate90"] = (t["goals"] + t["assists"]) * 90.0 / max(t["minutes"], MIN_MINUTES_RATE)
    fxm = sum(fx.get("min", 0) for fx in (rec.get("fx") or {}).values() if "fc" in fx)
    fc = sum(fx.get("fc", 0) for fx in (rec.get("fx") or {}).values() if "fc" in fx)
    yc = sum(fx.get("yc", 0) for fx in (rec.get("fx") or {}).values() if "fc" in fx)
    t["fouls90"] = fc * 90.0 / max(fxm, 270) if fxm else None
    t["cards90"] = yc * 90.0 / max(fxm, 270) if fxm else None
    t["fc"], t["fxm"] = fc, fxm
    return t


def team_players(db, team_id):
    tid = str(team_id)
    return {pid: r for pid, r in db["players"].items() if str(r.get("team_id")) == tid}


def team_features(db, team_id, start_xi, us_rate=None):
    """start_xi: [{id, name, pos}] -> ilk 11 olculeri. us_rate(ad) -> Understat npxG+xA / 90 (5 buyuk lig)."""
    roster = team_players(db, team_id)
    tot = {pid: player_totals(r) for pid, r in roster.items()}
    known = [p for p in start_xi if str(p["id"]) in tot]
    feats = {"coverage": round(len(known) / max(1, len(start_xi)), 2), "n_db": len(tot)}
    with_min = sorted(((pid, t) for pid, t in tot.items() if t["minutes"] > 0), key=lambda x: -x[1]["minutes"])
    if len(with_min) < 11:
        feats["ok"] = False
        return feats
    regular = with_min[:11]
    reg_ids = {pid for pid, _ in regular}
    xi_ids = {str(p["id"]) for p in start_xi}
    mean_rate = sum(t["rate90"] for _, t in with_min) / len(with_min)
    rate = lambda pid: tot[pid]["rate90"] if pid in tot else 0.5 * mean_rate   # tanimadigimiz oyuncu: yari ortalama
    reg_att = sum(t["rate90"] for _, t in regular)
    xi_att = sum(rate(pid) for pid in xi_ids)
    gk_reg = next((pid for pid, _ in with_min if pos1(roster[pid].get("pos")) == "G"), None)
    gk_xi = next((str(p["id"]) for p in start_xi if pos1(p.get("pos")) == "G"), None)
    defs = [pid for pid, _ in with_min if pos1(roster[pid].get("pos")) == "D"][:4]
    core = ([gk_reg] if gk_reg else []) + defs
    core_min = sum(tot[p]["minutes"] for p in core) or 1.0
    missing = [pid for pid in reg_ids if pid not in xi_ids]
    missing.sort(key=lambda pid: -tot[pid]["rate90"])
    feats.update(
        ok=True,
        att_ratio=round(min(1.6, max(0.4, xi_att / reg_att)) if reg_att > 0 else 1.0, 3),
        missing_regulars=len(missing),
        missing_names=[roster[pid].get("name") for pid in missing[:4]],
        def_share=round(sum(tot[p]["minutes"] for p in core if p in xi_ids) / core_min, 3),
        gk_changed=bool(gk_reg and gk_xi and gk_reg != gk_xi),
    )
    # reyting: sahadaki 11 vs duzenli 11 (en az 3 reytingli maci olan oyuncular)
    rated = lambda pid: tot[pid]["rating"] if pid in tot and tot[pid].get("rating") and tot[pid].get("rating_n", 0) >= 3 else None
    reg_r = [rated(pid) for pid in reg_ids if rated(pid)]
    if len(reg_r) >= 7:
        base_r = sum(reg_r) / len(reg_r)
        xi_r = [rated(pid) or (base_r - 0.3) for pid in xi_ids]
        feats.update(reg_rating=round(base_r, 2), xi_rating=round(sum(xi_r) / len(xi_r), 2))
    # faul egilimi: sahadaki 11'in 90 dk basina faulu / duzenli 11'inki
    has = [pid for pid in tot if tot[pid].get("fxm")]
    tm = sum(tot[pid]["fxm"] for pid in has)
    mean_f = sum(tot[pid]["fc"] for pid in has) * 90.0 / tm if tm else None
    # az oynayanin orani takim ortalamasina cekilir (270 dk sanal sure)
    f90 = {pid: (tot[pid]["fc"] * 90.0 + 270 * mean_f) / (tot[pid]["fxm"] + 270) for pid in has} if mean_f is not None else {}
    if sum(1 for pid in reg_ids if pid in f90) >= 7:
        reg_f = sum(f90.get(pid, mean_f) for pid in reg_ids)
        xi_f = sum(f90.get(pid, mean_f) for pid in xi_ids)
        feats["foul_ratio"] = round(xi_f / reg_f, 3) if reg_f > 0 else None
    # Understat: sahadaki 11'in npxG+xA katkisi / duzenli 11'inki (5 buyuk lig)
    if us_rate:
        name = lambda pid: (roster.get(pid) or {}).get("name")
        xi_names = {str(p["id"]): p.get("name") for p in start_xi}
        r_xi = {pid: us_rate(xi_names.get(pid) or name(pid)) for pid in xi_ids}
        r_reg = {pid: us_rate(name(pid)) for pid in reg_ids}
        found = [v for v in list(r_xi.values()) + list(r_reg.values()) if v is not None]
        cov = len(found) / max(1, len(r_xi) + len(r_reg))
        if cov >= 0.6:
            mean_x = sum(found) / len(found)
            sx = sum(v if v is not None else 0.5 * mean_x for v in r_xi.values())
            sr = sum(v if v is not None else 0.5 * mean_x for v in r_reg.values())
            feats.update(xg_ratio=round(min(1.6, max(0.4, sx / sr)), 3) if sr > 0 else None, xg_cov=round(cov, 2))
    return feats


US_CODES = {"EPL": "E0", "LL": "SP1", "BL1": "D1", "SA": "I1", "FL1": "F1"}
_US_CACHE = {}


def us_getter(m, side):
    """Understat oyuncu katkisi (5 buyuk lig): ad -> npxG+xA / 90. Yoksa None."""
    code = US_CODES.get(m.get("competition"))
    if not code:
        return None
    try:
        import understat_features as uf
    except Exception:
        return None
    if code not in _US_CACHE:
        _US_CACHE[code] = uf.UnderstatPlayers(code)
    up = _US_CACHE[code]
    if not up.n:
        return None
    team = m["home_team"] if side == "home" else m["away_team"]
    return up.getter(team)


def ingest_fixture_players(db, fixture_id, date_iso, resp):
    n = 0
    for team in resp or []:
        tid = (team.get("team") or {}).get("id")
        for pl in team.get("players") or []:
            p = pl.get("player") or {}
            st = (pl.get("statistics") or [{}])[0]
            g = st.get("games") or {}
            pid = str(p.get("id"))
            if not p.get("id"):
                continue
            rec = db["players"].setdefault(pid, {"name": p.get("name"), "team_id": tid, "pos": g.get("position")})
            rec["team_id"] = tid
            rec["name"] = p.get("name") or rec.get("name")
            rec["pos"] = g.get("position") or rec.get("pos")
            try:
                r = float(g.get("rating")) if g.get("rating") else None
            except ValueError:
                r = None
            nz = lambda d, k: int(((st.get(d) or {}).get(k)) or 0)
            rec.setdefault("fx", {})[str(fixture_id)] = {
                "date": date_iso, "min": int(g.get("minutes") or 0), "start": not g.get("substitute", True),
                "g": int((st.get("goals") or {}).get("total") or 0),
                "a": int((st.get("goals") or {}).get("assists") or 0), "r": r,
                # tam istatistik (ayni istekte geliyor; ilk 11 ve kart olculeri icin)
                "sh": nz("shots", "total"), "so": nz("shots", "on"), "kp": nz("passes", "key"),
                "tk": nz("tackles", "total"), "du": nz("duels", "total"), "dw": nz("duels", "won"),
                "dr": nz("dribbles", "success"), "fc": nz("fouls", "committed"), "fd": nz("fouls", "drawn"),
                "yc": nz("cards", "yellow"), "rc": nz("cards", "red")}
            n += 1
    db["fixtures_done"].append(str(fixture_id))
    return n


def ingest_team_season(db, team_id, resp, today_iso):
    n = 0
    for item in resp or []:
        p = item.get("player") or {}
        stats = [s for s in item.get("statistics") or [] if (s.get("team") or {}).get("id") == team_id]
        if not p.get("id") or not stats:
            continue
        agg = {"minutes": 0, "starts": 0, "apps": 0, "goals": 0, "assists": 0, "rating_sum": 0.0, "rating_n": 0}
        pos = None
        for s in stats:
            g = s.get("games") or {}
            agg["minutes"] += int(g.get("minutes") or 0)
            agg["starts"] += int(g.get("lineups") or 0)
            agg["apps"] += int(g.get("appearences") or 0)
            agg["goals"] += int((s.get("goals") or {}).get("total") or 0)
            agg["assists"] += int((s.get("goals") or {}).get("assists") or 0)
            try:
                if g.get("rating"):
                    agg["rating_sum"] += float(g["rating"]) * max(1, int(g.get("appearences") or 1))
                    agg["rating_n"] += max(1, int(g.get("appearences") or 1))
            except ValueError:
                pass
            pos = pos or g.get("position")
        rec = db["players"].setdefault(str(p["id"]), {})
        rec.update(name=p.get("name"), team_id=team_id, pos=pos or rec.get("pos"))
        agg["asof"] = today_iso
        rec["base"] = agg
        n += 1
    return n


# --------------------------------------------------------------------- akis
def map_fixtures(af, matches, today_trt, state):
    body = af.get("fixtures", date=today_trt, timezone="Europe/Istanbul")
    if body is None:
        return 0
    fx = body.get("response") or []
    hit = 0
    for m in matches:
        ko = parse_utc(m["kickoff_utc"])
        best, best_sc = None, 0.0
        for f in fx:
            fko = parse_utc((f.get("fixture") or {}).get("date"))
            if not fko or abs((fko - ko).total_seconds()) > 45 * 60:
                continue
            sh = name_sim(m["home_team"], f["teams"]["home"]["name"])
            sa = name_sim(m["away_team"], f["teams"]["away"]["name"])
            if max(sh, sa) < 0.75 or min(sh, sa) < 0.3:
                continue
            if sh + sa > best_sc:
                best, best_sc = f, sh + sa
        if best:
            m["af"] = {"fixture_id": best["fixture"]["id"], "home_id": best["teams"]["home"]["id"],
                       "away_id": best["teams"]["away"]["id"], "league_id": best["league"]["id"],
                       "season": best["league"].get("season"),
                       "home_name": best["teams"]["home"]["name"], "away_name": best["teams"]["away"]["name"]}
            ref = (best.get("fixture") or {}).get("referee")
            if ref:
                m["referee"] = ref.split(",")[0].strip()
            hit += 1
    state["mapped_day"] = today_trt
    state["mapped_at"] = datetime.now(timezone.utc).isoformat()
    state["map_count"] = int(state.get("map_count_day") == today_trt and state.get("map_count", 0)) + 1
    state["map_count_day"] = today_trt
    return hit


def _stat(team_stats, name):
    for x in team_stats or []:
        if (x.get("type") or "").lower() == name.lower():
            v = x.get("value")
            try:
                return int(str(v).rstrip("%")) if v is not None else None
            except ValueError:
                return None
    return None


def parse_fixture_result(f):
    """/fixtures?id= cevabindan 90 dk sonucu: skor, ilk yari, korner, sari, kirmizi. Bitmediyse None."""
    st = ((f.get("fixture") or {}).get("status") or {}).get("short")
    if st not in DONE_STATUS:
        return None
    sc = f.get("score") or {}
    ft, ht = sc.get("fulltime") or {}, sc.get("halftime") or {}
    if ft.get("home") is None:
        ft = f.get("goals") or {}
    if ft.get("home") is None:
        return None
    out = {"hg": int(ft["home"]), "ag": int(ft["away"]),
           "hthg": ht.get("home"), "htag": ht.get("away")}
    hid = ((f.get("teams") or {}).get("home") or {}).get("id")
    stats = {(x.get("team") or {}).get("id"): x.get("statistics") for x in f.get("statistics") or []}
    if len(stats) == 2:
        hs = stats.get(hid)
        as_ = next((v for k, v in stats.items() if k != hid), None)
        if hs is not None and as_ is not None:
            out["hc"], out["ac"] = _stat(hs, "Corner Kicks"), _stat(as_, "Corner Kicks")
            # kart istatistiginde "None" = 0 kart (istatistik listesi doluysa)
            out["hy"], out["ay"] = _stat(hs, "Yellow Cards") or 0, _stat(as_, "Yellow Cards") or 0
            out["hr"], out["ar"] = _stat(hs, "Red Cards") or 0, _stat(as_, "Red Cards") or 0
            out["hsh"], out["ash"] = _stat(hs, "Total Shots"), _stat(as_, "Total Shots")
            out["hst"], out["ast"] = _stat(hs, "Shots on Goal"), _stat(as_, "Shots on Goal")
            out["hf"], out["af"] = _stat(hs, "Fouls"), _stat(as_, "Fouls")
            out["hoff"], out["aoff"] = _stat(hs, "Offsides"), _stat(as_, "Offsides")
    # olaylar: gol dakikalari (90 dk; uzatma devresi haric) ve ilk yari sari kartlari
    ev = f.get("events")
    if isinstance(ev, list) and ev:
        gm, y1 = [], {"h": 0, "a": 0}
        for e in ev:
            tm = (e.get("time") or {}).get("elapsed")
            typ, det = (e.get("type") or ""), (e.get("detail") or "")
            if tm is None:
                continue
            if typ == "Goal" and det != "Missed Penalty" and tm <= 90 + 15:
                if tm <= 120 and not ((e.get("comments") or "") == "Penalty Shootout"):
                    gm.append(int(tm))
            if typ == "Card" and det == "Yellow Card" and tm <= 45:
                y1["h" if (e.get("team") or {}).get("id") == hid else "a"] += 1
        # yalniz gol sayisi skorla tutarliysa (90 dk) dakika listesini kaydet
        reg = [x for x in gm if x <= 90 + 10]
        if len(reg) >= out["hg"] + out["ag"]:
            out["gm"] = sorted(reg)[: out["hg"] + out["ag"]] if st == "FT" else None
        out["hy1"], out["ay1"] = y1["h"], y1["a"]
    out["status"] = st
    return out


KEY_BETS = ("match winner", "goals over/under", "both teams score", "double chance", "corner", "card",
            "first half", "handicap", "exact score")


def odds_check(af, matches, now, path):
    """API-Football /odds: bahis sirketleri, pazar turleri ve bugunku bir macin gercek oranlari.
    Sonuc history/af_odds_check.json (anahtar icermez). Bir kez calisir; dosya silinirse tekrar."""
    out = {"checked_at": now.isoformat(), "errors": []}
    n0 = len(af.errors)
    b = af.get("odds/bookmakers")
    out["bookmakers"] = [x.get("name") for x in (b or {}).get("response") or []]
    b = af.get("odds/bets")
    out["bet_types"] = [x.get("name") for x in (b or {}).get("response") or []]
    cands = sorted([m for m in matches if m.get("af") and parse_utc(m["kickoff_utc"]) > now],
                   key=lambda m: (prio(m.get("sport_key", "")), m["kickoff_utc"]))
    out["fixtures_tried"] = []
    for m in cands[:2]:
        body = af.get("odds", fixture=m["af"]["fixture_id"])
        resp = (body or {}).get("response") or []
        rec = {"match": f"{m['home_team']} - {m['away_team']}", "competition": m.get("competition"),
               "fixture_id": m["af"]["fixture_id"], "has_odds": bool(resp)}
        if resp:
            bms = resp[0].get("bookmakers") or []
            rec["bookmakers"] = {}
            for bm in bms:
                bets = bm.get("bets") or []
                rec["bookmakers"][bm.get("name")] = {
                    "n_bets": len(bets),
                    "bets": [x.get("name") for x in bets],
                    "sample": {x.get("name"): [(v.get("value"), v.get("odd")) for v in (x.get("values") or [])[:6]]
                               for x in bets if any(k in (x.get("name") or "").lower() for k in KEY_BETS)}}
        out["fixtures_tried"].append(rec)
        if resp:
            break
    out["errors"] = af.errors[n0:]
    write_json_atomic(path, out)
    got = next((f for f in out["fixtures_tried"] if f.get("has_odds")), None)
    if got:
        names = sorted({x for v in got["bookmakers"].values() for x in v["bets"]})
        kc = [x for x in names if any(k in x.lower() for k in ("corner", "card"))]
        return (f"Oran kontrolu: {len(out['bookmakers'])} bahis sirketi, {len(out['bet_types'])} pazar turu; "
                f"{got['match']} icin {len(got['bookmakers'])} sirket, korner/kart pazari: {', '.join(kc) or 'yok'}")
    return f"Oran kontrolu: mac orani donmedi (hatalar: {out['errors'][:2]}) -> {path.name}"


# ------------------------------------------------------------------ oranlar (API-Football, ucretsiz)
ODDS_WINDOW_MIN = 240      # bir ligin o gunku ilk macina <= 4 saat kala o ligin oranlari bir istekle cekilir
SIDE = {"Home": "1", "Draw": "X", "Away": "2"}


def _ou(val, prefix, lines):
    t = str(val).split()
    if len(t) == 2 and t[0] in ("Over", "Under") and t[1] in lines:
        return f"{prefix}_{t[1]}_{'O' if t[0] == 'Over' else 'U'}"
    return None


def bet_ids(name, val):
    """API-Football pazar/secenek adi -> panel katalog kimligi (yoksa None)."""
    n = (name or "").strip().lower()
    v = str(val or "").strip()
    if n == "match winner":
        return f"MS_{SIDE[v]}" if v in SIDE else None
    if n == "double chance":
        return {"Home/Draw": "CS_1X", "Home/Away": "CS_12", "Draw/Away": "CS_X2"}.get(v)
    if n == "goals over/under":
        return _ou(v, "OU", {"0.5", "1.5", "2.5", "3.5", "4.5", "5.5"})
    if n == "both teams score":
        return {"Yes": "KG_Y", "No": "KG_N"}.get(v)
    if n == "first half winner":
        return f"H1_{SIDE[v]}" if v in SIDE else None
    if n == "ht/ft double":
        a = v.split("/")
        return f"HTFT_{SIDE[a[0]]}_{SIDE[a[1]]}" if len(a) == 2 and a[0] in SIDE and a[1] in SIDE else None
    if n == "corners over under":
        return _ou(v, "CO", {"7.5", "8.5", "9.5", "10.5", "11.5", "12.5"})
    if n == "home corners over/under":
        return _ou(v, "CH", {"2.5", "3.5", "4.5", "5.5", "6.5"})
    if n == "away corners over/under":
        return _ou(v, "CA", {"2.5", "3.5", "4.5", "5.5", "6.5"})
    if n in ("cards over/under", "yellow cards over/under"):
        return _ou(v, "YO", {"2.5", "3.5", "4.5", "5.5", "6.5"})
    return None


def average_odds(bookmakers):
    """Sirketlerin ortalama orani (veri toplama icin: tek sirketin uc fiyati karari oynatmasin)."""
    acc = {}
    for bm in bookmakers or []:
        seen = set()
        for b in bm.get("bets") or []:
            for v in b.get("values") or []:
                k = bet_ids(b.get("name"), v.get("value"))
                try:
                    o = float(v.get("odd"))
                except (TypeError, ValueError):
                    continue
                if k and o > 1.0 and k not in seen:
                    seen.add(k)
                    acc.setdefault(k, []).append(o)
    return {k: round(sum(v) / len(v), 3) for k, v in acc.items()}, {k: len(v) for k, v in acc.items()}


def fetch_af_odds(af, matches, now, reserve):
    """Lig + tarih basina tek istek (sayfa basina 10 mac). Donmeyen mac icin mac basina tek istek."""
    groups = {}
    for m in matches:
        if not m.get("af") or m.get("af_odds") or int(m.get("af_odds_try", 0)) >= 3:
            continue
        last = parse_utc(m.get("af_odds_last"))
        if last and (now - last).total_seconds() < 60 * 60:       # oran yoksa en erken bir saat sonra tekrar dene
            continue
        ko = parse_utc(m["kickoff_utc"])
        to_ko = (ko - now).total_seconds() / 60
        if to_ko <= LINEUP_CLOSE_MIN:
            continue
        key = (m["af"]["league_id"], m["af"].get("season"), ko.astimezone(TRT).date().isoformat())
        groups.setdefault(key, []).append((to_ko, m))
    done = 0
    for (lid, season, day), items in sorted(groups.items(), key=lambda kv: min(x[0] for x in kv[1])):
        if min(x[0] for x in items) > ODDS_WINDOW_MIN or af.left() <= reserve:
            continue
        by_fid = {}
        page, pages = 1, 1
        while page <= min(pages, 3) and af.left() > reserve:
            body = af.get("odds", league=lid, season=season, date=day, timezone="Europe/Istanbul", page=page)
            if body is None:
                break
            for x in body.get("response") or []:
                by_fid[(x.get("fixture") or {}).get("id")] = x.get("bookmakers") or []
            pages = int((body.get("paging") or {}).get("total") or 1)
            page += 1
        singles = 0
        for _, m in items:
            bms = by_fid.get(m["af"]["fixture_id"])
            # lig cevabi dolu ama bu mac yoksa tek istekle dene (en fazla 3); lig cevabi bossa oranlar henuz acilmamis
            if bms is None and by_fid and singles < 3 and af.left() > reserve:
                singles += 1
                b2 = af.get("odds", fixture=m["af"]["fixture_id"])
                r2 = (b2 or {}).get("response") or []
                bms = r2[0].get("bookmakers") if r2 else None
            if bms:
                avg, cnt = average_odds(bms)
                m["af_odds"] = {"at": now.isoformat(), "n_bm": len(bms), "o": avg,
                                "n": {k: c for k, c in cnt.items() if k.startswith(("MS_", "OU_2.5", "CO_9.5"))}}
                done += 1
            else:
                m["af_odds_try"] = int(m.get("af_odds_try", 0)) + 1
                m["af_odds_last"] = now.isoformat()
    return done


def update_links(links, matches, now):
    for m in matches:
        if m.get("af") and m["match_id"] not in links:
            links[m["match_id"]] = {"fid": m["af"]["fixture_id"], "ko": m["kickoff_utc"],
                                    "comp": m.get("competition"), "sk": m.get("sport_key", ""),
                                    "name": f"{m['home_team']} - {m['away_team']}"}
    for k in [k for k, v in links.items() if (now - parse_utc(v["ko"])).days > RESULT_MAX_DAYS + 1]:
        links.pop(k)


def main():
    ap = argparse.ArgumentParser(description="Ilk 11, hakem ve oyuncu veritabani (API-Football).")
    ap.add_argument("--check", action="store_true", help="Anahtar ve sezon erisimini test et.")
    ap.add_argument("--now", default="", help="Test icin UTC zaman (ISO).")
    args = ap.parse_args()

    load_dotenv(BASE_DIR / ".env")
    key = (os.getenv("APIFOOTBALL_KEY") or os.getenv("API_FOOTBALL_KEY") or "").strip()
    if not key:
        print("fetch_lineups: APIFOOTBALL_KEY yok (.env), ilk 11/hakem adimi atlandi.")
        return
    HIST.mkdir(parents=True, exist_ok=True)
    LINEUP_DIR.mkdir(parents=True, exist_ok=True)
    state = read_json(STATE_FILE, {})
    af = AF(key, state)
    now = parse_utc(args.now) if args.now else datetime.now(timezone.utc)
    today_trt = now.astimezone(TRT).date().isoformat()

    if args.check:
        st = af.get("status")
        print("status:", json.dumps((st or {}).get("response"), ensure_ascii=False)[:400])
        body = af.get("fixtures", date=today_trt, timezone="Europe/Istanbul")
        n = len((body or {}).get("response") or [])
        print(f"Bugunun mac listesi: {n} mac" + ("" if body else " (ERISIM YOK)"))
        if body and n:
            f = body["response"][0]
            print(f"Ornek: {f['league']['name']} sezon {f['league']['season']} | hakem: {f['fixture'].get('referee')}")
        for e in af.errors:
            print("  HATA:", e)
        write_json_atomic(STATE_FILE, state)
        return

    mpath = BASE_DIR / "matches_today.json"
    data = read_json(mpath, {})
    matches = data.get("matches", [])
    db = db_load()
    log = []

    # 1) eslestirme (+ hakem gec aciklandiysa gunde en fazla 3 kez)
    need_map = state.get("mapped_day") != today_trt
    if not need_map:
        soon_no_ref = [m for m in matches if m.get("af") and not m.get("referee")
                       and 0 < (parse_utc(m["kickoff_utc"]) - now).total_seconds() / 3600 < 4]
        unmapped = [m for m in matches if not m.get("af") and parse_utc(m["kickoff_utc"]) > now]
        last = parse_utc(state.get("mapped_at"))
        if (soon_no_ref or unmapped) and int(state.get("map_count", 0)) < 3 and last and (now - last) > timedelta(hours=3):
            need_map = True
    if need_map and matches:
        hit = map_fixtures(af, matches, today_trt, state)
        log.append(f"Eslestirme: {hit}/{len(matches)} mac API-Football'a baglandi, "
                   f"hakemi belli: {sum(1 for m in matches if m.get('referee'))}")

    # 1b) tek seferlik oran kontrolu: API-Football ucretsiz planda hangi oran pazarlarini veriyor? (3-4 istek)
    chk = HIST / "af_odds_check.json"
    if not chk.exists() and af.left() > 25:
        log.append(odds_check(af, matches, now, chk))

    # 1c) oranlar: o ligin ilk macina 4 saat kala, lig basina bir istek (ilk 11'lere yer birakarak)
    p1_need = sum(1 for m in matches if m.get("af") and prio(m.get("sport_key", "")) == 1
                  and m.get("lineup_status") not in ("done", "unavailable") and parse_utc(m["kickoff_utc"]) > now)
    n_odds = fetch_af_odds(af, matches, now, reserve=p1_need + 8)
    if n_odds:
        log.append(f"Oranlar (API-Football, sirket ortalamasi): {n_odds} mac")

    # 2) ilk 11
    window = []
    for m in matches:
        if not m.get("af") or m.get("lineup_status") in ("done", "unavailable"):
            continue
        to_ko = (parse_utc(m["kickoff_utc"]) - now).total_seconds() / 60
        if LINEUP_CLOSE_MIN < to_ko <= LINEUP_OPEN_MIN:
            window.append((prio(m.get("sport_key", "")), to_ko, m))
    p1_left_today = sum(1 for m in matches if m.get("af") and prio(m.get("sport_key", "")) == 1
                        and m.get("lineup_status") != "done" and parse_utc(m["kickoff_utc"]) > now)
    for pr, to_ko, m in sorted(window, key=lambda x: (x[0], x[1])):
        if pr > 1 and af.left() - p1_left_today < 5:
            m["lineup_status"] = "skipped_quota"
            continue
        body = af.get("fixtures/lineups", fixture=m["af"]["fixture_id"])
        resp = (body or {}).get("response") or []
        if len(resp) == 2 and all(t.get("startXI") for t in resp):
            fid = m["af"]["fixture_id"]
            (LINEUP_DIR / f"{fid}.json").write_text(json.dumps(
                {"match_id": m["match_id"], "kickoff_utc": m["kickoff_utc"], "sport_key": m.get("sport_key"),
                 "fetched_at": now.isoformat(), "response": resp}, ensure_ascii=False), encoding="utf-8")
            out = {}
            for side, tid in (("home", m["af"]["home_id"]), ("away", m["af"]["away_id"])):
                t = next((x for x in resp if (x.get("team") or {}).get("id") == tid), None)
                if not t:
                    continue
                xi = [{"id": (p.get("player") or {}).get("id"), "name": (p.get("player") or {}).get("name"),
                       "pos": (p.get("player") or {}).get("pos")} for p in t.get("startXI") or []]
                f = team_features(db, tid, xi, us_getter(m, side))
                f.update(formation=t.get("formation"), coach=(t.get("coach") or {}).get("name"),
                         xi=[p["name"] for p in xi])
                out[side] = f
            m["lineups"] = out
            m["lineup_status"] = "done"
            m["needs_resim"] = True
            p1_left_today -= 1 if pr == 1 else 0
            h, a = out.get("home", {}), out.get("away", {})
            log.append(f"Ilk 11: {m['home_team']} - {m['away_team']} | eksik duzenli: "
                       f"{h.get('missing_regulars', '?')}/{a.get('missing_regulars', '?')} | "
                       f"hucum gucu: {h.get('att_ratio', '?')}/{a.get('att_ratio', '?')} | "
                       f"kapsama: {h.get('coverage', '?')}/{a.get('coverage', '?')}")
        elif body is not None:
            m["lineup_try"] = int(m.get("lineup_try", 0)) + 1
            if m["lineup_try"] >= LINEUP_MAX_TRY:
                m["lineup_status"] = "unavailable"
            log.append(f"Ilk 11 henuz yok: {m['home_team']} - {m['away_team']} (deneme {m['lineup_try']})")

    # 3) mac sonrasi: tek istekte (/fixtures?id=) sonuc + ilk yari + korner/kart + oyuncu istatistikleri
    #    Kupa/UEFA maclarinda football-data yok; ilk yari ve korner/kart yalniz buradan gelir.
    reserve = p1_left_today + 3
    done = set(db.get("fixtures_done", []))
    links = read_json(LINKS_FILE, {})
    update_links(links, matches, now)
    afres = read_json(AF_RESULTS, {})
    lineup_fids = {f.stem for f in LINEUP_DIR.glob("*.json")}
    finished = []
    for mid, ln in links.items():
        ko = parse_utc(ln["ko"])
        fid = str(ln["fid"])
        age_min = (now - ko).total_seconds() / 60
        if age_min <= FINISHED_AFTER_MIN or age_min > RESULT_MAX_DAYS * 1440:
            continue
        need_res = mid not in afres
        need_pl = fid in lineup_fids and fid not in done
        if not (need_res or need_pl) or int(ln.get("fail", 0)) >= 4:
            continue
        # oncelik: football-data'si olmayan (kupa/UEFA) maclar, sonra ilk 11'i cekilmis maclar, sonra ligler
        rank = 0 if ln.get("comp") not in FD_COMPS else (1 if need_pl else 2)
        finished.append((rank, prio(ln.get("sk", "")), ko, mid, fid))
    got_res = got_pl = 0
    for rank, _, ko, mid, fid in sorted(finished):
        if af.left() <= reserve + (8 if rank == 2 else 0):
            break
        body = af.get("fixtures", id=fid)
        if body is None:
            if not af.blocked:
                links[mid]["fail"] = int(links[mid].get("fail", 0)) + 1
            continue
        f = ((body.get("response") or [None])[0]) or {}
        res = parse_fixture_result(f)
        if res:
            res.update(fixture_id=int(fid), fetched_at=now.isoformat())
            afres[mid] = res
            got_res += 1
        if f.get("players") and fid not in done:
            ingest_fixture_players(db, fid, ko.date().isoformat(), f.get("players"))
            done.add(fid)
            got_pl += 1
    for k in [k for k in afres if k not in links]:
        afres.pop(k)
    write_json_atomic(LINKS_FILE, links)
    write_json_atomic(AF_RESULTS, afres)
    if got_res or got_pl:
        log.append(f"Mac sonu: {got_res} macin sonucu (ilk yari/korner/kart), {got_pl} macin oyuncu verisi")

    # 4) baslangic doldurma: bugun ve yarin oynayacak takimlar, once 1. oncelik
    teams = []
    upcoming = matches + [m for m in read_json(BASE_DIR / "fixtures_master.json", {}).get("matches", [])
                          if m.get("af")]
    seen = set()
    for m in upcoming:
        if not m.get("af"):
            continue
        for tid in (m["af"]["home_id"], m["af"]["away_id"]):
            if tid in seen:
                continue
            seen.add(tid)
            t = db["teams"].get(str(tid), {})
            stale = not t.get("asof") or (now.date() - datetime.fromisoformat(t["asof"]).date()).days >= 14
            if stale:
                teams.append((prio(m.get("sport_key", "")), parse_utc(m["kickoff_utc"]), tid, m["af"].get("season")))
    filled = 0
    forbidden = set(state.get("players_forbidden", []))       # plan bu sezonun oyuncu listesini vermiyorsa bir daha deneme
    for _, _, tid, season in sorted(teams):
        if af.left() <= reserve + 2:
            break
        season = season or season_of(now)
        if str(season) in forbidden:
            continue
        page, pages, n = 1, 1, 0
        while page <= pages and af.left() > reserve:
            n_err = len(af.errors)
            body = af.get("players", team=tid, season=season, page=page)
            if body is None:
                if any(("plan" in e.lower() or "season" in e.lower()) for e in af.errors[n_err:]):
                    forbidden.add(str(season))
                    state["players_forbidden"] = sorted(forbidden)
                    log.append(f"Sezon {season} oyuncu listesi ucretsiz planda kapali; duzenli 11 mac sonu verisinden kurulacak")
                break
            n += ingest_team_season(db, tid, body.get("response"), today_trt)
            pages = int((body.get("paging") or {}).get("total") or 1)
            page += 1
        if page > pages:
            db["teams"][str(tid)] = {"asof": today_trt, "players": n}
            filled += 1
    if filled:
        log.append(f"Takim sezon verisi dolduruldu: {filled} takim")

    # 5) ilk 11 olculerini guncel veritabaniyla yeniden hesapla (istek harcamaz)
    for m in matches:
        if m.get("lineup_status") != "done" or not m.get("af") or parse_utc(m["kickoff_utc"]) <= now:
            continue
        lf = read_json(LINEUP_DIR / f"{m['af']['fixture_id']}.json", {})
        resp = lf.get("response") or []
        new = {}
        for side, tid in (("home", m["af"]["home_id"]), ("away", m["af"]["away_id"])):
            t = next((x for x in resp if (x.get("team") or {}).get("id") == tid), None)
            if not t:
                continue
            xi = [{"id": (p.get("player") or {}).get("id"), "name": (p.get("player") or {}).get("name"),
                   "pos": (p.get("player") or {}).get("pos")} for p in t.get("startXI") or []]
            f = team_features(db, tid, xi, us_getter(m, side))
            f.update(formation=t.get("formation"), coach=(t.get("coach") or {}).get("name"), xi=[p["name"] for p in xi])
            new[side] = f
        old = m.get("lineups") or {}
        if any((new.get(s) or {}).get("coverage") != (old.get(s) or {}).get("coverage") for s in ("home", "away")):
            m["lineups"] = new
            m["needs_resim"] = True
            h, a = new.get("home", {}), new.get("away", {})
            log.append(f"Ilk 11 olculeri guncellendi: {m['home_team']} - {m['away_team']} | eksik duzenli "
                       f"{h.get('missing_regulars', '?')}/{a.get('missing_regulars', '?')} | hucum gucu "
                       f"{h.get('att_ratio', '?')}/{a.get('att_ratio', '?')} | eksik: {h.get('missing_names') or a.get('missing_names')}")

    write_json_atomic(PLAYER_DB, db)
    write_json_atomic(STATE_FILE, state)
    data["matches"] = matches
    write_json_atomic(mpath, data)

    print(f"=== ILK 11 / HAKEM ({now.astimezone(TRT).strftime('%d.%m.%Y %H:%M')} TRT) ===")
    print(f"API-Football cikis: {'sabit IP (AF_PROXY)' if os.getenv('AF_PROXY') else 'dogrudan (GitHub paylasilan IP!)'}")
    print(f"API-Football bugun kullanilan: {state.get('used', 0)} | kalan: {state.get('remaining', '?')}"
          f" | veritabaninda oyuncu: {len(db['players'])}, takim: {len(db['teams'])}")
    for ln in log:
        print("  " + ln)
    for e in af.errors:
        print("  HATA:", e)
    if any("plan" in e.lower() or "season" in e.lower() for e in af.errors):
        print("  NOT: Ucretsiz plan bu sezona erismiyor olabilir. 'python fetch_lineups.py --check' ile kontrol et.")


if __name__ == "__main__":
    main()
