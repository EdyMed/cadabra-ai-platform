"""Auditoría P-15: un PDF de un cliente no puede congelar al worker ni gastar sin límite."""
import asyncio
import io
import sys
import time

import pytest
from pypdf import PdfWriter

from cadabra.conversations import leer_pdf, multimedia
from cadabra.messaging.media import Archivo


def _pdf_en_blanco(paginas: int) -> bytes:
    w = PdfWriter()
    for _ in range(paginas):
        w.add_blank_page(width=100, height=100)
    b = io.BytesIO()
    w.write(b)
    return b.getvalue()


def _pdf_con_texto(texto: str) -> bytes:
    """Un PDF mínimo de una página con texto extraíble."""
    contenido = f"BT /F1 12 Tf 10 100 Td ({texto}) Tj ET".encode()
    objetos = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length %d >>\nstream\n" % len(contenido) + contenido + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    salida, offsets = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objetos, 1):
        offsets.append(len(salida))
        salida += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(salida)
    salida += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objetos) + 1)
    for off in offsets:
        salida += b"%010d 00000 n \n" % off
    salida += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objetos) + 1, xref)
    return bytes(salida)


def _doc(contenido: bytes) -> tuple[multimedia.Medio, Archivo]:
    return multimedia.Medio("document", filename="pedido.pdf"), Archivo(contenido, "application/pdf")


async def _leer(contenido: bytes) -> str:
    medio, archivo = _doc(contenido)
    return await multimedia.a_texto(medio, archivo, None, "w", "v")  # type: ignore[arg-type]


class _Pagina:
    def __init__(self, lector: "_Lector", i: int) -> None:
        self.lector, self.i = lector, i

    def extract_text(self) -> str:
        self.lector.leidas.append(self.i)
        return self.lector.texto


class _Lector:
    """Sustituto de PdfReader: registra qué páginas se leyeron."""
    def __init__(self, paginas: int = 1000, texto: str = "hola ") -> None:
        self.texto, self.leidas = texto, []
        self.pages = [_Pagina(self, i) for i in range(paginas)]


# ── leer_pdf.extraer_pdf (corre en el proceso aparte) ────────────────────────────────────────────────────────

def test_solo_lee_las_primeras_paginas(monkeypatch):
    lector = _Lector(paginas=1000)
    monkeypatch.setattr(leer_pdf, "PdfReader", lambda _b: lector)
    leer_pdf.extraer_pdf(b"x")
    assert lector.leidas == list(range(leer_pdf.MAX_PAGINAS_PDF))


def test_corta_cuando_ya_hay_suficiente_texto(monkeypatch):
    lector = _Lector(paginas=1000, texto="x" * 8000)
    monkeypatch.setattr(leer_pdf, "PdfReader", lambda _b: lector)
    texto = leer_pdf.extraer_pdf(b"x")
    assert len(lector.leidas) == 3 and len(texto) == leer_pdf.MAX_TEXTO_PDF


# ── multimedia: lo que ve el agente ──────────────────────────────────────────────────────────────────────────

