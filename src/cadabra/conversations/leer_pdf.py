"""Lectura de un PDF desconocido, pensada para correr en un proceso aparte (auditoría P-15).

Un PDF que manda un cliente es una entrada hostil posible. Medido: con 20.000 páginas, pypdf tarda ~9 s en armar el árbol
de páginas ANTES de entregar la primera, así que limitar las páginas no acota el tiempo; y un hilo no se puede matar. Por
eso conversations/multimedia.py ejecuta este módulo como `python -m cadabra.conversations.leer_pdf`, le pasa el PDF por la
entrada estándar y lo mata si pasa del plazo. Este módulo importa lo mínimo (solo pypdf) para arrancar rápido.
"""
import io
import sys
from collections.abc import Iterator

from pypdf import PdfReader

MAX_PAGINAS_PDF = 30
MAX_TEXTO_PDF = 20_000          # caracteres leídos; al agente le llegan 4.000 (multimedia.texto_documento)
MAX_MEMORIA_BYTES = 768 * 1024 * 1024


def paginas_pdf(contenido: bytes, max_paginas: int = MAX_PAGINAS_PDF) -> Iterator[str]:
    """Texto de cada página, en orden, hasta `max_paginas` páginas o MAX_TEXTO_PDF caracteres en total.

    Leer una sola página puede tardar segundos (medido: una boleta con código de barras, ~3 s con pypdf 7.1), así que se
    entrega página por página: si vence el plazo, el que llama conserva lo que ya llegó.
    """
    lector = PdfReader(io.BytesIO(contenido))
    total = 0
    for i, pagina in enumerate(lector.pages):
        if i >= max_paginas or total >= MAX_TEXTO_PDF:
            return
        texto = pagina.extract_text() or ""
        total += len(texto)
        yield texto


def extraer_pdf(contenido: bytes, max_paginas: int = MAX_PAGINAS_PDF) -> str:
    """Texto del comienzo del PDF: como máximo `max_paginas` páginas y MAX_TEXTO_PDF caracteres."""
    return "\n".join(paginas_pdf(contenido, max_paginas))[:MAX_TEXTO_PDF]


def _limitar_memoria() -> None:
    try:
        import resource  # solo en Linux/macOS (el servidor); en Windows se omite
        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORIA_BYTES, MAX_MEMORIA_BYTES))
    except (ImportError, ValueError, OSError):
        pass


def main() -> int:
    _limitar_memoria()
    salida = sys.stdout.buffer
    for texto in paginas_pdf(sys.stdin.buffer.read()):
        salida.write(texto.encode("utf-8") + b"\n")
        salida.flush()          # cada página llega apenas termina, no al final
    return 0


if __name__ == "__main__":
    sys.exit(main())
