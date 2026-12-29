"""Audios, fotos y documentos → texto para el agente. Traducción del bloque "2 · PROCESAMIENTO MULTIMEDIA" de n8n.

  audio     → Whisper (español)                    "Whisper transcribir" + "Normalizar audio"
  image     → GPT-4o lee la foto                   "GPT-4o Vision" + "Normalizar imagen"
  document  → texto del PDF                        "Extraer texto PDF" + "Normalizar documento"
  otro tipo → aviso fijo al cliente                "Enviar aviso (otros)"

Los textos que recibe el agente tienen el mismo formato que en n8n (paridad probada en tests/test_multimedia.py).
La instrucción de lectura de fotos ya NO es la de n8n: ver INSTRUCCION_IMAGEN.
Diferencia con n8n: si algo falla (Meta, OpenAI, PDF dañado) el turno sigue con el texto de respaldo en vez
de cortarse sin responder.
"""
import asyncio
import base64
import contextlib
import logging
import os
import sys
import weakref
from dataclasses import dataclass
from pathlib import Path

from openai import AsyncOpenAI

from cadabra.conversations.leer_pdf import MAX_TEXTO_PDF
from cadabra.messaging.media import Archivo

log = logging.getLogger(__name__)

TIPOS = {"audio", "image", "document"}
# Cómo empiezan los textos de texto_imagen / texto_documento: el filtro de alcance (alcance.py) los usa para saber si un turno
# trae un archivo (tests/test_filtro_alcance.py comprueba que no se desincronicen).
PREFIJO_IMAGEN = "[El cliente envió una IMAGEN."
PREFIJO_DOCUMENTO = "[El cliente envió un DOCUMENTO ("

# Un PDF o un .docx de un cliente es una entrada hostil posible (auditoría P-15). Medido: 5.000 páginas en blanco (613 KB) bloqueaban
# el worker 4,2 s y el tope de descarga (25 MB) permitía minutos. Ahora se lee en un proceso aparte (conversations/
# leer_pdf.py) con tamaño máximo, plazo (se mata al vencer), pocas lecturas a la vez y sin las claves del servicio.
MAX_BYTES_PDF = 5 * 1024 * 1024        # también para .docx
TIMEOUT_PDF_SEGUNDOS = 15.0
MAX_SALIDA_PDF = 4 * MAX_TEXTO_PDF        # bytes que se aceptan del proceso lector
LECTURAS_PDF_A_LA_VEZ = 2
_RAIZ_PAQUETE = Path(__file__).resolve().parents[2]      # carpeta que contiene el paquete cadabra
_COMANDO_LECTOR = [sys.executable, "-m", "cadabra.conversations.leer_pdf"]
_COMANDO_DOCX = [sys.executable, "-m", "cadabra.conversations.leer_docx"]
_cupos: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Semaphore]" = weakref.WeakKeyDictionary()

AVISO_OTROS = ("Por ahora puedo leer texto, notas de voz, fotos, PDF y documentos de Word 🙌. Ese tipo de mensaje no lo puedo procesar; "
               "cuéntame por texto o mándame una foto y te ayudo.")

# Instrucción neutral, válida para cualquier empresa. La de n8n nombraba los productos de la panadería y el modelo
# respondía "no es un producto de panadería o pastelería": esas palabras activaban la detección de interés
# (conversations/deteccion.py) con categorías falsas. Aquí solo se describe lo que se ve, sin opinar.
INSTRUCCION_IMAGEN = (
    "Describe en español, de forma breve y objetiva, lo que muestra esta imagen que un cliente envió por WhatsApp a "
    "un negocio. Si es un producto, di qué producto es, con sus características visibles (tipo, sabor, tamaño, marca, "
    "cantidad). Si es un documento (lista de pedido, comprobante, factura, cotización), transcribe su texto con los "
    "ítems y cantidades. Describe solo lo que se ve: no opines si se relaciona con el negocio ni menciones rubros o "
    "productos que no aparezcan en la imagen."
)


