import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
TRT = timezone(timedelta(hours=3))

# Ana 16 lig (Top 5 + Super Lig + 3 UEFA + alt ligler)
CORE_LEAGUES = {
    "soccer_turkey_super_league": ("TSL", "Turkey Super League"),
    "soccer_epl": ("EPL", "Premier League"),
    "soccer_efl_champ": ("ELC", "Championship"),
    "soccer_england_league1": ("ENG1", "League 1"),
    "soccer_england_league2": ("ENG2", "League 2"),
    "soccer_spain_la_liga": ("LL", "La Liga"),
    "soccer_spain_segunda_division": ("LL2", "La Liga 2"),
    "soccer_germany_bundesliga": ("BL1", "Bundesliga"),
    "soccer_germany_bundesliga2": ("BL2", "Bundesliga 2"),
    "soccer_germany_liga3": ("BL3", "3. Liga"),
    "soccer_italy_serie_a": ("SA", "Serie A"),
    "soccer_italy_serie_b": ("SB", "Serie B"),
    "soccer_france_ligue_one": ("FL1", "Ligue 1"),
    "soccer_uefa_champs_league": ("UCL", "UEFA Champions League"),
    "soccer_uefa_europa_league": ("UEL", "UEFA Europa League"),
    "soccer_uefa_europa_conference_league": ("UECL", "UEFA Europa Conference League"),
}

# Istege bagli ulusal kupalar (/events 0 kredi oldugu icin fiksturde acik tutmak ucretsiz)
CUP_LEAGUES = {
    "soccer_england_efl_cup": ("EFLC", "EFL Cup"),
    "soccer_spain_copa_del_rey": ("CDR", "Copa del Rey"),
    "soccer_germany_dfb_pokal": ("DFBP", "DFB-Pokal"),
    "soccer_france_coupe_de_france": ("CDF", "Coupe de France"),
}

INCLUDE_CUPS = True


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


def slugify(text: str) -> str:
    norm = unicodedata.normalize("NFKD", str(text))
    ascii_str = norm.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", "_", ascii_str).strip("_")


def fetch_json(url: str, headers: dict | None = None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, dict(resp.headers.items()), json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), None, e.read().decode("utf-8", "ignore")[:300]
    except Exception as e:
        return None, {}, None, str(e)


def write_json_atomic(path: Path, payload: dict) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def main() -> None:
    load_dotenv(BASE_DIR / ".env")
    odds_key = os.getenv("ODDS_API_KEY", "").strip()
    if not odds_key:
        print("HATA: ODDS_API_KEY bulunamadi (.env veya ortam degiskeni tanimli degil).")
        sys.exit(1)

    leagues = dict(CORE_LEAGUES)
    if INCLUDE_CUPS:
        leagues.update(CUP_LEAGUES)

    now_utc = datetime.now(timezone.utc)
    today_trt = now_utc.astimezone(TRT).date()
    fetched_at = now_utc.isoformat().replace("+00:00", "Z")

    fixtures = []
    league_counts = {}
    errors = []
    last_remaining = None
    total_cost = 0

    print(f"=== FIKSTUR CEKIMI BASLADI ({today_trt.strftime('%d.%m.%Y')} TRT | {len(leagues)} lig) ===")

    for sport_key, (code, title) in leagues.items():
        url = f"https://api.the-odds-api.com/v4/sports/{sport_key}/events?apiKey={odds_key}"
        st, hd, data, err = fetch_json(url)
        cost_hdr = get_header(hd, "x-requests-last")
        rem_hdr = get_header(hd, "x-requests-remaining")
        if cost_hdr is not None and str(cost_hdr).isdigit():
            total_cost += int(cost_hdr)
        if rem_hdr is not None:
            last_remaining = rem_hdr

        if not isinstance(data, list):
            errors.append((code, st, err))
            print(f"  [HATA] {code:<4} ({sport_key}): status={st} | {err}")
            time.sleep(0.15)
            continue

        league_counts[code] = len(data)
        for ev in data:
            commence = ev.get("commence_time")
            home = (ev.get("home_team") or "").strip()
            away = (ev.get("away_team") or "").strip()
            if not commence or not home or not away:
                continue

            dt_utc = datetime.fromisoformat(commence.replace("Z", "+00:00"))
            dt_trt = dt_utc.astimezone(TRT)
            match_id = f"{dt_utc.date().isoformat()}_{code}_{slugify(home)}_{slugify(away)}"

            fixtures.append({
                "match_id": match_id,
                "odds_event_id": ev.get("id"),
                "sport_key": sport_key,
                "competition": code,
                "competition_name": title,
                "kickoff_utc": dt_utc.isoformat().replace("+00:00", "Z"),
                "kickoff_trt": dt_trt.strftime("%Y-%m-%d %H:%M"),
                "kickoff_time_trt": dt_trt.strftime("%H:%M"),
                "date_trt": dt_trt.date().isoformat(),
                "home_team": home,
                "away_team": away,
                "status": "SCHEDULED" if dt_utc > now_utc else "STARTED_OR_LIVE",
                "odds": {
                    "home": None,
                    "draw": None,
                    "away": None,
                    "source": None,
                    "updated_at": None,
                },
                "clubelo": {"home": None, "away": None},
                "context": {
                    "home_motivation": "NEUTRAL",
                    "away_motivation": "NEUTRAL",
                    "source": "default",
                },
            })

        time.sleep(0.15)

    fixtures.sort(key=lambda m: (m["kickoff_utc"], m["competition"], m["home_team"]))
    today_matches = [m for m in fixtures if m["date_trt"] == today_trt.isoformat()]

    master_payload = {
        "generated_at_utc": fetched_at,
        "today_trt": today_trt.isoformat(),
        "total_fixtures": len(fixtures),
        "leagues_checked": len(leagues),
        "errors": errors,
        "matches": fixtures,
    }
    today_payload = {
        "generated_at_utc": fetched_at,
        "date_trt": today_trt.isoformat(),
        "match_count": len(today_matches),
        "active_leagues": sorted({m["sport_key"] for m in today_matches}),
        "matches": today_matches,
    }

    write_json_atomic(BASE_DIR / "fixtures_master.json", master_payload)
    write_json_atomic(BASE_DIR / "matches_today.json", today_payload)

    print("\n--- LIG BAZLI YAKLASAN MAC SAYISI (fixtures_master.json) ---")
    for code, count in sorted(league_counts.items(), key=lambda x: (-x[1], x[0])):
        print(f"  {code:<4}: {count:>3} mac")

    print(f"\nTOPLAM YAKLASAN MAC : {len(fixtures)} -> fixtures_master.json")
    print(f"BUGUN TRT ({today_trt.strftime('%d.%m.%Y')}): {len(today_matches)} -> matches_today.json")
    print(f"HARCANAN KREDI      : {total_cost} | KALAN KREDI: {last_remaining}")

    if today_matches:
        print("\n--- BUGUNUN MACLARI ---")
        for m in today_matches:
            print(f"  {m['kickoff_time_trt']} | {m['competition']:<4} | {m['home_team']} - {m['away_team']}")


if __name__ == "__main__":
    main()
