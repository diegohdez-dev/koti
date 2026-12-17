"""Build the documentation files: the flow diagram as PNG and the code guide as PDF.

Uses Chrome (or Edge) in headless mode, so nothing else needs to be installed.

    .venv\\Scripts\\python scripts\\build_docs.py

Inputs:  docs/img/flujo-sistema.svg, docs/img/flujo-odoo.svg, docs/GUIA-DEL-CODIGO.md
Outputs: docs/img/flujo-sistema.png, docs/img/flujo-odoo.png, docs/GUIA-DEL-CODIGO.pdf
"""

import subprocess
import sys
import tempfile
from pathlib import Path

import markdown

DOCS = Path(__file__).resolve().parent.parent / "docs"
BROWSERS = [
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
    Path("/usr/bin/google-chrome"),
    Path("/usr/bin/chromium"),
]

CSS = """
@page { size: A4; margin: 16mm 14mm; }
body { font-family: "Segoe UI", Arial, sans-serif; font-size: 10.5pt; line-height: 1.5; color: #2C2C2A; }
h1 { font-size: 20pt; color: #0C447C; border-bottom: 2px solid #185FA5; padding-bottom: 4px; }
h2 { font-size: 15pt; color: #0C447C; margin-top: 22px; break-after: avoid; }
h3 { font-size: 12pt; color: #085041; margin-top: 16px; break-after: avoid; }
code { font-family: Consolas, monospace; font-size: 9pt; background: #F1EFE8; padding: 1px 4px; border-radius: 3px; }
pre { background: #F1EFE8; padding: 8px; border-radius: 6px; white-space: pre-wrap; }
table { border-collapse: collapse; width: 100%; margin: 8px 0; font-size: 9pt; }
th, td { border: 1px solid #D3D1C7; padding: 4px 6px; vertical-align: top; text-align: left; }
th { background: #E6F1FB; color: #0C447C; }
tr { break-inside: avoid; }
a { color: #185FA5; text-decoration: none; }
img { max-width: 100%; display: block; margin: 10px auto; }
hr { border: none; border-top: 1px solid #D3D1C7; margin: 18px 0; }
li { margin: 2px 0; }
"""


def find_browser() -> Path:
    for path in BROWSERS:
        if path.exists():
            return path
    sys.exit("No encontré Chrome ni Edge para generar los archivos.")


def run(browser: Path, *args: str) -> None:
    subprocess.run([str(browser), "--headless=new", "--disable-gpu", "--no-first-run", *args],
                   check=True, capture_output=True, timeout=120)


DIAGRAMS = {"flujo-sistema.svg": (1000, 1320), "flujo-odoo.svg": (1000, 1040)}  # the SVGs' width and height


def build_png(browser: Path, name: str) -> Path:
    svg = DOCS / "img" / name
    png = svg.with_suffix(".png")
    width, height = DIAGRAMS[name]
    run(browser, f"--screenshot={png}", f"--window-size={width},{height}",
        "--force-device-scale-factor=2", "--hide-scrollbars", svg.as_uri())
    return png


def build_pdf(browser: Path) -> Path:
    source = DOCS / "GUIA-DEL-CODIGO.md"
    pdf = source.with_suffix(".pdf")
    body = markdown.markdown(source.read_text(encoding="utf-8"), extensions=["tables", "fenced_code"])
    html = (
        f'<!DOCTYPE html><html lang="es"><head><meta charset="utf-8">'
        f'<base href="{DOCS.as_uri()}/"><title>Guía del código</title><style>{CSS}</style></head>'
        f"<body>{body}</body></html>"
    )
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "guia.html"
        page.write_text(html, encoding="utf-8")
        run(browser, f"--print-to-pdf={pdf}", "--no-pdf-header-footer", page.as_uri())
    return pdf


def main() -> None:
    browser = find_browser()
    for name in DIAGRAMS:
        print(f"Imagen: {build_png(browser, name)}")
    print(f"PDF:    {build_pdf(browser)}")


if __name__ == "__main__":
    main()
