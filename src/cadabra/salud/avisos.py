"""Alertas del tablero de salud.

Números con el agente de Cadabra (motor 'codigo'): solo correo a Cadabra (sin evento ni correo al cliente); el aviso
por WhatsApp lo da el chequeo de salud de n8n con GET /v1/admin/salud.

Números de developers (motor 'webhook'):

Después de guardar el estado de un número:
1. Si el estado CAMBIÓ, se encola el evento linea.estado a su sistema (con firma, reintentos y registro, como todo).
   La primera revisión de un número sano no avisa nada (evita una ola de eventos al encender el tablero).
2. Correo al developer (si registró uno) con copia a Cadabra, UNO por número y vuelta, con:
   - problemas nuevos;  - los que siguen abiertos tras 24 h (recordatorio);  - los resueltos que se habían avisado.
   Cada incidente se marca como avisado SOLO si el correo salió: si falla, se reintenta en la próxima vuelta.
No se avisa por correo lo que ya avisa otro módulo o es muy pasajero (ver SIN_CORREO).
Todo el texto que viene de Meta o de la base se escapa antes de ir al HTML del correo.
"""
import html
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from cadabra.developers.consumo import Contacto, Correo
from cadabra.developers.eventos import evento_estado_linea
from cadabra.salud.reglas import Resultado
from cadabra.salud.repo import Linea

log = logging.getLogger(__name__)

# consumo_80/100: ya los avisa developers/consumo.py · prueba_vencida: es de la cuenta, no de un número (sería un
# correo por número) · entregas_fallidas: pasajero; si sigue, termina en destino_pausado, que sí se avisa.
SIN_CORREO = {"consumo_80", "consumo_100", "prueba_vencida", "entregas_fallidas"}
RECORDAR_CADA = timedelta(hours=24)
CONTACTO_CADABRA = "+56 9 9564 9108 o contacto@cadabra.cl"
NOMBRE_ESTADO = {"operativo": "operativo", "atencion": "requiere atención", "problema": "con problema",
                 "desconectado": "desconectado"}

Encolar = Callable[[int, str, dict[str, Any]], Awaitable[None]]   # (tenant_id, pnid, evento) → entrega al developer


@dataclass
class Dependencias:
    repo: Any                                   # RepoSaludSql (pendientes, marcar)
    contacto: Callable[[int, str], Awaitable[Contacto]]
    enviar: Correo
    encolar: Encolar
    correo_cadabra: str = ""


async def _avisar_cadabra(linea: Linea, r: Resultado, deps: Dependencias, ahora: datetime) -> None:
    """Número con el agente de Cadabra: correo solo a Cadabra. Se marca solo si salió."""
    if not deps.correo_cadabra:
        return
    try:
        grupos = clasificar(await deps.repo.pendientes(linea), ahora)
        if not any(grupos.values()):
            return
        contacto = await deps.contacto(linea.tenant_id, linea.phone_number_id)
        asunto, _, interno = textos_correo(contacto, linea.phone_number_id, r.estado, grupos)
        if not await deps.enviar(deps.correo_cadabra, f"[Salud · Agente] {contacto.empresa} · {asunto}", interno):
            log.warning("aviso de salud (agente) no enviado: se reintenta", extra={"datos": {"pnid": linea.phone_number_id}})
            return
        for tipo, items in grupos.items():
            await deps.repo.marcar(linea, tipo, [int(i["id"]) for i in items])
    except Exception:
        log.exception("aviso de salud (agente) falló", extra={"datos": {"pnid": linea.phone_number_id}})


def debe_avisar_evento(anterior: str | None, nuevo: str) -> bool:
    if anterior is None:
        return nuevo != "operativo"
    return anterior != nuevo


def clasificar(incidentes: list[dict[str, Any]], ahora: datetime) -> dict[str, list[dict[str, Any]]]:
    """Pura: {nuevo, recordatorio, resuelto} → incidentes que corresponde avisar por correo en esta vuelta."""
    salida: dict[str, list[dict[str, Any]]] = {"nuevo": [], "recordatorio": [], "resuelto": []}
    for i in incidentes:
        if i["codigo"] in SIN_CORREO:
            continue
        if i["cerrado_en"] is None:
            if i["avisado_en"] is None:
                salida["nuevo"].append(i)
            elif ahora - (i["recordado_en"] or i["avisado_en"]) >= RECORDAR_CADA:
                salida["recordatorio"].append(i)
        elif i["avisado_en"] is not None and i["aviso_cierre_en"] is None:
            salida["resuelto"].append(i)
    return salida


def _lista(items: list[dict[str, Any]], con_accion: bool) -> str:
    filas = []
    for i in items:
        accion = f"<br><i>Qué hacer:</i> {html.escape(i['accion'])}" if con_accion and i.get("accion") else ""
        filas.append(f"<li>{html.escape(i['texto'])}{accion}</li>")
    return "<ul>" + "".join(filas) + "</ul>"


