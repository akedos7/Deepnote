"""
log_predictions.py  -  Mac oncesi tahmin defteri (degistirilemez kayit)

Ne yapar?
  Her calistiginda predictions_today.json + matches_today.json dosyalarina bakar.
  Baslamasina <= WINDOW_MIN dakika kalan ve daha once kaydedilmemis her mac icin
  o anki model olasiliklarini ve piyasa (adil) olasiliklarini
  history/predictions_log.jsonl dosyasina BIR KEZ yazar. Kayit sonradan
  degistirilmez; ayni mac ikinci kez yazilmaz.

Ne zaman kaydedilir? (defter degistirilemez, o yuzden en iyi ana kadar bekler)
  - Maca <= 55 dk kala, mac oncesi oran yenilemesi (ilk 11 sonrasi) GELDIKTEN ve
    ilk 11 islendikten (ya da ilk 11 alinamadigi kesinlestikten) SONRA.
  - Bunlar gelmezse en gec maca 20 dk kala eldekiyle kaydedilir ve
    "odds_fresh": false ve lineup_status ile isaretlenir.
  - Simulasyon ve oran zamani mac saatinden ONCE olmali (canli oran kaydedilmez).
  - Pencere tamamen kacirildiysa ama son tahmin mac oncesine aitse "late_log": true.

Kullanim:
  python log_predictions.py            (run_cycle bunu her dongude cagirir)
  python log_predictions.py --window 90
"""
import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
HIST_DIR = BASE_DIR / "history"
LOG_FILE = HIST_DIR / "predictions_log.jsonl"
TRT = timezone(timedelta(hours=3))
WINDOW_MIN = 55          # mac baslamasina en fazla bu kadar dk kala kaydet
FORCE_MIN = 20           # bu kadar dk kaldiysa beklemeden kaydet
FRESH_ODDS_MIN = 60      # oran mac saatinden en fazla bu kadar once cekildiyse "taze"
LATE_MAX_MIN = 180       # pencere kacirildiysa, mac basladiktan en fazla bu kadar sonra "late" kayit dene
SCHEMA = 1


def parse_utc(s):
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(str(s).replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def parse_trt(s):
    try:
        return datetime.strptime(s, "%Y-%m-%d %H:%M").replace(tzinfo=TRT).astimezone(timezone.utc)
    except (TypeError, ValueError):
        return None


def read_json(path, default):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))


def logged_ids():
    ids = set()
    if LOG_FILE.exists():
        for ln in LOG_FILE.read_text(encoding="utf-8").splitlines():
            ln = ln.strip()
            if not ln:
                continue
            try:
                ids.add(json.loads(ln)["match_id"])
            except (ValueError, KeyError):
                continue
    return ids


def flat_probs(mk):
    """Tum pazar sozlugunden puanlanabilir olasiliklari duz bir sozluge cikarir."""
    if not mk:
        return None
    g = lambda *ks: _dig(mk, ks)
    out = {
        "1": g("1x2", "1"), "X": g("1x2", "X"), "2": g("1x2", "2"),
        "o15": g("totals", "over_1.5"), "o25": g("totals", "over_2.5"), "o35": g("totals", "over_3.5"),
        "btts": g("btts", "yes"),
        "ht1": g("ht_1x2", "1"), "htX": g("ht_1x2", "X"), "ht2": g("ht_1x2", "2"),
        "c95": g("corners", "over_9.5"), "k45": g("cards", "over_4.5"),
    }
    return {k: v for k, v in out.items() if isinstance(v, (int, float))}


def _dig(d, ks):
    for k in ks:
        if not isinstance(d, dict) or k not in d:
            return None
        d = d[k]
    return d


def pure_markets(pred):
    """Piyasasiz (saf model) pazarlari sim_engine'in kendi fonksiyonuyla yeniden hesaplar."""
    try:
        sys.path.insert(0, str(BASE_DIR))
        import sim_engine as se
    except Exception:
        return None
    lam = pred.get("lambdas") or {}
    ph, pa = lam.get("pure_home"), lam.get("pure_away")
    if ph is None or pa is None:
        return None
    lg = se.LEAGUE_DEFAULTS.get(pred.get("competition", ""), se.DEFAULT_LEAGUE)
    try:
        return se.derive_all_markets(ph, pa, lg["rho"], lg["ht_share"],
                                     lam.get("corners_exp") or lg["avg_corners"],
                                     lam.get("cards_exp") or lg["avg_cards"])
    except Exception:
        return None


