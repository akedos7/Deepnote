"""
fetch_odds.py  -  Butceli oran cekimi + kalici oran deposu

Her run_cycle dongusunde (15 dk) calisir. Ne zaman hangi ligin cekilecegine
odds_budget.py karar verir:
  - Cuma/Pazartesi/Sali/Persembe sabahi TOPLU cekim (onumuzdeki gunlerin maclari)
  - Maca 5-55 dk kala (ilk 11 aciklandiktan sonra) MAC ONCESI yenileme
Cekilen her MAC ONCESI oran odds_store.json'a yazilir; matches_today.json her gun
yeniden olusturulsa bile oranlar buradan geri yuklenir.
Mac basladiktan sonra gelen (canli) oranlar hicbir yere yazilmaz.

Kullanim:
  python fetch_odds.py              (run_cycle cagirir)
  python fetch_odds.py --dry-run    (istek atmadan plani ve butceyi goster)
  python fetch_odds.py --force      (butceyi yoksay, tum aktif ligleri cek)
"""
import argparse
import hashlib
import json
import os
import statistics
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import odds_budget

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
TRT = timezone(timedelta(hours=3))
DEFAULT_REGIONS = "eu"
DEFAULT_MARKETS = "h2h"

STORE_PATH = BASE_DIR / "odds_store.json"     # gun degisince kaybolmayan oran deposu (event id -> oran)
STORE_KEEP_DAYS = 3


def load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and not os.getenv(key):
            os.environ[key] = val


def get_header(headers: dict, name: str):
    target = name.lower()
    for k, v in headers.items():
        if k.lower() == target:
            return v
    return None


def fetch_json(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=25) as resp:
            return resp.status, dict(resp.headers.items()), json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), None, e.read().decode("utf-8", "ignore")[:300]
    except Exception as e:
        return None, {}, None, str(e)


def write_json_atomic(path: Path, payload: dict) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def parse_utc(iso_str: str) -> datetime:
    return datetime.fromisoformat(iso_str.replace("Z", "+00:00"))


def normalize_probs(odds_dict: dict) -> tuple[dict | None, float | None]:
    vals = {k: v for k, v in odds_dict.items() if isinstance(v, (int, float)) and v > 1.0}
    if "home" not in vals or "away" not in vals:
        return None, None
    inv = {k: 1.0 / v for k, v in vals.items()}
    total = sum(inv.values())
    if total <= 0:
        return None, None
    probs = {k: round(v / total, 4) for k, v in inv.items()}
    overround = round(total - 1.0, 4)
    return probs, overround


