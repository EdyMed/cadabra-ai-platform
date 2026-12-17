"""De un evento de Meta a los eventos simples que recibe el sistema del developer.

Formato (igual para todos los lenguajes; la página Desarrolladores de la landing lo documenta):
  {"evento": "mensaje.recibido", "evento_id": "evt_…", "fecha": "2026-12-03T14:05:00Z",
   "linea": {"phone_number_id": "…", "numero": "+56 9 …"},
   "contacto": {"telefono": "569…", "nombre": "Carolina"},
   "mensaje": {"id": "wamid…", "tipo": "text", "texto": "hola", "media_id": "", "caption": "", "boton_id": ""},
   "meta_original": {…}}                       ← el "value" de Meta, por si necesitan algo más

Eventos: mensaje.recibido · mensaje.estado (sent/delivered/read/failed) · mensaje.enviado_desde_app (eco de la app
WhatsApp Business del dueño, coexistencia) · cliente.conectado (un cliente del developer terminó de conectar su
WhatsApp; trae "cliente": {id, id_externo, nombre} y la línea nueva) · linea.estado (cambió el estado de salud de un
número: operativo / atencion / problema / desconectado, con los motivos) · contacto.baja / contacto.alta (un contacto
pidió no recibir más mensajes, o volver a recibirlos; ver bajas.py). Funciones puras: sin base ni red.
"""
import hashlib
from datetime import UTC, datetime
from typing import Any

TIPOS = ("mensaje.recibido", "mensaje.estado", "mensaje.enviado_desde_app", "cliente.conectado", "linea.estado",
         "contacto.baja", "contacto.alta")
TIPOS_CON_MEDIO = ("image", "audio", "video", "document", "sticker")


def _id_evento(*partes: str) -> str:
    return "evt_" + hashlib.sha256("|".join(partes).encode()).hexdigest()[:24]


def _fecha(ts: str | int | None) -> str:
    try:
        return datetime.fromtimestamp(int(ts or 0), UTC).strftime("%Y-%m-%dT%H:%M:%SZ") if ts else _ahora()
    except (TypeError, ValueError):
        return _ahora()


def _ahora() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _mensaje(m: dict[str, Any]) -> dict[str, str]:
    tipo = str(m.get("type") or "")
    texto, boton = "", ""
    if tipo == "text":
        texto = str((m.get("text") or {}).get("body") or "")
    elif tipo == "interactive":
        i = m.get("interactive") or {}
        r = i.get("button_reply") or i.get("list_reply") or {}
        boton, texto = str(r.get("id") or ""), str(r.get("title") or "")
    elif tipo == "button":   # botón de una plantilla
        b = m.get("button") or {}
        boton, texto = str(b.get("payload") or ""), str(b.get("text") or "")
    medio = m.get(tipo) if tipo in TIPOS_CON_MEDIO and isinstance(m.get(tipo), dict) else {}
    return {"id": str(m.get("id") or ""), "tipo": tipo, "texto": texto, "media_id": str(medio.get("id") or ""),
            "caption": str(medio.get("caption") or ""), "boton_id": boton}


