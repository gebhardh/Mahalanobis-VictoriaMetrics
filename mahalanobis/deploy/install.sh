#!/usr/bin/env bash
# Installiert oder aktualisiert mahalanobis_service als systemd-Dienst (Vorlage mahalanobis@.service).
# Getestet für Linux Mint 22 / Ubuntu 24.04; geeignet auch für Mint 21 / Ubuntu 22.04 und Debian 12.
#
#   sudo ./deploy/install.sh
#
# Jede Konfiguration /etc/mahalanobis/NAME.yml läuft als eigener Dienst mahalanobis@NAME.
# Erneuter Aufruf = Update: Programm und Python-Umgebung werden aktualisiert, Konfigurationen
# und Verarbeitungsstände bleiben erhalten, laufende Dienste werden neu gestartet.
# Eine ältere Installation mit einzelnem mahalanobis.service wird auf mahalanobis@config umgestellt.
set -euo pipefail

APP_DIR=/opt/mahalanobis
CONF_DIR=/etc/mahalanobis
STATE_DIR=/var/lib/mahalanobis
USER_NAME=mahalanobis
UNIT_DIR=/etc/systemd/system
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

info()   { printf '\033[1m==> %s\033[0m\n' "$*"; }
fehler() { printf 'FEHLER: %s\n' "$*" >&2; exit 1; }
konfigurationen() { find "$CONF_DIR" -maxdepth 1 -name '*.yml' -printf '%f\n' 2>/dev/null | sed 's/\.yml$//' | sort; }

[[ $EUID -eq 0 ]] || fehler "Bitte mit sudo ausführen: sudo $0"
command -v systemctl >/dev/null || fehler "systemd (systemctl) nicht gefunden."
for f in mahalanobis_analyse.py vm_export.py mahalanobis_service.py servicenow_export.py opensearch_quelle.py \
         requirements.txt config.example.yml \
         deploy/mahalanobis@.service deploy/mahalanobis-pruefen deploy/mahalanobis-neu; do
  [[ -f "$SRC/$f" ]] || fehler "$f fehlt im Paket ($SRC)."
done

# ------------------------------------------------------------------ Python
if ! command -v python3 >/dev/null; then
  info "Installiere python3"
  apt-get update -q && apt-get install -y -q python3
fi
PY=$(command -v python3)
"$PY" -c 'import sys; sys.exit(0 if sys.version_info >= (3, 8) else 1)' \
  || fehler "Python >= 3.8 benötigt, gefunden: $("$PY" --version 2>&1)."
if ! "$PY" -c 'import venv, ensurepip' 2>/dev/null; then
  VER=$("$PY" -c 'import sys; print("%d.%d" % sys.version_info[:2])')
  info "Installiere python${VER}-venv"
  apt-get update -q
  apt-get install -y -q "python${VER}-venv" || apt-get install -y -q python3-venv
fi

# ------------------------------------------------------------------ Benutzer
if ! id "$USER_NAME" >/dev/null 2>&1; then
  info "Lege Systembenutzer '$USER_NAME' an"
  useradd --system --no-create-home --home-dir "$STATE_DIR" --shell /usr/sbin/nologin "$USER_NAME"
fi

# ------------------------------------------------------------------ alte Einzel-Unit umstellen
ALT_AKTIV=0; ALT_AKTIVIERT=0
if [[ -f "$UNIT_DIR/mahalanobis.service" ]]; then
  info "Stelle bisherigen Dienst mahalanobis.service auf mahalanobis@config um"
  systemctl is-active --quiet mahalanobis.service 2>/dev/null && ALT_AKTIV=1
  systemctl is-enabled --quiet mahalanobis.service 2>/dev/null && ALT_AKTIVIERT=1
  systemctl disable --now --quiet mahalanobis.service 2>/dev/null || true
  rm -f "$UNIT_DIR/mahalanobis.service"
  if [[ -f "$STATE_DIR/state.json" && ! -f "$STATE_DIR/config/state.json" ]]; then
    install -d -m 750 -o "$USER_NAME" -g "$USER_NAME" "$STATE_DIR/config"
    mv "$STATE_DIR/state.json" "$STATE_DIR/config/state.json"
  fi
fi

# laufende Instanzen merken (für Neustart nach dem Update)
LAUFEND=()
for n in $(konfigurationen); do
  systemctl is-active --quiet "mahalanobis@$n.service" 2>/dev/null && LAUFEND+=("$n")
done

# ------------------------------------------------------------------ Programm
info "Kopiere Programm nach $APP_DIR"
install -d -m 755 "$APP_DIR"
install -m 644 "$SRC"/mahalanobis_analyse.py "$SRC"/vm_export.py "$SRC"/mahalanobis_service.py "$SRC"/servicenow_export.py \
               "$SRC"/opensearch_quelle.py \
               "$SRC"/requirements.txt "$SRC"/config.example.yml "$APP_DIR"/

