"""Consumo mensual por número del plan Developer (cuentas pagadas): avisos al 80 % y al 100 %, y bloqueo al 100 %.

Decisión de Edy (06-12-2026):
  - El plan incluye 5.000 mensajes enviados por la API por número al mes (mes calendario, hora de Chile).
  - Al 80 % (4.000) y al 100 % (5.000) se avisa por correo al developer, con copia a Cadabra. Una sola vez por número,
    mes y nivel (platform.avisos_consumo, migración 0008).
  - Al 100 % la API deja de enviar por ese número hasta el mes siguiente (402 limite_mensajes). Los mensajes que le
    escriban se siguen recibiendo y entregando a su sistema.
Solo cuentas activas (pagadas): la prueba gratis tiene su propio tope (cuenta.MENSAJES_PRUEBA). Las llaves de modo test
no cuentan ni se bloquean. Cuentan solo los envíos por la API (rol 'assistant'); lo que el cliente responde a mano desde
la app de WhatsApp Business (coexistencia, rol 'vendedor') no consume el plan.
"""
import html
import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy import text

from cadabra.core.config import Settings
from cadabra.db.session import sesion_tenant

log = logging.getLogger(__name__)

MENSAJES_POR_NUMERO = 5000
NIVELES = (80, 100)                 # % de MENSAJES_POR_NUMERO
CONTACTO_CADABRA = "+56 9 9564 9108 o contacto@cadabra.cl"
ZONA = ZoneInfo("America/Santiago")


def mes_actual(ahora: datetime | None = None) -> str:
    return (ahora.astimezone(ZONA) if ahora else datetime.now(ZONA)).strftime("%Y-%m")


def umbral(nivel: int) -> int:
    return MENSAJES_POR_NUMERO * nivel // 100


def nivel_alcanzado(enviados: int) -> int | None:
    """El nivel más alto alcanzado (80 o 100), o None si aún no llega al 80 %."""
    alcanzados = [n for n in NIVELES if enviados >= umbral(n)]
    return alcanzados[-1] if alcanzados else None


def sin_mensajes(enviados: int) -> bool:
    return enviados >= MENSAJES_POR_NUMERO


@dataclass(frozen=True)
class Contacto:
    empresa: str
    correo: str | None
    cliente: str | None = None      # nombre del cliente del developer dueño del número
    telefono: str | None = None


SQL_ENVIADOS_MES = text("""
    select count(*) from platform.messages m
    join platform.conversations c on c.id = m.conversation_id
    where c.tenant_id = :tenant and c.phone_number_id = :pnid
      and m.direccion = 'saliente' and m.rol = 'assistant'
      and m.creado_en >= (to_date(:mes || '-01', 'YYYY-MM-DD')::timestamp) at time zone 'America/Santiago'
""")
SQL_REGISTRAR_AVISO = text("""
    insert into platform.avisos_consumo (tenant_id, phone_number_id, mes, nivel, enviados)
    values (:tenant, :pnid, :mes, :nivel, :enviados)
    on conflict do nothing
    returning nivel
""")
SQL_CONTACTO = text("""
    select t.nombre, t.correo_avisos,
           (select l.nombre_cliente from public.developer_lineas l
             where l.phone_number_id = :pnid and l.empresa = t.id) as cliente,
           (select l.display_phone from public.developer_lineas l
             where l.phone_number_id = :pnid and l.empresa = t.id) as telefono
    from platform.tenants t where t.id = :tenant
""")
SQL_GUARDAR_CORREO = text("update platform.tenants set correo_avisos = :correo, actualizado_en = now() where id = :tenant")


class RepoConsumo(Protocol):
    async def enviados_mes(self, tenant_id: int, pnid: str, mes: str) -> int: ...
    async def registrar_aviso(self, tenant_id: int, pnid: str, mes: str, nivel: int, enviados: int) -> bool: ...
    async def contacto(self, tenant_id: int, pnid: str) -> Contacto: ...
    async def guardar_correo(self, tenant_id: int, correo: str | None) -> None: ...


class RepoConsumoSql:
    async def enviados_mes(self, tenant_id: int, pnid: str, mes: str) -> int:
        async with sesion_tenant(tenant_id) as s:
            return int((await s.execute(SQL_ENVIADOS_MES, {"tenant": tenant_id, "pnid": pnid, "mes": mes})).scalar() or 0)

    async def registrar_aviso(self, tenant_id: int, pnid: str, mes: str, nivel: int, enviados: int) -> bool:
        """True solo la primera vez (por número, mes y nivel): así el correo sale una vez aunque haya envíos en paralelo."""
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_REGISTRAR_AVISO, {"tenant": tenant_id, "pnid": pnid, "mes": mes,
                                                          "nivel": nivel, "enviados": enviados})).first()
        return fila is not None

    async def contacto(self, tenant_id: int, pnid: str) -> Contacto:
        async with sesion_tenant(tenant_id) as s:
            f = (await s.execute(SQL_CONTACTO, {"tenant": tenant_id, "pnid": pnid})).first()
        if not f:
            return Contacto(f"Empresa {tenant_id}", None)
        return Contacto(f.nombre, f.correo_avisos, f.cliente, f.telefono)

    async def guardar_correo(self, tenant_id: int, correo: str | None) -> None:
        async with sesion_tenant(tenant_id) as s:
            await s.execute(SQL_GUARDAR_CORREO, {"tenant": tenant_id, "correo": correo})