def trae_archivo(texto: str) -> bool:
    """¿El turno incluye una imagen o un documento ya convertidos a texto?"""
    return PREFIJO_IMAGEN in (texto or "") or PREFIJO_DOCUMENTO in (texto or "")


@dataclass(frozen=True)
class Medio:
    tipo: str            # audio | image | document
    caption: str = ""
    filename: str = ""


# ── Textos para el agente (idénticos a los nodos "Normalizar …") ──────────────────────────────────────────────

def texto_audio(transcripcion: str) -> str:
    return transcripcion.strip() or "(nota de voz vacía)"


def texto_imagen(lectura: str, caption: str) -> str:
    lectura = lectura.strip() or "(no pude leer la imagen)"
    caption = caption.strip()
    return f"[El cliente envió una IMAGEN. Lectura automática: {lectura}]" + (f"\nTexto del cliente: {caption}"
                                                                               if caption else "")


def texto_documento(contenido: str, filename: str, caption: str) -> str:
    contenido, caption, nombre = contenido.strip(), caption.strip(), filename or "documento"
    if contenido:
        texto = f"[El cliente envió un DOCUMENTO ({nombre}). Contenido extraído: {contenido[:4000]}]"
    else:
        texto = (f"[El cliente envió un DOCUMENTO ({nombre}) pero no pude extraer texto (puede ser un PDF escaneado "
                 "o una imagen). Pídele amablemente que te lo mande como foto o que escriba lo que necesita.]")
    return texto + (f"\nTexto del cliente: {caption}" if caption else "")


# ── Lectores ─────────────────────────────────────────────────────────────────────────────────────────────────

def _cupo() -> asyncio.Semaphore:
    """Un semáforo por bucle de eventos: como mucho LECTURAS_PDF_A_LA_VEZ procesos de lectura al mismo tiempo."""
    bucle = asyncio.get_running_loop()
    if bucle not in _cupos:
        _cupos[bucle] = asyncio.Semaphore(LECTURAS_PDF_A_LA_VEZ)
    return _cupos[bucle]