info "Richte Python-Umgebung ein (beim ersten Mal einige Minuten)"
[[ -x "$APP_DIR/venv/bin/python" ]] || "$PY" -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/python" -m pip install -q --disable-pip-version-check --upgrade pip
"$APP_DIR/venv/bin/python" -m pip install -q --disable-pip-version-check -r "$APP_DIR/requirements.txt"
"$APP_DIR/venv/bin/python" -c "import numpy, pandas, scipy, sklearn, requests, yaml" \
  || fehler "Python-Pakete konnten nicht installiert werden."

install -m 755 "$SRC/deploy/mahalanobis-pruefen" /usr/local/bin/mahalanobis-pruefen
install -m 755 "$SRC/deploy/mahalanobis-neu" /usr/local/bin/mahalanobis-neu

# ------------------------------------------------------------------ Konfiguration
install -d -m 750 -o root -g "$USER_NAME" "$CONF_DIR"
# OpenSearch-Query-Dateien (opensearch.queries_file) in einem Unterverzeichnis, damit sie nicht
# als eigene Konfiguration NAME.yml gelten
install -d -m 750 -o root -g "$USER_NAME" "$CONF_DIR/opensearch"
find "$CONF_DIR/opensearch" -maxdepth 1 -name '*.yml' -exec chown root:"$USER_NAME" {} + -exec chmod 640 {} +
install -d -m 750 -o "$USER_NAME" -g "$USER_NAME" "$STATE_DIR"
ERSTE_CONFIG=0
if [[ -z "$(konfigurationen)" ]]; then
  info "Lege erste Konfiguration $CONF_DIR/config.yml aus der Vorlage an"
  install -m 640 -o root -g "$USER_NAME" "$SRC/config.example.yml" "$CONF_DIR/config.yml"
  ERSTE_CONFIG=1
fi
for n in $(konfigurationen); do          # Rechte vereinheitlichen
  chown root:"$USER_NAME" "$CONF_DIR/$n.yml"; chmod 640 "$CONF_DIR/$n.yml"
done
if [[ ! -f "$CONF_DIR/env" ]]; then
  printf '%s\n' "# Umgebungsvariablen für alle Konfigurationen, in der Config als \${NAME} nutzbar." \
                "# Je Konfiguration zusätzlich: $CONF_DIR/NAME.env" \
                "# VM_PASSWORD=geheim" "# LOG_LEVEL=DEBUG" > "$CONF_DIR/env"
fi
find "$CONF_DIR" -maxdepth 1 -name '*env' -type f -exec chown root:root {} + -exec chmod 600 {} +

# ------------------------------------------------------------------ systemd
info "Richte systemd-Vorlage mahalanobis@.service ein"
install -m 644 "$SRC/deploy/mahalanobis@.service" "$UNIT_DIR/mahalanobis@.service"
systemctl daemon-reload

if [[ $ERSTE_CONFIG -eq 1 ]]; then
  systemctl enable --quiet mahalanobis@config.service
  cat <<EOF

Installation abgeschlossen. Der Dienst mahalanobis@config ist aktiviert, aber noch NICHT gestartet.

  1. Konfiguration anpassen:          sudo nano $CONF_DIR/config.yml
     Zugangsdaten ggf. in             $CONF_DIR/env  (VM_PASSWORD=...)
  2. Probelauf ohne Schreiben:        sudo mahalanobis-pruefen config
  3. Starten und Log verfolgen:       sudo systemctl start mahalanobis@config
                                      journalctl -u mahalanobis@config -f

Weitere Konfiguration:                sudo mahalanobis-neu NAME [VORLAGE]
                                      sudo systemctl enable --now mahalanobis@NAME
EOF
  exit 0
fi

if [[ $ALT_AKTIVIERT -eq 1 ]]; then systemctl enable --quiet mahalanobis@config.service; fi
if [[ $ALT_AKTIV -eq 1 ]]; then LAUFEND+=("config"); fi
for n in "${LAUFEND[@]}"; do
  info "Starte mahalanobis@$n neu"
  systemctl restart "mahalanobis@$n.service"
done

echo
echo "Update abgeschlossen. Konfigurationen und Status:"
for n in $(konfigurationen); do
  printf '  %-20s %-10s %s\n' "$n" \
    "$(systemctl is-active "mahalanobis@$n.service" 2>/dev/null || true)" \
    "$(systemctl is-enabled "mahalanobis@$n.service" 2>/dev/null || true)"
done
echo "Starten: sudo systemctl enable --now mahalanobis@NAME   Log: journalctl -u 'mahalanobis@*' -f"
