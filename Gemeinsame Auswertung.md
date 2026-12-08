Derzeit werden die Daten getrennt ausgewertet. Eine Konfiguration hat genau eine Datenquelle (`source: victoriametrics` oder `source: opensearch`), und alle Merkmale einer Analyse kommen aus dieser Quelle. Laufen zwei Konfigurationen, entstehen zwei unabhängige Modelle mit eigener Kovarianz und eigenem D. Korrelationen zwischen einer Log-Kennzahl aus OpenSearch und einer Systemmetrik aus VictoriaMetrics, etwa „Latenz steigt, CPU aber nicht“, erkennt so keine der beiden Analysen.

**Gemeinsame Analyse ist schon heute über einen Umweg möglich, ohne Codeänderung:**

1. Die OpenSearch-Konfiguration schreibt ihre Merkmalswerte nach VictoriaMetrics. Dazu setzt du `output.write_input: true`, dann entstehen z. B. `mahalanobis_input_latenz_p95_ms{instance="web01", modell="weblogs_v1"}`.
2. Eine zweite Konfiguration mit `source: victoriametrics` liest diese Reihen zusammen mit den VictoriaMetrics-Metriken als Merkmale:

```yaml
metrics:
  cpu:         'avg by (instance) (label_replace(rate(node_cpu_seconds_total{mode!="idle"}[5m]), "instance", "$1", "instance", "(.*):.*"))'
  latenz_p95:  'max by (instance) (mahalanobis_input_latenz_p95_ms{modell="weblogs_v1"})'
  fehler_rate: 'max by (instance) (mahalanobis_input_fehler_pro_s{modell="weblogs_v1"})'
```

Dabei sind drei Haken zu beachten:
- **`instance` muss gleich lauten.** In OpenSearch heißt der Host oft `web01`, in VictoriaMetrics `web01:9100`. Das lässt sich mit `label_replace` angleichen (siehe oben) oder in der Gruppierung der Query-Datei, aber eines davon muss passieren.
- **Die Historie wächst erst ab dem Einschalten.** `write_input` schreibt nur die bewerteten Messpunkte. Für 7 Tage Referenz muss die kombinierte Konfiguration also erst eine Woche Daten sammeln, oder du nimmst übergangsweise ein kürzeres `reference.window`.
- **Die Verzögerung addiert sich.** Die kombinierte Konfiguration braucht ein größeres `schedule.delay` als die OpenSearch-Konfiguration plus deren Intervall, z. B. 8m statt 1m. Sonst fehlen die neuesten Werte noch.

**Die saubere Lösung wäre eine Erweiterung:** gemischte Quellen in einer Konfiguration. Je Merkmal würde dann angegeben, woher es kommt: PromQL aus VictoriaMetrics oder eine Definition aus der OpenSearch-Query-Datei. Beide liegen ohnehin schon auf demselben Zeitraster, sodass der Service sie direkt je Instanz zusammenführen könnte. Damit entfielen der Umweg und die Wartezeit, weil auch die Referenz direkt aus beiden Quellen gelesen würde. Nur die Angleichung der `instance`-Namen bliebe nötig, dafür käme eine Zuordnungsregel in die Konfiguration.

Soll ich diese Erweiterung einbauen?
