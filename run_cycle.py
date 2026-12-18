import argparse
import json
import os
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
TRT = timezone(timedelta(hours=3))
LOCK_PATH = BASE_DIR / "run_cycle.lock"
LOG_PATH = BASE_DIR / "pipeline.log"
LOCK_STALE_SEC = 14 * 60   # Gorev Zamanlayici: run_cycle 15 dakikada bir


def log(msg: str) -> None:
    ts = datetime.now(TRT).strftime("%Y-%m-%d %H:%M:%S TRT")
    line = f"[{ts}] {msg}"
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(line + "\n")
    if sys.stdout is not None:
        try:
            print(line)
        except Exception:
            pass


def acquire_lock() -> bool:
    if LOCK_PATH.exists():
        age = time.time() - LOCK_PATH.stat().st_mtime
        if age < LOCK_STALE_SEC:
            log(f"ATLANDI: Onceki calisma suruyor (lock yasi: {int(age)} sn).")
            return False
        log(f"UYARI: Eski lock dosyasi temizlendi ({int(age)} sn).")
    LOCK_PATH.write_text(str(os.getpid()), encoding="utf-8")
    return True


def release_lock() -> None:
    try:
        if LOCK_PATH.exists():
            LOCK_PATH.unlink()
    except OSError:
        pass


def get_console_python() -> str:
    exe = Path(sys.executable)
    if exe.name.lower() == "pythonw.exe":
        cand = exe.with_name("python.exe")
        if cand.exists():
            return str(cand)
    return str(exe)


def run_step(name: str, script_name: str, extra_args: list[str] | None = None) -> tuple[bool, str]:
    script_path = BASE_DIR / script_name
    if not script_path.exists():
        log(f"HATA: {script_name} bulunamadi ({script_path}).")
        return False, ""

    cmd = [get_console_python(), str(script_path)] + (extra_args or [])
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    creationflags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0

    log(f"BASLADI: {name} -> {' '.join(cmd)}")
    proc = subprocess.run(
        cmd, cwd=str(BASE_DIR), env=env, capture_output=True, text=True,
        encoding="utf-8", errors="replace", timeout=300, creationflags=creationflags,
    )
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    if out:
        for ln in out.splitlines():
            log(f"  [{script_name}] {ln}")
    if err:
        for ln in err.splitlines():
            log(f"  [{script_name} ERR] {ln}")
    ok = proc.returncode == 0
    log(f"{'TAMAM' if ok else 'HATA'}: {name} (rc={proc.returncode})")
    return ok, out


def check_matches_status() -> tuple[bool, int, int, str]:
    matches_path = BASE_DIR / "matches_today.json"
    today_str = datetime.now(TRT).date().isoformat()
    if not matches_path.exists():
        return True, 0, 0, today_str
    try:
        data = json.loads(matches_path.read_text(encoding="utf-8-sig"))
    except Exception as e:
        log(f"UYARI: matches_today.json okunamadi ({e}); yeniden cekilecek.")
        return True, 0, 0, today_str
    file_date = data.get("date_trt", "")
    matches = data.get("matches", [])
    scheduled = [m for m in matches if m.get("status") == "SCHEDULED"]
    resim_needed = [m for m in scheduled if m.get("needs_resim", True)]
    return (file_date != today_str), len(scheduled), len(resim_needed), file_date


