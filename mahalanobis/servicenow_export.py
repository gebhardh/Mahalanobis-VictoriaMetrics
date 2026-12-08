"""
Ausgabe der Analyseergebnisse an einen ServiceNow MID Server.

Zwei Wege, einzeln oder gemeinsam nutzbar (Abschnitt `servicenow:` der Konfiguration):

1. Events  -> MID Web Server, Event Management:  POST <url>/api/mid/em/jsonv2
   Je Instanz wird ein ZUSTAND gemeldet, nicht jeder Messpunkt:
     - Anomalie bestätigt (Anteil anomaler Punkte im Fenster >= anteil_min in
       bestaetigung_laeufe aufeinanderfolgenden Läufen)  -> Event mit Schweregrad
     - Schweregrad oder Art ändert sich                    -> Aktualisierung (gleicher message_key)
     - Anomalie beendet                                    -> Clear (severity 0, resolution_state Closing)
   Kann ein Event nicht zugestellt werden, bleibt der alte Zustand stehen und der nächste
   Lauf sendet erneut.

2. Metriken -> MID Web Server, Metric Intelligence:  POST <url>/api/mid/sa/metrics
   Je Messpunkt mahalanobis_d und mahalanobis_anomalie (optional z-Werte je Merkmal).

Feldbelegung der Events (ServiceNow em_event):
  source           servicenow.source (Standard "Mahalanobis")
  event_class      "mahalanobis_service/<Konfiguration>"
  node             Instanz-Label (Port entfernt) -> Zuordnung zum CI im CMDB
  resource         Wert des Labels servicenow.resource_label (Standard "modell")
  metric_name      "mahalanobis_d"
  type             "Anomalie: Einzelmerkmal" | "Anomalie: Korrelationsbruch" |
                   "Betriebszustand außerhalb Referenz"
  severity         0 Clear, 1 Critical, 2 Major, 3 Minor, 4 Warning, 5 OK
  message_key      source:Konfiguration:node:resource (Deduplizierung, gleich für Update und Clear)
  time_of_event    Zeitpunkt des letzten Messpunkts, UTC "yyyy-MM-dd HH:mm:ss"
  description      Klartext mit Anteil, Distanz, Treibern
  additional_info  JSON-Text mit allen Labels und Kennwerten (z, Leave-one-out, Link ...)
"""

from __future__ import annotations

import json
import logging
import math
import re
from pathlib import Path

import pandas as pd
import requests

log = logging.getLogger("mahalanobis_service.servicenow")

STANDARD = {
    "url": None,                     # z. B. https://mid01.example.de:8097  (MID Web Server)
    "events": True,
    "metrics": False,
    "metrics_merkmale": False,       # zusätzlich z-Wert je Merkmal als Metrik
    "events_pfad": "/api/mid/em/jsonv2",
    "metrics_pfad": "/api/mid/sa/metrics",
    "username": None,
    "password": None,
    "headers": {},                   # z. B. API-Key-Header
    "verify_tls": True,              # true, false oder Pfad zu CA-Bundle
    "client_cert": None,             # mTLS: Zertifikat (PEM)
    "client_key": None,              # mTLS: Schlüssel (PEM)
    "timeout": "30s",
    "source": "Mahalanobis",
    "event_class": None,             # Standard: mahalanobis_service/<Konfiguration>
    "node_label": None,              # Standard: erstes group_label (instance)
    "node_ohne_port": True,          # "host:9100" -> "host"
    "resource_label": "modell",
    "fenster": "15m",                # betrachteter Zeitraum am Ende jedes Laufs
    "anteil_min": 0.5,               # Anteil anomaler Punkte im Fenster
    "bestaetigung_laeufe": 2,        # so viele Läufe in Folge, bevor ein Event entsteht
    "kritisch_faktor": 2.0,          # D >= Faktor x Schwelle (Median der anomalen Punkte) -> kritisch
    "severity": {"anomalie": 3, "kritisch": 2, "betriebszustand": 4},
    "dashboard_url": None,           # z. B. https://grafana/d/mahalanobis-anomalie?var-instance={instance}&var-modell={modell}
}


