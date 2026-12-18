"""
understat_features.py  -  Understat verisinden takim profili (yalniz mac ONCESI, son 10 mac)

Ozellikler (bir takim icin, rakibiyle eslesme):
  kendi npxG          : penaltisiz beklenen gol uretimi (sans payi az, gercek hucum kalitesi)
  rakibin npxGA'si    : rakibin savunmada verdigi beklenen gol
  kendi deep          : rakip ceza sahasi onune ulasan pas sayisi (korner/baski gostergesi)
  rakibin deep izni   : rakibin buna ne kadar izin verdigi
  kendi PPDA          : rakibe birakilan pas / savunma aksiyonu (DUSUK = yogun pres)
  rakibin PPDA'si     : rakibin pres yogunlugu
PRO'nun gol modeli zaten sut-bazli bir xG vekili kullanir; olculen, gercek xG ve presin EK katkisidir.
"""
import json
from bisect import bisect_left
from collections import defaultdict
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
LOCAL = BASE_DIR / "local_data"
WINDOW = 10
MIN_GAMES = 4
NAMES = ["kendi npxG", "rakibin npxGA'sı", "kendi deep", "rakibin deep izni", "kendi PPDA (düşük=pres)", "rakibin PPDA'sı"]
KEYS = ("npxg", "npxga", "deep", "deep_allowed", "ppda")


class Understat:
    def __init__(self, code):
        self.rows = defaultdict(list)
        self.n = 0
        for f in sorted(LOCAL.glob(f"understat_{code}_*.json")):
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                continue
            for r in d.get("rows", []):
                if r.get("date"):
                    self.rows[r["team"]].append(r)
                    self.n += 1
        for t in self.rows:
            self.rows[t].sort(key=lambda r: r["date"])
        self.dates = {t: [r["date"] for r in v] for t, v in self.rows.items()}

    def profile(self, team, day):
        """day: 'YYYY-MM-DD'. O gunden ONCEKI son 10 mac."""
        ds = self.dates.get(team)
        if not ds:
            return None
        i = bisect_left(ds, day)
        q = self.rows[team][max(0, i - WINDOW):i]
        if len(q) < MIN_GAMES:
            return None
        out = {"n": len(q)}
        for k in KEYS:
            v = [r[k] for r in q if r.get(k) is not None]
            out[k] = sum(v) / len(v) if v else None
        return out


def side_vec(own, opp):
    if not own or not opp:
        return None
    return [own["npxg"], opp["npxga"], own["deep"], opp["deep_allowed"], own["ppda"], opp["ppda"]]


def describe(p):
    if not p:
        return None
    f = lambda v, n=2: "–" if v is None else f"{v:.{n}f}"
    return f"npxG {f(p['npxg'])} · npxGA {f(p['npxga'])} · deep {f(p['deep'], 1)} · PPDA {f(p['ppda'], 1)} (son {p['n']} maç)"
