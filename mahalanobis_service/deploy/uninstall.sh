#!/usr/bin/env bash
# Entfernt den Mahalanobis-Dienst mit allen Konfigurations-Instanzen.
#
#   sudo ./deploy/uninstall.sh           Programm und Dienste entfernen, Konfigurationen und Stände behalten
#   sudo ./deploy/uninstall.sh --purge   zusätzlich Konfigurationen, Stände und Systembenutzer entfernen
set -euo pipefail
[[ $EUID -eq 0 ]] || { echo "Bitte mit sudo ausführen: sudo $0" >&2; exit 1; }

# alle Instanzen: aus den Konfigurationsdateien und den aktivierten Verknüpfungen
INSTANZEN=$( { find /etc/mahalanobis -maxdepth 1 -name '*.yml' -printf 'mahalanobis@%f\n' 2>/dev/null | sed 's/\.yml$/.service/';
               find /etc/systemd/system -path '*.wants/mahalanobis@*.service' -printf '%f\n' 2>/dev/null; } | sort -u)
for u in $INSTANZEN mahalanobis.service; do
  systemctl disable --now --quiet "$u" 2>/dev/null || true
done
rm -f /etc/systemd/system/mahalanobis@.service /etc/systemd/system/mahalanobis.service \
      /usr/local/bin/mahalanobis-pruefen /usr/local/bin/mahalanobis-neu
find /etc/systemd/system -path '*.wants/mahalanobis@*.service' -delete 2>/dev/null || true
systemctl daemon-reload
rm -rf /opt/mahalanobis
echo "Dienste und Programm entfernt${INSTANZEN:+ (}$(echo "$INSTANZEN" | sed 's/mahalanobis@//; s/\.service//' | paste -sd, -)${INSTANZEN:+)}."

if [[ "${1:-}" == "--purge" ]]; then
  rm -rf /etc/mahalanobis /var/lib/mahalanobis
  id mahalanobis >/dev/null 2>&1 && userdel mahalanobis
  echo "Konfigurationen, Verarbeitungsstände und Benutzer 'mahalanobis' entfernt."
else
  echo "Behalten: /etc/mahalanobis (Konfigurationen), /var/lib/mahalanobis (Stände)."
  echo "Vollständig entfernen: sudo $0 --purge"
fi