def textos_correo(c: Contacto, pnid: str, estado: str, grupos: dict[str, list[dict[str, Any]]]) -> tuple[str, str, str]:
    """Pura: (asunto, html para el developer, html para Cadabra). Llamar solo si algún grupo tiene incidentes."""
    nombre = c.cliente or c.telefono or pnid
    numero = html.escape(c.telefono or pnid)
    quien = f"{html.escape(c.cliente)} ({numero})" if c.cliente else numero
    if grupos["nuevo"]:
        asunto = f"⚠️ Problema con el WhatsApp de {nombre}"
    elif grupos["recordatorio"]:
        asunto = f"Recordatorio: sigue el problema con el WhatsApp de {nombre}"
    else:
        asunto = f"✅ Resuelto: el WhatsApp de {nombre} volvió a funcionar"
    partes = [f"<p>El número <b>{quien}</b> está <b>{NOMBRE_ESTADO.get(estado, estado)}</b>.</p>"]
    if grupos["nuevo"]:
        partes.append("<p><b>Problemas nuevos:</b></p>" + _lista(grupos["nuevo"], True))
    if grupos["recordatorio"]:
        partes.append("<p><b>Siguen sin resolverse:</b></p>" + _lista(grupos["recordatorio"], True))
    if grupos["resuelto"]:
        partes.append("<p><b>Ya se resolvió:</b></p>" + _lista(grupos["resuelto"], False))
    detalle = "".join(partes)
    dev = (f"<p>Hola, {html.escape(c.empresa)}:</p>{detalle}"
           f"<p>Puedes ver el estado de todos tus números en el panel, sección <b>Desarrolladores</b>. "
           f"Si necesitas ayuda, escríbenos al {CONTACTO_CADABRA}.</p><p>Equipo Cadabra</p>")
    correo_dev = html.escape(c.correo) if c.correo else "SIN CORREO REGISTRADO (no se le avisó)"
    interno = (f"<p>Aviso de salud de número.</p><ul><li>Cuenta: <b>{html.escape(c.empresa)}</b></li>"
               f"<li>Número: {quien} · <code>{html.escape(pnid)}</code></li>"
               f"<li>Correo del developer: {correo_dev}</li></ul>{detalle}")
    return asunto, dev, interno


async def despues_de_guardar(linea: Linea, anterior: str | None, r: Resultado, cambio: datetime,
                             deps: Dependencias, ahora: datetime | None = None) -> None:
    """Evento + correo de un número de developer. Cada parte se protege por separado: si falla el evento, el correo
    igual sale (y al revés)."""
    if linea.motor not in ("webhook", "codigo"):
        return
    ahora = ahora or datetime.now(UTC)
    if linea.motor == "codigo":
        await _avisar_cadabra(linea, r, deps, ahora)
        return
    contacto: Contacto | None = None
    try:
        contacto = await deps.contacto(linea.tenant_id, linea.phone_number_id)
    except Exception:
        log.exception("no se pudo leer el contacto del developer", extra={"datos": {"pnid": linea.phone_number_id}})

    if debe_avisar_evento(anterior, r.estado):
        try:
            evento = evento_estado_linea(linea.phone_number_id, (contacto.telefono if contacto else None) or "",
                                         r.estado, anterior, [m.como_dict() for m in r.motivos],
                                         cambio.isoformat())
            await deps.encolar(linea.tenant_id, linea.phone_number_id, evento)
        except Exception:
            log.exception("no se pudo encolar linea.estado", extra={"datos": {"pnid": linea.phone_number_id}})

    if contacto is None:
        return
    try:
        grupos = clasificar(await deps.repo.pendientes(linea), ahora)
        if not any(grupos.values()):
            return
        asunto, dev, interno = textos_correo(contacto, linea.phone_number_id, r.estado, grupos)
        enviado = False
        if contacto.correo:
            enviado = await deps.enviar(contacto.correo, asunto, dev)
        if deps.correo_cadabra:
            copia = await deps.enviar(deps.correo_cadabra, f"[Salud] {contacto.empresa} · {asunto}", interno)
            enviado = enviado or (copia and not contacto.correo)
        if not enviado:
            log.warning("aviso de salud no enviado: se reintenta en la próxima vuelta",
                        extra={"datos": {"pnid": linea.phone_number_id}})
            return
        for tipo, items in grupos.items():
            await deps.repo.marcar(linea, tipo, [int(i["id"]) for i in items])
        log.info("aviso de salud enviado", extra={"datos": {
            "pnid": linea.phone_number_id, "estado": r.estado, **{t: len(v) for t, v in grupos.items()}}})
    except Exception:
        log.exception("aviso de salud falló", extra={"datos": {"pnid": linea.phone_number_id}})
