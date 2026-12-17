import argparse
import csv
import hashlib
import io
import json
import math
import os
import random
import re
import sys
import unicodedata
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
LOCAL_DATA_DIR = BASE_DIR / "local_data"
BRIEFS_DIR = BASE_DIR / "briefs"
TRT = timezone(timedelta(hours=3))

# football-data.co.uk lig kodu eslesmeleri (ucretsiz gecmis mac + sut/korner/kart verisi)
FD_LEAGUE_CODES = {
    "TSL": "T1",
    "EPL": "E0",
    "ELC": "E1",
    "ENG1": "E2",
    "ENG2": "E3",
    "LL": "SP1",
    "LL2": "SP2",
    "BL1": "D1",
    "BL2": "D2",
    "SA": "I1",
    "SB": "I2",
    "FL1": "F1",
}

# Varsayilan lig ortalamalari (CSV yoksa kullanilir)
LEAGUE_DEFAULTS = {
    "TSL":  {"avg_goals": 2.75, "home_elo": 62, "rho": -0.08, "avg_corners": 9.8,  "avg_cards": 4.9, "ht_share": 0.43},
    "EPL":  {"avg_goals": 2.88, "home_elo": 58, "rho": -0.08, "avg_corners": 10.4, "avg_cards": 4.2, "ht_share": 0.44},
    "ELC":  {"avg_goals": 2.58, "home_elo": 60, "rho": -0.09, "avg_corners": 10.3, "avg_cards": 4.1, "ht_share": 0.43},
    "ENG1": {"avg_goals": 2.66, "home_elo": 58, "rho": -0.08, "avg_corners": 10.2, "avg_cards": 4.0, "ht_share": 0.43},
    "ENG2": {"avg_goals": 2.62, "home_elo": 58, "rho": -0.08, "avg_corners": 10.1, "avg_cards": 4.1, "ht_share": 0.43},
    "LL":   {"avg_goals": 2.56, "home_elo": 62, "rho": -0.09, "avg_corners": 9.5,  "avg_cards": 5.0, "ht_share": 0.43},
    "LL2":  {"avg_goals": 2.24, "home_elo": 64, "rho": -0.10, "avg_corners": 9.4,  "avg_cards": 5.2, "ht_share": 0.42},
    "BL1":  {"avg_goals": 3.12, "home_elo": 58, "rho": -0.07, "avg_corners": 9.8,  "avg_cards": 4.0, "ht_share": 0.44},
    "BL2":  {"avg_goals": 2.95, "home_elo": 58, "rho": -0.07, "avg_corners": 10.0, "avg_cards": 4.3, "ht_share": 0.44},
    "BL3":  {"avg_goals": 2.86, "home_elo": 56, "rho": -0.07, "avg_corners": 9.9,  "avg_cards": 4.5, "ht_share": 0.44},
    "SA":   {"avg_goals": 2.58, "home_elo": 58, "rho": -0.09, "avg_corners": 9.5,  "avg_cards": 4.5, "ht_share": 0.43},
    "SB":   {"avg_goals": 2.40, "home_elo": 60, "rho": -0.09, "avg_corners": 9.6,  "avg_cards": 4.9, "ht_share": 0.42},
    "FL1":  {"avg_goals": 2.72, "home_elo": 60, "rho": -0.08, "avg_corners": 9.7,  "avg_cards": 3.9, "ht_share": 0.43},
    "UCL":  {"avg_goals": 3.05, "home_elo": 56, "rho": -0.07, "avg_corners": 9.8,  "avg_cards": 4.2, "ht_share": 0.44},
    "UEL":  {"avg_goals": 2.84, "home_elo": 62, "rho": -0.08, "avg_corners": 9.7,  "avg_cards": 4.5, "ht_share": 0.44},
    "UECL": {"avg_goals": 2.78, "home_elo": 64, "rho": -0.08, "avg_corners": 9.5,  "avg_cards": 4.6, "ht_share": 0.43},
    "CDR":  {"avg_goals": 2.82, "home_elo": 56, "rho": -0.08, "avg_corners": 9.6,  "avg_cards": 4.6, "ht_share": 0.43},
    "EFLC": {"avg_goals": 2.80, "home_elo": 54, "rho": -0.08, "avg_corners": 10.2, "avg_cards": 3.8, "ht_share": 0.43},
    "DFBP": {"avg_goals": 3.25, "home_elo": 54, "rho": -0.06, "avg_corners": 10.1, "avg_cards": 4.0, "ht_share": 0.44},
    "CDF":  {"avg_goals": 2.85, "home_elo": 54, "rho": -0.08, "avg_corners": 9.4,  "avg_cards": 3.7, "ht_share": 0.43},
}
DEFAULT_LEAGUE = {"avg_goals": 2.72, "home_elo": 60, "rho": -0.08, "avg_corners": 9.8, "avg_cards": 4.3, "ht_share": 0.43}

# Motivasyon ve taktik baglam carpanlari ("ust akil" katmani)
MOTIVATION_MODS = {
    "NEUTRAL":            {"att": 1.00, "def": 1.00, "corners": 1.00, "cards": 1.00},
    "MUST_WIN":           {"att": 1.12, "def": 1.06, "corners": 1.09, "cards": 1.10},
    "DRAW_OK":            {"att": 0.88, "def": 0.90, "corners": 0.91, "cards": 1.04},
    "DEAD_RUBBER":        {"att": 0.92, "def": 1.08, "corners": 0.93, "cards": 0.84},
    "ROTATION":           {"att": 0.86, "def": 1.10, "corners": 0.94, "cards": 0.96},
    "CUP_HEAVY_ROTATION": {"att": 0.78, "def": 1.16, "corners": 0.90, "cards": 0.92},
    "DERBY":              {"att": 0.97, "def": 0.97, "corners": 1.05, "cards": 1.24},
    "REVENGE":            {"att": 1.08, "def": 1.02, "corners": 1.06, "cards": 1.12},
}

STYLE_MODS = {
    "BALANCED":   {"pace": 1.00, "att": 1.00, "def": 1.00, "corners": 1.00, "cards": 1.00},
    "HIGH_PRESS": {"pace": 1.08, "att": 1.06, "def": 1.05, "corners": 1.08, "cards": 1.09},
    "POSSESSION": {"pace": 0.96, "att": 1.04, "def": 0.94, "corners": 1.09, "cards": 0.92},
    "COUNTER":    {"pace": 0.98, "att": 1.02, "def": 0.98, "corners": 0.94, "cards": 1.04},
    "LOW_BLOCK":  {"pace": 0.84, "att": 0.88, "def": 0.88, "corners": 0.88, "cards": 1.11},
    "DIRECT":     {"pace": 1.02, "att": 1.00, "def": 1.02, "corners": 1.06, "cards": 1.06},
}

