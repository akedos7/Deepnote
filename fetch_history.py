"""
fetch_history.py  -  Gecmis hakem ve kadro verisini API-Football'dan ARTAN kotayla toplar.

Neden?
  football-data CSV'lerinde hakem adi yalniz Ingiltere liglerinde var. Kart/faul sayilari ise her
  ligde var. API-Football tek istekte bir ligin bir sezonundaki TUM maclari hakem adiyla verir.
  Ikisini tarih + takim adiyla eslestirince her lig icin hakem profili (sari, kirmizi, faul) cikar.
  Ayni sezon listesindeki mac numaralariyla, gecmis maclarin oyuncu verisi (kim basladi, kac dk,
  gol/asist) cekilir; "duzenli 11" ve ilk 11 etkisi bundan hesaplanir.

Kota kurali: bugunun ilk 11 / mac sonu istekleri icin yer AYRILIR; bu adim yalniz artani kullanir.
  1) Sezon mac listeleri: 15 lig x 3 sezon, bir kez (bu sezon 3 gunde bir tazelenir)  ~40 istek
  2) Hakem eslestirme -> local_data/referees_<KOD>.csv  (istek harcamaz)
  3) Oyuncu verisi: bu sezonun oynanmis maclari, once yakinda oynayacak takimlar      1 istek/mac

Kullanim: run_cycle her dongude cagirir.  Elle:  python fetch_history.py [--max N] [--status]
"""
import argparse
import csv
import io
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(BASE_DIR))
from grade_results import name_sim, load_dotenv, parse_utc, read_json, write_json_atomic  # noqa: E402
import fetch_lineups as fl  # noqa: E402

SEASON_DIR = BASE_DIR / "history" / "af_season"
LOCAL = BASE_DIR / "local_data"
STATE = BASE_DIR / "history" / "history_state.json"
# football-data kodu -> (API-Football lig id, Dindot/Deepnote yarisma kodu, oncelik)
LEAGUES = {
    "T1": (203, "TSL", 1), "E0": (39, "EPL", 1), "SP1": (140, "LL", 1), "I1": (135, "SA", 1),
    "D1": (78, "BL1", 1), "F1": (61, "FL1", 1), "N1": (88, "ERE", 2), "P1": (94, "PPL", 2),
    "E1": (40, "ELC", 2), "E2": (41, "ENG1", 3), "E3": (42, "ENG2", 3), "SP2": (141, "LL2", 2),
    "D2": (79, "BL2", 2), "I2": (136, "SB", 2), "F2": (62, "FL2", 3),
}
# Avrupa ve ulusal kupalar: yalniz mac takvimi icin (yorgunluk / rotasyon). kod -> (API-Football lig no, oncelik)
CUPS = {"UCL": (2, 1), "UEL": (3, 1), "UECL": (848, 1), "FAC": (45, 2), "EFLC": (48, 2), "CDR": (143, 2),
        "CI": (137, 2), "DFBP": (81, 2), "CDF": (66, 2), "TFF": (206, 2), "KNVB": (90, 3), "TDP": (96, 3)}
CUP_SEASONS = 5
PLAYER_BACKFILL = {"T1", "E0", "SP1", "I1", "D1", "F1", "N1", "P1"}   # kadro gecmisi doldurulan ligler
CUR_REFRESH_DAYS = 3
MAX_PER_RUN = 12
TEAM_LAST_N = 6            # yakinda oynayacak takimin son kac maci once doldurulur


def season_start_year(now):
    return now.year if now.month >= 7 else now.year - 1


def reserve_today(now):
    """Bugun hala gereken istekler: acilacak ilk 11'ler + mac sonu oyuncu verisi + esleme payi."""
    mt = read_json(BASE_DIR / "matches_today.json", {})
    db = read_json(fl.PLAYER_DB, {})
    done = set(db.get("fixtures_done", []))
    pend_lu = sum(1 for m in mt.get("matches", []) if m.get("af") and m.get("lineup_status") not in
                  ("done", "unavailable") and (parse_utc(m["kickoff_utc"]) or now) > now)
    pend_post = sum(1 for m in mt.get("matches", []) if m.get("af") and m.get("lineup_status") == "done"
                    and str(m["af"]["fixture_id"]) not in done)
    return pend_lu + pend_post + 4


def plan_error(errs):
    return any(("plan" in e.lower() or "season" in e.lower() or "access" in e.lower()) for e in errs)