def get_repo_consumo() -> RepoConsumo:
    return RepoConsumoSql()


# ── Correos ────────────────────────────────────────────────────────────────────────────────────────────────

class Correo(Protocol):
    async def __call__(self, para: str, asunto: str, cuerpo_html: str) -> bool: ...


def correo_resend(settings: Settings) -> Correo:
    """Envía por Resend (el mismo servicio y remitente que usa el panel). Sin clave configurada, solo deja registro."""
    clave = settings.resend_api_key.get_secret_value()

    async def enviar(para: str, asunto: str, cuerpo_html: str) -> bool:
        if not clave or not settings.resend_from_email:
            log.warning("correo no enviado: falta CADABRA_RESEND_API_KEY o CADABRA_RESEND_FROM_EMAIL",
                        extra={"datos": {"asunto": asunto}})
            return False
        try:
            async with httpx.AsyncClient(timeout=15) as http:
                r = await http.post("https://api.resend.com/emails", headers={"Authorization": f"Bearer {clave}"},
                                    json={"from": settings.resend_from_email, "to": [para], "subject": asunto,
                                          "html": cuerpo_html})
            if r.status_code >= 400:
                log.error("correo rechazado por Resend", extra={"datos": {"status": r.status_code, "asunto": asunto}})
                return False
            return True
        except httpx.HTTPError as e:
            log.error("correo no enviado", extra={"datos": {"error": str(e), "asunto": asunto}})
            return False

    return enviar


def _miles(n: int) -> str:
    return f"{n:,}".replace(",", ".")


def textos_aviso(c: Contacto, pnid: str, nivel: int, enviados: int, mes: str) -> tuple[str, str, str]:
    """(asunto, html para el developer, html para Cadabra)."""
    numero = html.escape(c.telefono or pnid)
    cliente = html.escape(c.cliente) if c.cliente else None
    quien = f"{cliente} ({numero})" if cliente else numero
    incluidos = _miles(MENSAJES_POR_NUMERO)
    if nivel >= 100:
        asunto = f"Llegaste a los {incluidos} mensajes de {c.cliente or c.telefono or 'un número'} este mes"
        detalle = (f"<p>El número <b>{quien}</b> llegó a los <b>{incluidos} mensajes</b> enviados que incluye tu plan "
                   f"este mes. <b>Desde ahora la API no envía más mensajes por ese número hasta el 1 del próximo mes</b>"
                   f" (responde error 402 <code>limite_mensajes</code>).</p>"
                   f"<p>Los mensajes que le escriban a ese número te siguen llegando a tu sistema y al panel.</p>"
                   f"<p>Para seguir enviando este mes, escríbenos al {CONTACTO_CADABRA}.</p>")
    else:
        asunto = f"Vas en el {nivel} % de los mensajes de {c.cliente or c.telefono or 'un número'} este mes"
        detalle = (f"<p>El número <b>{quien}</b> lleva <b>{_miles(enviados)} de {incluidos} mensajes</b> enviados que "
                   f"incluye tu plan este mes ({nivel} %).</p>"
                   f"<p>Al llegar a {incluidos}, la API deja de enviar por ese número hasta el 1 del próximo mes "
                   f"(los mensajes que le escriban te siguen llegando). Si crees que te faltarán, escríbenos al "
                   f"{CONTACTO_CADABRA}.</p>")
    dev = (f"<p>Hola, {html.escape(c.empresa)}:</p>{detalle}"
           f"<p>Puedes ver el consumo de cada número en el panel, sección <b>Desarrolladores</b>.</p>"
           f"<p>Equipo Cadabra</p>")
    interno = (f"<p>Aviso de consumo {nivel} % ({mes}).</p><ul>"
               f"<li>Cuenta: <b>{html.escape(c.empresa)}</b></li><li>Número: {quien} · <code>{html.escape(pnid)}</code></li>"
               f"<li>Enviados este mes: {_miles(enviados)} de {incluidos}</li>"
               f"<li>Correo del developer: {html.escape(c.correo) if c.correo else 'SIN CORREO REGISTRADO (no se le avisó)'}</li>"
               f"</ul>" + ("<p><b>El número quedó bloqueado para enviar hasta el próximo mes.</b></p>" if nivel >= 100 else ""))
    return asunto, dev, interno


async def avisar(repo: RepoConsumo, enviar: Correo, settings: Settings, tenant_id: int, pnid: str, nivel: int,
                 enviados: int, mes: str) -> None:
    """Correo al developer (si tiene correo registrado) y copia a Cadabra. Corre en segundo plano: nunca levanta."""
    try:
        c = await repo.contacto(tenant_id, pnid)
        asunto, dev, interno = textos_aviso(c, pnid, nivel, enviados, mes)
        if c.correo:
            await enviar(c.correo, asunto, dev)
        if settings.aviso_cadabra_email:
            await enviar(settings.aviso_cadabra_email, f"[Consumo {nivel} %] {c.empresa} · {c.cliente or pnid}", interno)
        log.info("aviso de consumo", extra={"datos": {"empresa": tenant_id, "pnid": pnid, "nivel": nivel,
                                                       "enviados": enviados, "correo": bool(c.correo)}})
    except Exception:
        log.exception("aviso de consumo falló", extra={"datos": {"empresa": tenant_id, "pnid": pnid, "nivel": nivel}})
