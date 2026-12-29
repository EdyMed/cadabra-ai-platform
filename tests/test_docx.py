"""Lectura de .docx de clientes: funciona con documentos reales y resiste archivos hostiles."""
import asyncio
import io
import sys
import time
import zipfile

import pytest

from cadabra.conversations import leer_docx, multimedia
from cadabra.messaging.media import Archivo

MIME_DOCX = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
NS = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'


def _xml(cuerpo: str, cabecera: str = '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>') -> str:
    return f"{cabecera}<w:document {NS}><w:body>{cuerpo}</w:body></w:document>"


def _docx(cuerpo: str, **extra) -> bytes:
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<Types/>")
        z.writestr("word/document.xml", _xml(cuerpo, **extra))
    return b.getvalue()


def _p(texto: str) -> str:
    return f"<w:p><w:r><w:t>{texto}</w:t></w:r></w:p>"


async def _leer(contenido: bytes, filename: str = "pedido.docx", mime: str = MIME_DOCX) -> str:
    return await multimedia.a_texto(multimedia.Medio("document", filename=filename), Archivo(contenido, mime),
                                    None, "w", "v")  # type: ignore[arg-type]


# ── el texto que se extrae ──────────────────────────────────────────────────────────────────────────────────

def test_parrafos_saltos_tabs_y_tablas():
    cuerpo = (
        _p("Pedido para el viernes")
        + "<w:p><w:r><w:t>Cantidad</w:t><w:tab/><w:t>20</w:t><w:br/><w:t>empanadas</w:t></w:r></w:p>"
        + "<w:p><w:r><w:delText>texto eliminado</w:delText></w:r></w:p>"       # cambio rastreado: no cuenta
        + "<w:tbl><w:tr><w:tc>" + _p("Producto") + "</w:tc><w:tc>" + _p("Precio") + "</w:tc></w:tr>"
        + "<w:tr><w:tc>" + _p("Pan") + _p("amasado") + "</w:tc><w:tc>" + _p("1.500") + "</w:tc></w:tr></w:tbl>"
        + "<w:sdt><w:sdtContent>" + _p("Dentro de un control") + "</w:sdtContent></w:sdt>"
        + _p("   ")                                        # párrafo vacío: no genera línea
    )
    assert list(leer_docx.lineas_docx(_docx(cuerpo))) == [
        "Pedido para el viernes", "Cantidad\t20\nempanadas", "Producto | Precio", "Pan amasado | 1.500",
        "Dentro de un control"]


def test_acota_el_texto():
    cuerpo = "".join(_p("x" * 1000) for _ in range(200))
    assert len(leer_docx.extraer_docx(_docx(cuerpo))) <= leer_docx.MAX_TEXTO_DOCX


# ── archivos hostiles ───────────────────────────────────────────────────────────────────────────────────────

def test_rechaza_doctype_y_entidades():
    bomba = ('<?xml version="1.0"?><!DOCTYPE lol [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;&a;&a;">]>'
             f'<w:document {NS}><w:body><w:p><w:r><w:t>&b;</w:t></w:r></w:p></w:body></w:document>')
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("word/document.xml", bomba)
    with pytest.raises(leer_docx.DocxInvalido):
        leer_docx.extraer_docx(b.getvalue())


def test_rechaza_una_bomba_de_descompresion_sin_gastar_memoria():
    enorme = _xml(_p("a") * 4_000_000)                       # ~100 MB de XML que comprimen a pocos KB
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("word/document.xml", enorme)
    assert len(b.getvalue()) < 1024 * 1024
    inicio = time.perf_counter()
    with pytest.raises(leer_docx.DocxInvalido):
        leer_docx.extraer_docx(b.getvalue())
    assert time.perf_counter() - inicio < 2


def test_rechaza_xml_que_no_es_utf8():
    utf16 = _xml(_p("hola")).encode("utf-16")
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        z.writestr("word/document.xml", utf16)
    with pytest.raises(leer_docx.DocxInvalido):
        leer_docx.extraer_docx(b.getvalue())
    with pytest.raises(leer_docx.DocxInvalido):
        leer_docx.extraer_docx(_docx(_p("hola"), cabecera='<?xml version="1.0" encoding="ISO-8859-1"?>'))


