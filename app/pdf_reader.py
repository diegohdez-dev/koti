"""Extract plain text from a PDF."""

from io import BytesIO

from pypdf import PdfReader

MIN_TEXT_CHARS = 20


class EmptyPdfTextError(ValueError):
    """The PDF has no extractable text, usually because it is a scanned image."""


def extract_text(pdf_bytes: bytes) -> str:
    reader = PdfReader(BytesIO(pdf_bytes))
    text = "\n".join(page.extract_text() or "" for page in reader.pages).strip()
    if len(text) < MIN_TEXT_CHARS:
        raise EmptyPdfTextError(
            "El PDF no tiene texto que se pueda extraer; probablemente es una imagen escaneada."
        )
    return text
