"""Errores de WhatsApp (Meta) traducidos al español, para POST /v1/messages.

Cuando Meta rechaza un envío, la API responde 502 whatsapp_rechazo con:
  - mensaje:     qué pasó, en español (con el texto original de Meta si el código no está en la tabla);
  - que_hacer:   la acción concreta para resolverlo;
  - meta_codigo: el código numérico de Meta, para que el developer lo maneje en su sistema.
Pura (sin red ni base): se prueba sola. La misma tabla está en la documentación (/docs → "Errores de WhatsApp").
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ErrorMeta:
    mensaje: str
    que_hacer: str


TABLA: dict[int, ErrorMeta] = {
    131047: ErrorMeta("Pasaron más de 24 horas desde el último mensaje de este cliente.",
                      "Envíale una plantilla aprobada (tipo \"plantilla\"); cuando responda se abre otra ventana de 24 h."),
    131026: ErrorMeta("WhatsApp no pudo entregar el mensaje a ese número.",
                      "Revisa que el número sea correcto y tenga WhatsApp (con código de país, solo dígitos: 569…). "
                      "También pasa si la persona usa una versión muy antigua de WhatsApp."),
    131021: ErrorMeta("El destinatario es el mismo número que envía.", "Usa como destinatario otro número."),
    131049: ErrorMeta("Meta decidió no entregar este mensaje de marketing para cuidar la experiencia del usuario.",
                      "No lo reintentes de inmediato. Espera unos días antes de volver a enviarle marketing."),
    131050: ErrorMeta("Esta persona pidió no recibir mensajes de marketing de tu empresa.",
                      "No le envíes más marketing. Sí puedes responderle si te escribe."),
    131056: ErrorMeta("Enviaste demasiados mensajes seguidos a la misma persona.",
                      "Espera unos segundos antes de volver a escribirle a ese número."),
    130429: ErrorMeta("Se superó el límite de envíos por segundo del número.",
                      "Envía más lento o usa una cola; reintenta en unos segundos."),
    131048: ErrorMeta("Meta limitó los envíos de este número por posible spam (muchos bloqueos o reportes).",
                      "Revisa la calidad del número en el panel (Desarrolladores → Estado de tus números) y envía solo "
                      "a personas que aceptaron recibir mensajes."),
    131042: ErrorMeta("Hay un problema con el medio de pago de la cuenta de WhatsApp.",
                      "El dueño del número debe revisar Administrador de WhatsApp → Configuración de pagos."),
    131031: ErrorMeta("La cuenta de WhatsApp está bloqueada por Meta.",
                      "El dueño del número debe revisar el Administrador de WhatsApp; escríbenos si necesitas ayuda."),
    368: ErrorMeta("Meta bloqueó temporalmente este número por incumplir sus políticas.",
                   "Revisa el aviso en el Administrador de WhatsApp. No sigas enviando hasta resolverlo."),
    133010: ErrorMeta("El número no está registrado en WhatsApp Business Platform.",
                      "Vuelve a conectar el número desde el panel o escríbenos."),
    131051: ErrorMeta("WhatsApp no admite ese tipo de mensaje.", "Usa uno de los tipos que acepta la API."),
    131053: ErrorMeta("WhatsApp no pudo descargar el archivo desde la URL.",
                      "Revisa que la URL sea pública (https, sin login), que el archivo exista y que pese menos de "
                      "lo que permite WhatsApp (imágenes 5 MB, documentos 100 MB)."),
    131008: ErrorMeta("Falta un dato obligatorio en el mensaje.", "Revisa el cuerpo del envío."),
    131009: ErrorMeta("Uno de los datos del mensaje no es válido.", "Revisa el cuerpo del envío."),
    100: ErrorMeta("Uno de los datos del mensaje no es válido.", "Revisa el cuerpo del envío."),
    132000: ErrorMeta("La cantidad de variables no coincide con la plantilla.",
                      "Envía exactamente las variables que tiene el cuerpo de la plantilla ({{1}}, {{2}}…), en orden."),
    132001: ErrorMeta("La plantilla no existe con ese nombre e idioma, o aún no está aprobada.",
                      "Revisa el nombre exacto y el idioma (por ejemplo \"es\") en el panel → Plantillas."),
    132005: ErrorMeta("El texto de la plantilla con las variables es demasiado largo.", "Acorta las variables."),
    132007: ErrorMeta("El contenido de las variables no cumple las reglas de Meta.",
                      "Evita saltos de línea, tabulaciones o más de 4 espacios seguidos dentro de las variables."),
    132012: ErrorMeta("El formato de una variable no coincide con el de la plantilla.",
                      "Revisa el tipo de cada variable (texto, fecha, moneda)."),
    132015: ErrorMeta("La plantilla está pausada por baja calidad.",
                      "Revísala en el panel → Plantillas; usa otra mientras tanto."),
    132016: ErrorMeta("La plantilla fue desactivada por Meta.", "Crea una plantilla nueva en el panel → Plantillas."),
    190: ErrorMeta("La conexión de Cadabra con WhatsApp venció.", "No depende de ti: escríbenos y lo resolvemos."),
}

GENERICO = "Reintenta en unos minutos; si sigue pasando, escríbenos con el código de Meta."

# Códigos genéricos de "dato inválido": el detalle de Meta dice CUÁL dato, así que se agrega al mensaje.
CON_DETALLE = {100, 131008, 131009, 131051}


def traducir(error_meta: dict[str, Any] | None, status: int) -> dict[str, Any]:
    """Detalle del 502 whatsapp_rechazo a partir del objeto "error" que devuelve Meta."""
    e = error_meta or {}
    codigo = e.get("code")
    try:
        codigo = int(codigo) if codigo is not None else None
    except (TypeError, ValueError):
        codigo = None
    conocido = TABLA.get(codigo) if codigo is not None else None
    original = (e.get("error_data") or {}).get("details") or e.get("message") or f"estado {status}"
    if conocido:
        mensaje, que_hacer = conocido.mensaje, conocido.que_hacer
        if codigo in CON_DETALLE:
            mensaje = f"{mensaje} Meta indica: {original}"
    else:
        mensaje, que_hacer = f"WhatsApp rechazó el mensaje: {original}", GENERICO
    return {"error": "whatsapp_rechazo", "mensaje": mensaje, "que_hacer": que_hacer, "meta_codigo": codigo}