TEAM_ALIASES = {
    "atalanta bc": "atalanta", "panathinaikos fc": "panathinaikos",
    "brighton and hove albion": "brighton", "red star belgrade": "crvena zvezda",
    "as monaco": "monaco", "fc copenhagen": "kobenhavn", "fc twente enschede": "twente",
    "fc lugano": "lugano", "fc midtjylland": "midtjylland", "fc nordsjaelland": "nordsjaelland",
    "kups kuopio": "kups", "fc kairat": "kairat", "sc freiburg": "freiburg",
    "sc braga": "braga", "sint truiden": "st truiden", "sk brann": "brann",
    "agf aarhus": "agf", "fc thun": "thun", "pfc cska sofia": "cska sofia",
    "pafos fc": "pafos", "hearts": "heart of midlothian", "cadiz cf": "cadiz",
    "sporting gijon": "sp gijon", "granada cf": "granada", "athletic bilbao": "ath bilbao",
    "andorra cf": "andorra", "universitatea craiova": "u craiova",
    "fk borac banja luka": "borac banja luka", "fk jablonec": "jablonec",
    "fk kauno zalgiris": "kauno zalgiris", "mjallby aif": "mjallby",
    "hajduk split": "hajduk", "lincoln red imps fc": "lincoln red imps",
    "inter club d escaldes": "inter escaldes", "kf egnatia": "egnatia",
    "fc iberia 1999": "iberia 1999", "manchester united": "man united",
    "manchester city": "man city", "nottingham forest": "nott m forest",
    "tottenham hotspur": "tottenham", "west ham united": "west ham",
    "wolverhampton wanderers": "wolves", "newcastle united": "newcastle",
    "bayern munich": "bayern", "borussia dortmund": "dortmund",
    "bayer leverkusen": "leverkusen", "borussia monchengladbach": "m gladbach",
    "eintracht frankfurt": "ein frankfurt", "vfb stuttgart": "stuttgart",
    "paris saint germain": "paris sg", "olympique marseille": "marseille",
    "olympique lyon": "lyon", "inter milan": "inter", "ac milan": "milan", "as roma": "roma",
}

CLUBELO_ALIASES = {
    "sporting gijon": "gijon",
    "athletic bilbao": "athletic club",
    "crewe alexandra": "crewe",
    "salford city": "salford",
    "lincoln red imps fc": "lincoln",
    "kups kuopio": "kuopio",
    "inter club d escaldes": "escaldes",
    "agf aarhus": "aarhus",
    "pafos fc": "paphos",
    "kf egnatia": "egnatia rrogozhine",
}

GENERIC_TOKENS = {
    "city", "united", "real", "inter", "sporting", "athletic", "atletico",
    "dynamo", "dinamo", "lokomotiv", "spartak", "slavia", "rapid", "olympique",
    "olympiakos", "olympiacos", "borussia", "victoria", "viktoria", "racing",
    "union", "national", "red", "star", "town", "rovers", "wanderers", "albion",
    "hotspur", "villa", "palace", "forest", "county", "saint", "santa", "san",
    "fortuna", "eintracht", "hertha", "bayer", "energy", "youth", "reserves",
}

STRIP_TOKENS = {
    "fc", "cf", "sc", "ac", "bc", "as", "fk", "sk", "pfc", "kf", "afc", "aif",
    "cd", "ud", "rc", "rcd", "sv", "vfb", "vfl", "tsg", "ss", "ssc", "us", "ogc",
    "club", "de", "la", "el", "the", "and",
}


def write_json_atomic(path: Path, payload: dict) -> None:
    tmp_path = path.with_suffix(path.suffix + ".tmp")
    tmp_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp_path, path)


def read_json(path: Path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def normalize_name(name: str) -> str:
    norm = unicodedata.normalize("NFKD", str(name or ""))
    ascii_str = norm.encode("ascii", "ignore").decode("ascii").lower()
    return re.sub(r"[^a-z0-9]+", " ", ascii_str).strip()


def canonical_tokens(name: str) -> str:
    norm = normalize_name(name)
    aliased = TEAM_ALIASES.get(norm, norm)
    tokens = [t for t in aliased.split() if t and t not in STRIP_TOKENS]
    return " ".join(tokens) if tokens else aliased


def load_clubelo_aliases() -> dict[str, str]:
    LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    ext_path = LOCAL_DATA_DIR / "clubelo_aliases.json"
    merged = dict(CLUBELO_ALIASES)
    if not ext_path.exists():
        write_json_atomic(ext_path, CLUBELO_ALIASES)
    else:
        try:
            data = json.loads(ext_path.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if not str(k).startswith("_") and v:
                        merged[normalize_name(k)] = str(v)
        except Exception:
            pass
    return merged


def top_candidates(team_name: str, index_map: dict, k: int = 3) -> list[dict]:
    canon = canonical_tokens(team_name)
    canon_toks = {t for t in canon.split() if len(t) >= 3}
    scored = []
    seen = set()
    for key in index_map.keys():
        if key in seen or len(key) < 3:
            continue
        seen.add(key)
        score = SequenceMatcher(None, canon, key).ratio()
        k_toks = {t for t in key.split() if len(t) >= 3}
        if canon_toks and k_toks and (canon_toks & k_toks):
            score = max(score, 0.78)
        scored.append((score, key))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [{"key": key, "score": round(sc, 3), "elo": round(index_map[key], 1)} for sc, key in scored[:k]]


def fuzzy_lookup(team_name: str, index_map: dict, min_ratio: float = 0.84, extra_aliases: dict | None = None):
    if not index_map:
        return None, None
    raw_norm = normalize_name(team_name)
    if raw_norm in index_map:
        return index_map[raw_norm], raw_norm
    if extra_aliases and raw_norm in extra_aliases:
        ea = extra_aliases[raw_norm]
        ea_norm = normalize_name(ea)
        if ea_norm in index_map:
            return index_map[ea_norm], ea_norm
        ea_canon = canonical_tokens(ea)
        if ea_canon in index_map:
            return index_map[ea_canon], ea_canon
    alias = TEAM_ALIASES.get(raw_norm)
    if alias and alias in index_map:
        return index_map[alias], alias
    canon = canonical_tokens(team_name)
    if canon in index_map:
        return index_map[canon], canon

    # Katman 2: Token alt kume / kesisim kontrolu (orn. Monaco <-> AS Monaco, Lincoln <-> Lincoln Red Imps FC)
    q_toks = {t for t in canon.split() if len(t) >= 5 and t not in GENERIC_TOKENS}
    if q_toks:
        token_hits = []
        for k in index_map.keys():
            if len(k) < 4:
                continue
            k_toks = {t for t in k.split() if len(t) >= 5 and t not in GENERIC_TOKENS}
            if not k_toks:
                continue
            common = q_toks & k_toks
            if common:
                subset = q_toks.issubset(k_toks) or k_toks.issubset(q_toks)
                if subset or max(len(t) for t in common) >= 6:
                    ratio = SequenceMatcher(None, canon, k).ratio()
                    token_hits.append((1 if subset else 0, len(common), ratio, -abs(len(k) - len(canon)), k))
        if token_hits:
            token_hits.sort(reverse=True)
            best_k = token_hits[0][4]
            return index_map[best_k], best_k

    # Katman 3: Klasik SequenceMatcher benzerligi
    best_key, best_score = None, 0.0
    for k in index_map.keys():
        if len(k) < 3 or len(canon) < 3:
            continue
        score = SequenceMatcher(None, canon, k).ratio()
        if score > best_score:
            best_score, best_key = score, k
    if best_key is not None and best_score >= min_ratio:
        return index_map[best_key], best_key
    return None, None


def http_get_text(url: str, timeout: int = 18) -> str | None:
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; MatchSim/1.0)"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8", errors="replace")
    except Exception:
        return None