async def _leer_en_proceso_aparte(contenido: bytes, comando: list[str] | None = None) -> str:
    """Corre leer_pdf (o el `comando` dado, p. ej. leer_docx) en otro proceso y junta el texto a medida que llega, página por página.

    Si pasa del plazo (o el turno se cancela) el proceso se mata; si ya había entregado texto, se usa ese texto parcial
    (una página puede tardar segundos); si no había entregado nada, es TimeoutError. Sin variables CADABRA_* ni OPENAI*
    en su entorno: el lector de un archivo desconocido no necesita ningún secreto."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith(("CADABRA_", "OPENAI"))}
    env["PYTHONPATH"] = os.pathsep.join(p for p in (str(_RAIZ_PAQUETE), env.get("PYTHONPATH", "")) if p)
    proceso = await asyncio.create_subprocess_exec(
        *(comando or _COMANDO_LECTOR),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env)
    partes: list[bytes] = []

    async def conversar() -> None:
        assert proceso.stdin is not None and proceso.stdout is not None
        with contextlib.suppress(BrokenPipeError, ConnectionResetError):
            proceso.stdin.write(contenido)
            await proceso.stdin.drain()
            proceso.stdin.close()
        leidos = 0
        while leidos < MAX_SALIDA_PDF:
            trozo = await proceso.stdout.read(65536)
            if not trozo:
                await proceso.wait()      # terminó solo
                return
            partes.append(trozo)
            leidos += len(trozo)

    vencio = False
    try:
        await asyncio.wait_for(conversar(), TIMEOUT_PDF_SEGUNDOS)
    except TimeoutError:
        vencio = True
    finally:   # sigue corriendo si vencio el plazo, se llenó el tope o se canceló el turno: no debe quedar vivo
        if proceso.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                proceso.kill()
        await proceso.wait()
    texto = b"".join(partes).decode("utf-8", "replace")
    if texto.strip():
        return texto
    if vencio:
        raise TimeoutError
    if proceso.returncode != 0:
        raise RuntimeError(f"no se pudo leer el PDF (código {proceso.returncode})")
    return texto


def _es_docx(archivo: Archivo, filename: str) -> bool:
    return "wordprocessingml.document" in archivo.mime.lower() or filename.lower().endswith(".docx")


async def _contenido_documento(archivo: Archivo, filename: str) -> str:
    """Texto del PDF o del .docx; vacío si es otro tipo de archivo, si pesa demasiado o si tarda más del plazo."""
    if _es_pdf(archivo, filename):
        comando = None
    elif _es_docx(archivo, filename):
        comando = _COMANDO_DOCX
    else:
        return ""
    if len(archivo.contenido) > MAX_BYTES_PDF:
        log.warning("documento demasiado grande: no se lee", extra={"datos": {"bytes": len(archivo.contenido)}})
        return ""
    async with _cupo():
        try:
            if comando is None:
                return await _leer_en_proceso_aparte(archivo.contenido)
            return await _leer_en_proceso_aparte(archivo.contenido, comando)
        except TimeoutError:
            log.warning("documento tardó demasiado en leerse: se descarta",
                        extra={"datos": {"bytes": len(archivo.contenido)}})
            return ""


def _es_pdf(archivo: Archivo, filename: str) -> bool:
    return "pdf" in archivo.mime.lower() or filename.lower().endswith(".pdf") or archivo.contenido[:5] == b"%PDF-"


def _extension_audio(mime: str) -> str:
    mime = mime.split(";")[0].strip().lower()
    return {"audio/ogg": "ogg", "audio/mpeg": "mp3", "audio/mp4": "m4a", "audio/aac": "m4a", "audio/amr": "amr",
            "audio/wav": "wav", "audio/webm": "webm"}.get(mime, "ogg")


async def transcribir(archivo: Archivo, cliente: AsyncOpenAI, modelo: str) -> str:
    r = await cliente.audio.transcriptions.create(
        model=modelo, language="es",
        file=(f"nota.{_extension_audio(archivo.mime)}", archivo.contenido, archivo.mime or "audio/ogg"),
    )
    return r.text or ""


async def leer_imagen(archivo: Archivo, caption: str, cliente: AsyncOpenAI, modelo: str) -> str:
    instruccion = INSTRUCCION_IMAGEN + (f' El cliente escribió junto a la imagen: "{caption}".' if caption else "")
    datos = base64.b64encode(archivo.contenido).decode()
    r = await cliente.chat.completions.create(model=modelo, max_tokens=500, messages=[{"role": "user", "content": [
        {"type": "text", "text": instruccion},
        {"type": "image_url", "image_url": {"url": f"data:{archivo.mime or 'image/jpeg'};base64,{datos}"}},
    ]}])
    return r.choices[0].message.content or ""


async def a_texto(medio: Medio, archivo: Archivo | None, cliente: AsyncOpenAI,
                  modelo_audio: str, modelo_vision: str) -> str:
    """Texto que recibe el agente. `archivo` None = no se pudo descargar (se usa el texto de respaldo)."""
    try:
        if archivo is not None and medio.tipo == "audio":
            return texto_audio(await transcribir(archivo, cliente, modelo_audio))
        if archivo is not None and medio.tipo == "image":
            return texto_imagen(await leer_imagen(archivo, medio.caption, cliente, modelo_vision), medio.caption)
        if archivo is not None and medio.tipo == "document":
            contenido = await _contenido_documento(archivo, medio.filename)
            return texto_documento(contenido, medio.filename, medio.caption)
    except Exception:  # un archivo ilegible no debe dejar al cliente sin respuesta
        log.exception("no se pudo leer el archivo del cliente", extra={"datos": {"tipo": medio.tipo}})
    return {"audio": texto_audio(""), "image": texto_imagen("", medio.caption)}.get(
        medio.tipo, texto_documento("", medio.filename, medio.caption))
