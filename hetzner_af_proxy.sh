#!/usr/bin/env bash
# Deepnote: API-Football istekleri icin sabit IP'li aktarici (Hetzner).
# GitHub Actions'in paylasilan IP'leri API-Football'un kotuye kullanim korumasina takiliyor;
# bu betik sunucuya sifreli bir aktarici (tinyproxy) kurar ve YALNIZ v3.football.api-sports.io'ya izin verir.
#
# Kullanim (sunucuda, root ya da sudo ile):   bash hetzner_af_proxy.sh
# Sonunda ekrana "AF_PROXY=..." satiri yazar: onu GitHub -> Deepnote -> Settings -> Secrets -> Actions
# icine AF_PROXY adiyla kaydet. Betigi tekrar calistirmak guvenlidir (sifreyi korur).
set -euo pipefail

PORT="${PORT:-8899}"
CONF=/etc/tinyproxy/tinyproxy.conf
FILTER=/etc/tinyproxy/deepnote_filter
PASSFILE=/etc/tinyproxy/deepnote_pass

if [ "$(id -u)" -ne 0 ]; then echo "root ya da sudo ile calistir: sudo bash $0"; exit 1; fi

echo ">> tinyproxy kuruluyor"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq tinyproxy curl >/dev/null

if [ ! -s "$PASSFILE" ]; then
  tr -dc 'A-Za-z0-9' </dev/urandom | head -c 32 > "$PASSFILE"
  chmod 600 "$PASSFILE"
fi
PASS="$(cat "$PASSFILE")"

# yalniz API-Football adresine izin
printf '%s\n' '^v3\.football\.api-sports\.io$' > "$FILTER"

[ -f "$CONF.orijinal" ] || cp "$CONF" "$CONF.orijinal" 2>/dev/null || true
cat > "$CONF" <<EOF
User tinyproxy
Group tinyproxy
Port $PORT
Listen 0.0.0.0
Timeout 60
LogLevel Warning
MaxClients 20
# GitHub'in IP'leri degisken: herkese acik ama sifreli ve yalniz tek adrese
Allow 0.0.0.0/0
BasicAuth deepnote $PASS
ConnectPort 443
Filter "$FILTER"
FilterType ere
FilterDefaultDeny Yes
DisableViaHeader Yes
EOF

systemctl enable tinyproxy >/dev/null 2>&1 || true
systemctl restart tinyproxy
sleep 1
systemctl is-active --quiet tinyproxy || { echo "tinyproxy baslamadi:"; journalctl -u tinyproxy -n 20 --no-pager; exit 1; }

if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow "$PORT"/tcp >/dev/null && echo ">> ufw: $PORT/tcp acildi"
fi

IP="$(curl -s -4 https://ifconfig.me || hostname -I | awk '{print $1}')"

echo ">> Deneme 1: API-Football'a aktarici uzerinden baglanti (anahtarsiz; 'errors' cevabi normal)"
OUT="$(curl -s -m 20 -x "http://deepnote:$PASS@127.0.0.1:$PORT" https://v3.football.api-sports.io/status || true)"
if echo "$OUT" | grep -q '"errors"'; then echo "   TAMAM: API-Football'a ulasildi"; else echo "   UYARI: beklenmeyen cevap: ${OUT:0:200}"; fi

echo ">> Deneme 2: baska bir adres engellenmeli"
if curl -s -m 10 -o /dev/null -x "http://deepnote:$PASS@127.0.0.1:$PORT" https://example.com; then
  echo "   UYARI: example.com engellenmedi! Filtreyi kontrol et."
else
  echo "   TAMAM: diger adresler kapali"
fi

cat <<EOF

=====================================================================
Sunucunun sabit IP'si: $IP
GitHub -> akedos7/Deepnote -> Settings -> Secrets and variables -> Actions
  -> New repository secret
     Name:   AF_PROXY
     Secret: http://deepnote:$PASS@$IP:$PORT
Hetzner Cloud panelinde bir Firewall kullaniyorsan $PORT/tcp girisini ac.
Bu satiri kimseyle paylasma ve hicbir dosyaya yazma.
=====================================================================
EOF
