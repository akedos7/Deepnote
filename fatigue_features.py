"""
fatigue_features.py  -  Yorgunluk / rotasyon ozellikleri

Takimin TUM maclari (lig: football-data; Avrupa kupalari ve ulusal kupa: API-Football mac listeleri,
fetch_history.py indirir) tarih sirasina konur. Her mac icin, yalniz takvimden (sonuca bakmadan):
  dinlenme gunu      : bir onceki mactan bu yana gecen gun (1-10)
  kisa dinlenme      : <= 3 gun
  Avrupa'dan donus   : son 4 gun icinde Avrupa maci oynadi
  Avrupa oncesi      : onumuzdeki 4 gun icinde Avrupa maci var (rotasyon riski)
  dinlenme ustunlugu : rakibe gore kac gun fazla dinlendi (-4..+4, olcekli)
Takim eslesmesi API-Football takim numarasiyla yapilir (fetch_history'nin hakem eslestirmesinden: numara -> football-data adi).
Kupa listesi henuz yoksa yalniz lig takvimi kullanilir (Avrupa ozellikleri 0 kalir) ve rapor bunu yazar.
"""
import csv
import io
import json
from bisect import bisect_left
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd

BASE_DIR = Path(__file__).resolve().parent
SEASON_DIR = BASE_DIR / "history" / "af_season"
LOCAL = BASE_DIR / "local_data"
TRT = timezone(timedelta(hours=3))
# API-Football lig numarasi -> tur (E: Avrupa, C: ulusal kupa)
CUP_LEAGUES = {2: "E", 3: "E", 848: "E", 45: "C", 48: "C", 143: "C", 137: "C", 81: "C", 66: "C", 206: "C", 90: "C", 96: "C"}
NAMES = ["kısa dinlenme (≤3 gün)", "Avrupa maçından dönüş", "önünde Avrupa maçı (rotasyon)", "dinlenme üstünlüğü"]


def team_id_map(code):
    f = LOCAL / f"referees_{code}.csv"
    votes = defaultdict(Counter)
    if f.exists():
        for r in csv.DictReader(io.StringIO(f.read_text(encoding="utf-8"))):
            for idk, nk in (("af_home", "HomeTeam"), ("af_away", "AwayTeam")):
                if r.get(idk):
                    votes[r[idk]][r[nk]] += 1
    return {int(k): c.most_common(1)[0][0] for k, c in votes.items() if k.isdigit()}


def cup_dates():
    """{af_takim_no: [(tarih, tur)]} - tum Avrupa/kupa maclari (oynanmis ve planlanmis)."""
    out = defaultdict(list)
    n_files = 0
    for f in SEASON_DIR.glob("*.json") if SEASON_DIR.exists() else []:
        try:
            lid = int(f.stem.split("_")[0])
        except ValueError:
            continue
        kind = CUP_LEAGUES.get(lid)
        if not kind:
            continue
        n_files += 1
        for x in json.loads(f.read_text(encoding="utf-8")).get("fixtures", []):
            try:
                d = datetime.fromisoformat(str(x["date"]).replace("Z", "+00:00")).astimezone(TRT).date()
            except (KeyError, ValueError):
                continue
            if x.get("st") in ("PST", "CANC", "ABD"):
                continue
            for t in (x.get("hid"), x.get("aid")):
                if t:
                    out[int(t)].append((d, kind))
    return out, n_files


class Schedule:
    def __init__(self, df, code, cups=None):
        if cups is None:
            cups, _ = cup_dates()
        idmap = team_id_map(code)
        ev = defaultdict(list)
        for r in df.itertuples():
            d = r.Date.date()
            ev[r.HomeTeam].append((d, "L"))
            ev[r.AwayTeam].append((d, "L"))
        self.cup_matched = 0
        for tid, name in idmap.items():
            for d, k in cups.get(tid, []):
                ev[name].append((d, k))
                self.cup_matched += 1
        self.ev = {t: sorted(set(v)) for t, v in ev.items()}
        self.dates = {t: [d for d, _ in v] for t, v in self.ev.items()}

    def info(self, team, day):
        """day: datetime.date. Onceki/sonraki maclar."""
        ds = self.dates.get(team)
        if not ds:
            return None
        i = bisect_left(ds, day)
        prev = self.ev[team][i - 1] if i > 0 else None
        j = i + 1 if i < len(ds) and ds[i] == day else i
        nxt = self.ev[team][j:j + 3]
        rest = min(10, (day - prev[0]).days) if prev else 10
        return {"rest": rest, "prev_kind": prev[1] if prev else None,
                "euro_next": any(k == "E" and 0 < (d - day).days <= 4 for d, k in nxt)}


def side_x(own, opp):
    if not own or not opp:
        return [0, 0, 0, 0.0]
    return [int(own["rest"] <= 3), int(own["prev_kind"] == "E" and own["rest"] <= 4), int(own["euro_next"]),
            max(-4, min(4, own["rest"] - opp["rest"])) / 4.0]


def describe(i):
    if not i:
        return None
    s = f"{i['rest']} gün dinlendi"
    if i["prev_kind"] == "E" and i["rest"] <= 4:
        s += ", Avrupa maçından geliyor"
    elif i["prev_kind"] == "C" and i["rest"] <= 4:
        s += ", kupa maçından geliyor"
    if i["euro_next"]:
        s += ", 4 gün içinde Avrupa maçı var"
    return s
