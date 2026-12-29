"""Lectura del texto de un .docx desconocido, pensada para correr en un proceso aparte (igual que leer_pdf.py).

Un .docx es un zip con XML. Se lee con la biblioteca estándar, sin dependencias nuevas, y asumiendo que el archivo puede
ser hostil (lo manda un cliente):
- solo se abre `word/document.xml`, nunca se extrae nada a disco;
- el XML se lee con un tope de bytes, aunque la cabecera del zip diga otra cosa (bomba de descompresión);
- se rechaza todo XML con DOCTYPE o ENTITY (Word nunca los emite) o que no sea UTF-8 (expansión de entidades, XXE);
- se limita el número de entradas del zip, la profundidad que se recorre y el texto que se conserva.
Se ejecuta como `python -m cadabra.conversations.leer_docx`, con el archivo por la entrada estándar; el que lo llama lo
mata si pasa del plazo (conversations/multimedia.py).
"""
import io
import re
import sys
import zipfile
from collections.abc import Iterator
from xml.etree import ElementTree

MAX_XML_BYTES = 5 * 1024 * 1024
MAX_ENTRADAS = 2000
MAX_PROFUNDIDAD = 20
MAX_TEXTO_DOCX = 20_000          # caracteres leídos; al agente le llegan 4.000 (multimedia.texto_documento)
MAX_MEMORIA_BYTES = 768 * 1024 * 1024

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
CONTENEDORES = {W + "sdt", W + "sdtContent", W + "customXml", W + "ins", W + "smartTag"}


class DocxInvalido(Exception):
    """No es un .docx legible o supera algún límite."""


def _xml_principal(contenido: bytes) -> bytes:
    try:
        z = zipfile.ZipFile(io.BytesIO(contenido))
    except zipfile.BadZipFile as e:
        raise DocxInvalido("no es un zip") from e
    with z:
        if len(z.infolist()) > MAX_ENTRADAS:
            raise DocxInvalido("demasiadas entradas")
        try:
            info = z.getinfo("word/document.xml")
        except KeyError as e:
            raise DocxInvalido("no es un documento de Word") from e
        if info.file_size > MAX_XML_BYTES:
            raise DocxInvalido("documento demasiado grande")
        with z.open(info) as f:
            datos = f.read(MAX_XML_BYTES + 1)      # la cabecera puede mentir: se lee con tope
    if len(datos) > MAX_XML_BYTES:
        raise DocxInvalido("documento demasiado grande")
    cuerpo = datos[3:] if datos.startswith(b"\xef\xbb\xbf") else datos
    codificacion = re.search(rb'encoding\s*=\s*["\']([^"\']+)["\']', cuerpo[:200])
    if not cuerpo.lstrip().startswith(b"<") or (codificacion and codificacion.group(1).lower() != b"utf-8"):
        raise DocxInvalido("XML no UTF-8")
    if b"<!DOCTYPE" in datos or b"<!ENTITY" in datos:
        raise DocxInvalido("XML con DOCTYPE o ENTITY")
    return datos


def _texto_parrafo(p: ElementTree.Element) -> str:
    partes: list[str] = []
    for e in p.iter():
        if e.tag == W + "t":
            partes.append(e.text or "")
        elif e.tag == W + "tab":
            partes.append("\t")
        elif e.tag in (W + "br", W + "cr"):
            partes.append("\n")
    return "".join(partes).strip()


def _lineas(elem: ElementTree.Element, profundidad: int = 0) -> Iterator[str]:
    if profundidad > MAX_PROFUNDIDAD:
        return
    for h in elem:
        if h.tag == W + "p":
            texto = _texto_parrafo(h)
            if texto:
                yield texto
        elif h.tag == W + "tbl":
            for fila in h.findall(W + "tr"):
                celdas = [" ".join(_lineas(c, profundidad + 1)) for c in fila.findall(W + "tc")]
                texto = " | ".join(c for c in celdas if c)
                if texto:
                    yield texto
        elif h.tag in CONTENEDORES:
            yield from _lineas(h, profundidad + 1)


def lineas_docx(contenido: bytes) -> Iterator[str]:
    """Párrafos del cuerpo del documento, en orden (una tabla = una línea por fila, celdas separadas por " | ")."""
    raiz = ElementTree.fromstring(_xml_principal(contenido))
    cuerpo = raiz.find(W + "body")
    if cuerpo is None:
        raise DocxInvalido("sin cuerpo")
    total = 0
    for linea in _lineas(cuerpo):
        if total >= MAX_TEXTO_DOCX:
            return
        total += len(linea)
        yield linea


def extraer_docx(contenido: bytes) -> str:
    return "\n".join(lineas_docx(contenido))[:MAX_TEXTO_DOCX]


def _limitar_memoria() -> None:
    try:
        import resource  # solo en Linux/macOS (el servidor); en Windows se omite
        resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORIA_BYTES, MAX_MEMORIA_BYTES))
    except (ImportError, ValueError, OSError):
        pass


def main() -> int:
    _limitar_memoria()
    salida = sys.stdout.buffer
    for linea in lineas_docx(sys.stdin.buffer.read()):
        salida.write(linea.encode("utf-8") + b"\n")
        salida.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