def extract_h2h_and_totals(event: dict) -> dict:
    home_name = event.get("home_team", "")
    away_name = event.get("away_team", "")
    bookmakers = event.get("bookmakers", []) or []

    h_list, d_list, a_list = [], [], []
    pinnacle_h2h = None
    totals_25_over, totals_25_under = [], []
    pinnacle_totals = None
    totals_alt = {}

    for bm in bookmakers:
        bm_key = (bm.get("key") or "").lower()
        for mkt in bm.get("markets", []) or []:
            mkey = mkt.get("key")
            outcomes = mkt.get("outcomes", []) or []

            if mkey == "h2h":
                parsed = {}
                for o in outcomes:
                    nm = o.get("name")
                    pr = o.get("price")
                    if not isinstance(pr, (int, float)) or pr <= 1.0:
                        continue
                    if nm == home_name:
                        parsed["home"] = float(pr)
                    elif nm == away_name:
                        parsed["away"] = float(pr)
                    elif nm and nm.lower() == "draw":
                        parsed["draw"] = float(pr)
                if "home" in parsed and "away" in parsed:
                    h_list.append(parsed["home"])
                    a_list.append(parsed["away"])
                    if "draw" in parsed:
                        d_list.append(parsed["draw"])
                    if bm_key == "pinnacle":
                        pinnacle_h2h = parsed

            elif mkey == "totals":
                by_point = {}
                for o in outcomes:
                    pt = o.get("point")
                    nm = (o.get("name") or "").lower()
                    pr = o.get("price")
                    if pt is None or not isinstance(pr, (int, float)) or pr <= 1.0:
                        continue
                    by_point.setdefault(float(pt), {})[nm] = float(pr)
                for pt, sides in by_point.items():
                    if "over" in sides and "under" in sides:
                        if abs(pt - 2.5) < 1e-6:
                            totals_25_over.append(sides["over"])
                            totals_25_under.append(sides["under"])
                            if bm_key == "pinnacle":
                                pinnacle_totals = {"line": 2.5, "over": sides["over"], "under": sides["under"]}
                        else:
                            totals_alt.setdefault(pt, {"over": [], "under": []})
                            totals_alt[pt]["over"].append(sides["over"])
                            totals_alt[pt]["under"].append(sides["under"])

    if not h_list or not a_list:
        return {"available": False, "bookmaker_count": len(bookmakers)}

    median_h2h = {
        "home": round(statistics.median(h_list), 3),
        "draw": round(statistics.median(d_list), 3) if d_list else None,
        "away": round(statistics.median(a_list), 3),
    }

    if pinnacle_h2h and ("draw" in pinnacle_h2h or not d_list):
        source = "pinnacle"
        primary_odds = {
            "home": round(pinnacle_h2h["home"], 3),
            "draw": round(pinnacle_h2h["draw"], 3) if "draw" in pinnacle_h2h else None,
            "away": round(pinnacle_h2h["away"], 3),
        }
    else:
        source = "eu_median"
        primary_odds = median_h2h

    fair_probs, overround = normalize_probs(primary_odds)

    totals_out = None
    if totals_25_over and totals_25_under:
        t_primary = pinnacle_totals or {
            "line": 2.5,
            "over": round(statistics.median(totals_25_over), 3),
            "under": round(statistics.median(totals_25_under), 3),
        }
        t_inv = (1.0 / t_primary["over"]) + (1.0 / t_primary["under"])
        totals_out = {
            "line": 2.5,
            "over": t_primary["over"],
            "under": t_primary["under"],
            "fair_over": round((1.0 / t_primary["over"]) / t_inv, 4),
            "fair_under": round((1.0 / t_primary["under"]) / t_inv, 4),
            "source": "pinnacle" if pinnacle_totals else "eu_median",
        }
    elif totals_alt:
        closest_pt = min(totals_alt.keys(), key=lambda x: abs(x - 2.5))
        ov = round(statistics.median(totals_alt[closest_pt]["over"]), 3)
        un = round(statistics.median(totals_alt[closest_pt]["under"]), 3)
        t_inv = (1.0 / ov) + (1.0 / un)
        totals_out = {
            "line": closest_pt,
            "over": ov,
            "under": un,
            "fair_over": round((1.0 / ov) / t_inv, 4),
            "fair_under": round((1.0 / un) / t_inv, 4),
            "source": "eu_median",
        }

    return {
        "available": True,
        "home": primary_odds["home"],
        "draw": primary_odds["draw"],
        "away": primary_odds["away"],
        "median_h2h": median_h2h,
        "pinnacle_h2h": pinnacle_h2h,
        "fair_probs": fair_probs,
        "overround": overround,
        "bookmaker_count": len(h_list),
        "totals": totals_out,
        "source": source,
    }


def compute_data_hash(match: dict) -> str:
    odds = match.get("odds") or {}
    payload = {
        "status": match.get("status"),
        "odds": {
            "home": odds.get("home"),
            "draw": odds.get("draw"),
            "away": odds.get("away"),
            "totals": odds.get("totals"),
        },
        "clubelo": match.get("clubelo"),
        "context": match.get("context"),
    }
    raw = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[:16]


def odds_payload(parsed: dict, now_iso: str) -> dict:
    return {
        "home": parsed["home"], "draw": parsed["draw"], "away": parsed["away"],
        "median_h2h": parsed["median_h2h"], "pinnacle_h2h": parsed["pinnacle_h2h"],
        "fair_probs": parsed["fair_probs"], "overround": parsed["overround"],
        "bookmaker_count": parsed["bookmaker_count"], "totals": parsed["totals"],
        "source": parsed["source"], "updated_at": now_iso,
    }


