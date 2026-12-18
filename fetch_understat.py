"""
fetch_understat.py  -  Understat'tan takim-mac bazinda xG, PPDA (pres) ve "deep" verisi (5 buyuk lig)

Ne cekilir: her lig-sezon icin TEK istek (lig sayfasinin veri uc noktasi). Icinde her takimin her
macina ait: xG / xGA, npxG / npxGA (penaltisiz), PPDA (rakibin pas sayisi / bizim savunma aksiyonumuz:
dusuk = yogun pres), rakibin bize karsi PPDA'si, deep (rakip ceza sahasina 20 m icine ulasan pas).
Nezaket: sezon basina 1 istek, istekler arasi 3 sn; gecmis sezonlar bir kez, bu sezon 12 saatte bir.
Not: Understat'in resmi bir API'si yok; bu adim kamuya acik sayfa verisini dusuk yogunlukla okur.
Cikti: local_data/understat_<KOD>_<YIL>.json  (takim adlari football-data adlarina cevrilmis)
"""
import argparse
import codecs
import json
import os
import re
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
BASE_DIR = Path(__file__).resolve().parent
LOCAL = BASE_DIR / "local_data"
LEAGUES = {"E0": "EPL", "SP1": "La_liga", "D1": "Bundesliga", "I1": "Serie_A", "F1": "Ligue_1"}
SEASONS = 5
CUR_MAX_AGE_H = 12
UA = "Mozilla/5.0 (compatible; DeepnotePersonalResearch/1.0; low-volume)"
PAUSE = 3.0


def season_start(now):
    return now.year if now.month >= 7 else now.year - 1


def _get(url, accept="application/json"):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": accept, "X-Requested-With": "XMLHttpRequest",
                                               "Referer": "https://understat.com/"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", errors="replace")


def parse_payload(text):
    """Iki bicimi de okur: (1) JSON {"teams":..., "dates":...}  (2) eski HTML: var teamsData = JSON.parse('\\x7B...')"""
    t = text.lstrip()
    if t.startswith("{"):
        d = json.loads(t)
        PLAYERS["last"] = d.get("players") or d.get("playersData")
        return d.get("teams") or d.get("teamsData"), d.get("dates") or d.get("datesData")
    out = {}
    for name in ("teamsData", "datesData", "playersData"):
        m = re.search(name + r"\s*=\s*JSON\.parse\('(.+?)'\)", text, re.S)
        if m:
            out[name] = json.loads(codecs.decode(m.group(1), "unicode_escape"))
    PLAYERS["last"] = out.get("playersData")
    return out.get("teamsData"), out.get("datesData")


PLAYERS = {"last": None}


def normalize_players(players, fd_names):
    """Oyuncu sezon satirlari: ad, takim (football-data adi), dakika, npxG, xA, mac."""
    sys.path.insert(0, str(BASE_DIR))
    import match_simulator_pro as msp
    res = msp.Resolver(fd_names) if fd_names else None
    out = []
    for p in players or []:
        f = lambda k: float(p.get(k) or 0)
        teams = [x.strip() for x in str(p.get("team_title") or "").split(",") if x.strip()]
        team = res.find(teams[-1]) if (res and teams) else (teams[-1] if teams else None)
        if not team:
            continue
        out.append({"name": p.get("player_name"), "team": team, "min": f("time"), "games": f("games"),
                    "npxg": f("npxG"), "xa": f("xA"), "pos": p.get("position")})
    return out


