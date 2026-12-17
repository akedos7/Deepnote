"""
odds_budget.py  -  The Odds API kredi butcesi: "ne zaman, hangi ligi cekelim?"

Plan (fetch_odds.py bunu kullanir):
  1) TOPLU CEKIM (haftada 4 sabah, 08:00 sonrasi ilk dongu):
       Cuma      -> Cuma, Cumartesi, Pazar maclari
       Pazartesi -> Pazartesi maclari
       Sali      -> Sali, Carsamba maclari (Sampiyonlar Ligi vb.)
       Persembe  -> Persembe maclari (Avrupa / Konferans Ligi vb.)
     Tek /odds cagrisi ligin TUM yaklasan maclarini getirir: lig basina 1 kredi.
  2) MAC ONCESI YENILEME (ilk 11 aciklandiktan sonra):
     Bir ligde baslamasina 5-55 dk kalan ve son 60 dk icinde orani cekilmemis
     mac varsa o lig cekilir. Ayni saat dilimindeki maclar tek krediye gelir.
       1. oncelik (UEFA, Super Lig, 5 buyuk lig): her zaman
       2./3. oncelik: gunluk pay elverirse
  3) Gunluk pay = (kalan kredi - yedek) / ay sonuna kalan gun.
     Krediler her ayin 1'inde sifirlanir (The Odds API SSS). Farkliysa .env: ODDS_RESET_DAY=..
     Kalan kredi yedegin altina inerse yalnizca 1. oncelik cekilir.
"""
import calendar
import os
from datetime import datetime, timedelta, timezone

TRT = timezone(timedelta(hours=3))

BATCH_PLAN = {4: [4, 5, 6], 0: [0], 1: [1, 2], 3: [3]}   # haftanin gunu (Pzt=0) -> kapsadigi gunler
BATCH_HOUR = 8
NEAR_OPEN_MIN = 55          # ilk 11 genelde ~60 dk once aciklanir; 55 dk kala yenile
NEAR_CLOSE_MIN = 5          # 5 dk'dan az kaldiysa artik cekme
FRESH_MIN = 60              # mac saatinden en fazla 60 dk once cekilmis oran "taze" sayilir
CLUSTER_MIN = 45            # bir yenileme, ilk mactan 45 dk sonra baslayanlari da kapsar
RESERVE = 40                # /scores ve acil durum icin dokunulmayan kredi
DEFAULT_QUOTA = 500

PRIORITY = {
    "soccer_uefa_champs_league": 1, "soccer_uefa_europa_league": 1,
    "soccer_uefa_europa_conference_league": 1, "soccer_turkey_super_league": 1,
    "soccer_epl": 1, "soccer_spain_la_liga": 1, "soccer_germany_bundesliga": 1,
    "soccer_italy_serie_a": 1, "soccer_france_ligue_one": 1,
    "soccer_efl_champ": 2, "soccer_spain_segunda_division": 2, "soccer_germany_bundesliga2": 2,
    "soccer_italy_serie_b": 2, "soccer_england_efl_cup": 2, "soccer_spain_copa_del_rey": 2,
    "soccer_germany_dfb_pokal": 2, "soccer_france_coupe_de_france": 2,
    "soccer_england_league1": 3, "soccer_england_league2": 3, "soccer_germany_liga3": 3,
}


def prio(sk):
    return PRIORITY.get(sk, 2)


def _p(s):
    if not s:
        return None
    try:
        d = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return d if d.tzinfo else d.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def days_to_reset(now, reset_day=None):
    reset_day = reset_day or int(os.getenv("ODDS_RESET_DAY", "1") or 1)
    t = now.astimezone(TRT).date()
    y, m = t.year, t.month
    cand = datetime(y, m, min(reset_day, calendar.monthrange(y, m)[1])).date()
    if cand <= t:
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
        cand = datetime(y, m, min(reset_day, calendar.monthrange(y, m)[1])).date()
    return max(1, (cand - t).days)


def p1_slots_left_today(today_matches, now):
    """Bugun kalan 1. oncelik mac-oncesi yenileme sayisi (saat dilimi kumeleri)."""
    by = {}
    for m in today_matches:
        ko = _p(m.get("kickoff_utc"))
        if ko and ko > now + timedelta(minutes=NEAR_CLOSE_MIN) and prio(m["sport_key"]) == 1:
            by.setdefault(m["sport_key"], []).append(ko)
    n = 0
    for kos in by.values():
        start = None
        for k in sorted(kos):
            if start is None or k > start + timedelta(minutes=CLUSTER_MIN):
                n += 1
                start = k
    return n


