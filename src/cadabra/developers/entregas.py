"""Entrega de eventos al sistema del developer: destino, firma, POST, registro y reintentos.

- Destinos (platform.webhook_destinos): uno por línea y, opcional, uno de la CUENTA (phone_number_id NULL) que
  recibe los eventos de los números sin URL propia y el aviso cliente.conectado. Solo https y solo direcciones públicas (anti-SSRF): se revisa
  al guardarlo y antes de cada entrega (el DNS puede cambiar).
- Cualquier 2xx = entregado. Si no: reintentos a los 30 s, 2 min, 10 min, 1 h y 6 h; después queda 'fallido'.
  Los reintentos esperan en un ZSET de Redis (plat:webhook:reintentos) y los despacha el worker de webhooks.
- Tras CADABRA_WEBHOOK_MAX_FALLAS intentos fallidos seguidos, el destino se pausa (activo=false).
- Todo intento queda en platform.webhook_entregas: es el log que ve el developer.
"""
import asyncio
import ipaddress
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx
from redis.asyncio import Redis
from sqlalchemy import text

from cadabra.db.session import sesion_tenant
from cadabra.developers.firma import firmar, secreto_destino

log = logging.getLogger(__name__)

REINTENTOS = (30, 120, 600, 3600, 21600)   # segundos de espera antes de los intentos 2…6
ZSET_REINTENTOS = "plat:webhook:reintentos"


@dataclass(frozen=True)
class Destino:
    id: str
    tenant_id: int
    phone_number_id: str | None   # None = webhook de la cuenta
    url: str
    version_secreto: int
    eventos: tuple[str, ...]
    activo: bool


# ── Seguridad de la URL ─────────────────────────────────────────────────────────────────────────────────────

async def problema_url(url: str) -> str | None:
    """None si la URL es aceptable; si no, el motivo (para mostrarlo al developer)."""
    try:
        partes = urlsplit(url)
    except ValueError:
        return "URL inválida"
    if partes.scheme != "https" or not partes.hostname:
        return "La URL debe empezar con https://"
    if partes.username or partes.password:
        return "La URL no puede llevar usuario ni contraseña"
    try:
        infos = await asyncio.get_running_loop().getaddrinfo(partes.hostname, partes.port or 443)
    except OSError:
        return f"No se encontró el dominio {partes.hostname}"
    for info in infos:
        try:
            ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])   # fe80::1%eth0 → sin el scope
        except ValueError:
            return "La URL apunta a una dirección que no se pudo validar"
        if not ip.is_global:
            return "La URL apunta a una dirección privada o local; debe ser una dirección pública de internet"
    return None


# ── Base de datos (reemplazable en las pruebas) ─────────────────────────────────────────────────────────────

# :pnid NULL = el destino de la cuenta.
SQL_OBTENER = text("""
    select id, tenant_id, phone_number_id, url, version_secreto, eventos, activo
    from platform.webhook_destinos
    where tenant_id = :tenant and phone_number_id is not distinct from cast(:pnid as text)
""")
# Para entregar: el de la línea si tiene; si no, el de la cuenta.
SQL_PARA_ENTREGA = text("""
    select id, tenant_id, phone_number_id, url, version_secreto, eventos, activo
    from platform.webhook_destinos
    where tenant_id = :tenant and (phone_number_id = cast(:pnid as text) or phone_number_id is null)
      -- prueba gratis vencida: no se entrega nada (migración 0007)
      and not exists (select 1 from platform.tenants t
                       where t.id = :tenant and t.prueba_hasta is not null and t.prueba_hasta <= now())
    order by phone_number_id is null
    limit 1
""")
SQL_GUARDAR = text("""
    insert into platform.webhook_destinos (tenant_id, phone_number_id, url)
    values (:tenant, :pnid, :url)
    on conflict (phone_number_id) do update
      set url = excluded.url, activo = true, fallas_seguidas = 0, actualizado_en = now()
    returning id, tenant_id, phone_number_id, url, version_secreto, eventos, activo
""")
SQL_GUARDAR_CUENTA = text("""
    insert into platform.webhook_destinos (tenant_id, phone_number_id, url) values (:tenant, null, :url)
    on conflict (tenant_id) where phone_number_id is null do update
      set url = excluded.url, activo = true, fallas_seguidas = 0, actualizado_en = now()
    returning id, tenant_id, phone_number_id, url, version_secreto, eventos, activo
""")
SQL_ROTAR = text("""
    update platform.webhook_destinos set version_secreto = version_secreto + 1, actualizado_en = now()
    where tenant_id = :tenant and phone_number_id is not distinct from cast(:pnid as text)
    returning id, tenant_id, phone_number_id, url, version_secreto, eventos, activo
""")
SQL_ENTREGA = text("""
    insert into platform.webhook_entregas
      (tenant_id, destino_id, evento_id, tipo, intento, estado, http_status, ms, error, payload)
    values (:tenant, cast(:destino as uuid), :evento_id, :tipo, :intento, :estado, :status, :ms, :error,
            cast(:payload as jsonb))
""")
SQL_OK = text("update platform.webhook_destinos set fallas_seguidas = 0 where id = cast(:destino as uuid)")
SQL_FALLA = text("""
    update platform.webhook_destinos
    set fallas_seguidas = fallas_seguidas + 1,
        activo = case when fallas_seguidas + 1 >= :maximo then false else activo end
    where id = cast(:destino as uuid)
    returning activo
""")
# La línea de una entrega: la del destino o, si fue por el webhook de la cuenta, la que trae el evento.
SQL_LISTAR = text("""
    select coalesce(d.phone_number_id, e.payload->'linea'->>'phone_number_id') as phone_number_id,
           d.phone_number_id is null as por_cuenta,
           e.evento_id, e.tipo, e.intento, e.estado, e.http_status, e.ms, e.error, e.creado_en
    from platform.webhook_entregas e join platform.webhook_destinos d on d.id = e.destino_id
    where e.tenant_id = :tenant
      and (cast(:pnid as text) is null
           or coalesce(d.phone_number_id, e.payload->'linea'->>'phone_number_id') = cast(:pnid as text))
    order by e.creado_en desc limit :limite
""")