def normalize(code, teams, fd_names):
    """Takim-mac satirlari; Understat adi football-data adina cevrilir."""
    sys.path.insert(0, str(BASE_DIR))
    import match_simulator_pro as msp
    res = msp.Resolver(fd_names) if fd_names else None
    rows, unmatched = [], set()
    title_of = {tid: (t.get("title") or "") for tid, t in (teams or {}).items()}
    for tid, t in (teams or {}).items():
        title = t.get("title") or ""
        name = res.find(title) if res else title
        if not name:
            unmatched.add(title)
            continue
        for h in t.get("history") or []:
            pp, pa = h.get("ppda") or {}, h.get("ppda_allowed") or {}
            f = lambda x: float(x) if x not in (None, "") else None
            rows.append({"date": str(h.get("date", ""))[:10], "team": name, "ha": h.get("h_a"),
                         "xg": f(h.get("xG")), "xga": f(h.get("xGA")), "npxg": f(h.get("npxG")), "npxga": f(h.get("npxGA")),
                         "ppda": (f(pp.get("att")) / f(pp.get("def"))) if pp.get("def") not in (None, 0, "0") and pp.get("att") is not None else None,
                         "ppda_allowed": (f(pa.get("att")) / f(pa.get("def"))) if pa.get("def") not in (None, 0, "0") and pa.get("att") is not None else None,
                         "deep": f(h.get("deep")), "deep_allowed": f(h.get("deep_allowed")),
                         "g": f(h.get("scored")), "ga": f(h.get("missed"))})
    return rows, sorted(unmatched)


def fd_team_names(code):
    import csv
    import io
    names = set()
    for f in LOCAL.glob(f"{code}_*.csv"):
        if not f.stem.split("_")[-1].isdigit():
            continue
        for r in csv.DictReader(io.StringIO(f.read_bytes().decode("utf-8-sig", errors="replace"))):
            for k in ("HomeTeam", "AwayTeam"):
                if r.get(k):
                    names.add(r[k])
    return sorted(names)


def fetch(code, lg, year):
    errors = []
    for url, acc in ((f"https://understat.com/getLeagueData/{lg}/{year}", "application/json"),
                     (f"https://understat.com/league/{lg}/{year}", "text/html")):
        try:
            teams, _ = parse_payload(_get(url, acc))
            if teams:
                return teams, None
            errors.append(f"{url}: veri yok")
        except Exception as e:
            errors.append(f"{url}: {e}")
        time.sleep(PAUSE)
    return None, " | ".join(errors)


def main():
    ap = argparse.ArgumentParser(description="Understat xG/PPDA/deep (5 lig)")
    ap.add_argument("--force", action="store_true")
    args = ap.parse_args()
    now = datetime.now(timezone.utc)
    y = season_start(now)
    LOCAL.mkdir(exist_ok=True)
    print(f"=== UNDERSTAT ({now.strftime('%Y-%m-%d %H:%M')} UTC) ===")
    n_req, fails = 0, 0
    for code, lg in LEAGUES.items():
        fd_names = fd_team_names(code)
        for year in range(y, y - SEASONS, -1):
            out = LOCAL / f"understat_{code}_{year}.json"
            if out.exists() and not args.force:
                if year < y:
                    continue
                if (time.time() - out.stat().st_mtime) / 3600 < CUR_MAX_AGE_H:
                    continue
            if fails >= 3:
                print("  ust uste hata: bu calismada Understat birakildi")
                break
            teams, err = fetch(code, lg, year)
            n_req += 1
            time.sleep(PAUSE)
            if not teams:
                fails += 1
                print(f"  {code} {year}: alinamadi ({err})")
                continue
            fails = 0
            rows, unmatched = normalize(code, teams, fd_names)
            pl = normalize_players(PLAYERS["last"], fd_names)
            if pl:
                pf = LOCAL / f"understat_players_{code}_{year}.json"
                pf.write_text(json.dumps({"code": code, "season": year, "players": pl}, ensure_ascii=False), encoding="utf-8")
            tmp = out.with_suffix(".tmp")
            tmp.write_text(json.dumps({"code": code, "season": year, "fetched_utc": now.isoformat(), "rows": rows,
                                       "unmatched": unmatched}, ensure_ascii=False), encoding="utf-8")
            os.replace(tmp, out)
            print(f"  {code} {year}: {len(rows)} takim-mac, {len(pl)} oyuncu" + (f" | eslesmeyen takim: {', '.join(unmatched)}" if unmatched else ""))
    print(f"  istek: {n_req}")


if __name__ == "__main__":
    main()