def load_clubelo_map(date_str: str, allow_net: bool = True) -> dict[str, float]:
    LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = LOCAL_DATA_DIR / f"clubelo_{date_str}.csv"
    text = None
    if cache_path.exists() and cache_path.stat().st_size > 200:
        text = cache_path.read_text(encoding="utf-8-sig", errors="replace")
    elif allow_net:
        text = http_get_text(f"http://api.clubelo.com/{date_str}", timeout=18)
        if text and "Club,Country" in text[:120]:
            cache_path.write_text(text, encoding="utf-8")
        else:
            text = None
    if not text:
        cached = sorted(LOCAL_DATA_DIR.glob("clubelo_*.csv"), reverse=True)
        if cached:
            text = cached[0].read_text(encoding="utf-8-sig", errors="replace")
        elif (LOCAL_DATA_DIR / "elo.csv").exists():
            text = (LOCAL_DATA_DIR / "elo.csv").read_text(encoding="utf-8-sig", errors="replace")
    if not text:
        return {}
    elo_map = {}
    for row in csv.DictReader(io.StringIO(text)):
        club = (row.get("Club") or "").strip()
        elo_raw = row.get("Elo")
        if not club or not elo_raw:
            continue
        try:
            elo = float(elo_raw)
        except ValueError:
            continue
        nk, ck = normalize_name(club), canonical_tokens(club)
        if nk:
            elo_map[nk] = elo
        if ck and ck not in elo_map:
            elo_map[ck] = elo
    return elo_map


def current_season_codes(dt: datetime) -> list[str]:
    yr = dt.year % 100
    if dt.month >= 7:
        return [f"{yr:02d}{(yr + 1) % 100:02d}", f"{(yr - 1) % 100:02d}{yr:02d}"]
    return [f"{(yr - 1) % 100:02d}{yr:02d}", f"{(yr - 2) % 100:02d}{(yr - 1) % 100:02d}"]


def parse_fd_csv_stats(text: str) -> dict | None:
    if not text or "HomeTeam" not in text[:300] or "AwayTeam" not in text[:300]:
        return None
    rows = []

    def _opt(r, k):
        v = r.get(k)
        if v in (None, ""):
            return None
        try:
            return float(v)
        except ValueError:
            return None

    for r in csv.DictReader(io.StringIO(text)):
        ht, at = (r.get("HomeTeam") or "").strip(), (r.get("AwayTeam") or "").strip()
        hg, ag = _opt(r, "FTHG"), _opt(r, "FTAG")
        if not ht or not at or hg is None or ag is None:
            continue
        rows.append({
            "home": ht, "away": at, "hg": hg, "ag": ag,
            "hthg": _opt(r, "HTHG"), "htag": _opt(r, "HTAG"),
            "hs": _opt(r, "HS"), "as": _opt(r, "AS"),
            "hst": _opt(r, "HST"), "ast": _opt(r, "AST"),
            "hc": _opt(r, "HC"), "ac": _opt(r, "AC"),
            "hy": _opt(r, "HY"), "ay": _opt(r, "AY"),
            "hr": _opt(r, "HR"), "ar": _opt(r, "AR"),
        })
    if len(rows) < 20:
        return None
    n = len(rows)
    w_sum = tot_hg = tot_ag = tot_htg = tot_ftg = tot_hc = tot_ac = tot_cards = 0.0
    ht_cnt = c_cnt = k_cnt = 0.0
    teams = {}

    def _init():
        return {k: 0.0 for k in (
            "hw", "hgf", "hga", "hxgf", "hxga", "hxw", "hc_f", "hc_a", "hc_w", "hy_f", "hy_w",
            "aw", "agf", "aga", "axgf", "axga", "axw", "ac_f", "ac_a", "ac_w", "ay_f", "ay_w", "games"
        )}

    for idx, row in enumerate(rows):
        w = math.exp(-0.004 * (n - 1 - idx))
        w_sum += w
        tot_hg += w * row["hg"]
        tot_ag += w * row["ag"]
        if row["hthg"] is not None and row["htag"] is not None:
            tot_htg += w * (row["hthg"] + row["htag"])
            tot_ftg += w * (row["hg"] + row["ag"])
            ht_cnt += w
        if row["hc"] is not None and row["ac"] is not None:
            tot_hc += w * row["hc"]
            tot_ac += w * row["ac"]
            c_cnt += w
        if row["hy"] is not None and row["ay"] is not None:
            tot_cards += w * (row["hy"] + row["ay"] + 1.5 * ((row["hr"] or 0.0) + (row["ar"] or 0.0)))
            k_cnt += w
        h_xg, a_xg = row["hg"], row["ag"]
        if None not in (row["hs"], row["as"], row["hst"], row["ast"]):
            h_xg = 0.45 * row["hg"] + 0.55 * (0.28 * row["hst"] + 0.06 * max(0.0, row["hs"] - row["hst"]))
            a_xg = 0.45 * row["ag"] + 0.55 * (0.28 * row["ast"] + 0.06 * max(0.0, row["as"] - row["ast"]))
        th, ta = teams.setdefault(row["home"], _init()), teams.setdefault(row["away"], _init())
        th["games"] += 1
        ta["games"] += 1
        th["hw"] += w
        th["hgf"] += w * row["hg"]
        th["hga"] += w * row["ag"]
        th["hxgf"] += w * h_xg
        th["hxga"] += w * a_xg
        th["hxw"] += w
        ta["aw"] += w
        ta["agf"] += w * row["ag"]
        ta["aga"] += w * row["hg"]
        ta["axgf"] += w * a_xg
        ta["axga"] += w * h_xg
        ta["axw"] += w
        if row["hc"] is not None and row["ac"] is not None:
            th["hc_f"] += w * row["hc"]
            th["hc_a"] += w * row["ac"]
            th["hc_w"] += w
            ta["ac_f"] += w * row["ac"]
            ta["ac_a"] += w * row["hc"]
            ta["ac_w"] += w
        if row["hy"] is not None and row["ay"] is not None:
            th["hy_f"] += w * (row["hy"] + 1.5 * (row["hr"] or 0.0))
            th["hy_w"] += w
            ta["ay_f"] += w * (row["ay"] + 1.5 * (row["ar"] or 0.0))
            ta["ay_w"] += w

    lg_hg, lg_ag = max(0.8, tot_hg / w_sum), max(0.6, tot_ag / w_sum)
    lg_ht = (tot_htg / tot_ftg) if (ht_cnt > 10 and tot_ftg > 10) else 0.43
    lg_hc = (tot_hc / c_cnt) if c_cnt > 10 else 5.3
    lg_ac = (tot_ac / c_cnt) if c_cnt > 10 else 4.5
    lg_cards = (tot_cards / k_cnt) if k_cnt > 10 else 4.3
    k_s = 4.0
    team_index = {}
    for raw_name, t in teams.items():
        obj = {
            "raw_name": raw_name, "games": int(t["games"]),
            "h_att": ((t["hxgf"] + k_s * lg_hg) / (t["hxw"] + k_s)) / lg_hg,
            "h_def": ((t["hxga"] + k_s * lg_ag) / (t["hxw"] + k_s)) / lg_ag,
            "a_att": ((t["axgf"] + k_s * lg_ag) / (t["axw"] + k_s)) / lg_ag,
            "a_def": ((t["axga"] + k_s * lg_hg) / (t["axw"] + k_s)) / lg_hg,
            "hc_f": (t["hc_f"] + k_s * lg_hc) / (t["hc_w"] + k_s),
            "hc_a": (t["hc_a"] + k_s * lg_ac) / (t["hc_w"] + k_s),
            "ac_f": (t["ac_f"] + k_s * lg_ac) / (t["ac_w"] + k_s),
            "ac_a": (t["ac_a"] + k_s * lg_hc) / (t["ac_w"] + k_s),
            "hy": (t["hy_f"] + k_s * (lg_cards / 2.0)) / (t["hy_w"] + k_s),
            "ay": (t["ay_f"] + k_s * (lg_cards / 2.0)) / (t["ay_w"] + k_s),
        }
        nk, ck = normalize_name(raw_name), canonical_tokens(raw_name)
        team_index[nk] = obj
        if ck and ck not in team_index:
            team_index[ck] = obj
    return {
        "rows": n, "lg_hg": lg_hg, "lg_ag": lg_ag,
        "lg_ht_share": max(0.36, min(0.52, lg_ht)),
        "lg_corners": lg_hc + lg_ac, "lg_cards": lg_cards, "teams": team_index,
    }