def budget_info(state, now):
    rem = state.get("last_remaining")
    try:
        rem = int(rem) if rem is not None else None
    except (TypeError, ValueError):
        rem = None
    known = rem is not None
    r = rem if known else DEFAULT_QUOTA
    dleft = days_to_reset(now)
    today = now.astimezone(TRT).date().isoformat()
    return {"remaining": rem, "known": known, "days_to_reset": dleft,
            "daily_allowance": round(max(0.0, r - RESERVE) / dleft, 1),
            "spent_today": int((state.get("spent_by_day") or {}).get(today, 0)),
            "lean_mode": known and r <= RESERVE, "today": today}


def plan(today_matches, upcoming_matches, state, now, cost_per_call=1, force=False):
    """
    today_matches:    bugunun maclari  [{sport_key, kickoff_utc, odds:{updated_at}}]
    upcoming_matches: onumuzdeki ~7 gunun maclari (fixtures_master) - toplu cekim icin
    Doner: due=[(sk, sebep)], skipped=[(sk, sebep)], info{}
    """
    info = budget_info(state, now)
    now_trt = now.astimezone(TRT)
    due, skipped, taken = [], [], set()

    if force:
        lgs = sorted({m["sport_key"] for m in upcoming_matches + today_matches
                      if (_p(m.get("kickoff_utc")) or now) > now})
        return [(sk, "force") for sk in lgs], [], info

    # 1) TOPLU CEKIM
    wd = now_trt.weekday()
    batch_key = info["today"]
    if wd in BATCH_PLAN and now_trt.hour >= BATCH_HOUR and state.get("batch_done") != batch_key:
        target_dates = {(now_trt + timedelta(days=(d - wd) % 7)).date().isoformat() for d in BATCH_PLAN[wd]}
        lgs = set()
        for m in upcoming_matches + today_matches:
            ko = _p(m.get("kickoff_utc"))
            if ko and ko > now and ko.astimezone(TRT).date().isoformat() in target_dates:
                lgs.add(m["sport_key"])
        for sk in sorted(lgs, key=lambda s: (prio(s), s)):
            if info["lean_mode"] and prio(sk) > 1:
                skipped.append((sk, "toplu: kredi az, sadece 1. oncelik"))
                continue
            due.append((sk, f"TOPLU ({', '.join(sorted(d[5:] for d in target_dates))})"))
            taken.add(sk)
        info["batch_now"] = True

    # 2) MAC ONCESI YENILEME (ilk 11 sonrasi)
    need = {}
    for m in today_matches:
        ko = _p(m.get("kickoff_utc"))
        if not ko:
            continue
        to_ko = (ko - now).total_seconds() / 60
        upd = _p((m.get("odds") or {}).get("updated_at"))
        if NEAR_CLOSE_MIN < to_ko <= NEAR_OPEN_MIN and (upd is None or upd < ko - timedelta(minutes=FRESH_MIN)):
            need.setdefault(m["sport_key"], to_ko)
            need[m["sport_key"]] = min(need[m["sport_key"]], to_ko)

    spend = len(due) * cost_per_call
    p1_future = p1_slots_left_today(today_matches, now) * cost_per_call
    for sk, to_ko in sorted(need.items(), key=lambda x: (prio(x[0]), x[1])):
        if sk in taken:
            continue
        why = f"MAC ONCESI ({to_ko:.0f} dk sonra mac, ilk 11 sonrasi oran)"
        if prio(sk) == 1:
            due.append((sk, why))
            spend += cost_per_call
            continue
        if info["lean_mode"]:
            skipped.append((sk, "kredi az, sadece 1. oncelik"))
            continue
        room = info["daily_allowance"] - info["spent_today"] - spend - p1_future
        if room >= cost_per_call:
            due.append((sk, why + f" [{prio(sk)}. oncelik, butce uygun]"))
            spend += cost_per_call
        else:
            skipped.append((sk, f"{prio(sk)}. oncelik, gunluk pay yetmiyor (toplu oranla devam)"))
    info["planned_cost"] = spend
    return due, skipped, info
