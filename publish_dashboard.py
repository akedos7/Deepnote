"""
publish_dashboard.py  -  dashboard'u GitHub Pages'e gonderir (telefondan PWA olarak acmak icin)

GONDERILEN: yalniz dashboard.html (index.html olarak), manifest.webmanifest, sw.js, icon.svg, .nojekyll
            ve data/<gun>.json (gecmis gunlerin panel verisi; yalniz degisenler)
GONDERILMEYEN: kod, .env, API anahtarlari, gecmis dosyalari. Kod depoya hic gitmez.
GUVENLIK: Gondermeden once .env'deki her degeri dosyalarda arar; bulursa HICBIR SEY gondermez.

Git kurulumu gerekmez (GitHub dosya API'si kullanilir).

Kurulum (bir kez) - NASIL.txt'de adim adim var:
  1) GitHub'da bos, PUBLIC bir depo ac (ornek: deepnote-panel). Sadece dashboard icin.
  2) Settings -> Pages -> Source: Deploy from a branch -> main / (root) -> Save
  3) Fine-grained token: yalniz bu depo, Permissions -> Contents: Read and write
  4) .env:  GITHUB_TOKEN=...   GITHUB_REPO=kullaniciadi/deepnote-panel
Adres: https://kullaniciadi.github.io/deepnote-panel/

Kullanim: python publish_dashboard.py [--force]
run_cycle her dongude cagirir; en fazla PUBLISH_EVERY_MIN dakikada bir gonderir (vars. 15).
"""
import argparse
import base64
import hashlib
import json
import os
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

BASE_DIR = Path(__file__).resolve().parent
STATE = BASE_DIR / "history" / "publish_state.json"
SECRET_ENV = ("ODDS_API_KEY", "APIFOOTBALL_KEY", "API_FOOTBALL_KEY", "FOOTBALL_DATA_API_KEY", "GITHUB_TOKEN", "AF_PROXY")
FILES = [("dashboard.html", "index.html"), ("manifest.webmanifest", "manifest.webmanifest"),
         ("sw.js", "sw.js"), ("icon.svg", "icon.svg"), (None, ".nojekyll")]


def load_env():
    env = {}
    p = BASE_DIR / ".env"
    if p.exists():
        for raw in p.read_text(encoding="utf-8-sig").splitlines():
            line = raw.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    for k, v in env.items():
        os.environ.setdefault(k, v)
    return env


def blob_sha(data):
    return hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()