def load_league_csv_stats(comp_code: str, now_dt: datetime, allow_net: bool = True) -> dict | None:
    fd_div = FD_LEAGUE_CODES.get(comp_code)
    if not fd_div:
        return None
    LOCAL_DATA_DIR.mkdir(parents=True, exist_ok=True)
    cache_path = LOCAL_DATA_DIR / f"fd_{comp_code}.csv"
    fresh = cache_path.exists() and cache_path.stat().st_size > 500 and (
        datetime.now().timestamp() - cache_path.stat().st_mtime < 12 * 3600
    )
    text = None
    if fresh:
        text = cache_path.read_text(encoding="utf-8-sig", errors="replace")
    elif allow_net:
        for scode in current_season_codes(now_dt):
            cand = http_get_text(f"https://www.football-data.co.uk/mmz4281/{scode}/{fd_div}.csv", timeout=18)
            if cand and "HomeTeam" in cand[:300] and len(cand.splitlines()) > 25:
                cache_path.write_text(cand, encoding="utf-8")
                text = cand
                break
    if not text and cache_path.exists() and cache_path.stat().st_size > 500:
        text = cache_path.read_text(encoding="utf-8-sig", errors="replace")
    return parse_fd_csv_stats(text) if text else None


def load_context_overrides() -> dict:
    path = BASE_DIR / "context_overrides.json"
    if not path.exists():
        write_json_atomic(path, {
            "_note": "match_id veya 'Ev - Dep' anahtariyla motivasyon/taktik/eksik girebilirsin. Kaydedince sim_engine yalnizca o maci yeniden hesaplar.",
            "_valid_motivations": list(MOTIVATION_MODS.keys()),
            "_valid_styles": list(STYLE_MODS.keys()),
            "matches": {},
        })
        return {}
    data = read_json(path, {})
    return data.get("matches", {}) if isinstance(data, dict) else {}


def load_match_brief(match: dict, overrides: dict) -> dict:
    merged = {
        "home_motivation": "NEUTRAL", "away_motivation": "NEUTRAL",
        "home_style": "BALANCED", "away_style": "BALANCED",
        "home_lambda_mult": 1.0, "away_lambda_mult": 1.0,
        "home_missing_impact": 0.0, "away_missing_impact": 0.0,
        "notes": "", "source": "default",
    }
    ctx = match.get("context") or {}
    if ctx.get("home_motivation") in MOTIVATION_MODS:
        merged["home_motivation"] = ctx["home_motivation"]
    if ctx.get("away_motivation") in MOTIVATION_MODS:
        merged["away_motivation"] = ctx["away_motivation"]

    mid = match.get("match_id", "")
    pair_key = f"{match.get('home_team', '')} - {match.get('away_team', '')}"
    ov = overrides.get(mid) or overrides.get(pair_key)
    if isinstance(ov, dict):
        merged.update(ov)
        merged["source"] = "context_overrides.json"
    for bp in (BRIEFS_DIR / f"match_brief_{mid}.json", BASE_DIR / f"match_brief_{mid}.json"):
        if bp.exists():
            bdata = read_json(bp, {})
            if isinstance(bdata, dict):
                merged.update(bdata)
                merged["source"] = bp.name
            break
    return merged


def poisson_pmf(k: int, lam: float) -> float:
    return (1.0 if k == 0 else 0.0) if lam <= 0.0 else math.exp(-lam + k * math.log(lam) - math.lgamma(k + 1))


def dc_tau(x: int, y: int, lh: float, la: float, rho: float) -> float:
    if x == 0 and y == 0:
        return max(0.05, 1.0 - lh * la * rho)
    if x == 0 and y == 1:
        return max(0.05, 1.0 + lh * rho)
    if x == 1 and y == 0:
        return max(0.05, 1.0 + la * rho)
    if x == 1 and y == 1:
        return max(0.05, 1.0 - rho)
    return 1.0


def build_score_matrix(lh: float, la: float, rho: float = -0.08, max_goals: int = 10) -> list[list[float]]:
    lh, la = max(0.08, min(6.5, lh)), max(0.08, min(6.5, la))
    ph = [poisson_pmf(i, lh) for i in range(max_goals + 1)]
    pa = [poisson_pmf(j, la) for j in range(max_goals + 1)]
    mat = [[ph[i] * pa[j] * dc_tau(i, j, lh, la, rho) for j in range(max_goals + 1)] for i in range(max_goals + 1)]
    inv = 1.0 / (sum(sum(row) for row in mat) or 1.0)
    return [[p * inv for p in row] for row in mat]


def probs_from_matrix(mat: list[list[float]]) -> tuple[float, float, float]:
    n = len(mat)
    p1 = px = p2 = 0.0
    for i in range(n):
        for j in range(n):
            if i > j:
                p1 += mat[i][j]
            elif i == j:
                px += mat[i][j]
            else:
                p2 += mat[i][j]
    return p1, px, p2


def fit_market_lambdas(fair_probs: dict | None, totals_info: dict | None, avg_goals: float, rho: float):
    if not fair_probs or "home" not in fair_probs or "away" not in fair_probs:
        return None
    th, td, ta = float(fair_probs["home"]), float(fair_probs.get("draw") or 0.25), float(fair_probs["away"])
    has_totals = bool(totals_info and totals_info.get("fair_over") is not None and totals_info.get("line"))
    max_fav = max(th, ta)
    if has_totals:
        line, p_over = float(totals_info["line"]), float(totals_info["fair_over"])
        lo, hi = 0.8, 6.5
        for _ in range(22):
            mid = 0.5 * (lo + hi)
            p_under = sum(poisson_pmf(k, mid) for k in range(int(math.floor(line)) + 1))
            if (1.0 - p_under) < p_over:
                lo = mid
            else:
                hi = mid
        target_tot = 0.5 * (lo + hi)
        tot_w = 0.08
    else:
        target_tot = avg_goals * (1.0 + 0.55 * max(0.0, max_fav - 0.65) / 0.30)
        tot_w = 0.008 if max_fav > 0.72 else 0.035

    def _loss(lh, la):
        p1, px, p2 = probs_from_matrix(build_score_matrix(lh, la, rho=rho, max_goals=9))
        return (p1 - th) ** 2 + 1.2 * (px - td) ** 2 + (p2 - ta) ** 2 + tot_w * ((lh + la - target_tot) ** 2)

    best_lh, best_la, best_err = target_tot * 0.55, target_tot * 0.45, 1e9
    for tot_mult in (0.9, 1.0, 1.15, 1.35):
        t_try = target_tot * tot_mult
        for s in [i * 0.03 for i in range(2, 32)]:
            lh, la = max(0.10, min(5.8, t_try * s)), max(0.10, min(5.8, t_try * (1.0 - s)))
            err = _loss(lh, la)
            if err < best_err:
                best_lh, best_la, best_err = lh, la, err
    for step in (0.25, 0.10, 0.035, 0.01):
        improved = True
        while improved:
            improved = False
            for dlh, dala in ((step, 0), (-step, 0), (0, step), (0, -step), (step, -step), (-step, step)):
                clh, cla = max(0.10, min(5.8, best_lh + dlh)), max(0.10, min(5.8, best_la + dala))
                err = _loss(clh, cla)
                if err + 1e-10 < best_err:
                    best_lh, best_la, best_err, improved = clh, cla, err, True
    return best_lh, best_la


