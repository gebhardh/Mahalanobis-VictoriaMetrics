"""
OpenSearch als Datenquelle für mahalanobis_service.py.

Die Merkmale werden in einer eigenen YAML-Datei definiert (config: opensearch.queries_file).
Je Merkmal wird eine Aggregation über ein Zeitraster gebildet, gruppiert nach den Feldern,
die als Labels dienen (z. B. host.name -> instance). Das Ergebnis hat dieselbe Form wie
VMClient.query_range(): je Zeitreihe (labels, zeitstempel_s, werte). Analyse, Schreiben nach
VictoriaMetrics, Alerts, Dashboard und ServiceNow-Output bleiben dadurch unverändert.

Zeitsemantik wie bei PromQL: Der Wert zum Zeitpunkt t aggregiert die Dokumente im Intervall
[t - fenster, t), fenster = schedule.step. Ein Zeitpunkt ist also erst vollständig, wenn alle
Dokumente bis t eingetroffen sind – schedule.delay entsprechend der Indexierungsverzögerung wählen.
Das Fenster ist für Messprobe und Referenz gleich, auch wenn die Referenz mit gröberem
reference.step gelesen wird (dann wird nur jeder k-te Zeitpunkt verwendet): Werte über 1 min
und über 5 min aggregiert streuen unterschiedlich stark und wären nicht vergleichbar.

Benötigt Python >= 3.8.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import re
from pathlib import Path
from urllib.parse import quote

import numpy as np
import pandas as pd
import requests
import yaml

log = logging.getLogger("mahalanobis_service.opensearch")

# Aggregationen: Name -> (OpenSearch-Aggregation oder None für doc_count, leere Intervalle = 0?)
AGGREGATIONEN = {
    "count": (None, True),                 # Anzahl Dokumente
    "value_count": ("value_count", True),  # Anzahl Werte eines Feldes
    "sum": ("sum", True),
    "cardinality": ("cardinality", True),  # Anzahl verschiedener Werte (näherungsweise)
    "avg": ("avg", False),
    "min": ("min", False),
    "max": ("max", False),
    "percentile": ("percentiles", False),
}

STANDARD_MERKMAL = {
    "index": None,
    "zeitfeld": "@timestamp",
    "gruppierung": None,     # {label: feld}
    "filter": None,          # Lucene-Syntax (query_string)
    "query": None,           # OpenSearch Query DSL (dict), zusätzlich zu filter
    "aggregation": None,
    "feld": None,
    "perzentil": None,
    "pro_sekunde": False,    # count/sum/value_count durch die Intervalllänge teilen (wie rate())
    "glaettung": None,       # gleitender Mittelwert über diese Dauer (wie avg_over_time[...])
    "leer": None,            # Wert für Intervalle ohne Dokumente: 0 oder nan (Standard je Aggregation)
}

_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


# =========================================================================== Query-Datei

def lade_queries(pfad: str | Path, group_labels: list, dauer_s) -> dict:
    """
    Liest und prüft die Query-Datei. Rückgabe: {merkmal: vollständige Definition}.
    Werte aus `standard` gelten für alle Merkmale, sofern das Merkmal sie nicht selbst setzt.
    """
    pfad = Path(pfad)
    try:
        inhalt = yaml.safe_load(pfad.read_text(encoding="utf-8")) or {}
    except OSError as e:
        raise ValueError(f"OpenSearch-Query-Datei {pfad} nicht lesbar: {e}") from e
    except yaml.YAMLError as e:
        raise ValueError(f"OpenSearch-Query-Datei {pfad} ist kein gültiges YAML: {e}") from e
    if not isinstance(inhalt, dict):
        raise ValueError(f"{pfad}: erwartet die Abschnitte 'standard' und 'merkmale'.")
    unbekannt = set(inhalt) - {"standard", "merkmale"}
    if unbekannt:
        raise ValueError(f"{pfad}: unbekannte Abschnitte {sorted(unbekannt)} (erlaubt: standard, merkmale).")
    standard = inhalt.get("standard") or {}
    merkmale = inhalt.get("merkmale") or {}
    if not isinstance(standard, dict) or not isinstance(merkmale, dict) or not merkmale:
        raise ValueError(f"{pfad}: 'merkmale' muss mindestens ein Merkmal enthalten.")
    _unbekannte_schluessel(standard, f"{pfad}: standard")

    ergebnis = {}
    for name, d in merkmale.items():
        wo = f"{pfad}: Merkmal {name!r}"
        if not isinstance(name, str) or not _NAME.match(name):
            raise ValueError(f"{wo}: Name nur aus Buchstaben, Ziffern und _ (z. B. cpu_avg).")
        if not isinstance(d, dict):
            raise ValueError(f"{wo}: erwartet eine Definition mit mindestens 'aggregation'.")
        _unbekannte_schluessel(d, wo)
        m = {**copy.deepcopy(STANDARD_MERKMAL), **copy.deepcopy(standard), **copy.deepcopy(d)}

        if not m["index"]:
            raise ValueError(f"{wo}: 'index' fehlt (z. B. metricbeat-*).")
        if not m["zeitfeld"]:
            raise ValueError(f"{wo}: 'zeitfeld' fehlt.")
        g = m["gruppierung"]
        if not isinstance(g, dict) or not g or not all(isinstance(v, str) and v for v in g.values()):
            raise ValueError(f"{wo}: 'gruppierung' muss Labels auf Felder abbilden, z. B. {{instance: host.name}}.")
        if list(g) != list(group_labels):
            raise ValueError(f"{wo}: gruppierung {list(g)} passt nicht zu group_labels {list(group_labels)} "
                             "der Konfiguration (gleiche Labels in gleicher Reihenfolge).")
        agg = m["aggregation"]
        if agg not in AGGREGATIONEN:
            raise ValueError(f"{wo}: aggregation {agg!r} unbekannt, erlaubt: {', '.join(AGGREGATIONEN)}.")
        if agg != "count" and not m["feld"]:
            raise ValueError(f"{wo}: 'feld' fehlt (für aggregation {agg}).")
        if agg == "percentile":
            p = m["perzentil"]
            if isinstance(p, bool) or not isinstance(p, (int, float)) or not 0 < p < 100:
                raise ValueError(f"{wo}: 'perzentil' zwischen 0 und 100 angeben (z. B. 95).")
        if m["pro_sekunde"] and agg not in ("count", "sum", "value_count"):
            raise ValueError(f"{wo}: pro_sekunde nur bei count, sum oder value_count sinnvoll.")
        if m["filter"] is not None and not isinstance(m["filter"], str):
            raise ValueError(f"{wo}: 'filter' ist ein Text in Lucene-Syntax, z. B. 'log.level:error'.")
        if m["query"] is not None and not isinstance(m["query"], dict):
            raise ValueError(f"{wo}: 'query' muss ein OpenSearch-Query-DSL-Objekt sein, z. B. {{term: {{...}}}}.")
        m["glaettung"] = dauer_s(m["glaettung"]) if m["glaettung"] else 0.0
        leer = m["leer"]
        if leer is None:
            m["leer"] = 0.0 if AGGREGATIONEN[agg][1] else math.nan
        elif isinstance(leer, str) and leer.lower() == "nan":
            m["leer"] = math.nan
        elif isinstance(leer, (int, float)) and not isinstance(leer, bool):
            m["leer"] = float(leer)
        else:
            raise ValueError(f"{wo}: 'leer' muss 0 (oder eine andere Zahl) oder nan sein.")
        ergebnis[name] = m
    return ergebnis


def _unbekannte_schluessel(d: dict, wo: str):
    falsch = set(d) - set(STANDARD_MERKMAL)
    if falsch:
        raise ValueError(f"{wo}: unbekannte Schlüssel {sorted(falsch)} (erlaubt: {', '.join(STANDARD_MERKMAL)}).")


def beschreibung(m: dict) -> str:
    """Kurzbeschreibung einer Merkmal-Definition für das Log."""
    teil = m["aggregation"] + (f"({m['feld']})" if m["feld"] else "")
    if m["aggregation"] == "percentile":
        teil = f"p{m['perzentil']:g}({m['feld']})"
    if m["pro_sekunde"]:
        teil += "/s"
    return f"{teil} in {m['index']}" + (f" [{m['filter']}]" if m["filter"] else "")


# =========================================================================== Client

class OpenSearchClient:
    """Liest Merkmale aus OpenSearch über eine composite aggregation (seitenweise, ohne Größenlimit)."""

    def __init__(self, os_cfg: dict, fenster: float):
        self.fenster = float(fenster)           # Aggregationsintervall = schedule.step
        self.url = os_cfg["url"].rstrip("/")
        self.timeout = os_cfg["timeout"]
        self.verify = os_cfg["verify_tls"]
        self.seitengroesse = int(os_cfg["page_size"])
        self.auth = (os_cfg["username"], os_cfg["password"] or "") if os_cfg["username"] else None
        self.headers = {"Content-Type": "application/json"}
        if os_cfg["api_key"]:
            self.headers["Authorization"] = f"ApiKey {os_cfg['api_key']}"
        self.headers.update(os_cfg["headers"] or {})
        self.cert = None
        if os_cfg["client_cert"]:
            self.cert = (os_cfg["client_cert"], os_cfg["client_key"]) if os_cfg["client_key"] else os_cfg["client_cert"]
        self.session = requests.Session()

    # ------------------------------------------------------------------ Abfrage

    def _anfrage(self, m: dict, von: float, bis: float, step: float, after=None) -> dict:
        filter_ = [{"range": {m["zeitfeld"]: {"gte": int(round(von * 1000)), "lt": int(round(bis * 1000)),
                                               "format": "epoch_millis"}}}]
        if m["filter"]:
            filter_.append({"query_string": {"query": m["filter"], "analyze_wildcard": True}})
        if m["query"]:
            filter_.append(m["query"])
        quellen = [{f"g{i}": {"terms": {"field": feld}}} for i, feld in enumerate(m["gruppierung"].values())]
        quellen.append({"t": {"date_histogram": {"field": m["zeitfeld"], "fixed_interval": _intervall(step)}}})
        composite = {"size": self.seitengroesse, "sources": quellen}
        if after:
            composite["after"] = after
        agg = {"composite": composite}
        os_agg = AGGREGATIONEN[m["aggregation"]][0]
        if os_agg == "percentiles":
            agg["aggs"] = {"v": {"percentiles": {"field": m["feld"], "percents": [m["perzentil"]], "keyed": False}}}
        elif os_agg:
            agg["aggs"] = {"v": {os_agg: {"field": m["feld"]}}}
        return {"size": 0, "track_total_hits": False, "query": {"bool": {"filter": filter_}}, "aggs": {"r": agg}}

    def _suchen(self, index: str, body: dict) -> dict:
        r = self.session.post(f"{self.url}/{quote(index, safe=',*')}/_search", data=json.dumps(body),
                              auth=self.auth, headers=self.headers, timeout=self.timeout,
                              verify=self.verify, cert=self.cert)
        if r.status_code != 200:
            try:
                fehler = r.json().get("error", {})
                grund = fehler.get("root_cause", [{}])[0].get("reason") or fehler.get("reason") or r.text
            except Exception:
                grund = r.text
            raise RuntimeError(f"OpenSearch HTTP {r.status_code} ({index}): {str(grund)[:300]}")
        antwort = r.json()
        if antwort.get("timed_out"):
            raise RuntimeError(f"OpenSearch-Abfrage auf {index} hat das Zeitlimit überschritten (timed_out).")
        shards = antwort.get("_shards", {})
        if shards.get("failed"):
            grund = (shards.get("failures") or [{}])[0].get("reason", {})
            raise RuntimeError(f"OpenSearch: {shards['failed']} von {shards.get('total')} Shards fehlgeschlagen "
                               f"({index}): {json.dumps(grund)[:300]}")
        return antwort

    def query_range(self, m: dict, start: float, end: float, step: float) -> list[tuple[dict, np.ndarray, np.ndarray]]:
        """
        Liefert je Gruppe (labels, zeitstempel_s, werte) auf dem Raster k*step im Bereich [start, end].
        Der Wert zum Zeitpunkt t aggregiert [t - fenster, t). Fehlende Intervalle: m['leer'] (0 oder NaN).
        """
        f = self.fenster
        raster_start = math.ceil(start / step) * step
        if raster_start > end:
            return []
        vorlauf = m["glaettung"] - f if m["glaettung"] > f else 0.0
        lese_start = raster_start - math.ceil(vorlauf / f) * f              # Vorlauf für die Glättung
        von, bis = lese_start - f, end                                      # Intervall des ersten/letzten Punkts

        labels_namen = list(m["gruppierung"])
        roh: dict[tuple, dict[float, float]] = {}
        after, seiten = None, 0
        while True:
            antwort = self._suchen(m["index"], self._anfrage(m, von, bis, f, after))
            r = (antwort.get("aggregations") or {}).get("r") or {}
            for b in r.get("buckets", []):
                schl = tuple(_label_text(b["key"][f"g{i}"]) for i in range(len(labels_namen)))
                t = b["key"]["t"] / 1000.0 + f                  # Intervallbeginn -> Zeitpunkt am Intervallende
                roh.setdefault(schl, {})[t] = _wert(m, b)
            seiten += 1
            after = r.get("after_key")
            if not after or not r.get("buckets"):
                break
            if seiten > 10000:
                raise RuntimeError(f"OpenSearch: mehr als 10000 Ergebnisseiten für {beschreibung(m)} – "
                                   "Zeitraum oder Gruppierung prüfen.")
        log.debug("OpenSearch %s: %d Gruppe(n), %d Seite(n)", beschreibung(m), len(roh), seiten)

        raster = np.arange(lese_start, end + 1e-6, f)
        ausgabe = np.arange(raster_start, end + 1e-6, step)            # gewünschtes Raster (k*step)
        ergebnis = []
        for schl, werte in roh.items():
            s = pd.Series(werte, dtype=float).reindex(raster)
            s = s.fillna(m["leer"]) if not math.isnan(m["leer"]) else s
            s = self._nachbearbeiten(m, s, f)
            s = s.reindex(ausgabe, method="nearest", tolerance=f / 1000)
            ergebnis.append((dict(zip(labels_namen, schl)), s.index.to_numpy(dtype=float), s.to_numpy(dtype=float)))
        return ergebnis

    def leere_reihe(self, m: dict, start: float, end: float, step: float) -> tuple[np.ndarray, np.ndarray] | None:
        """
        Zeitreihe für eine Gruppe, für die die Abfrage keine Dokumente fand. Bei count/sum/... ist das
        ein gültiger Messwert (0 Fehler, 0 Anfragen), sonst None (Merkmal fehlt, Instanz wird übersprungen).
        """
        if math.isnan(m["leer"]):
            return None
        raster = np.arange(math.ceil(start / step) * step, end + 1e-6, step)
        wert = m["leer"] / self.fenster if m["pro_sekunde"] else m["leer"]
        return raster, np.full(len(raster), wert)

    @staticmethod
    def _nachbearbeiten(m: dict, s: pd.Series, step: float) -> pd.Series:
        if m["pro_sekunde"]:
            s = s / step
        if m["glaettung"] > step:
            idx = pd.to_datetime(s.index, unit="s", utc=True)
            g = pd.Series(s.to_numpy(), index=idx).rolling(f"{int(round(m['glaettung']))}s", min_periods=1).mean()
            s = pd.Series(g.to_numpy(), index=s.index)
        return s

    def pruefe_verbindung(self) -> str:
        """GET / – liefert Clustername und Version, für das Startprotokoll."""
        r = self.session.get(self.url + "/", auth=self.auth, headers=self.headers, timeout=self.timeout,
                             verify=self.verify, cert=self.cert)
        if r.status_code != 200:
            raise RuntimeError(f"OpenSearch {self.url} HTTP {r.status_code}: {r.text[:200]}")
        d = r.json()
        return f"{d.get('cluster_name', '?')}, Version {d.get('version', {}).get('number', '?')}"


def _intervall(step: float) -> str:
    ms = int(round(step * 1000))
    return f"{ms // 1000}s" if ms % 1000 == 0 else f"{ms}ms"


def _label_text(v) -> str:
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v)


def _wert(m: dict, bucket: dict) -> float:
    if m["aggregation"] == "count":
        return float(bucket["doc_count"])
    v = bucket.get("v") or {}
    if m["aggregation"] == "percentile":
        werte = v.get("values") or []
        w = werte[0].get("value") if werte else None
    else:
        w = v.get("value")
    return math.nan if w is None else float(w)
