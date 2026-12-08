# Installation als systemd-Dienst (Linux Mint / Ubuntu / Debian)

Jede Konfiguration `/etc/mahalanobis/NAME.yml` läuft als eigener Dienst `mahalanobis@NAME`
mit eigenem Verarbeitungsstand und eigenem Log.

```bash
unzip mahalanobis_service.zip && cd mahalanobis_service
sudo ./deploy/install.sh                     # Erstinstallation oder Update
sudo nano /etc/mahalanobis/config.yml        # erste Konfiguration "config" anpassen
sudo mahalanobis-pruefen config              # Probelauf ohne Schreiben
sudo systemctl start mahalanobis@config
```

## Weitere Konfigurationen

```bash
sudo mahalanobis-neu netz config             # /etc/mahalanobis/netz.yml als Kopie von config.yml
sudo nano /etc/mahalanobis/netz.yml
sudo mahalanobis-pruefen netz
sudo systemctl enable --now mahalanobis@netz # starten und beim Booten automatisch starten
```

Analysieren zwei Konfigurationen dieselben Instanzen, müssen sich ihre `output.labels` unterscheiden
(z. B. `modell: last` und `modell: netz`). Sonst überschreiben sich die Ergebnis-Metriken in VictoriaMetrics.
Die Service-Metriken tragen automatisch das Label `konfiguration=NAME`.

Konfiguration stoppen und deaktivieren: `sudo systemctl disable --now mahalanobis@netz`
(danach kann `/etc/mahalanobis/netz.yml` gelöscht werden).

## OpenSearch als Datenquelle

Eine Konfiguration kann ihre Merkmale statt per PromQL aus OpenSearch lesen (`source: opensearch`).
Die Ergebnisse gehen weiterhin nach VictoriaMetrics, Alerts, Dashboard und ServiceNow-Output bleiben
gleich. Die Merkmale stehen in einer eigenen Query-Datei unter `/etc/mahalanobis/opensearch/`.
Dieses Verzeichnis legt `install.sh` an. Dateien darin gelten nicht als eigene Konfiguration.

```bash
sudo install -m 640 -o root -g mahalanobis beispiele/opensearch-weblogs.yml /etc/mahalanobis/weblogs.yml
sudo install -m 640 -o root -g mahalanobis beispiele/opensearch/weblogs.yml /etc/mahalanobis/opensearch/weblogs.yml
echo 'OS_PASSWORD=geheim' | sudo tee -a /etc/mahalanobis/weblogs.env
sudo nano /etc/mahalanobis/opensearch/weblogs.yml   # Index, Felder, Filter an das eigene Mapping anpassen
sudo mahalanobis-pruefen weblogs                    # zeigt beim Start jedes Merkmal mit Aggregation und Index
sudo systemctl enable --now mahalanobis@weblogs
```

Der OpenSearch-Benutzer braucht nur Leserechte, z. B. eine Rolle mit `read` und `search`
auf die verwendeten Indexmuster. Eine Query-Datei kann von mehreren Konfigurationen genutzt werden.

## Dateien

| Was | Wo |
| --- | --- |
| Programm und Python-Umgebung | `/opt/mahalanobis` |
| Konfigurationen (root, für den Dienst lesbar) | `/etc/mahalanobis/NAME.yml` |
| OpenSearch-Query-Dateien | `/etc/mahalanobis/opensearch/*.yml` |
| Umgebungsvariablen für alle Konfigurationen (nur root) | `/etc/mahalanobis/env` |
| Umgebungsvariablen für eine Konfiguration (nur root) | `/etc/mahalanobis/NAME.env` |
| Verarbeitungsstand je Konfiguration | `/var/lib/mahalanobis/NAME/state.json` |
| Dienst-Vorlage | `/etc/systemd/system/mahalanobis@.service`, Benutzer `mahalanobis` |

Umgebungsvariablen sind in der Konfiguration als `${NAME}` nutzbar, z. B. `password: ${VM_PASSWORD}`.
`LOG_LEVEL=DEBUG` in der env-Datei schaltet ausführliches Logging ein. `schedule.state_file` in der
Konfiguration wird vom Dienst ignoriert; er verwendet immer den Pfad oben.

## Betrieb

```bash
systemctl status 'mahalanobis@*'              # alle Konfigurationen
journalctl -u mahalanobis@netz -f             # Log einer Konfiguration live
journalctl -u 'mahalanobis@*' -p warning      # Warnungen und Fehler aller Konfigurationen
sudo systemctl restart mahalanobis@netz       # nach Änderung der Konfiguration
```

Bei einem Fehler in der Konfiguration beendet sich der Dienst mit Exit-Code 3 und wird nicht neu
gestartet (`systemctl status` zeigt "failed", der Grund steht im Journal). Nach der Korrektur:
`sudo systemctl restart mahalanobis@NAME`.

## Update und Deinstallation

- Update: neues Paket entpacken, `sudo ./deploy/install.sh`. Konfigurationen und Stände bleiben erhalten,
  laufende Dienste werden neu gestartet. Eine ältere Installation mit einzelnem `mahalanobis.service`
  wird dabei auf `mahalanobis@config` umgestellt (Status und Verarbeitungsstand werden übernommen).
- Entfernen: `sudo ./deploy/uninstall.sh` (Konfigurationen bleiben) oder `--purge` (alles inkl. Benutzer).