def derive_all_markets(lh: float, la: float, rho: float, ht_share: float, avg_corners: float, avg_cards: float) -> dict:
    mat = build_score_matrix(lh, la, rho=rho, max_goals=10)
    ht_mat = build_score_matrix(lh * ht_share, la * ht_share, rho=rho * 0.7, max_goals=6)
    sh_mat = build_score_matrix(lh * (1.0 - ht_share), la * (1.0 - ht_share), rho=rho * 0.7, max_goals=7)
    n = len(mat)
    p1 = px = p2 = btts_yes = wtn_h = wtn_a = odd_tot = 0.0
    g_dist, h_dist, a_dist = [0.0] * (2 * n + 1), [0.0] * n, [0.0] * n
    diff_dist, scores = {}, []
    combo = {k: 0.0 for k in (
        "1_and_over25", "1_and_under25", "1_and_btts", "1_and_under35", "1_and_over15",
        "x_and_over25", "x_and_under25", "x_and_btts",
        "2_and_over25", "2_and_under25", "2_and_btts", "2_and_under35", "2_and_over15",
        "1x_and_under35", "1x_and_over15", "x2_and_under35", "x2_and_over15",
    )}
    for i in range(n):
        for j in range(n):
            p = mat[i][j]
            tot = i + j
            g_dist[tot] += p
            h_dist[i] += p
            a_dist[j] += p
            diff_dist[i - j] = diff_dist.get(i - j, 0.0) + p
            if i <= 6 and j <= 6:
                scores.append((f"{i}-{j}", p))
            if i > 0 and j > 0:
                btts_yes += p
            if tot % 2 == 1:
                odd_tot += p
            if i > j:
                p1 += p
                if j == 0:
                    wtn_h += p
                combo["1_and_over25" if tot > 2.5 else "1_and_under25"] += p
                if tot < 3.5:
                    combo["1_and_under35"] += p
                    combo["1x_and_under35"] += p
                if tot > 1.5:
                    combo["1_and_over15"] += p
                    combo["1x_and_over15"] += p
                if i > 0 and j > 0:
                    combo["1_and_btts"] += p
            elif i == j:
                px += p
                combo["x_and_over25" if tot > 2.5 else "x_and_under25"] += p
                if i > 0 and j > 0:
                    combo["x_and_btts"] += p
                if tot < 3.5:
                    combo["1x_and_under35"] += p
                    combo["x2_and_under35"] += p
                if tot > 1.5:
                    combo["1x_and_over15"] += p
                    combo["x2_and_over15"] += p
            else:
                p2 += p
                if i == 0:
                    wtn_a += p
                combo["2_and_over25" if tot > 2.5 else "2_and_under25"] += p
                if tot < 3.5:
                    combo["2_and_under35"] += p
                    combo["x2_and_under35"] += p
                if tot > 1.5:
                    combo["2_and_over15"] += p
                    combo["x2_and_over15"] += p
                if i > 0 and j > 0:
                    combo["2_and_btts"] += p

    _r = lambda x: round(max(0.0, min(1.0, x)), 4)
    _over = lambda d, ln: sum(d[k] for k in range(int(math.floor(ln)) + 1, len(d)))
    _p_over = lambda lam, ln: max(0.0, min(1.0, 1.0 - sum(poisson_pmf(k, lam) for k in range(int(math.floor(ln)) + 1))))

    def _ah_home(ln):
        win = push = 0.0
        for d, p in diff_dist.items():
            if d + ln > 1e-9:
                win += p
            elif abs(d + ln) <= 1e-9:
                push += p
        return (win / (1.0 - push)) if push < 0.999 else 0.5

    ht_p1, ht_px, ht_p2 = probs_from_matrix(ht_mat)
    ht_btts = sum(ht_mat[i][j] for i in range(1, 7) for j in range(1, 7))
    ht_dist = [0.0] * 13
    for i in range(7):
        for j in range(7):
            ht_dist[i + j] += ht_mat[i][j]
    htft = {f"{a}/{b}": 0.0 for a in ("1", "X", "2") for b in ("1", "X", "2")}
    for i1 in range(5):
        for j1 in range(5):
            r1 = "1" if i1 > j1 else ("X" if i1 == j1 else "2")
            for i2 in range(6):
                for j2 in range(6):
                    fi, fj = i1 + i2, j1 + j2
                    r2 = "1" if fi > fj else ("X" if fi == fj else "2")
                    htft[f"{r1}/{r2}"] += ht_mat[i1][j1] * sh_mat[i2][j2]
    htft_s = sum(htft.values()) or 1.0
    htft = {k: _r(v / htft_s) for k, v in htft.items()}

    scores.sort(key=lambda x: x[1], reverse=True)
    dnb_s = p1 + p2 or 1.0
    return {
        "1x2": {"1": _r(p1), "X": _r(px), "2": _r(p2)},
        "double_chance": {"1X": _r(p1 + px), "12": _r(p1 + p2), "X2": _r(px + p2)},
        "dnb": {"1": _r(p1 / dnb_s), "2": _r(p2 / dnb_s)},
        "btts": {"yes": _r(btts_yes), "no": _r(1.0 - btts_yes)},
        "totals": {f"{s}_{ln}": _r(_over(g_dist, ln) if s == "over" else 1.0 - _over(g_dist, ln)) for ln in (0.5, 1.5, 2.5, 3.5, 4.5, 5.5) for s in ("over", "under")},
        "home_totals": {f"{s}_{ln}": _r(_over(h_dist, ln) if s == "over" else 1.0 - _over(h_dist, ln)) for ln in (0.5, 1.5, 2.5, 3.5) for s in ("over", "under")},
        "away_totals": {f"{s}_{ln}": _r(_over(a_dist, ln) if s == "over" else 1.0 - _over(a_dist, ln)) for ln in (0.5, 1.5, 2.5, 3.5) for s in ("over", "under")},
        "goal_range": {"0_1": _r(g_dist[0] + g_dist[1]), "2_3": _r(g_dist[2] + g_dist[3]), "4_5": _r(g_dist[4] + g_dist[5]), "6_plus": _r(sum(g_dist[6:]))},
        "win_to_nil": {"1": _r(wtn_h), "2": _r(wtn_a)},
        "odd_even": {"odd": _r(odd_tot), "even": _r(1.0 - odd_tot)},
        "eu_handicap": {
            "home_m1": _r(sum(p for d, p in diff_dist.items() if d >= 2)),
            "draw_m1": _r(diff_dist.get(1, 0.0)),
            "away_p1": _r(sum(p for d, p in diff_dist.items() if d <= 0)),
            "home_m2": _r(sum(p for d, p in diff_dist.items() if d >= 3)),
            "home_p1": _r(sum(p for d, p in diff_dist.items() if d >= 0)),
            "away_m1": _r(sum(p for d, p in diff_dist.items() if d <= -2)),
        },
        "asian_handicap_home": {str(ln): _r(_ah_home(ln)) for ln in (-2.5, -2.0, -1.5, -1.0, -0.5, 0.0, 0.5, 1.0, 1.5, 2.0, 2.5)},
        "combos": {k: _r(v) for k, v in combo.items()},
        "ht_1x2": {"1": _r(ht_p1), "X": _r(ht_px), "2": _r(ht_p2)},
        "ht_btts": {"yes": _r(ht_btts), "no": _r(1.0 - ht_btts)},
        "ht_totals": {f"{s}_{ln}": _r(_over(ht_dist, ln) if s == "over" else 1.0 - _over(ht_dist, ln)) for ln in (0.5, 1.5, 2.5) for s in ("over", "under")},
        "htft": htft,
        "corners": {f"{s}_{ln}": _r(_p_over(avg_corners, ln) if s == "over" else 1.0 - _p_over(avg_corners, ln)) for ln in (7.5, 8.5, 9.5, 10.5, 11.5, 12.5) for s in ("over", "under")},
        "cards": {f"{s}_{ln}": _r(_p_over(avg_cards, ln) if s == "over" else 1.0 - _p_over(avg_cards, ln)) for ln in (2.5, 3.5, 4.5, 5.5, 6.5) for s in ("over", "under")},
        "top_scores": [{"score": s, "prob": _r(p)} for s, p in scores[:6]],
    }


