#!/usr/bin/env python3
"""
Erzeugt die Word- und PDF-Fassung der Modelldokumentation aus README.md.

  README.md  ->  Mahalanobis-Anomalieerkennung – Modelldokumentation.md   (Kopie)
             ->  Mahalanobis-Anomalieerkennung – Modelldokumentation.docx (pandoc)
             ->  Modelldokumentation.pdf, Mahalanobis-Anomalieerkennung – Doku.pdf (LibreOffice)

Aufruf aus dem Wurzelverzeichnis des Repos:
  python doku/doku_bauen.py

Voraussetzungen
  Python-Pakete: pip install -r doku/requirements.txt   (pypandoc_binary bringt pandoc mit)
  Programme:     Graphviz (dot) und LibreOffice (soffice) im PATH

Hinweise
  - Formeln (```math-Blöcke) werden mit matplotlib als Bilder gerendert: Word-Formeln (OMML)
    bleiben beim PDF-Export mit LibreOffice leer.
  - Das Datenfluss-Diagramm steht in README.md als Mermaid-Block (für GitHub) und hier als
    doku/datenfluss.dot (für DOCX/PDF). Bei Änderungen beide anpassen.
  - Die alte DOCX taugt nicht als --reference-doc (Tabellen zerfallen); verwendet wird das
    Standard-Layout von pandoc.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import pypandoc
from PIL import Image

REPO = Path(__file__).resolve().parent.parent
QUELLE = REPO / "README.md"
NAME = "Mahalanobis-Anomalieerkennung – Modelldokumentation"
MD_KOPIE = REPO / f"{NAME}.md"
DOCX = REPO / f"{NAME}.docx"
PDFS = [REPO / "Modelldokumentation.pdf", REPO / "Mahalanobis-Anomalieerkennung – Doku.pdf"]
DOT = REPO / "doku" / "datenfluss.dot"

DPI = 250
SKALIERUNG = 0.72   # Formelbilder etwa in Fließtextgröße


def formel_bild(tex: str, ziel: Path) -> float:
    """Rendert eine Formel als PNG und gibt die Breite in cm für das Dokument zurück."""
    # matplotlib-mathtext kennt \textstyle und \big nicht; \dfrac für gut lesbare Brüche
    tex = (tex.replace(r"\textstyle", "").replace(r"\big(", "(").replace(r"\big)", ")")
              .replace(r"\qquad", r"\quad\quad").replace(r"\frac", r"\dfrac"))
    matplotlib.rcParams["mathtext.fontset"] = "dejavusans"
    fig = plt.figure()
    fig.text(0, 0, f"${tex}$", fontsize=15)
    fig.savefig(ziel, dpi=DPI, bbox_inches="tight", pad_inches=0.05, facecolor="white")
    plt.close(fig)
    return Image.open(ziel).size[0] / DPI * 2.54 * SKALIERUNG


def main() -> int:
    for prog in ("dot", "soffice"):
        if not shutil.which(prog):
            print(f"Fehler: {prog} nicht gefunden (Graphviz bzw. LibreOffice installieren).", file=sys.stderr)
            return 1

    text = QUELLE.read_text(encoding="utf-8")
    with tempfile.TemporaryDirectory() as tmp:
        tmp = Path(tmp)

        # Datenfluss-Diagramm
        subprocess.run(["dot", "-Tpng", f"-Gdpi={DPI}", str(DOT), "-o", str(tmp / "datenfluss.png")], check=True)
        md, n = re.subn(r"```mermaid\n.*?```",
                        "![Datenfluss · Lesen, Referenzmodell, Bewertung je Instanz](datenfluss.png){width=16cm}",
                        text, count=1, flags=re.S)
        if n != 1:
            print("Warnung: kein Mermaid-Block gefunden, Diagramm nicht eingefügt.", file=sys.stderr)

        # Formeln
        nummer = 0

        def ersetze(m: re.Match) -> str:
            nonlocal nummer
            nummer += 1
            breite = formel_bild(m.group(1).strip(), tmp / f"formel{nummer}.png")
            return f"![](formel{nummer}.png){{width={breite:.2f}cm}}\\\n"

        md = re.sub(r"```math\n(.*?)\n```", ersetze, md, flags=re.S)

        # erste Überschrift als Dokumenttitel
        titel = re.match(r"# (.+)\n", md).group(1)
        md = re.sub(r"\A# .+\n", "", md)
        (tmp / "doku.md").write_text(md, encoding="utf-8")

        docx = tmp / "doku.docx"
        pypandoc.convert_file(str(tmp / "doku.md"), "docx",
                              format="markdown+pipe_tables-implicit_figures", outputfile=str(docx),
                              extra_args=["-M", f"title={titel}", "-M", "lang=de-DE",
                                          f"--resource-path={tmp}"])

        # PDF mit eigenem LibreOffice-Profil (stört keine laufende Instanz)
        subprocess.run(["soffice", f"-env:UserInstallation=file://{tmp / 'lo-profil'}", "--headless",
                        "--convert-to", "pdf", str(docx), "--outdir", str(tmp)],
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        pdf = tmp / "doku.pdf"
        if not pdf.exists():
            print("Fehler: LibreOffice hat kein PDF erzeugt.", file=sys.stderr)
            return 1

        shutil.copyfile(QUELLE, MD_KOPIE)
        shutil.copyfile(docx, DOCX)
        for ziel in PDFS:
            shutil.copyfile(pdf, ziel)

    print(f"{nummer} Formel(n), erzeugt:")
    for p in (MD_KOPIE, DOCX, *PDFS):
        print("  ", p.relative_to(REPO))
    return 0


if __name__ == "__main__":
    sys.exit(main())