async def test_un_pdf_normal_se_lee_en_un_proceso_aparte(monkeypatch):
    monkeypatch.setenv("CADABRA_META_APP_SECRET", "secreto-que-no-debe-llegar")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-que-no-debe-llegar")
    entornos = []
    original = asyncio.create_subprocess_exec

    async def espiar(*args, **kwargs):
        entornos.append(kwargs["env"])
        return await original(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", espiar)
    texto = await _leer(_pdf_con_texto("Pedido: 20 empanadas"))
    assert "Pedido: 20 empanadas" in texto and texto.startswith("[El cliente envió un DOCUMENTO (pedido.pdf)")
    assert len(entornos) == 1 and not [k for k in entornos[0] if k.upper().startswith(("CADABRA_", "OPENAI"))]


async def test_pdf_demasiado_grande_ni_se_abre(monkeypatch):
    async def no_debe_llamarse(*_a, **_k):
        raise AssertionError("no debería leer un PDF de más de MAX_BYTES_PDF")

    monkeypatch.setattr(multimedia, "_leer_en_proceso_aparte", no_debe_llamarse)
    texto = await _leer(b"%PDF-" + b"0" * multimedia.MAX_BYTES_PDF)
    assert "no pude extraer texto" in texto


async def test_si_tarda_demasiado_se_mata_el_proceso_y_el_turno_sigue(monkeypatch):
    monkeypatch.setattr(multimedia, "TIMEOUT_PDF_SEGUNDOS", 0.5)
    procesos = []
    original = asyncio.create_subprocess_exec

    async def espiar(*args, **kwargs):
        p = await original(*args, **kwargs)
        procesos.append(p)
        return p

    monkeypatch.setattr(asyncio, "create_subprocess_exec", espiar)
    pdf = _pdf_en_blanco(8_000)          # armar su árbol de páginas tarda varios segundos (medido: 20.000 → 9 s)
    latidos = 0

    async def latir():
        nonlocal latidos
        while True:
            await asyncio.sleep(0.01)
            latidos += 1

    tarea = asyncio.create_task(latir())
    inicio = time.perf_counter()
    texto = await _leer(pdf)
    transcurrido = time.perf_counter() - inicio
    tarea.cancel()
    assert transcurrido < 3.0                                  # no esperó a que el PDF terminara
    assert "no pude extraer texto" in texto                    # el turno sigue con el texto de respaldo
    assert latidos >= 20                                       # el bucle de eventos nunca se detuvo
    assert len(procesos) == 1 and procesos[0].returncode is not None   # y el proceso fue terminado, no quedó corriendo


async def test_si_vence_el_plazo_se_usa_el_texto_de_las_paginas_ya_leidas(monkeypatch):
    """Una página puede tardar segundos (una boleta con código de barras, ~3 s): no se tira lo ya leído."""
    lector = ("import sys, time; sys.stdin.buffer.read(); sys.stdout.write('pagina uno: 20 empanadas\\n'); "
              "sys.stdout.flush(); time.sleep(60)")
    monkeypatch.setattr(multimedia, "_COMANDO_LECTOR", [sys.executable, "-c", lector])
    monkeypatch.setattr(multimedia, "TIMEOUT_PDF_SEGUNDOS", 1.5)
    procesos = []
    original = asyncio.create_subprocess_exec

    async def espiar(*args, **kwargs):
        p = await original(*args, **kwargs)
        procesos.append(p)
        return p

    monkeypatch.setattr(asyncio, "create_subprocess_exec", espiar)
    inicio = time.perf_counter()
    texto = await _leer(b"%PDF-1.4")
    assert time.perf_counter() - inicio < 5
    assert "pagina uno: 20 empanadas" in texto                      # lo leído hasta el plazo se conserva
    assert procesos[0].returncode is not None                       # y el proceso fue terminado


async def test_si_el_proceso_falla_sin_entregar_nada_cae_al_respaldo(monkeypatch):
    monkeypatch.setattr(multimedia, "_COMANDO_LECTOR", [sys.executable, "-c", "import sys; sys.exit(3)"])
    assert "no pude extraer texto" in await _leer(b"%PDF-1.4")


async def test_a_lo_mas_dos_lecturas_a_la_vez(monkeypatch):
    activas = maximo = 0

    async def lectura(_contenido: bytes) -> str:
        nonlocal activas, maximo
        activas += 1
        maximo = max(maximo, activas)
        await asyncio.sleep(0.05)
        activas -= 1
        return "ok"

    monkeypatch.setattr(multimedia, "_leer_en_proceso_aparte", lectura)
    _, archivo = _doc(b"%PDF-1.4")
    await asyncio.gather(*(multimedia._contenido_documento(archivo, "x.pdf") for _ in range(6)))
    assert maximo == multimedia.LECTURAS_PDF_A_LA_VEZ == 2


@pytest.mark.parametrize("contenido", [b"PK...", b"%PDF-roto", b""])
async def test_archivo_que_no_es_pdf_o_esta_roto_cae_al_respaldo(contenido):
    assert "no pude extraer texto" in await _leer(contenido)
