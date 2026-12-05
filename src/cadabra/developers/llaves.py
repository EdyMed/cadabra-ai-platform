"""API keys de los developers: `Authorization: Bearer cbr_live_…` (o cbr_test_…).

- Se guarda solo el hash SHA-256 (platform.api_keys.hash); la llave completa se muestra una sola vez al crearla.
- La llave llega sin tenant: platform.resolver_api_key(hash) (SECURITY DEFINER) dice de qué empresa es. Desde ahí
  todo corre con sesion_tenant(tenant) y el RLS impide tocar datos de otra empresa.
- Llaves 'test': todo funciona igual, pero POST /v1/messages no envía a WhatsApp (simula la respuesta).
- Límite: CADABRA_LIMITE_API_MINUTO llamadas por minuto por llave (Redis), con el mismo patrón que tope.py.
"""
import hashlib
import secrets
import time
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from typing import Annotated, Any, Literal, Protocol

from fastapi import Depends, Header, HTTPException, Request
from redis.asyncio import Redis
from redis.exceptions import RedisError
from sqlalchemy import text

from cadabra.core.config import Settings, get_settings
from cadabra.db.session import sesion_sin_tenant, sesion_tenant

Modo = Literal["live", "test"]
SCOPES = ("messages:send", "media:read", "webhooks:manage", "clientes:manage")


@dataclass(frozen=True)
class Llave:
    id: str
    tenant_id: int
    scopes: tuple[str, ...]
    modo: Modo


def generar(modo: Modo = "live") -> tuple[str, str, str]:
    """(llave completa, prefijo visible, hash). La llave solo se muestra una vez."""
    llave = f"cbr_{modo}_{secrets.token_urlsafe(24)}"
    return llave, llave[:13] + "…", hash_llave(llave)


def hash_llave(llave: str) -> str:
    return hashlib.sha256(llave.encode()).hexdigest()


# ── Base de datos (reemplazable en las pruebas) ─────────────────────────────────────────────────────────────

SQL_RESOLVER = text("select id, tenant_id, scopes, modo from platform.resolver_api_key(cast(:hash as text))")
SQL_USO = text("update platform.api_keys set ultimo_uso = now() where id = cast(:id as uuid)")
SQL_CREAR = text("""
    insert into platform.api_keys (tenant_id, nombre, prefijo, hash, modo)
    values (:tenant, :nombre, :prefijo, :hash, :modo) returning id
""")

SQL_LISTAR = text("""
    select id, nombre, prefijo, modo, creado_en, ultimo_uso from platform.api_keys
    where tenant_id = :tenant and revocada_en is null order by creado_en desc
""")
SQL_REVOCAR = text("""
    update platform.api_keys set revocada_en = now()
    where id = cast(:id as uuid) and tenant_id = :tenant and revocada_en is null
""")


class RepoLlaves(Protocol):
    async def resolver(self, hash_: str) -> Llave | None: ...
    async def crear(self, tenant_id: int, nombre: str, prefijo: str, hash_: str, modo: Modo) -> str: ...
    async def listar(self, tenant_id: int) -> list[dict[str, Any]]: ...
    async def revocar(self, tenant_id: int, id_: str) -> bool: ...


class RepoLlavesSql:
    async def resolver(self, hash_: str) -> Llave | None:
        async with sesion_sin_tenant() as s:
            fila = (await s.execute(SQL_RESOLVER, {"hash": hash_})).first()
        if fila is None:
            return None
        async with sesion_tenant(fila.tenant_id) as s:   # registro de uso; nunca debe botar la llamada
            await s.execute(SQL_USO, {"id": str(fila.id)})
        return Llave(str(fila.id), fila.tenant_id, tuple(fila.scopes or ()), fila.modo)

    async def crear(self, tenant_id: int, nombre: str, prefijo: str, hash_: str, modo: Modo) -> str:
        async with sesion_tenant(tenant_id) as s:
            return str((await s.execute(SQL_CREAR, {"tenant": tenant_id, "nombre": nombre, "prefijo": prefijo,
                                                    "hash": hash_, "modo": modo})).scalar_one())

    async def listar(self, tenant_id: int) -> list[dict[str, Any]]:
        async with sesion_tenant(tenant_id) as s:
            filas = (await s.execute(SQL_LISTAR, {"tenant": tenant_id})).mappings().all()
        return [{"id": str(f["id"]), "nombre": f["nombre"], "prefijo": f["prefijo"], "modo": f["modo"],
                 "creado_en": f["creado_en"].isoformat(),
                 "ultimo_uso": f["ultimo_uso"].isoformat() if f["ultimo_uso"] else None} for f in filas]

    async def revocar(self, tenant_id: int, id_: str) -> bool:
        async with sesion_tenant(tenant_id) as s:
            return bool((await s.execute(SQL_REVOCAR, {"id": id_, "tenant": tenant_id})).rowcount)


def get_repo_llaves() -> RepoLlaves:
    return RepoLlavesSql()


# ── Dependencia de FastAPI ──────────────────────────────────────────────────────────────────────────────────

async def dentro_del_limite(redis: Redis, llave_id: str, limite: int, ahora: float | None = None) -> bool:
    minuto = int((ahora if ahora is not None else time.time()) // 60)
    clave = f"plat:api:limite:{llave_id}:{minuto}"
    try:
        n = await redis.incr(clave)
        if n == 1:
            await redis.expire(clave, 120)
    except (RedisError, OSError):
        return True   # sin Redis no se bloquea al developer: el límite es una protección, no un cobro
    return n <= limite


def requiere(scope: str | None = None) -> Callable[..., Coroutine[Any, Any, Llave]]:
    """Dependencia: valida la llave, el scope (None = cualquiera) y el límite por minuto. Devuelve la llave."""

    async def autorizar_llave(
        request: Request,
        settings: Annotated[Settings, Depends(get_settings)],
        repo: Annotated[RepoLlaves, Depends(get_repo_llaves)],
        authorization: Annotated[str, Header()] = "",
    ) -> Llave:
        token = authorization.removeprefix("Bearer ").strip()
        if not token.startswith(("cbr_live_", "cbr_test_")):
            raise HTTPException(401, detail={"error": "llave_invalida",
                                             "mensaje": "Falta la llave o no tiene el formato cbr_live_…"})
        llave = await repo.resolver(hash_llave(token))
        if llave is None:
            raise HTTPException(401, detail={"error": "llave_invalida",
                                             "mensaje": "La llave no existe o fue revocada"})
        if scope and scope not in llave.scopes:
            raise HTTPException(403, detail={"error": "sin_permiso", "mensaje": f"La llave no tiene el permiso {scope}"})
        if not await dentro_del_limite(request.app.state.redis, llave.id, settings.limite_api_minuto):
            raise HTTPException(429, detail={"error": "limite_excedido",
                                             "mensaje": f"Máximo {settings.limite_api_minuto} llamadas por minuto"})
        return llave

    return autorizar_llave
