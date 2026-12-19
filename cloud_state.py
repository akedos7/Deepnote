"""
cloud_state.py  -  bulut calismasinin sonunda, durum depoya kaydedilmeden once calisir.

1) Guvenlik: depoya girecek HER dosyada API anahtarlarini arar. Bulursa durum kaydedilmez
   (cikis kodu 2, git add yapilmadan is durur).
   PC'de ilk yuklemeden once:  python cloud_state.py --local
   (.env'deki TUM degerleri, depoya girecek dosyalarda arar; hicbir sey silmez.)
2) Budama: ClubElo gunluk dosyalarindan yalniz son 3'u tutulur (her biri ~600 KB, depo sismesin).
"""
import os
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
KEYS = ("ODDS_API_KEY", "APIFOOTBALL_KEY", "API_FOOTBALL_KEY", "FOOTBALL_DATA_API_KEY", "GITHUB_TOKEN", "AF_PROXY")
KEEP_ELO = 3


def prune():
    files = sorted((BASE / "local_data").glob("clubelo_2*.csv"))
    for f in files[:-KEEP_ELO]:
        f.unlink()
        print("budandi:", f.name)


def candidate_files():
    if not (BASE / ".git").exists():                 # henuz depo degil: .gitignore'a gore kaba liste
        skip = {".env", "cache", "__pycache__", "data", "pipeline.log", "dashboard.html"}
        return [p for p in BASE.rglob("*") if p.is_file() and not (set(p.relative_to(BASE).parts) & skip)
                and not p.name.endswith((".env", ".tmp", ".xlsx"))]
    try:
        out = subprocess.run(["git", "ls-files", "-mo", "--exclude-standard"], cwd=BASE,
                             capture_output=True, text=True, check=True).stdout.split("\n")
        return [BASE / x for x in out if x.strip()]
    except Exception:
        return [p for p in BASE.rglob("*") if p.is_file() and ".git" not in p.parts]


def env_values():
    vals = []
    p = BASE / ".env"
    if p.exists():
        for raw in p.read_text(encoding="utf-8-sig").splitlines():
            if "=" in raw and not raw.strip().startswith("#"):
                k, v = raw.split("=", 1)
                v = v.strip().strip('"').strip("'")
                if len(v) >= 8 and k.strip().upper() not in ("GITHUB_REPO", "GITHUB_BRANCH"):
                    vals.append(v)
    return vals


def main():
    local = "--local" in sys.argv
    if not local:
        prune()
    secrets = [os.getenv(k, "") for k in KEYS if len(os.getenv(k, "")) >= 8]
    if local:
        secrets += env_values()
        gi = BASE / ".gitignore"
        ign = gi.exists() and ".env" in gi.read_text(encoding="utf-8").split()
        if (BASE / ".git").exists():
            try:
                ign = subprocess.run(["git", "check-ignore", "-q", ".env"], cwd=BASE).returncode == 0
            except Exception:
                pass
        if not ign:
            print("GUVENLIK: .env .gitignore'da degil!")
            sys.exit(2)
    elif (BASE / ".env").exists():
        print("GUVENLIK: .env dosyasi depoda olmamali; .gitignore kontrol et.")
        sys.exit(2)
    bad = []
    for f in candidate_files():
        if not f.is_file() or f.stat().st_size > 30_000_000:
            continue
        data = f.read_bytes()
        for s in secrets:
            if s.encode() in data:
                bad.append(f.relative_to(BASE).as_posix())
                break
    if bad:
        print("GUVENLIK: API anahtari iceren dosya(lar): " + ", ".join(bad) + " -> DURUM KAYDEDILMEDI.")
        sys.exit(2)
    print(f"guvenlik taramasi temiz ({len(secrets)} anahtar kontrol edildi)")


if __name__ == "__main__":
    main()