# ------------------------------------------------------------------ 1) sezon listeleri
def fetch_seasons(af, st, now, budget):
    y = season_start_year(now)
    todo = []
    for code, (lid, _, pr) in LEAGUES.items():
        for s in (y, y - 1, y - 2):
            key = f"{lid}_{s}"
            if key in st.get("forbidden", []):
                continue
            f = SEASON_DIR / f"{key}.json"
            if s < y and code.startswith("E"):
                continue                  # Ingiltere gecmis sezon: hakem zaten CSV'de, oyuncu verisi gecmis sezonda cekilmez
            if f.exists():
                if s < y:
                    continue
                age = (now - datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)).days
                if age < CUR_REFRESH_DAYS:
                    continue
            todo.append((0 if s == y else 1, pr, code, lid, s))
    for code, (lid, pr) in CUPS.items():
        for s in range(y, y - CUP_SEASONS, -1):
            key = f"{lid}_{s}"
            if key in st.get("forbidden", []):
                continue
            f = SEASON_DIR / f"{key}.json"
            if f.exists():
                if s < y:
                    continue
                age = (now - datetime.fromtimestamp(f.stat().st_mtime, timezone.utc)).days
                if age < CUR_REFRESH_DAYS:
                    continue
            todo.append((0 if s == y else 2, pr, code, lid, s))
    got = 0
    for _, _, code, lid, s in sorted(todo):
        if got >= budget or af.left() <= 0:
            break
        n_err = len(af.errors)
        body = af.get("fixtures", league=lid, season=s, timezone="Europe/Istanbul")
        got += 1
        if body is None:
            if plan_error(af.errors[n_err:]):
                st.setdefault("forbidden", []).append(f"{lid}_{s}")
                print(f"  sezon {code} {s}: plan izin vermiyor, bir daha denenmeyecek")
            continue
        rows = []
        for x in body.get("response") or []:
            fx, tm = x.get("fixture") or {}, x.get("teams") or {}
            rows.append({"id": fx.get("id"), "date": fx.get("date"), "ref": (fx.get("referee") or "").split(",")[0].strip() or None,
                         "st": (fx.get("status") or {}).get("short"), "h": tm.get("home", {}).get("name"),
                         "a": tm.get("away", {}).get("name"), "hid": tm.get("home", {}).get("id"),
                         "aid": tm.get("away", {}).get("id")})
        SEASON_DIR.mkdir(parents=True, exist_ok=True)
        write_json_atomic(SEASON_DIR / f"{lid}_{s}.json", {"league": lid, "season": s, "code": code,
                                                           "fetched_utc": now.isoformat(), "fixtures": rows})
        st.setdefault("changed", []).append(code)
        print(f"  sezon listesi: {code} {s} -> {len(rows)} mac, hakemli {sum(1 for r in rows if r['ref'])}")
    return got


# ------------------------------------------------------------------ 2) hakem eslestirme
def fd_rows(code):
    out = []
    for f in sorted(LOCAL.glob(f"{code}_*.csv")):
        if not f.stem.split("_")[-1].isdigit():
            continue
        txt = f.read_bytes().decode("utf-8-sig", errors="replace")
        for r in csv.DictReader(io.StringIO(txt)):
            d = r.get("Date") or ""
            try:
                dd, mm, yy = d.split("/")
                yy = int(yy) + (2000 if len(yy) == 2 else 0)
                dt = datetime(yy, int(mm), int(dd)).date()
            except ValueError:
                continue
            if r.get("HomeTeam") and r.get("AwayTeam"):
                out.append((dt, r["HomeTeam"], r["AwayTeam"], (r.get("Referee") or "").strip()))
    return out


def build_referees(code):
    lid = LEAGUES[code][0]
    fx = []
    for f in SEASON_DIR.glob(f"{lid}_*.json"):
        fx += read_json(f, {}).get("fixtures", [])
    if not fx and not code.startswith("E"):
        return None
    by_day = {}
    for x in fx:
        d = parse_utc(x.get("date"))
        if d:
            by_day.setdefault(d.astimezone(timezone(timedelta(hours=3))).date(), []).append(x)
    rows, hit, n = [], 0, 0
    for dt, h, a, ref in fd_rows(code):
        n += 1
        best, sc = None, 0.0
        for dd in (dt, dt - timedelta(days=1), dt + timedelta(days=1)):
            for x in by_day.get(dd, []):
                sh, sa = name_sim(h, x["h"] or ""), name_sim(a, x["a"] or "")
                if max(sh, sa) < 0.6 or min(sh, sa) < 0.3:
                    continue
                if sh + sa > sc:
                    best, sc = x, sh + sa
        if best:
            hit += 1
            rows.append([dt.strftime("%d/%m/%Y"), h, a, ref or best.get("ref") or "", best["id"], best["hid"], best["aid"]])
        elif ref:                                   # Ingiltere: hakem zaten CSV'de
            rows.append([dt.strftime("%d/%m/%Y"), h, a, ref, "", "", ""])
    out = LOCAL / f"referees_{code}.csv"
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date", "HomeTeam", "AwayTeam", "Referee", "af_fixture", "af_home", "af_away"])
    w.writerows(rows)
    tmp = out.with_suffix(".tmp")
    tmp.write_text(buf.getvalue(), encoding="utf-8")
    os.replace(tmp, out)
    with_ref = sum(1 for r in rows if r[3])
    return n, hit, with_ref