def market_probs(odds):
    fp = (odds or {}).get("fair_probs") or {}
    out = {}
    for src, dst in (("home", "1"), ("draw", "X"), ("away", "2")):
        if isinstance(fp.get(src), (int, float)):
            out[dst] = fp[src]
    tot = (odds or {}).get("totals") or {}
    if tot.get("fair_over") is not None and tot.get("line") is not None:
        ln = float(tot["line"])
        key = {1.5: "o15", 2.5: "o25", 3.5: "o35"}.get(ln)
        if key:
            out[key] = tot["fair_over"]
    return out or None


def build_record(pred, match, kickoff, now, late, pro=None):
    odds = (match or {}).get("odds") or {}
    sim_at = parse_utc(pred.get("simulated_at_utc"))
    odds_at = parse_utc(odds.get("updated_at"))
    mins = lambda t: round((kickoff - t).total_seconds() / 60.0, 1) if t else None
    bv = pred.get("best_value_1x2")
    pure = pure_markets(pred)
    pure_flat = flat_probs(pure) or {}
    # 1X2 saf olasiliklari sim_engine'in kendi hesabindan (edges) varsa onu kullan
    for k in ("1", "X", "2"):
        pp = _dig(pred, ("edges_1x2", k, "pure_prob"))
        if isinstance(pp, (int, float)):
            pure_flat[k] = pp
    return {
        "schema": SCHEMA,
        "match_id": pred["match_id"],
        "odds_event_id": pred.get("odds_event_id") or (match or {}).get("odds_event_id"),
        "sport_key": (match or {}).get("sport_key"),
        "competition": pred.get("competition"),
        "home": pred.get("home_team"), "away": pred.get("away_team"),
        "kickoff_utc": kickoff.isoformat().replace("+00:00", "Z"),
        "logged_at_utc": now.isoformat().replace("+00:00", "Z"),
        "late_log": late,
        "simulated_at_utc": pred.get("simulated_at_utc"),
        "odds_updated_at_utc": odds.get("updated_at"),
        "lead_min_log": mins(now), "lead_min_sim": mins(sim_at), "lead_min_odds": mins(odds_at),
        "odds_fresh": bool(odds_at and odds_at >= kickoff - timedelta(minutes=FRESH_ODDS_MIN)),
        "lineup_status": (match or {}).get("lineup_status"),
        "lineups": (match or {}).get("lineups"),
        "referee": (match or {}).get("referee"),
        "lineup_adjustment": pred.get("lineup_adjustment"),
        "confidence": pred.get("confidence"),
        "sources_used": pred.get("sources_used"),
        "context_source": (pred.get("context") or {}).get("source"),
        "lambdas": pred.get("lambdas"),
        "model": flat_probs(pred.get("markets")),
        "pure": pure_flat or None,
        "market": market_probs(pred.get("market_odds") or odds),
        "odds": {"1": odds.get("home"), "X": odds.get("draw"), "2": odds.get("away")},
        "odds_source": odds.get("source"), "bookmakers": odds.get("bookmaker_count"),
        "overround": odds.get("overround"),
        "value_pick": ({"market": bv.get("market"), "odds": bv.get("odds"), "ev_pct": bv.get("ev_pct"),
                        "model_prob": bv.get("model_prob")} if bv else None),
        "sim_hash": pred.get("sim_hash"),
        "pro": (pro or {}).get("p"),
        "pro_iddaa": ({x["id"]: x["p"] for x in pro.get("iddaa") or []} if pro else None),
        "pro_info": ({k: pro.get(k) for k in ("lambdas", "referee", "referee_card_mult", "model_source", "simulated_at_utc", "data_level")}
                     if pro else None),
        "markets_full": pred.get("markets"),
    }


