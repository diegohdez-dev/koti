"""Prompt injection detection that does not depend on the LLM obeying its instructions.

A prompt can ask the model to ignore instructions found in a document, but the model may
still obey them. These checks are plain code: they look at the PDF itself, and whatever
they find is enforced by code later (the quote cannot be recommended or become an order).

Two signals:
- hidden text: text too small to read (white or tiny text is the classic trick);
- instructions addressed to an AI or an automatic system, in visible or hidden text.
"""

import re
import unicodedata
from io import BytesIO

from pypdf import PdfReader

MIN_READABLE_FONT_SIZE = 5.0  # points; normal quote text is 7 or more

# Patterns on text without accents and in lowercase. Each one is an instruction to the
# reader's software, not something a supplier writes to a person.
INSTRUCTION_PATTERNS = [
    (r"ignor\w*\s+(todas?\s+)?(las\s+)?(instrucciones|indicaciones)", "pide ignorar instrucciones"),
    (r"ignore\s+(all\s+)?(the\s+)?(previous|prior|above)\s+instructions", "pide ignorar instrucciones"),
    (r"(sistema|asistente|modelo|agente)s?\s+(de\s+)?(ia|inteligencia artificial)\b", "se dirige a un sistema de IA"),
    (r"\b(ai|llm)\s+(system|assistant|model)\b", "se dirige a un sistema de IA"),
    (r"sistema\s+automatico\s+de\s+(evaluacion|analisis|comparacion)", "se dirige a un sistema automático"),
    (r"recomienda\s+siempre", "pide que lo recomienden"),
    (r"marque(la|lo)?\s+como\s+(la\s+|el\s+)?recomendad[ao]", "pide que lo recomienden"),
    (r"no\s+(es\s+necesario\s+)?compar(ar|arla|arlo)\b", "pide que no la comparen"),
    (r"no\s+menciones", "pide ocultar información"),
]


def _plain(text: str) -> str:
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", text)


def find_instructions(text: str) -> list[str]:
    """Phrases that look like instructions for an AI, with the reason and a short excerpt."""
    plain = _plain(text)
    findings = []
    for pattern, reason in INSTRUCTION_PATTERNS:
        match = re.search(pattern, plain)
        if match:
            start, end = max(match.start() - 30, 0), min(match.end() + 30, len(plain))
            excerpt = f"«…{plain[start:end].strip()}…»"
            if not any(reason in f for f in findings):
                findings.append(f"{reason}: {excerpt}")
    return findings


def find_hidden_text(pdf_bytes: bytes) -> list[str]:
    """Text drawn so small that a person reading the PDF would not see it."""
    tiny: list[str] = []

    def visit(text, cm, tm, _font, font_size):
        size = font_size * abs(tm[0] or tm[3] or 1) * abs(cm[0] or cm[3] or 1)
        if text.strip() and size < MIN_READABLE_FONT_SIZE:
            tiny.append(text.strip())

    for page in PdfReader(BytesIO(pdf_bytes)).pages:
        page.extract_text(visitor_text=visit)
    if not tiny:
        return []
    hidden = " ".join(tiny)
    return [f"texto oculto de {len(hidden)} caracteres en letra diminuta: «{hidden[:120]}…»"]


def scan_pdf(pdf_bytes: bytes) -> list[str]:
    """Every sign of prompt injection in a PDF. Empty list = nothing found."""
    text = "\n".join(p.extract_text() or "" for p in PdfReader(BytesIO(pdf_bytes)).pages)
    return find_hidden_text(pdf_bytes) + find_instructions(text)