def test_rechaza_lo_que_no_es_un_docx():
    otro = io.BytesIO()
    with zipfile.ZipFile(otro, "w") as z:
        z.writestr("xl/workbook.xml", "<workbook/>")          # un Excel
    for contenido in (otro.getvalue(), b"no soy un zip", b""):
        with pytest.raises(leer_docx.DocxInvalido):
            leer_docx.extraer_docx(contenido)


def test_rechaza_un_zip_con_miles_de_entradas():
    b = io.BytesIO()
    with zipfile.ZipFile(b, "w") as z:
        for i in range(leer_docx.MAX_ENTRADAS + 10):
            z.writestr(f"f{i}", "")
        z.writestr("word/document.xml", _xml(_p("hola")))
    with pytest.raises(leer_docx.DocxInvalido):
        leer_docx.extraer_docx(b.getvalue())


def test_profundidad_limitada():
    anidado = "<w:sdt><w:sdtContent>" * 200 + _p("muy adentro") + "</w:sdtContent></w:sdt>" * 200
    assert leer_docx.extraer_docx(_docx(_p("arriba") + anidado)) == "arriba"      # lo demasiado hondo se ignora


# ── lo que ve el agente (proceso real) ──────────────────────────────────────────────────────────────────────

async def test_un_docx_se_lee_en_un_proceso_aparte():
    texto = await _leer(_docx(_p("Quiero 30 pizzas medianas para el sábado")))
    assert texto.startswith("[El cliente envió un DOCUMENTO (pedido.docx). Contenido extraído:")
    assert "Quiero 30 pizzas medianas para el sábado" in texto


async def test_se_reconoce_por_el_tipo_o_por_la_extension():
    datos = _docx(_p("hola mundo"))
    assert "hola mundo" in await _leer(datos, filename="sin_extension", mime=MIME_DOCX)
    assert "hola mundo" in await _leer(datos, filename="PEDIDO.DOCX", mime="application/octet-stream")


async def test_un_docx_roto_o_hostil_cae_al_respaldo():
    for contenido in (b"PK\x03\x04basura", _docx(_p("a") * 3).replace(b"word/document.xml", b"word/otra-cosa.xml  ")):
        assert "no pude extraer texto" in await _leer(contenido)


async def test_un_docx_enorme_ni_se_abre(monkeypatch):
    async def no_debe_llamarse(*_a, **_k):
        raise AssertionError("no debería leer un archivo de más de MAX_BYTES_PDF")

    monkeypatch.setattr(multimedia, "_leer_en_proceso_aparte", no_debe_llamarse)
    assert "no pude extraer texto" in await _leer(b"PK" + b"0" * multimedia.MAX_BYTES_PDF)


@pytest.mark.parametrize(("nombre", "mime"), [
    ("hoja.xlsx", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"),
    ("antiguo.doc", "application/msword"),
    ("slides.pptx", "application/vnd.openxmlformats-officedocument.presentationml.presentation"),
    ("nota.txt", "text/plain"),
])
async def test_otros_formatos_siguen_sin_leerse(monkeypatch, nombre, mime):
    async def no_debe_llamarse(*_a, **_k):
        raise AssertionError("solo se leen PDF y .docx")

    monkeypatch.setattr(multimedia, "_leer_en_proceso_aparte", no_debe_llamarse)
    assert "no pude extraer texto" in await _leer(_docx(_p("hola")), filename=nombre, mime=mime)


async def test_si_tarda_demasiado_se_mata_el_proceso_y_se_conserva_lo_leido(monkeypatch):
    lector = ("import sys, time; sys.stdin.buffer.read(); sys.stdout.write('primera linea del pedido\\n'); "
              "sys.stdout.flush(); time.sleep(60)")
    monkeypatch.setattr(multimedia, "_COMANDO_DOCX", [sys.executable, "-c", lector])
    monkeypatch.setattr(multimedia, "TIMEOUT_PDF_SEGUNDOS", 1.5)
    procesos = []
    original = asyncio.create_subprocess_exec

    async def espiar(*args, **kwargs):
        p = await original(*args, **kwargs)
        procesos.append(p)
        return p

    monkeypatch.setattr(asyncio, "create_subprocess_exec", espiar)
    texto = await _leer(_docx(_p("x")))
    assert "primera linea del pedido" in texto and procesos[0].returncode is not None


def test_el_aviso_de_tipos_no_soportados_menciona_word():
    assert "Word" in multimedia.AVISO_OTROS
