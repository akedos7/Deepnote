import os
import requests

FD_KEY = os.getenv("FOOTBALL_DATA_API_KEY")
ODDS_KEY = os.getenv("ODDS_API_KEY")

print("=== 1) FOOTBALL-DATA.ORG ===")
if not FD_KEY:
    print("FOOTBALL_DATA_API_KEY tanimli degil.")
else:
    r = requests.get(
        "https://api.football-data.org/v4/competitions",
        headers={"X-Auth-Token": FD_KEY},
        timeout=20,
    )
    print("Status:", r.status_code)
    for k, v in r.headers.items():
        if any(w in k.lower() for w in ["limit", "request", "remain", "reset"]):
            print(f"  Header {k}: {v}")
    if r.ok:
        comps = r.json().get("competitions", [])
        print(f"Toplam acik turnuva: {len(comps)}")
        for c in comps:
            code = str(c.get("code") or "-")
            area = str(c.get("area", {}).get("name") or "")
            name = str(c.get("name") or "")
            print(f"  {code:<6} | {area:<15} | {name}")
    else:
        print(r.text[:300])

print("\n=== 2) THE ODDS API ===")
if not ODDS_KEY:
    print("ODDS_API_KEY tanimli degil.")
else:
    r = requests.get(
        "https://api.the-odds-api.com/v4/sports/",
        params={"apiKey": ODDS_KEY},
        timeout=20,
    )
    print("Status:", r.status_code)
    for k, v in r.headers.items():
        if any(w in k.lower() for w in ["request", "remain", "used", "limit"]):
            print(f"  Header {k}: {v}")
    if r.ok:
        sports = [s for s in r.json() if s.get("key", "").startswith("soccer_")]
        keywords = [
            "turkey", "epl", "efl", "england", "spain", "germany",
            "italy", "france", "uefa", "champions", "europa", "conference"
        ]
        filtered = [
            s for s in sports
            if any(kw in s.get("key", "").lower() for kw in keywords)
        ]
        print(f"Toplam aktif futbol ligi: {len(sports)} | Eslesen: {len(filtered)}")
        for s in filtered:
            print(f"  {s.get('key'):<35} | {s.get('title')}")
    else:
        print(r.text[:300])