def _destino(fila: Any) -> Destino:
    return Destino(str(fila.id), fila.tenant_id, fila.phone_number_id, fila.url, fila.version_secreto,
                   tuple(fila.eventos or ()), fila.activo)


class RepoDestinos(Protocol):
    # pnid None = el webhook de la cuenta
    async def obtener(self, tenant_id: int, pnid: str | None) -> Destino | None: ...
    async def para_entrega(self, tenant_id: int, pnid: str | None) -> Destino | None: ...
    async def guardar(self, tenant_id: int, pnid: str | None, url: str) -> Destino: ...
    async def rotar(self, tenant_id: int, pnid: str | None) -> Destino | None: ...
    async def registrar(self, destino: Destino, evento: dict[str, Any], intento: int, estado: str,
                        status: int | None, ms: int, error: str | None) -> None: ...
    async def marcar_ok(self, destino: Destino) -> None: ...
    async def marcar_falla(self, destino: Destino, maximo: int) -> bool: ...   # True = sigue activo
    async def listar(self, tenant_id: int, limite: int, pnid: str | None = None) -> list[dict[str, Any]]: ...


class RepoDestinosSql:
    async def obtener(self, tenant_id: int, pnid: str | None) -> Destino | None:
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_OBTENER, {"pnid": pnid, "tenant": tenant_id})).first()
        return _destino(fila) if fila else None

    async def para_entrega(self, tenant_id: int, pnid: str | None) -> Destino | None:
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_PARA_ENTREGA, {"pnid": pnid, "tenant": tenant_id})).first()
        return _destino(fila) if fila else None

    async def guardar(self, tenant_id: int, pnid: str | None, url: str) -> Destino:
        async with sesion_tenant(tenant_id) as s:
            if pnid is None:
                return _destino((await s.execute(SQL_GUARDAR_CUENTA, {"tenant": tenant_id, "url": url})).one())
            return _destino((await s.execute(SQL_GUARDAR, {"tenant": tenant_id, "pnid": pnid, "url": url})).one())

    async def rotar(self, tenant_id: int, pnid: str | None) -> Destino | None:
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_ROTAR, {"pnid": pnid, "tenant": tenant_id})).first()
        return _destino(fila) if fila else None

    async def registrar(self, destino: Destino, evento: dict[str, Any], intento: int, estado: str,
                        status: int | None, ms: int, error: str | None) -> None:
        async with sesion_tenant(destino.tenant_id) as s:
            await s.execute(SQL_ENTREGA, {
                "tenant": destino.tenant_id, "destino": destino.id, "evento_id": evento["evento_id"],
                "tipo": evento["evento"], "intento": intento, "estado": estado, "status": status, "ms": ms,
                "error": (error or "")[:500] or None, "payload": json.dumps(evento, ensure_ascii=False)})

    async def marcar_ok(self, destino: Destino) -> None:
        async with sesion_tenant(destino.tenant_id) as s:
            await s.execute(SQL_OK, {"destino": destino.id})

    async def marcar_falla(self, destino: Destino, maximo: int) -> bool:
        async with sesion_tenant(destino.tenant_id) as s:
            return bool((await s.execute(SQL_FALLA, {"destino": destino.id, "maximo": maximo})).scalar())

    async def listar(self, tenant_id: int, limite: int, pnid: str | None = None) -> list[dict[str, Any]]:
        async with sesion_tenant(tenant_id) as s:
            filas = (await s.execute(SQL_LISTAR, {"tenant": tenant_id, "pnid": pnid, "limite": limite})).mappings().all()
        return [{**f, "creado_en": f["creado_en"].isoformat()} for f in filas]