def main() -> None:
    parser = argparse.ArgumentParser(description="Gunluk fikstur + akilli oran + simulasyon orkestratoru.")
    parser.add_argument("--refresh-fixtures", action="store_true", help="Gunu beklemeden fiksturu yenile (0 kredi).")
    parser.add_argument("--force-odds", action="store_true", help="Akilli esigi yoksay, oranlari zorla cek.")
    parser.add_argument("--force-sim", action="store_true", help="Hash kontrolunu atlayip tum maclari simule et.")
    parser.add_argument("--markets", default="h2h", help="The Odds API market parametresi.")
    parser.add_argument("--dry-run", action="store_true", help="Oran cekimini dry-run calistir (0 kredi).")
    args = parser.parse_args()

    if not acquire_lock():
        return
    try:
        log("=== RUN_CYCLE BASLADI ===")
        need_fixtures, _, _, file_date = check_matches_status()
        today_str = datetime.now(TRT).date().isoformat()
        if args.refresh_fixtures or need_fixtures:
            log(f"Fikstur guncelleniyor (dosya={file_date or 'yok'}, bugun={today_str}).")
            ok_fix, _ = run_step("Fikstur cekimi", "fetch_fixtures.py")
            if not ok_fix:
                log("UYARI: Fikstur guncellemesi basarisiz, mevcut veriyle devam denenecek.")

        odds_args = ["--markets", args.markets]
        if args.force_odds: odds_args.append("--force")
        if args.dry_run: odds_args.append("--dry-run")
        run_step("Oran guncelleme", "fetch_odds.py", odds_args)

        # Ilk 11 + hakem + oyuncu veritabani (API-Football, APIFOOTBALL_KEY yoksa kendini atlar)
        if (BASE_DIR / "fetch_lineups.py").exists() and not args.dry_run:
            run_step("Ilk 11 / hakem", "fetch_lineups.py")
        # Gecmis hakem + kadro verisi: yalniz artan API-Football kotasiyla (bugunun ihtiyaci ayrilir)
        if (BASE_DIR / "fetch_history.py").exists() and not args.dry_run:
            run_step("Gecmis hakem/kadro", "fetch_history.py")
        # Understat xG/PPDA (5 buyuk lig): gecmis sezonlar bir kez, bu sezon 12 saatte bir; sezon basina 1 istek
        if (BASE_DIR / "fetch_understat.py").exists() and not args.dry_run:
            run_step("Understat", "fetch_understat.py")

        _, scheduled_cnt, resim_cnt, _ = check_matches_status()
        sim_path = BASE_DIR / "sim_engine.py"
        preds_exists = (BASE_DIR / "predictions_today.json").exists()
        if sim_path.exists():
            sim_args = []
            if args.force_sim: sim_args.append("--force")
            if args.dry_run: sim_args.append("--no-net")
            log(f"SIM_ENGINE TETIKLENIYOR (baslamamis={scheduled_cnt}, resim_bekleyen={resim_cnt}, preds_var={preds_exists})")
            run_step("Simulasyon motoru", "sim_engine.py", sim_args)
        else:
            log(f"UYARI: sim_engine.py bulunamadi (baslamamis={scheduled_cnt}, resim_bekleyen={resim_cnt}).")

        # Motor 2 (PRO): match_simulator_pro.py klasordeyse; yalniz yeni/degisen maclari hesaplar
        if (BASE_DIR / "pro_bridge.py").exists() and (BASE_DIR / "match_simulator_pro.py").exists():
            run_step("PRO motor", "pro_bridge.py")

        # Tahmin defteri: baslamasina <=60 dk kalan maclari bir kez, degistirilemez sekilde kaydeder (0 kredi)
        if (BASE_DIR / "log_predictions.py").exists():
            run_step("Tahmin defteri", "log_predictions.py")
        # Puanlama: 12 saatte bir sonuclari toplar ve karneyi gunceller (kupa/UEFA icin lig basina 2 kredi)
        if (BASE_DIR / "grade_results.py").exists():
            run_step("Sonuc puanlama", "grade_results.py", ["--auto"] + (["--no-net"] if args.dry_run else []))
        # Geriye donuk test: gunde bir kez ya da yeni veri gelince (~30 sn, istek harcamaz)
        if (BASE_DIR / "backtest.py").exists():
            run_step("Geriye donuk test", "backtest.py", ["--auto"])
        if (BASE_DIR / "build_dashboard.py").exists():
            run_step("Dashboard", "build_dashboard.py")
        # GitHub Pages yayini (GITHUB_TOKEN / GITHUB_REPO yoksa kendini atlar; kod ve anahtar gonderilmez)
        if (BASE_DIR / "publish_dashboard.py").exists() and not args.dry_run:
            run_step("Yayin", "publish_dashboard.py")
        log("=== RUN_CYCLE BITTI ===\n")
    except Exception as e:
        log(f"BEKLENMEYEN HATA: {e}")
    finally:
        release_lock()


if __name__ == "__main__":
    main()