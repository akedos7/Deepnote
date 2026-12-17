import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone

sys.stdout.reconfigure(encoding="utf-8", errors="replace")

FD_KEY = os.getenv("FOOTBALL_DATA_API_KEY", "").strip()
ODDS_KEY = os.getenv("ODDS_API_KEY", "").strip()

TRT = timezone(timedelta(hours=3))
today_trt = datetime.now(TRT).date()
date_from = today_trt.isoformat()
date_to = (today_trt + timedelta(days=1)).isoformat()

def fetch_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            return resp.status, dict(resp.headers.items()), json.loads(resp.read().decode("utf-8")), None
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers.items()), None, e.read().decode("utf-8", "ignore")[:300]
    except Exception as e:
        return None, {}, None, str(e)

print(f"=== BUGUN ({today_trt.strftime('%d.%m.%Y')} TRT) ===")

print("\n[1] FOOTBALL-DATA.ORG (Tek istekte 7 lig)")
fd_codes = "PL,ELC,CL,FL1,BL1,SA,PD"
url_fd = f"https://api.football-data.org/v4/matches?competitions={fd_codes}&dateFrom={date_from}&dateTo={date_to}"
st, hd, data, err = fetch_json(url_fd, {"X-Auth-Token": FD_KEY, "User-Agent": "Mozilla/5.0"})
print("Status:", st, "| Kalan dk hakki:", hd.get("x-requests-available-minute"))
if isinstance(data, dict):
    matches = data.get("matches", [])
    today_matches = []
    for m in matches:
        dt_trt = datetime.fromisoformat(m["utcDate"].replace("Z", "+00:00")).astimezone(TRT)
        if dt_trt.date() == today_trt:
            today_matches.append((dt_trt, m))
    print(f"Bugun TRT mac sayisi: {len(today_matches)}")
    for dt_trt, m in sorted(today_matches, key=lambda x: x[0]):
        comp = m.get("competition", {}).get("code", "")
        home = m.get("homeTeam", {}).get("name", "")
        away = m.get("awayTeam", {}).get("name", "")
        print(f"  {dt_trt.strftime('%H:%M')} | {comp:<4} | {home} - {away} | {m.get('status')}")
else:
    print("Hata:", err)

print("\n[2] THE ODDS API - UECL /events maliyet testi (tek istek)")
url_ev = f"https://api.the-odds-api.com/v4/sports/soccer_uefa_europa_conference_league/events?apiKey={ODDS_KEY}"
st, hd, data, err = fetch_json(url_ev)
print("Status:", st, "| Last cost:", hd.get("x-requests-last"), "| Remaining:", hd.get("x-requests-remaining"))
if isinstance(data, list):
    today_uecl = []
    for e in data:
        dt_trt = datetime.fromisoformat(e["commence_time"].replace("Z", "+00:00")).astimezone(TRT)
        if dt_trt.date() == today_trt:
            today_uecl.append((dt_trt, e))
    print(f"Toplam yaklasan UECL: {len(data)} | Bugun TRT: {len(today_uecl)}")
    for dt_trt, e in sorted(today_uecl, key=lambda x: x[0])[:25]:
        print(f"  {dt_trt.strftime('%H:%M')} | UECL | {e.get('home_team')} - {e.get('away_team')}")
else:
    print("Hata:", err)