def apply_store(matches: list, store: dict) -> int:
    """Depodaki oran, mactakinden yeniyse maca yazar. Degisen mac sayisini doner."""
    changed = 0
    for m in matches:
        ent = store.get(m.get("odds_event_id") or "")
        if not ent:
            continue
        cur = (m.get("odds") or {}).get("updated_at")
        if not cur or parse_utc(ent["odds"]["updated_at"]) > parse_utc(cur):
            old_hash = m.get("data_hash") or compute_data_hash(m)
            m["odds"] = dict(ent["odds"])
            new_hash = compute_data_hash(m)
            m["data_hash"] = new_hash
            if new_hash != old_hash:
                m["needs_resim"] = True
                changed += 1
    return changed


def prune_store(store: dict, now_utc: datetime) -> None:
    for eid in [k for k, v in store.items()
                if parse_utc(v["commence_time"]) < now_utc - timedelta(days=STORE_KEEP_DAYS)]:
        store.pop(eid, None)


def main() -> None:
    parser = argparse.ArgumentParser(description="Butceli oran cekimi (toplu + mac oncesi) ve oran deposu.")
    parser.add_argument("--force", action="store_true", help="Butceyi yoksay, tum aktif ligleri cek.")
    parser.add_argument("--dry-run", action="store_true", help="Istek atmadan plani ve butceyi goster.")
    parser.add_argument("--markets", default=DEFAULT_MARKETS, help="Virgulle marketler (ornek: h2h veya h2h,totals).")
    parser.add_argument("--regions", default=DEFAULT_REGIONS, help="Bolge (kredi tasarrufu icin tek: eu).")
    parser.add_argument("--now", default="", help="Test icin UTC zaman (ISO).")
    args = parser.parse_args()

    load_dotenv(BASE_DIR / ".env")
    odds_key = os.getenv("ODDS_API_KEY", "").strip()
    if not odds_key and not args.dry_run:
        print("HATA: ODDS_API_KEY bulunamadi (.env kontrol et).")
        sys.exit(1)

    matches_path = BASE_DIR / "matches_today.json"
    if not matches_path.exists():
        print("HATA: matches_today.json yok. Once fetch_fixtures.py calistir.")
        sys.exit(1)

    today_data = read_json(matches_path, {})
    master = read_json(BASE_DIR / "fixtures_master.json", {}).get("matches", [])
    state_path = BASE_DIR / "odds_state.json"
    state = read_json(state_path, {"last_fetched": {}, "last_remaining": None})
    store = read_json(STORE_PATH, {})

    now_utc = parse_utc(args.now) if args.now else datetime.now(timezone.utc)
    now_iso = now_utc.isoformat().replace("+00:00", "Z")
    matches = today_data.get("matches", [])

    for m in matches:
        m["status"] = "SCHEDULED" if parse_utc(m["kickoff_utc"]) > now_utc else "STARTED_OR_LIVE"

    restored = apply_store(matches, store)

    market_list = [x.strip() for x in args.markets.split(",") if x.strip()]
    region_list = [x.strip() for x in args.regions.split(",") if x.strip()]
    cost = len(market_list) * len(region_list)

    due, skipped, binfo = odds_budget.plan(matches, master, state, now_utc, cost, force=args.force)

    print(f"=== ORAN GUNCELLEME ({now_utc.astimezone(TRT).strftime('%d.%m.%Y %H:%M')} TRT) ===")
    print(f"Market: {','.join(market_list)} | Bolge: {','.join(region_list)} | Lig basi: {cost} kredi")
    print(f"BUTCE: kalan {binfo['remaining'] if binfo['remaining'] is not None else '?'}"
          f" | sifirlamaya {binfo['days_to_reset']} gun | gunluk pay {binfo['daily_allowance']}"
          f" | bugun harcanan {binfo['spent_today']}{' | TASARRUF MODU' if binfo['lean_mode'] else ''}")
    if restored:
        print(f"Depodan geri yuklenen oran: {restored} mac")
    print(f"Cekilecek lig: {len(due)} | Atlanan: {len(skipped)} | Tahmini maliyet: {len(due) * cost} kredi")
    for sk, why in due:
        print(f"  [CEK]  {sk:<38} | {why}")
    for sk, why in skipped:
        print(f"  [ATLA] {sk:<38} | {why}")

    if args.dry_run:
        print("\n(--dry-run) Istek atilmadi, 0 kredi harcandi.")
        return

    total_cost = 0
    last_remaining = state.get("last_remaining")
    stored_events = 0
    day_key = now_utc.astimezone(TRT).date().isoformat()
    for sk, why in due:
        url = (f"https://api.the-odds-api.com/v4/sports/{sk}/odds/"
               f"?apiKey={odds_key}&regions={','.join(region_list)}"
               f"&markets={','.join(market_list)}&oddsFormat=decimal")
        st, hd, data, err = fetch_json(url)
        cost_hdr = get_header(hd, "x-requests-last")
        rem_hdr = get_header(hd, "x-requests-remaining")
        if cost_hdr is not None and str(cost_hdr).isdigit():
            total_cost += int(cost_hdr)
            sbd = state.setdefault("spent_by_day", {})
            sbd[day_key] = int(sbd.get(day_key, 0)) + int(cost_hdr)
            for old_day in sorted(sbd)[:-40]:
                sbd.pop(old_day, None)
        if rem_hdr is not None:
            last_remaining = rem_hdr
            state["last_remaining"] = rem_hdr
        if not isinstance(data, list):
            print(f"  [HATA] {sk}: status={st} | {err}")
            time.sleep(0.2)
            continue

        state.setdefault("last_fetched", {})[sk] = now_iso
        n_ev = 0
        for ev in data:
            ct = parse_utc(ev.get("commence_time") or "")
            if ct is None or ct <= now_utc:
                continue                       # baslamis mac: canli oran, saklama
            parsed = extract_h2h_and_totals(ev)
            if not parsed.get("available"):
                continue
            store[ev["id"]] = {"sport_key": sk, "home": ev.get("home_team"), "away": ev.get("away_team"),
                               "commence_time": ev.get("commence_time"), "odds": odds_payload(parsed, now_iso)}
            n_ev += 1
        stored_events += n_ev
        print(f"  [OK]   {sk:<38} | depolanan mac: {n_ev:>3} | maliyet: {cost_hdr} | kalan: {rem_hdr}")
        time.sleep(0.2)

    if binfo.get("batch_now") and due:
        state["batch_done"] = binfo["today"]

    updated = apply_store(matches, store)
    for m in matches:
        if not m.get("data_hash"):
            m["data_hash"] = compute_data_hash(m)
            m["needs_resim"] = True

    prune_store(store, now_utc)
    today_data["odds_updated_at_utc"] = now_iso
    today_data["matches"] = matches
    state["last_remaining"] = last_remaining
    state["last_run_utc"] = now_iso
    write_json_atomic(STORE_PATH, store)
    write_json_atomic(matches_path, today_data)
    write_json_atomic(state_path, state)

    print(f"\nDepoya yazilan mac: {stored_events} | Bugunun maclarinda guncellenen: {updated}")
    print(f"HARCANAN KREDI : {total_cost} | KALAN KREDI: {last_remaining}")
    print("\n--- ORAN OZETI (bugun) ---")
    for m in matches:
        o = m.get("odds") or {}
        if o.get("home") and o.get("away"):
            fp = o.get("fair_probs") or {}
            age = (parse_utc(m["kickoff_utc"]) - parse_utc(o["updated_at"])).total_seconds() / 3600 if o.get("updated_at") else 0
            print(f"  {m['kickoff_time_trt']} | {m['competition']:<4} | {m['home_team']} - {m['away_team']} | "
                  f"Adil:{fp.get('home', 0)*100:.1f}/{fp.get('draw', 0)*100:.1f}/{fp.get('away', 0)*100:.1f}% "
                  f"({o.get('source', '')}, mactan {age:.1f} sa once)")
        else:
            print(f"  {m['kickoff_time_trt']} | {m['competition']:<4} | {m['home_team']} - {m['away_team']} | (oran yok)")


if __name__ == "__main__":
    main()