def gh(method, url, token, body=None):
    req = urllib.request.Request(url, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                                          "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "deepnote-publisher",
                                          "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read().decode() or "{}")
        except ValueError:
            return e.code, {}
    except Exception as e:
        return None, {"message": str(e)}


API_ROOT = os.getenv("GITHUB_API_URL_OVERRIDE", "https://api.github.com")       # yalniz test icin


def push_one_commit(repo, branch, token, changed, removed, message):
    """Tum degisen dosyalari TEK commit olarak gonderir (GitHub Pages saatte 10 yayin siniri icin).
    Depo bossa ilk dosyalari tek tek gonderir (dal henuz yok)."""
    api = f"{API_ROOT}/repos/{repo}"
    st, ref = gh("GET", f"{api}/git/ref/heads/{branch}", token)
    if st == 401:
        return False, "token gecersiz ya da suresi dolmus (401)"
    if st in (403,):
        return False, f"izin yok (403): {ref.get('message')} - token'da bu depo ve 'Contents: Read and write' olmali"
    if st != 200:                                    # bos depo: dal yok -> ilk kurulum icin dosya dosya
        for dst, data in changed.items():
            s2, r2 = gh("PUT", f"{api}/contents/{dst}", token, {"message": message, "branch": branch,
                                                                 "content": base64.b64encode(data).decode()})
            if s2 not in (200, 201):
                return False, f"{dst}: {s2} {r2.get('message')}"
        return True, "ilk gonderim"
    head = ref["object"]["sha"]
    st, cm = gh("GET", f"{api}/git/commits/{head}", token)
    if st != 200:
        return False, f"son commit okunamadi ({st})"
    entries = []
    for dst, data in changed.items():
        st, bl = gh("POST", f"{api}/git/blobs", token, {"content": base64.b64encode(data).decode(), "encoding": "base64"})
        if st != 201:
            return False, f"{dst} blob olusturulamadi ({st}: {bl.get('message')})"
        entries.append({"path": dst, "mode": "100644", "type": "blob", "sha": bl["sha"]})
    entries += [{"path": dst, "mode": "100644", "type": "blob", "sha": None} for dst in removed]
    st, tr = gh("POST", f"{api}/git/trees", token, {"base_tree": cm["tree"]["sha"], "tree": entries})
    if st != 201:
        return False, f"agac olusturulamadi ({st}: {tr.get('message')})"
    st, nc = gh("POST", f"{api}/git/commits", token, {"message": message, "tree": tr["sha"], "parents": [head]})
    if st != 201:
        return False, f"commit olusturulamadi ({st}: {nc.get('message')})"
    st, up = gh("PATCH", f"{api}/git/refs/heads/{branch}", token, {"sha": nc["sha"]})
    if st != 200:
        return False, f"dal guncellenemedi ({st}: {up.get('message')})"
    return True, "tek commit"


def main():
    ap = argparse.ArgumentParser(description="dashboard'u GitHub Pages'e gonder")
    ap.add_argument("--force", action="store_true", help="Sure sinirini yoksay")
    args = ap.parse_args()
    env = load_env()
    token, repo = os.getenv("GITHUB_TOKEN", "").strip(), os.getenv("GITHUB_REPO", "").strip()
    branch = os.getenv("GITHUB_BRANCH", "main").strip() or "main"
    every = int(os.getenv("PUBLISH_EVERY_MIN", "15") or 15)
    if not token or not repo or "/" not in repo:
        print("publish_dashboard: GITHUB_TOKEN / GITHUB_REPO yok (.env), yayin atlandi.")
        return
    state = json.loads(STATE.read_text(encoding="utf-8")) if STATE.exists() else {}
    now = datetime.now(timezone.utc)
    last = state.get("last_push_utc")
    if last and not args.force and (now - datetime.fromisoformat(last)).total_seconds() < every * 60:
        print(f"publish_dashboard: son gonderim {int((now - datetime.fromisoformat(last)).total_seconds() // 60)} dk once,"
              f" atlandi (her {every} dk).")
        return

    # guvenlik taramasi: .env'deki hicbir deger gonderilecek dosyalarda olmamali
    secrets = [v for k, v in env.items() if len(v) >= 8 and k.upper() not in ("GITHUB_REPO", "GITHUB_BRANCH")]
    secrets += [os.getenv(k, "") for k in SECRET_ENV if len(os.getenv(k, "")) >= 8]   # bulutta .env yok, ortam degiskeni var
    payload = {}
    files = list(FILES) + [(f"data/{f.name}", f"data/{f.name}") for f in sorted((BASE_DIR / "data").glob("*.json"))]
    for src, dst in files:
        data = b"" if src is None else (BASE_DIR / src).read_bytes() if (BASE_DIR / src).exists() else None
        if data is None:
            print(f"publish_dashboard: {src} yok (once build_dashboard.py), yayin atlandi.")
            return
        text = data.decode("utf-8", errors="ignore")
        leak = [s[:4] + "..." for s in secrets if s in text]
        if leak:
            print(f"GUVENLIK: {src} icinde .env degeri bulundu ({', '.join(leak)}). HICBIR DOSYA GONDERILMEDI.")
            sys.exit(2)
        payload[dst] = data

    shas = state.setdefault("sha", {})
    changed = {dst: data for dst, data in payload.items() if shas.get(dst) != blob_sha(data)}
    removed = [k for k in shas if k.startswith("data/") and k not in payload]      # 60 gunden eski gunler
    kept = len(payload) - len(changed)
    sent = []
    if changed or removed:
        ok, msg = push_one_commit(repo, branch, token, changed, removed,
                                  f"panel {now.strftime('%Y-%m-%d %H:%M')} UTC ({len(changed)} dosya)")
        if ok:
            for dst, data in changed.items():
                shas[dst] = blob_sha(data)
            for dst in removed:
                shas.pop(dst, None)
            sent = list(changed)
        else:
            print(f"publish_dashboard: gonderilemedi: {msg}")
    if sent:
        state["last_push_utc"] = now.isoformat()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
    owner, name = repo.split("/", 1)
    url = f"https://{owner}.github.io/" if name.lower() == f"{owner.lower()}.github.io" else f"https://{owner}.github.io/{name}/"
    print(f"publish_dashboard: tek commit, gonderilen {len(sent)} ({', '.join(sent[:6]) or '-'}{' ...' if len(sent) > 6 else ''}) | degismeyen {kept} | adres: {url}")


if __name__ == "__main__":
    main()
