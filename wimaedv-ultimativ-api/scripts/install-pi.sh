#!/usr/bin/env bash
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo 'Bitte mit sudo ausführen.' >&2; exit 2; }
SRC="$(cd "$(dirname "$0")/.." && pwd)"; DST=/opt/wimaedv-vvs
apt-get update
apt-get install -y python3 python3-venv rsync ca-certificates
id wimaedv-vvs >/dev/null 2>&1 || useradd --system --home "$DST" --shell /usr/sbin/nologin wimaedv-vvs
mkdir -p "$DST" "$DST/data"
# Code is replaceable; operational data is not. Never let --delete enter data/.
rsync -a --delete --exclude '.venv/' --exclude 'data/' "$SRC/" "$DST/"
python3 -m venv "$DST/.venv"
"$DST/.venv/bin/pip" install --upgrade pip
"$DST/.venv/bin/pip" install "$DST"
chown -R wimaedv-vvs:wimaedv-vvs "$DST"
if [[ ! -f /etc/wimaedv-vvs.env ]]; then
  cp "$DST/.env.example" /etc/wimaedv-vvs.env
  chmod 640 /etc/wimaedv-vvs.env
  chown root:wimaedv-vvs /etc/wimaedv-vvs.env
fi
install -m 0644 "$DST/systemd/wimaedv-vvs-api.service" /etc/systemd/system/wimaedv-vvs-api.service
systemctl daemon-reload
systemctl enable wimaedv-vvs-api.service
cat <<EOF
Installiert/aktualisiert. data/ wurde nicht verändert.
Jetzt:
1) GTFS Static nach $DST/data/gtfs.zip kopieren (nur bei Erstinstallation/Feed-Update)
2) /etc/wimaedv-vvs.env prüfen (bei LAN: BIND_HOST + API_KEY)
3) sudo systemctl restart wimaedv-vvs-api
4) sudo journalctl -u wimaedv-vvs-api -f
EOF