def count_leaf_markets(markets: dict) -> int:
    return sum(len(v) for v in markets.values() if isinstance(v, (dict, list)))


def fair_odds(p: float | None) -> float | None:
    return None if (p is None or p <= 0.001) else round(1.0 / p, 2)


def run_mc_sensitivity(lh: float, la: float, rho: float, seed_str: str, n_sims: int = 4000) -> dict:
    rng = random.Random(int(hashlib.sha256(seed_str.encode("utf-8")).hexdigest()[:8], 16))

    def _draw_p(lam):
        L, k, p = math.exp(-lam), 0, 1.0
        while p > L:
            k += 1
            p *= rng.random()
        return k - 1

    hw = dr = aw = ov = bt = 0
    for _ in range(n_sims):
        hg, ag = _draw_p(lh), _draw_p(la)
        if hg > ag:
            hw += 1
        elif hg == ag:
            dr += 1
        else:
            aw += 1
        if hg + ag > 2.5:
            ov += 1
        if hg > 0 and ag > 0:
            bt += 1
    bands = {}
    for label, mult in (("low_pace", 0.88), ("base", 1.00), ("high_pace", 1.12)):
        m = build_score_matrix(lh * mult, la * mult, rho=rho, max_goals=9)
        p1, px, p2 = probs_from_matrix(m)
        bands[label] = {"1": round(p1, 4), "X": round(px, 4), "2": round(p2, 4), "over_2.5": round(sum(m[i][j] for i in range(10) for j in range(10) if i + j > 2.5), 4)}
    return {
        "mc_runs": n_sims,
        "mc_check": {"1": round(hw / n_sims, 4), "X": round(dr / n_sims, 4), "2": round(aw / n_sims, 4), "over_2.5": round(ov / n_sims, 4), "btts_yes": round(bt / n_sims, 4)},
        "pace_sensitivity": bands,
    }