def pruefe_config(sn: dict, dauer_s) -> dict:
    """Ergänzt Standardwerte, prüft Werte und rechnet Dauern um. Gibt die fertige Konfiguration zurück."""
    out = {**STANDARD, **(sn or {})}
    out["severity"] = {**STANDARD["severity"], **((sn or {}).get("severity") or {})}
    if not out["url"]:
        return out
    if not re.match(r"^https?://", str(out["url"])):
        raise ValueError(f"config: servicenow.url muss mit http:// oder https:// beginnen, nicht {out['url']!r}.")
    if not (out["events"] or out["metrics"]):
        raise ValueError("config: servicenow.events und servicenow.metrics sind beide aus.")
    for k, v in out["severity"].items():
        if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 5:
            raise ValueError(f"config: servicenow.severity.{k} muss 1 (Critical) bis 5 (OK) sein, nicht {v!r}.")
    a = out["anteil_min"]
    if isinstance(a, bool) or not isinstance(a, (int, float)) or not 0 < a <= 1:
        raise ValueError(f"config: servicenow.anteil_min muss zwischen 0 und 1 liegen, nicht {a!r}.")
    b = out["bestaetigung_laeufe"]
    if isinstance(b, bool) or not isinstance(b, int) or b < 1:
        raise ValueError(f"config: servicenow.bestaetigung_laeufe muss eine ganze Zahl >= 1 sein, nicht {b!r}.")
    f = out["kritisch_faktor"]
    if isinstance(f, bool) or not isinstance(f, (int, float)) or f <= 1:
        raise ValueError(f"config: servicenow.kritisch_faktor muss > 1 sein, nicht {f!r}.")
    if bool(out["client_cert"]) != bool(out["client_key"]):
        raise ValueError("config: servicenow.client_cert und client_key nur gemeinsam angeben.")
    out["timeout"] = dauer_s(out["timeout"])
    out["fenster"] = dauer_s(out["fenster"])
    out["url"] = str(out["url"]).rstrip("/")
    return out


def _utc(ts) -> pd.Timestamp:
    ts = pd.Timestamp(ts)
    return ts.tz_localize("UTC") if ts.tzinfo is None else ts.tz_convert("UTC")


def _de(x, stellen=1) -> str:
    """Zahl in deutscher Schreibweise."""
    return f"{x:.{stellen}f}".replace(".", ",")


def _prozent(x) -> str:
    return f"{x * 100:.0f} %"


def _zahl(v, stellen=4):
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return round(f, stellen) if math.isfinite(f) else None


