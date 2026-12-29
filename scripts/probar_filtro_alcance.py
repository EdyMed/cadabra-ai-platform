"""Prueba el filtro de alcance con documentos de muestra, sin pasar por WhatsApp.

Uso (desde la carpeta cadabra-ai-platform, con el .env que ya tienes para la plataforma):
  .venv\\Scripts\\python scripts\\probar_filtro_alcance.py --negocio "Panadería y pastelería chilena" ^
      "C:\\ruta\\Presentacion2.docx" "C:\\ruta\\pedido.pdf" "Transferencia de $25.000 a Cadabra Demo"

Cada argumento puede ser un archivo (.pdf o .docx) o un texto, que se trata como el contenido de un documento. Por cada uno
imprime la categoría y el motivo (no imprime el contenido). Hace UNA llamada pequeña a OpenAI por argumento, con la clave
CADABRA_OPENAI_API_KEY de tu .env. No escribe nada en la base de datos ni envía mensajes.
"""
import argparse
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from cadabra.agents.contexto import ContextoTurno
from cadabra.agents.perfil import construir_perfil
from cadabra.conversations import alcance, multimedia
from cadabra.core.config import get_settings
from cadabra.messaging.media import Archivo

MIMES = {".pdf": "application/pdf",
         ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document"}


async def _texto_de(entrada: str) -> tuple[str, str]:
    """(nombre para mostrar, texto del turno) de un archivo o de un texto suelto."""
    ruta = Path(entrada)
    if ruta.is_file():
        if ruta.suffix.lower() not in MIMES:
            raise SystemExit(f"{ruta.name}: solo se prueban .pdf y .docx (o un texto entre comillas)")
        contenido = await multimedia._contenido_documento(Archivo(ruta.read_bytes(), MIMES[ruta.suffix.lower()]), ruta.name)
        return ruta.name, multimedia.texto_documento(contenido, ruta.name, "")
    return f"texto: {entrada[:40]}…", multimedia.texto_documento(entrada, "documento.pdf", "")


async def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--negocio", required=True, help="descripción del negocio, como en la ficha del agente")
    ap.add_argument("--nombre", default="el negocio", help="nombre de la empresa (por defecto: 'el negocio')")
    ap.add_argument("entradas", nargs="+", help="archivos .pdf/.docx o textos de muestra")
    args = ap.parse_args()

    ajustes = get_settings().model_copy(update={"filtro_alcance": "activo"})
    config = {"configurado": True, "negocio": {"descripcion": args.negocio}}
    for entrada in args.entradas:
        nombre, texto = await _texto_de(entrada)
        ctx = ContextoTurno(empresa=0, nombre_empresa=args.nombre, nombre_asistente="Asistente", config=config,
                            perfil=construir_perfil(config, "Asistente", args.nombre), telefono="0", phone_number_id="0",
                            mensaje=texto, rol="customer")
        d = await alcance.evaluar(ctx, ajustes)
        print(f"{nombre:<46} → {d.categoria:<15} {'(BLOQUEARÍA)' if d.bloquear else '(pasa)':<13} {d.motivo}")


if __name__ == "__main__":
    asyncio.run(main())