def compute_sim_hash(match: dict, brief: dict) -> str:
    return hashlib.sha256(json.dumps({"data_hash": match.get("data_hash"), "odds": match.get("odds"), "brief": brief}, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def load_model_config() -> dict:
    """model_config.json: grade_results.py'nin olctugu katsayilar. Yoksa hepsi 0 (etkisiz)."""
    cfg = read_json(BASE_DIR / "model_config.json", {})
    return cfg if isinstance(cfg, dict) else {}


MODEL_CFG = None


def lineup_multipliers(match: dict):
    """Ilk 11 olculerinden saf-model gol beklentisi carpanlari. Katsayi 0 ise 1.0 doner."""
    global MODEL_CFG
    if MODEL_CFG is None:
        MODEL_CFG = load_model_config()
    b_att = float(MODEL_CFG.get("lineup_beta_att", 0.0) or 0.0)
    b_def = float(MODEL_CFG.get("lineup_beta_def", 0.0) or 0.0)
    lu = match.get("lineups") or {}
    h, a = lu.get("home") or {}, lu.get("away") or {}
    if not (b_att or b_def) or not (h.get("ok") and a.get("ok")) or min(h.get("coverage", 0), a.get("coverage", 0)) < 0.6:
        return 1.0, 1.0, None
    mh = math.exp(b_att * math.log(h["att_ratio"]) + b_def * (1.0 - a["def_share"]))
    ma = math.exp(b_att * math.log(a["att_ratio"]) + b_def * (1.0 - h["def_share"]))
    mh, ma = max(0.75, min(1.25, mh)), max(0.75, min(1.25, ma))
    return mh, ma, {"home_mult": round(mh, 3), "away_mult": round(ma, 3), "beta_att": b_att, "beta_def": b_def}


def simulate_match(match: dict, clubelo_map: dict, league_csv: dict | None, brief: dict, n_mc: int = 4000, elo_aliases: dict | None = None) -> dict:
    comp = match.get("competition", "")
    lg = LEAGUE_DEFAULTS.get(comp, DEFAULT_LEAGUE)
    home_team, away_team = match.get("home_team", ""), match.get("away_team", "")
    odds = match.get("odds") or {}
    fair_probs, totals_info, rho = odds.get("fair_probs"), odds.get("totals"), lg["rho"]

    avg_goals = (league_csv["lg_hg"] + league_csv["lg_ag"]) if league_csv else lg["avg_goals"]
    ht_share = league_csv["lg_ht_share"] if league_csv else lg["ht_share"]
    base_corners = league_csv["lg_corners"] if league_csv else lg["avg_corners"]
    base_cards = league_csv["lg_cards"] if league_csv else lg["avg_cards"]
    sources_used = []

    elo_h, elo_h_key = fuzzy_lookup(home_team, clubelo_map, extra_aliases=elo_aliases)
    elo_a, elo_a_key = fuzzy_lookup(away_team, clubelo_map, extra_aliases=elo_aliases)
    lam_elo = None
    if elo_h is not None and elo_a is not None:
        sources_used.append("clubelo")
        diff = (elo_h - elo_a) + lg["home_elo"]
        win_exp = 1.0 / (1.0 + 10.0 ** (-diff / 400.0))
        share_h = max(0.06, min(0.94, 0.50 + 0.80 * (win_exp - 0.50)))
        tot_elo = avg_goals * (1.0 + 0.32 * min(1.3, abs(diff) / 450.0))
        lam_elo = (tot_elo * share_h, tot_elo * (1.0 - share_h))

    lam_csv = None
    if league_csv and league_csv.get("teams"):
        hs_t, _ = fuzzy_lookup(home_team, league_csv["teams"])
        as_t, _ = fuzzy_lookup(away_team, league_csv["teams"])
        if hs_t and as_t:
            sources_used.append("fd_csv")
            lam_csv = (
                max(0.20, min(4.8, league_csv["lg_hg"] * hs_t["h_att"] * as_t["a_def"])),
                max(0.20, min(4.5, league_csv["lg_ag"] * as_t["a_att"] * hs_t["h_def"])),
            )
            base_corners = 0.5 * ((hs_t["hc_f"] + as_t["ac_a"]) + (as_t["ac_f"] + hs_t["hc_a"]))
            base_cards = hs_t["hy"] + as_t["ay"]

    lam_mkt = fit_market_lambdas(fair_probs, totals_info, avg_goals, rho)
    if lam_mkt is not None:
        sources_used.append(f"market:{odds.get('source', 'eu')}")

    if lam_csv and lam_elo:
        lh_pure, la_pure = 0.60 * lam_csv[0] + 0.40 * lam_elo[0], 0.60 * lam_csv[1] + 0.40 * lam_elo[1]
        w_mkt, confidence = 0.35, "HIGH"
    elif lam_csv:
        (lh_pure, la_pure), w_mkt, confidence = lam_csv, 0.45, "MEDIUM"
    elif lam_elo:
        (lh_pure, la_pure), w_mkt, confidence = lam_elo, 0.50, "MEDIUM"
    elif lam_mkt:
        (lh_pure, la_pure), w_mkt, confidence = lam_mkt, 1.00, "LOW_MARKET_ONLY"
    else:
        (lh_pure, la_pure), w_mkt, confidence = (avg_goals * 0.55, avg_goals * 0.45), 0.0, "LOW_LEAGUE_DEFAULT"

    hm = MOTIVATION_MODS.get(str(brief.get("home_motivation", "NEUTRAL")).upper(), MOTIVATION_MODS["NEUTRAL"])
    am = MOTIVATION_MODS.get(str(brief.get("away_motivation", "NEUTRAL")).upper(), MOTIVATION_MODS["NEUTRAL"])
    hs = STYLE_MODS.get(str(brief.get("home_style", "BALANCED")).upper(), STYLE_MODS["BALANCED"])
    as_ = STYLE_MODS.get(str(brief.get("away_style", "BALANCED")).upper(), STYLE_MODS["BALANCED"])
    pace = math.sqrt(hs["pace"] * as_["pace"])
    h_miss = max(0.0, min(0.35, float(brief.get("home_missing_impact", 0.0) or 0.0)))
    a_miss = max(0.0, min(0.35, float(brief.get("away_missing_impact", 0.0) or 0.0)))
    h_ext = max(0.60, min(1.50, float(brief.get("home_lambda_mult", 1.0) or 1.0)))
    a_ext = max(0.60, min(1.50, float(brief.get("away_lambda_mult", 1.0) or 1.0)))
    ctx_h = pace * hm["att"] * am["def"] * hs["att"] * as_["def"] * (1.0 - h_miss) * h_ext
    ctx_a = pace * am["att"] * hm["def"] * as_["att"] * hs["def"] * (1.0 - a_miss) * a_ext

    lu_h, lu_a, lineup_note = lineup_multipliers(match)
    lh_pure_adj = max(0.10, min(6.0, lh_pure * ctx_h * lu_h))
    la_pure_adj = max(0.10, min(6.0, la_pure * ctx_a * lu_a))
    if lam_mkt is not None:
        m_lh = lam_mkt[0] * ctx_h if brief.get("source") != "default" else lam_mkt[0]
        m_la = lam_mkt[1] * ctx_a if brief.get("source") != "default" else lam_mkt[1]
        lh_final = (1.0 - w_mkt) * lh_pure_adj + w_mkt * m_lh
        la_final = (1.0 - w_mkt) * la_pure_adj + w_mkt * m_la
    else:
        lh_final, la_final = lh_pure_adj, la_pure_adj

    est_corners = max(6.0, min(14.5, base_corners * hm["corners"] * am["corners"] * hs["corners"] * as_["corners"]))
    est_cards = max(2.0, min(8.0, base_cards * hm["cards"] * am["cards"] * hs["cards"] * as_["cards"]))
    markets_pure = derive_all_markets(lh_pure_adj, la_pure_adj, rho, ht_share, est_corners, est_cards)
    markets_final = derive_all_markets(lh_final, la_final, rho, ht_share, est_corners, est_cards)

    edges, best_edge = {}, None
    if odds.get("home") and odds.get("away"):
        for code, dec in (("1", odds.get("home")), ("X", odds.get("draw")), ("2", odds.get("away"))):
            if not isinstance(dec, (int, float)) or dec <= 1.0:
                continue
            p_m, p_p = markets_final["1x2"][code], markets_pure["1x2"][code]
            p_pin = float(fair_probs.get({"1": "home", "X": "draw", "2": "away"}[code], 0.0)) if fair_probs else 0.0
            entry = {
                "odds": dec, "model_prob": p_m, "pure_prob": p_p,
                "market_fair_prob": round(p_pin, 4), "fair_odds_model": fair_odds(p_m),
                "edge_pp": round((p_m - p_pin) * 100.0, 2),
                "ev_pct": round((p_m * dec - 1.0) * 100.0, 2),
                "ev_pure_pct": round((p_p * dec - 1.0) * 100.0, 2),
            }
            edges[code] = entry
            if confidence != "LOW_MARKET_ONLY" and (best_edge is None or entry["ev_pct"] > best_edge["ev_pct"]):
                best_edge = {"market": f"MS {code}", **entry}

    mc_info = run_mc_sensitivity(lh_final, la_final, rho, f"{match['match_id']}_{lh_final:.4f}_{la_final:.4f}", n_sims=n_mc)
    p1x2 = markets_final["1x2"]
    fav = max(p1x2, key=p1x2.get)
    highlights = []
    if best_edge and best_edge["ev_pct"] >= 3.0:
        highlights.append(f"DEGER: {best_edge['market']} @{best_edge['odds']} (EV {best_edge['ev_pct']:+.1f}%)")
    highlights.append(f"MS {fav} %{p1x2[fav]*100:.1f} (Adil @{fair_odds(p1x2[fav])})")
    if markets_final["totals"]["over_2.5"] >= 0.58:
        highlights.append(f"2.5 Ust %{markets_final['totals']['over_2.5']*100:.1f}")
    elif markets_final["totals"]["under_2.5"] >= 0.58:
        highlights.append(f"2.5 Alt %{markets_final['totals']['under_2.5']*100:.1f}")
    if markets_final["btts"]["yes"] >= 0.58:
        highlights.append(f"KG Var %{markets_final['btts']['yes']*100:.1f}")
    elif markets_final["btts"]["no"] >= 0.62:
        highlights.append(f"KG Yok %{markets_final['btts']['no']*100:.1f}")

    return {
        "match_id": match.get("match_id"), "odds_event_id": match.get("odds_event_id"),
        "competition": comp, "competition_name": match.get("competition_name", comp),
        "kickoff_trt": match.get("kickoff_trt"), "kickoff_time_trt": match.get("kickoff_time_trt"),
        "home_team": home_team, "away_team": away_team, "status": match.get("status", "SCHEDULED"),
        "confidence": confidence, "sources_used": sources_used,
        "clubelo": {"home": round(elo_h, 1) if elo_h is not None else None, "away": round(elo_a, 1) if elo_a is not None else None, "home_matched": elo_h_key, "away_matched": elo_a_key},
        "context": brief,
        "referee": match.get("referee"),
        "lineups": match.get("lineups"),
        "lineup_adjustment": lineup_note,
        "lambdas": {
            "pure_home": round(lh_pure_adj, 3), "pure_away": round(la_pure_adj, 3),
            "market_home": round(lam_mkt[0], 3) if lam_mkt else None, "market_away": round(lam_mkt[1], 3) if lam_mkt else None,
            "final_home": round(lh_final, 3), "final_away": round(la_final, 3),
            "total_goals": round(lh_final + la_final, 3),
            "corners_exp": round(est_corners, 2), "cards_exp": round(est_cards, 2),
        },
        "market_odds": {"home": odds.get("home"), "draw": odds.get("draw"), "away": odds.get("away"), "fair_probs": fair_probs, "overround": odds.get("overround"), "source": odds.get("source"), "totals": totals_info},
        "edges_1x2": edges, "best_value_1x2": best_edge if (best_edge and best_edge["ev_pct"] > 0) else None,
        "highlights": highlights, "markets": markets_final, "market_count": count_leaf_markets(markets_final),
        "sensitivity": mc_info, "sim_hash": compute_sim_hash(match, brief),
        "simulated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Dixon-Coles + Monte Carlo + ClubElo/CSV/Context simulasyon motoru.")
    parser.add_argument("--force", action="store_true", help="Tum maclari bastan simule et.")
    parser.add_argument("--match", default="", help="Sadece adi iceren maci filtrele (ornek: Ajax).")
    parser.add_argument("--no-net", action="store_true", help="ClubElo ve CSV indirme yapma.")
    parser.add_argument("--mc", type=int, default=4000, help="Duyarlilik Monte Carlo tur sayisi.")
    args = parser.parse_args()

    matches_path = BASE_DIR / "matches_today.json"
    if not matches_path.exists():
        print("HATA: matches_today.json bulunamadi. Once fetch_fixtures.py calistir.")
        sys.exit(1)

    today_data = read_json(matches_path, {})
    matches = today_data.get("matches", [])
    preds_path = BASE_DIR / "predictions_today.json"
    pred_map = {p["match_id"]: p for p in read_json(preds_path, {"predictions": []}).get("predictions", []) if p.get("match_id")}
    overrides = load_context_overrides()
    elo_aliases = load_clubelo_aliases()
    now_trt = datetime.now(TRT)
    allow_net = not args.no_net

    print(f"=== SIM_ENGINE BASLADI ({now_trt.strftime('%d.%m.%Y %H:%M')} TRT | {len(matches)} mac) ===")
    clubelo_map = load_clubelo_map(now_trt.date().isoformat(), allow_net=allow_net)
    print(f"ClubElo kayit sayisi: {len(clubelo_map)} | Harici alias: {len(elo_aliases)}")

    league_csv_cache = {}
    for comp in sorted({m.get("competition", "") for m in matches if m.get("competition") in FD_LEAGUE_CODES}):
        st = load_league_csv_stats(comp, now_trt, allow_net=allow_net)
        league_csv_cache[comp] = st
        print(f"  [CSV] {comp:<4}: {st['rows']} mac yuklendi (ort gol={st['lg_hg']+st['lg_ag']:.2f})" if st else f"  [CSV] {comp:<4}: yok/erisim yok (ClubElo+piyasa)")

    sim_count = skip_count = 0
    new_preds = []
    flt = args.match.strip().lower()
    for m in matches:
        mid = m.get("match_id")
        pair = f"{m.get('home_team', '')} - {m.get('away_team', '')}"
        if flt and flt not in pair.lower() and flt not in mid.lower():
            if mid in pred_map:
                new_preds.append(pred_map[mid])
            continue
        brief = load_match_brief(m, overrides)
        cur_hash = compute_sim_hash(m, brief)
        prev = pred_map.get(mid)
        if (not args.force) and prev and prev.get("sim_hash") == cur_hash and (not m.get("needs_resim", False)):
            new_preds.append(prev)
            skip_count += 1
            continue
        pred = simulate_match(m, clubelo_map, league_csv_cache.get(m.get("competition", "")), brief, n_mc=args.mc, elo_aliases=elo_aliases)
        new_preds.append(pred)
        m["needs_resim"] = False
        m["sim_hash"] = cur_hash
        sim_count += 1

    write_json_atomic(preds_path, {
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "date_trt": today_data.get("date_trt", now_trt.date().isoformat()),
        "match_count": len(new_preds), "simulated_this_run": sim_count, "skipped_cached": skip_count,
        "clubelo_teams_loaded": len(clubelo_map), "predictions": new_preds,
    })
    write_json_atomic(matches_path, today_data)

    # Eslesmeyen takimlari raporla
    unmatched = []
    seen_un = set()
    for p in new_preds:
        ce = p.get("clubelo") or {}
        for side, tname in (("home", p.get("home_team", "")), ("away", p.get("away_team", ""))):
            if ce.get(side) is None and tname and tname not in seen_un:
                seen_un.add(tname)
                unmatched.append({
                    "team": tname,
                    "competition": p.get("competition", ""),
                    "match": f"{p.get('home_team', '')} - {p.get('away_team', '')}",
                    "candidates": top_candidates(tname, clubelo_map, k=3),
                })
    write_json_atomic(BASE_DIR / "unmatched_teams.json", {
        "generated_at_utc": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "count": len(unmatched),
        "unmatched": unmatched,
    })

    print(f"\nSimule edilen: {sim_count} | Onbellekten atlanan: {skip_count} | Toplam: {len(new_preds)} -> predictions_today.json")
    if new_preds:
        print(f"\n--- TAHMIN OZETI (Pazar/mac: {new_preds[0]['market_count']}) ---")
        for p in new_preds:
            if flt and flt not in f"{p['home_team']} - {p['away_team']}".lower():
                continue
            lm, pr = p["lambdas"], p["markets"]["1x2"]
            elo_s = f"{p['clubelo']['home']:.0f}/{p['clubelo']['away']:.0f}" if (p["clubelo"]["home"] and p["clubelo"]["away"]) else "-/-"
            bv = p.get("best_value_1x2")
            ev_s = f" | VALUE: {bv['market']} @{bv['odds']} ({bv['ev_pct']:+.1f}%)" if bv else ""
            print(f"  {p['kickoff_time_trt']} | {p['competition']:<4} | {p['home_team']} - {p['away_team']} | xG:{lm['final_home']:.2f}-{lm['final_away']:.2f} | 1X2:{pr['1']*100:.0f}/{pr['X']*100:.0f}/{pr['2']*100:.0f}% | 2.5U:{p['markets']['totals']['over_2.5']*100:.0f}% KG:{p['markets']['btts']['yes']*100:.0f}% | Elo:{elo_s} [{p['confidence']}]{ev_s}")

    if unmatched:
        print(f"\n[UYARI] ClubElo eslesmeyen takim sayisi: {len(unmatched)} -> unmatched_teams.json")
        for u in unmatched:
            cands = ", ".join(f"{c['key']} ({c['elo']:.0f})" for c in u["candidates"])
            print(f"  - {u['team']} [{u['competition']}] | adaylar: {cands}")
    else:
        print("\n[OK] Tum takimlar ClubElo ile eslesti (0 eksik).")


if __name__ == "__main__":
    main()