class ServiceNowAusgabe:
    def __init__(self, sn: dict, name: str | None, group_labels: list, zustand_pfad: Path | None,
                 dry_run: bool = False):
        self.sn = sn
        self.name = name or "default"
        self.node_label = sn["node_label"] or group_labels[0]
        self.dry_run = dry_run
        self.zustand_pfad = zustand_pfad
        self.zustand: dict[str, dict] = self._laden()
        self.session = requests.Session()
        if sn["username"]:
            self.session.auth = (sn["username"], sn["password"] or "")
        self.session.headers.update({"Content-Type": "application/json", "Accept": "application/json",
                                     **(sn["headers"] or {})})
        self.session.verify = sn["verify_tls"]
        if sn["client_cert"]:
            self.session.cert = (sn["client_cert"], sn["client_key"])

    # ------------------------------------------------------------------ Zustand

    def _laden(self) -> dict:
        if self.zustand_pfad and self.zustand_pfad.exists():
            try:
                return json.loads(self.zustand_pfad.read_text())
            except Exception:
                log.exception("ServiceNow-Zustand %s unlesbar, starte ohne", self.zustand_pfad)
        return {}

    def speichern(self):
        if self.zustand_pfad and not self.dry_run:
            tmp = self.zustand_pfad.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.zustand, indent=1, sort_keys=True, ensure_ascii=False))
            tmp.replace(self.zustand_pfad)

    # ------------------------------------------------------------------ Senden

    def _post(self, pfad: str, nutzlast) -> None:
        url = self.sn["url"] + pfad
        if self.dry_run:
            log.info("[dry-run] ServiceNow POST %s:\n%s", url, json.dumps(nutzlast, indent=1, ensure_ascii=False)[:3000])
            return
        r = self.session.post(url, data=json.dumps(nutzlast, ensure_ascii=False).encode("utf-8"),
                              timeout=self.sn["timeout"])
        if r.status_code >= 300:
            raise RuntimeError(f"MID Server {url}: HTTP {r.status_code} {r.text[:300]}")

    # ------------------------------------------------------------------ Hilfsfunktionen

    def _node(self, labels: dict) -> str:
        n = str(labels.get(self.node_label, ""))
        if self.sn["node_ohne_port"]:
            n = re.sub(r"^\[(.*)\]:\d+$", r"\1", n)          # [IPv6]:Port
            n = re.sub(r"^([^:\[\]]+):\d+$", r"\1", n)       # host:Port
        return n

    def _resource(self, labels: dict) -> str:
        return str(labels.get(self.sn["resource_label"]) or self.name)

    def _dashboard(self, labels: dict) -> str | None:
        vorlage = self.sn["dashboard_url"]
        if not vorlage:
            return None
        try:
            return vorlage.format_map({**{k: str(v) for k, v in labels.items()}, "konfiguration": self.name})
        except (KeyError, ValueError):
            return vorlage

    # ------------------------------------------------------------------ Metriken

    def sende_metriken(self, labels: dict, erg: pd.DataFrame):
        node, res = self._node(labels), self._resource(labels)
        quelle = self.sn["source"]
        z_spalten = [c for c in erg.columns if c.startswith("z_")] if self.sn["metrics_merkmale"] else []
        werte = []
        for ts, zeile in erg.iterrows():
            t_ms = int(_utc(ts).timestamp() * 1000)
            paare = [("mahalanobis_d", zeile.get("mahalanobis_d")),
                     ("mahalanobis_anomalie", 1 if bool(zeile.get("anomalie")) else 0)]
            paare += [(f"mahalanobis_z_{c[2:]}", zeile.get(c)) for c in z_spalten]
            for typ, wert in paare:
                w = _zahl(wert, 6)
                if w is not None:
                    werte.append({"metric_type": typ, "resource_path": res, "node": node, "value": w,
                                  "timestamp": t_ms, "ci2metric_id": {"node": node}, "source": quelle})
        for i in range(0, len(werte), 1000):
            self._post(self.sn["metrics_pfad"], werte[i:i + 1000])
        return len(werte)

    # ------------------------------------------------------------------ Events

    def _bewerte(self, erg: pd.DataFrame) -> dict:
        """Kennwerte des Fensters am Ende des Laufs."""
        ende = erg.index.max()
        f = erg[erg.index > ende - pd.Timedelta(seconds=self.sn["fenster"])]
        anom = f[f["anomalie"].astype(bool)]
        z_spalten = [c for c in f.columns if c.startswith("z_")]
        konst = f["konstant_abweichung"].dropna() if "konstant_abweichung" in f else pd.Series(dtype=object)
        konst_merkmale = sorted({m.strip() for s in konst for m in str(s).split(",") if m.strip()})
        ergebnis = {
            "ende": ende, "n": len(f),
            "anteil": float(f["anomalie"].astype(bool).mean()) if len(f) else 0.0,
            "anteil_konstant": float(len(konst) / len(f)) if len(f) else 0.0,
            "konstant": konst_merkmale,
            "schwelle_d": _zahl(f["schwelle_d"].iloc[-1]) if len(f) else None,
            "d_max": _zahl(f["mahalanobis_d"].max()) if len(f) else None,
        }
        if len(anom):
            verh = anom["mahalanobis_d"] / anom["schwelle_d"]
            z_med = anom[z_spalten].median()
            loo_med = anom[[f"loo_{c[2:]}" for c in z_spalten if f"loo_{c[2:]}" in anom]].median()
            top = z_med.abs().sort_values(ascending=False).index[:5]
            ergebnis.update({
                "verhaeltnis_median": float(verh.median()),
                "verhaeltnis_max": float(verh.max()),
                "haupttreiber": (anom["haupttreiber"].dropna().mode().iat[0]
                                 if anom["haupttreiber"].notna().any() else None),
                "einzelmerkmal": bool((z_med.abs() >= 3).any()),
                "merkmale": {c[2:]: {"z": _zahl(z_med[c], 2), "loo": _zahl(loo_med.get(f"loo_{c[2:]}"), 2)}
                             for c in top},
            })
        return ergebnis

    def verarbeite(self, labels: dict, erg: pd.DataFrame) -> str:
        """Aktualisiert den Zustand einer Instanz und sendet bei Bedarf ein Event. Gibt eine Kurzinfo zurück."""
        if erg.empty:
            return "–"
        node, res = self._node(labels), self._resource(labels)
        schluessel = f"{node}|{res}"
        z = self.zustand.setdefault(schluessel, {"zaehler": 0, "offen": False, "severity": None, "typ": None})
        b = self._bewerte(erg)
        sev = self.sn["severity"]

        betroffen = b["anteil"] >= self.sn["anteil_min"] or b["anteil_konstant"] >= self.sn["anteil_min"]
        z["zaehler"] = z["zaehler"] + 1 if betroffen else 0
        ziel_sev, ziel_typ = None, None
        if z["zaehler"] >= self.sn["bestaetigung_laeufe"]:
            if b["anteil"] >= self.sn["anteil_min"]:
                kritisch = b.get("verhaeltnis_median", 0) >= self.sn["kritisch_faktor"]
                ziel_sev = sev["kritisch"] if kritisch else sev["anomalie"]
                ziel_typ = "Anomalie: Einzelmerkmal" if b.get("einzelmerkmal") else "Anomalie: Korrelationsbruch"
            else:
                ziel_sev, ziel_typ = sev["betriebszustand"], "Betriebszustand außerhalb Referenz"

        if ziel_sev is not None and (not z["offen"] or ziel_sev != z["severity"] or ziel_typ != z["typ"]):
            event = self._event(labels, node, res, b, ziel_sev, ziel_typ)
            self._post(self.sn["events_pfad"], {"records": [event]})
            z.update(offen=True, severity=ziel_sev, typ=ziel_typ)
            return f"Event {ziel_typ}, Schweregrad {ziel_sev}"
        if ziel_sev is None and z["offen"] and z["zaehler"] == 0:
            event = self._event(labels, node, res, b, 0, z["typ"] or "Anomalie")
            event["resolution_state"] = "Closing"
            self._post(self.sn["events_pfad"], {"records": [event]})
            z.update(offen=False, severity=None, typ=None)
            return "Clear gesendet"
        return "offen, unverändert" if z["offen"] else (f"Bestätigung {z['zaehler']}/{self.sn['bestaetigung_laeufe']}"
                                                         if z["zaehler"] else "normal")

    def _event(self, labels, node, res, b, severity, typ) -> dict:
        quelle = self.sn["source"]
        if severity == 0:
            text = f"Anomalie auf {node} ({res}) beendet: {_prozent(b['anteil'])} der Messpunkte der letzten " \
                   f"{self.sn['fenster'] / 60:.0f} min anomal."
        elif typ.startswith("Betriebszustand"):
            text = (f"{node} ({res}): Betriebszustand außerhalb der Referenz – in der Referenz konstante "
                    f"Merkmale weichen ab: {', '.join(b['konstant'])}. Die Anomaliebewertung ist für diesen "
                    f"Zustand nicht aussagekräftig.")
        else:
            merkmale = b.get("merkmale", {})
            if typ.endswith("Einzelmerkmal"):
                art = "Einzelne Messgrößen weichen deutlich ab."
                liste = ", ".join(f"{m} (z = {'+' if w['z'] >= 0 else '−'}{_de(abs(w['z']))})"
                                  for m, w in merkmale.items() if w["z"] is not None and abs(w["z"]) >= 2)
                treiber = f"Auffällige Merkmale: {liste or '–'}."
            else:
                art = "Alle Einzelwerte liegen im Normalbereich, aber ihre Kombination ist untypisch."
                nach_loo = sorted(((m, w["loo"]) for m, w in merkmale.items() if w["loo"] is not None),
                                  key=lambda x: -x[1])[:3]
                treiber = ("Stärkster Beitrag zum gestörten Zusammenhang (Leave-one-out): "
                           + (", ".join(f"{m} ({_de(v)})" for m, v in nach_loo) or "–") + ".")
            text = (f"Anhaltende Anomalie auf {node} ({res}): {_prozent(b['anteil'])} der Messpunkte der letzten "
                    f"{self.sn['fenster'] / 60:.0f} min anomal, Mahalanobis-Distanz bis {_de(b['d_max'])} "
                    f"(Schwelle {_de(b['schwelle_d'])}). {art} Haupttreiber: {b.get('haupttreiber') or '–'}. "
                    f"{treiber}")
        info = {
            "konfiguration": self.name,
            "labels": {k: str(v) for k, v in labels.items()},
            "anteil_anomal": _zahl(b["anteil"], 3),
            "d_max": b["d_max"], "schwelle_d": b["schwelle_d"],
            "d_verhaeltnis_median": _zahl(b.get("verhaeltnis_median"), 2),
            "d_verhaeltnis_max": _zahl(b.get("verhaeltnis_max"), 2),
            "haupttreiber": b.get("haupttreiber"),
            "merkmale": b.get("merkmale", {}),
            "konstant_abweichung": b["konstant"],
            "fenster_minuten": round(self.sn["fenster"] / 60),
            "messpunkte_im_fenster": b["n"],
        }
        link = self._dashboard(labels)
        if link:
            info["dashboard"] = link
        return {
            "source": quelle,
            "event_class": self.sn["event_class"] or f"mahalanobis_service/{self.name}",
            "node": node,
            "resource": res,
            "metric_name": "mahalanobis_d",
            "type": typ,
            "severity": str(severity),
            "message_key": f"{quelle}:{self.name}:{node}:{res}",
            "time_of_event": _utc(b["ende"]).strftime("%Y-%m-%d %H:%M:%S"),
            "description": text,
            "additional_info": json.dumps({k: v for k, v in info.items() if v is not None}, ensure_ascii=False),
        }