# ------------------------------------------------------------------ 3) oyuncu verisi
def backfill_players(af, now, budget, reserve):
    db = fl.db_load()
    done = set(db.get("fixtures_done", []))
    y = season_start_year(now)
    upcoming = set()
    mt = read_json(BASE_DIR / "matches_today.json", {}).get("matches", [])
    fm = read_json(BASE_DIR / "fixtures_master.json", {}).get("matches", [])
    for m in mt + fm:
        k = parse_utc(m.get("kickoff_utc"))
        if m.get("af") and k and now <= k <= now + timedelta(days=4):
            upcoming.update({m["af"]["home_id"], m["af"]["away_id"]})
    cand = []
    for code in PLAYER_BACKFILL:
        for x in read_json(SEASON_DIR / f"{LEAGUES[code][0]}_{y}.json", {}).get("fixtures", []):
            if x.get("st") not in ("FT", "AET", "PEN") or str(x["id"]) in done:
                continue
            cand.append((x, code))
    team_last = {}
    for x, code in sorted(cand, key=lambda c: c[0]["date"], reverse=True):
        for t in (x["hid"], x["aid"]):
            team_last.setdefault(t, []).append(x["id"])
    first = []
    for t in upcoming:
        first += team_last.get(t, [])[:TEAM_LAST_N]
    # P1 ligler once, her ligde yeniden eskiye
    pr_sorted = sorted(cand, key=lambda c: (LEAGUES[c[1]][2], -parse_utc(c[0]["date"]).timestamp()))
    order = list(dict.fromkeys(first + [x["id"] for x, _ in pr_sorted]))
    date_of = {x["id"]: x["date"] for x, _ in cand}
    got = 0
    for fid in order:
        if got >= budget or af.left() <= reserve:
            break
        body = af.get("fixtures/players", fixture=fid)
        got += 1
        if body is None:
            continue
        fl.ingest_fixture_players(db, fid, (parse_utc(date_of.get(fid)) or now).date().isoformat(), body.get("response"))
    if got:
        write_json_atomic(fl.PLAYER_DB, db)
    left = len([1 for x, _ in cand if str(x["id"]) not in set(db.get("fixtures_done", []))])
    return got, left


def main():
    ap = argparse.ArgumentParser(description="Gecmis hakem/kadro verisi (artan API-Football kotasiyla).")
    ap.add_argument("--max", type=int, default=MAX_PER_RUN)
    ap.add_argument("--status", action="store_true", help="Yalniz durum ozeti, istek yok.")
    ap.add_argument("--rebuild", action="store_true", help="Hakem eslestirmesini istek atmadan yeniden kur.")
    args = ap.parse_args()
    load_dotenv(BASE_DIR / ".env")
    now = datetime.now(timezone.utc)
    st = read_json(STATE, {})
    st["changed"] = []
    print(f"=== GECMIS HAKEM / KADRO ({now.astimezone(timezone(timedelta(hours=3))).strftime('%d.%m.%Y %H:%M')} TRT) ===")
    key = (os.getenv("APIFOOTBALL_KEY") or os.getenv("API_FOOTBALL_KEY") or "").strip()
    if key and not args.status and not args.rebuild:
        afst = read_json(fl.STATE_FILE, {})
        af = fl.AF(key, afst)
        res = reserve_today(now)
        spare = max(0, af.left() - res)
        if spare <= 0:
            print(f"  artan kota yok (kalan {af.left()}, bugune ayrilan {res})")
        else:
            n1 = fetch_seasons(af, st, now, min(args.max, spare))
            n2, left = backfill_players(af, now, min(args.max, spare) - n1, res)
            print(f"  istek: sezon {n1}, oyuncu {n2} | kalan doldurulacak mac {left} | bugune ayrilan {res}")
            st["players_left"] = left
        for e in af.errors[-5:]:
            print("  HATA:", e)
        write_json_atomic(fl.STATE_FILE, afst)
    elif not key:
        print("  APIFOOTBALL_KEY yok, istek atilmadi.")
    codes = set(st.get("changed", [])) if not args.rebuild else set(LEAGUES)
    for code in LEAGUES:
        if code in codes or not (LOCAL / f"referees_{code}.csv").exists():
            r = build_referees(code)
            if r:
                n, hit, wr = r
                st.setdefault("ref", {})[code] = {"fd_rows": n, "matched": hit, "with_ref": wr}
    cov = st.get("ref", {})
    if cov:
        print("  hakem kapsami (mac / hakemli): " + ", ".join(f"{c} {v['with_ref']}/{v['fd_rows']}" for c, v in sorted(cov.items())))
    st.pop("changed", None)
    st["last_run_utc"] = now.isoformat()
    write_json_atomic(STATE, st)


if __name__ == "__main__":
    main()