# ── Entrega ─────────────────────────────────────────────────────────────────────────────────────────────────

@dataclass(frozen=True)
class Resultado:
    ok: bool
    status: int | None
    ms: int
    error: str | None


async def enviar(destino: Destino, evento: dict[str, Any], maestra: str, timeout: float,
                 http: httpx.AsyncClient | None = None) -> Resultado:
    """Un intento: firma y POST. No lanza excepciones: todo termina en un Resultado."""
    inicio = time.monotonic()
    problema = await problema_url(destino.url)
    if problema:
        return Resultado(False, None, 0, problema)
    # JSON compacto: en n8n, JSON.stringify($json.body) reproduce exactamente estos bytes y la firma se puede
    # verificar con el nodo Crypto (n8n no expone el cuerpo crudo de forma simple).
    cuerpo = json.dumps(evento, ensure_ascii=False, separators=(",", ":")).encode()
    ts = int(time.time())
    cabeceras = {
        "Content-Type": "application/json", "User-Agent": "Cadabra-Webhooks/1.0",
        "X-Cadabra-Evento": evento["evento"], "X-Cadabra-Evento-Id": evento["evento_id"],
        "X-Cadabra-Timestamp": str(ts),
        "X-Cadabra-Firma": firmar(secreto_destino(maestra, destino.id, destino.version_secreto), ts, cuerpo),
    }
    propio = http is None
    http = http or httpx.AsyncClient(timeout=timeout, follow_redirects=False)
    try:
        r = await http.post(destino.url, content=cuerpo, headers=cabeceras)
        ms = int((time.monotonic() - inicio) * 1000)
        return Resultado(r.is_success, r.status_code, ms, None if r.is_success else f"respondió {r.status_code}")
    except httpx.HTTPError as e:
        return Resultado(False, None, int((time.monotonic() - inicio) * 1000), f"{type(e).__name__}: {e}"[:300])
    finally:
        if propio:
            await http.aclose()


Programador = Callable[[float, dict[str, Any]], Awaitable[None]]   # (espera en s, trabajo) → agenda un reintento


async def entregar(tenant_id: int, pnid: str | None, evento: dict[str, Any], intento: int, repo: RepoDestinos,
                   maestra: str, timeout: float, max_fallas: int, programar: Programador,
                   http: httpx.AsyncClient | None = None) -> Resultado | None:
    """Intenta entregar un evento al destino de la línea o, si no tiene, al de la cuenta. None si no hay destino
    activo o ese destino no quiere ese tipo de evento."""
    destino = await repo.para_entrega(tenant_id, pnid)
    if destino is None or not destino.activo or evento["evento"] not in destino.eventos:
        log.info("evento sin destino activo", extra={"datos": {"pnid": pnid, "evento": evento["evento"]}})
        return None
    r = await enviar(destino, evento, maestra, timeout, http)
    if r.ok:
        await repo.registrar(destino, evento, intento, "ok", r.status, r.ms, None)
        await repo.marcar_ok(destino)
        return r
    quedan = intento <= len(REINTENTOS)
    await repo.registrar(destino, evento, intento, "error" if quedan else "fallido", r.status, r.ms, r.error)
    sigue_activo = await repo.marcar_falla(destino, max_fallas)
    if not sigue_activo:
        log.warning("destino pausado por fallas seguidas", extra={"datos": {"pnid": pnid, "url": destino.url}})
    elif quedan:
        await programar(REINTENTOS[intento - 1], {"tenant_id": tenant_id, "pnid": pnid, "evento": evento,
                                                  "intento": intento + 1})
    return r


# ── Reintentos en Redis ─────────────────────────────────────────────────────────────────────────────────────

async def programar_en_redis(redis: Redis, espera: float, trabajo: dict[str, Any]) -> None:
    await redis.zadd(ZSET_REINTENTOS, {json.dumps(trabajo, ensure_ascii=False): time.time() + espera})


async def reintentos_vencidos(redis: Redis, ahora: float | None = None, maximo: int = 100) -> list[dict[str, Any]]:
    """Saca del ZSET los reintentos que ya tocan. ZREM confirma que solo un worker se queda con cada uno."""
    vencidos = await redis.zrangebyscore(ZSET_REINTENTOS, 0, ahora if ahora is not None else time.time(),
                                         start=0, num=maximo)
    tomados = []
    for miembro in vencidos:
        if await redis.zrem(ZSET_REINTENTOS, miembro):
            tomados.append(json.loads(miembro))
    return tomados
