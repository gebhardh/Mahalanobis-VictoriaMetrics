# Mahalanobis-Anomalieerkennung – Paketinhalt (Stand 07.12.2026)

| Pfad | Inhalt |
|---|---|
| mahalanobis_analyse.py | Analysekern: D², z-Werte, Beiträge, Leave-one-out, Haupttreiber, Referenzbereinigung |
| vm_export.py | Export nach VictoriaMetrics (Prometheus-Textformat, mit Zeitstempel und Labels) |
| mahalanobis_service.py | Dienst: liest Merkmale je Instanz (VictoriaMetrics oder OpenSearch), analysiert, schreibt nach VictoriaMetrics |
| opensearch_quelle.py | Datenquelle OpenSearch: Query-Datei, composite aggregation, Zeitraster wie PromQL |
| servicenow_export.py | Optionaler Output an ServiceNow MID Server (Events und Metriken) |
| config.example.yml | Vollständig kommentierte Beispielkonfiguration |
| requirements.txt, Dockerfile | Abhängigkeiten, Container-Build |
| mahalanobis_alerts.yml | vmalert-Regeln A–H |
| grafana/ | Dashboard (JSON zum Import) und Generator build_dashboard.py |
| deploy/ | systemd-Vorlage mahalanobis@.service, install.sh, uninstall.sh, mahalanobis-pruefen, mahalanobis-neu, README |
| beispiele/ | Konfigurationen: vmstorage-cluster, vmagent, linux-telegraf, victoriametrics-single, opensearch-weblogs |
| beispiele/opensearch/weblogs.yml | OpenSearch-Query-Datei zum Beispiel opensearch-weblogs (Web-Logs + Metricbeat) |
| doku/Modelldokumentation_Mahalanobis.docx | Modelldokumentation (Export der Claude-Doc) |
| doku/Mahalanobis_Linux_Telegraf.docx | Linux-/Telegraf-Metriken mit Erläuterung |

Installation (Linux Mint / Ubuntu / Debian): `sudo ./deploy/install.sh` – Details in deploy/README.md.
