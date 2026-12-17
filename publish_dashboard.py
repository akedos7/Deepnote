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
SECRET_ENV = ("ODDS_API_KEY", "APIFOOTBALL_KEY", "API_FOOTBALL_KEY", "FOOTBALL_DATA_API_KEY", "GITHUB_TOKEN")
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

    api = f"https://api.github.com/repos/{repo}/contents"
    sent, kept = [], 0
    shas = state.setdefault("sha", {})
    for dst, data in payload.items():
        local = blob_sha(data)
        if shas.get(dst) == local:
            kept += 1
            continue
        body = {"message": f"dashboard {now.strftime('%Y-%m-%d %H:%M')} UTC", "branch": branch,
                "content": base64.b64encode(data).decode()}
        if shas.get(dst):
            body["sha"] = shas[dst]
        st, res = gh("PUT", f"{api}/{dst}", token, body)
        if st in (409, 422) or (st == 404 and "sha" in body):        # uzak dosya bizim bildigimizden farkli
            st2, cur = gh("GET", f"{api}/{dst}?ref={branch}", token)
            body.pop("sha", None)
            if st2 == 200 and cur.get("sha"):
                body["sha"] = cur["sha"]
            st, res = gh("PUT", f"{api}/{dst}", token, body)
        if st in (200, 201):
            shas[dst] = (res.get("content") or {}).get("sha", local)
            sent.append(dst)
        elif st == 401:
            print("publish_dashboard: token gecersiz ya da suresi dolmus (401).")
            break
        elif st == 403 or st == 404:
            print(f"publish_dashboard: depoya yazma izni yok ya da depo bulunamadi ({st}): {res.get('message')}."
                  " Token'da bu depo secili ve 'Contents: Read and write' olmali.")
            break
        else:
            print(f"publish_dashboard: {dst} gonderilemedi ({st}): {res.get('message')}")
    for dst in [k for k in shas if k.startswith("data/") and k not in payload]:     # 60 gunden eski gunler
        st, _ = gh("DELETE", f"{api}/{dst}", token, {"message": f"eski gun {dst}", "sha": shas[dst], "branch": branch})
        if st in (200, 404):
            shas.pop(dst, None)
    if sent:
        state["last_push_utc"] = now.isoformat()
    STATE.parent.mkdir(parents=True, exist_ok=True)
    STATE.write_text(json.dumps(state, indent=1), encoding="utf-8")
    owner, name = repo.split("/", 1)
    url = f"https://{owner}.github.io/" if name.lower() == f"{owner.lower()}.github.io" else f"https://{owner}.github.io/{name}/"
    print(f"publish_dashboard: gonderilen {len(sent)} ({', '.join(sent) or '-'}) | degismeyen {kept} | adres: {url}")


if __name__ == "__main__":
    main()
