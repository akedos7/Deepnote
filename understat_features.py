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


def _fold(s):
    import unicodedata
    s = unicodedata.normalize("NFKD", str(s or "")).encode("ascii", "ignore").decode().lower()
    return " ".join("".join(c if c.isalnum() else " " for c in s).split())


class UnderstatPlayers:
    """Oyuncu basina npxG+xA / 90 (bu sezon + gecen sezon yarim agirlikla). Ilk 11 hucum katkisi icin."""
    def __init__(self, code):
        import glob
        files = sorted(LOCAL.glob(f"understat_players_{code}_*.json"))[-2:]
        acc = defaultdict(lambda: [0.0, 0.0])
        self.n = 0
        for i, f in enumerate(files):
            w = 1.0 if i == len(files) - 1 else 0.5
            try:
                d = json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                continue
            for p in d.get("players", []):
                k = (p["team"], _fold(p["name"]))
                acc[k][0] += w * (p["npxg"] + p["xa"])
                acc[k][1] += w * p["min"]
                self.n += 1
        self.rate = {k: v[0] * 90.0 / max(v[1], 450.0) for k, v in acc.items() if v[1] > 0}
        self.by_team = defaultdict(dict)
        for (team, nm), r in self.rate.items():
            self.by_team[team][nm] = r
        self.teams = list(self.by_team)

    def getter(self, team_name):
        import sys
        sys.path.insert(0, str(BASE_DIR))
        import match_simulator_pro as msp
        t = msp.Resolver(self.teams).find(team_name) if self.teams else None
        if not t:
            return None
        pool = self.by_team[t]

        def rate(player_name):
            q = _fold(player_name)
            if not q:
                return None
            if q in pool:
                return pool[q]
            last = q.split()[-1]
            c = [k for k in pool if k.split()[-1] == last]
            if len(c) > 1:
                c = [k for k in c if k[0] == q[0]] or c
            return pool[c[0]] if len(c) == 1 else None
        return rate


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