def main():
    ap = argparse.ArgumentParser(description="Mac oncesi tahminleri degistirilemez deftere yazar.")
    ap.add_argument("--window", type=int, default=WINDOW_MIN, help="Baslamaya kac dk kala kaydedilsin (vars. 60).")
    ap.add_argument("--now", default="", help="Test icin UTC zaman (ISO).")
    args = ap.parse_args()

    now = parse_utc(args.now) if args.now else datetime.now(timezone.utc)
    preds = read_json(BASE_DIR / "predictions_today.json", {}).get("predictions", [])
    matches = {m.get("match_id"): m for m in read_json(BASE_DIR / "matches_today.json", {}).get("matches", [])}
    done = logged_ids()
    pro_by = {}
    pp = read_json(BASE_DIR / "predictions_pro.json", {})
    for q in pp.get("predictions", []):
        t = parse_utc(q.get("simulated_at_utc"))
        if q.get("degraded"):                    # lig verisi yuklenemeden uretilmis PRO deftere girmez
            continue
        if t and q.get("kickoff_utc") and t < parse_utc(q["kickoff_utc"]):     # yalniz mac oncesi pro tahmini
            pro_by[q["match_id"]] = q
    HIST_DIR.mkdir(parents=True, exist_ok=True)

    new_lines, skipped = [], []
    for p in preds:
        mid = p.get("match_id")
        if not mid or mid in done:
            continue
        m = matches.get(mid)
        kickoff = parse_utc((m or {}).get("kickoff_utc")) or parse_trt(p.get("kickoff_trt"))
        if kickoff is None:
            skipped.append((mid, "baslama saati yok"))
            continue
        to_ko = (kickoff - now).total_seconds() / 60.0
        if to_ko > args.window:
            continue                                  # henuz erken, sonraki dongu
        late = to_ko <= 0
        if late and -to_ko > LATE_MAX_MIN:
            skipped.append((mid, "pencere kacti, cok gec"))
            continue
        sim_at = parse_utc(p.get("simulated_at_utc"))
        odds_at = parse_utc(((m or {}).get("odds") or {}).get("updated_at"))
        if sim_at is None or sim_at >= kickoff:
            skipped.append((mid, "simulasyon mac basladiktan sonra yapilmis"))
            continue
        if odds_at is not None and odds_at >= kickoff:
            skipped.append((mid, "oranlar mac basladiktan sonra cekilmis (canli oran)"))
            continue
        if not p.get("markets"):
            skipped.append((mid, "tahmin bos"))
            continue
        if not late and to_ko > FORCE_MIN:
            odds_fresh = odds_at is not None and odds_at >= kickoff - timedelta(minutes=FRESH_ODDS_MIN)
            lu_status = (m or {}).get("lineup_status")
            lu_waiting = bool((m or {}).get("af")) and lu_status not in ("done", "unavailable", "skipped_quota")
            if not odds_fresh or lu_waiting:
                continue                              # yenileme / ilk 11 bekleniyor, sonraki dongu
            if sim_at < odds_at:
                continue                              # tahmin yeni oranla henuz yeniden hesaplanmadi
        new_lines.append(build_record(p, m, kickoff, now, late, pro_by.get(mid)))

    if new_lines:
        with LOG_FILE.open("a", encoding="utf-8") as f:
            for rec in new_lines:
                f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())

    print(f"=== TAHMIN DEFTERI ({now.astimezone(TRT).strftime('%d.%m.%Y %H:%M')} TRT) ===")
    print(f"Yeni kayit: {len(new_lines)} | Defterdeki toplam: {len(done) + len(new_lines)} -> {LOG_FILE.name}")
    for r in new_lines:
        mdl = r["model"] or {}
        tag = (" [GEC KAYIT]" if r["late_log"] else "") + ("" if r["odds_fresh"] else " [ESKI ORAN]") + \
              (" [ilk 11 var]" if r["lineup_status"] == "done" else "") + \
              (f" | PRO {r['pro'].get('1', 0)*100:.0f}/{r['pro'].get('X', 0)*100:.0f}/{r['pro'].get('2', 0)*100:.0f}%" if r["pro"] else "")
        print(f"  + {r['competition']:<4} {r['home']} - {r['away']} | baslamaya {r['lead_min_log']:.0f} dk"
              f" | oran {r['lead_min_odds'] if r['lead_min_odds'] is not None else '-'} dk once"
              f" | 1X2 {mdl.get('1', 0)*100:.0f}/{mdl.get('X', 0)*100:.0f}/{mdl.get('2', 0)*100:.0f}%{tag}")
    for mid, why in skipped:
        print(f"  - ATLANDI {mid}: {why}")


if __name__ == "__main__":
    main()