def eventos_para_developer(evento: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """[(phone_number_id, evento simple)] de todo lo que trae un webhook de Meta."""
    salida: list[tuple[str, dict[str, Any]]] = []
    for entrada in evento.get("entry") or []:
        for cambio in entrada.get("changes") or []:
            campo = cambio.get("field") or "messages"
            valor = cambio.get("value") or {}
            meta = valor.get("metadata") or {}
            pnid = str(meta.get("phone_number_id") or "")
            if not pnid:
                continue
            linea = {"phone_number_id": pnid, "numero": str(meta.get("display_phone_number") or "")}
            nombres = {str(c.get("wa_id")): str((c.get("profile") or {}).get("name") or "")
                       for c in valor.get("contacts") or []}
            if campo == "messages":
                for m in valor.get("messages") or []:
                    if not m.get("id"):
                        continue
                    tel = str(m.get("from") or "")
                    salida.append((pnid, {
                        "evento": "mensaje.recibido", "evento_id": _id_evento("recibido", str(m["id"])),
                        "fecha": _fecha(m.get("timestamp")), "linea": linea,
                        "contacto": {"telefono": tel, "nombre": nombres.get(tel, "")},
                        "mensaje": _mensaje(m), "meta_original": valor}))
                for s in valor.get("statuses") or []:
                    error = (s.get("errors") or [{}])[0]
                    salida.append((pnid, {
                        "evento": "mensaje.estado",
                        "evento_id": _id_evento("estado", str(s.get("id")), str(s.get("status"))),
                        "fecha": _fecha(s.get("timestamp")), "linea": linea,
                        "contacto": {"telefono": str(s.get("recipient_id") or ""), "nombre": ""},
                        "estado": {"mensaje_id": str(s.get("id") or ""), "estado": str(s.get("status") or ""),
                                   "error": str(error.get("title") or error.get("message") or "")},
                        "meta_original": valor}))
            elif campo == "smb_message_echoes":
                for m in valor.get("message_echoes") or []:
                    if not m.get("id"):
                        continue
                    salida.append((pnid, {
                        "evento": "mensaje.enviado_desde_app", "evento_id": _id_evento("eco", str(m["id"])),
                        "fecha": _fecha(m.get("timestamp")), "linea": linea,
                        "contacto": {"telefono": str(m.get("to") or ""), "nombre": ""},
                        "mensaje": _mensaje(m), "meta_original": valor}))
    return salida


def evento_cliente_conectado(cliente: dict[str, Any], pnid: str, numero: str = "") -> dict[str, Any]:
    """Aviso al sistema del developer: su cliente terminó de conectar su WhatsApp (va al webhook de la cuenta)."""
    return {"evento": "cliente.conectado", "evento_id": _id_evento("cliente", str(cliente.get("id")), pnid),
            "fecha": _ahora(), "linea": {"phone_number_id": pnid, "numero": numero},
            "cliente": {"id": cliente.get("id"), "id_externo": cliente.get("id_externo"),
                        "nombre": cliente.get("nombre")}}


def evento_estado_linea(pnid: str, numero: str, estado: str, anterior: str | None,
                        motivos: list[dict[str, str]], cambio: str) -> dict[str, Any]:
    """Aviso al sistema del developer: cambió el estado de salud de un número (tablero de salud, salud/).
    cambio = fecha del cambio (ISO): con el número y el estado hace único el evento_id."""
    return {"evento": "linea.estado", "evento_id": _id_evento("linea", pnid, estado, cambio), "fecha": _ahora(),
            "linea": {"phone_number_id": pnid, "numero": numero},
            "estado": estado, "estado_anterior": anterior, "motivos": motivos}


def evento_contacto(pedido: str, linea: dict[str, str], telefono: str, origen: str, referencia: str) -> dict[str, Any]:
    """contacto.baja / contacto.alta. origen = 'mensaje' (lo escribió el contacto) o 'api' (lo registró el developer).
    referencia (id del mensaje o fecha) hace único el evento_id."""
    return {"evento": f"contacto.{pedido}", "evento_id": _id_evento("contacto", pedido, linea["phone_number_id"],
                                                                     telefono, referencia),
            "fecha": _ahora(), "linea": linea, "contacto": {"telefono": telefono, "nombre": ""}, "origen": origen}


def evento_de_prueba(pnid: str, numero: str = "") -> dict[str, Any]:
    """Lo que manda el botón "Enviar prueba" (POST /v1/lineas/{pnid}/webhook/prueba)."""
    return {"evento": "mensaje.recibido", "evento_id": _id_evento("prueba", pnid, _ahora()), "fecha": _ahora(),
            "prueba": True, "linea": {"phone_number_id": pnid, "numero": numero},
            "contacto": {"telefono": "56900000000", "nombre": "Prueba Cadabra"},
            "mensaje": {"id": "wamid.PRUEBA", "tipo": "text", "texto": "Hola, este es un mensaje de prueba de Cadabra",
                        "media_id": "", "caption": "", "boton_id": ""},
            "meta_original": {}}
