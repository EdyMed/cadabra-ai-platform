"""Clientes del developer, gestionados por API (plan Developer).

El sistema del developer crea a SU cliente (con su propio id_externo), pide un enlace y se lo muestra; el cliente
conecta su WhatsApp en la página pública del panel (/crm/conectar/<token>), la misma que usan las invitaciones
creadas a mano. Al terminar, el panel registra la línea en la plataforma y llega el aviso cliente.conectado.

Tablas (del panel, "CRM Whatsap/sql/14_developers_clientes.sql"): public.developer_clientes,
public.developer_invitaciones y public.developer_lineas (solo columnas sin secretos). El rol de la plataforma solo ve
las filas de la empresa fijada en app.tenant_id; además cada consulta filtra por empresa.

El enlace guarda solo el sha256 del token (igual que el panel), vence a los 7 días y sirve una vez. Pedir un enlace
nuevo anula los anteriores del mismo cliente que sigan pendientes.
"""
import hashlib
import secrets
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import text

from cadabra.db.session import sesion_tenant

SQL_CREAR = text("""
    insert into public.developer_clientes (empresa, nombre, id_externo) values (:tenant, :nombre, :externo)
    on conflict (empresa, id_externo) do nothing
    returning id
""")
_COLUMNAS = """
    c.id, c.nombre, c.id_externo, c.phone_number_id, c.creado_en, c.conectado_en,
    l.display_phone, l.estado as estado_linea
    from public.developer_clientes c
    left join public.developer_lineas l on l.phone_number_id = c.phone_number_id and l.empresa = c.empresa
"""
SQL_POR_EXTERNO = text(f"select {_COLUMNAS} where c.empresa = :tenant and c.id_externo = :externo")
SQL_OBTENER = text(f"select {_COLUMNAS} where c.empresa = :tenant and c.id = cast(:id as uuid)")
SQL_LISTAR = text(f"""
    select {_COLUMNAS}
    where c.empresa = :tenant and (cast(:externo as text) is null or c.id_externo = cast(:externo as text))
    order by c.creado_en desc limit :limite
""")
SQL_ANULAR_ENLACES = text("""
    update public.developer_invitaciones set expira_en = now()
    where empresa = :tenant and cliente_id = cast(:id as uuid) and usado_en is null and expira_en > now()
""")
SQL_ENLACE = text("""
    insert into public.developer_invitaciones (token_hash, empresa, nombre_cliente, nombre_developer, cliente_id)
    values (:hash, :tenant, :nombre_cliente, :nombre_developer, cast(:id as uuid))
    returning expira_en
""")
SQL_NOMBRE_EMPRESA = text("select nombre from platform.tenants where id = :tenant")


def estado(fila: Any) -> str:
    if not fila.phone_number_id:
        return "pendiente"
    return "conectado" if fila.estado_linea == "conectado" else "desconectado"


def vista(fila: Any) -> dict[str, Any]:
    return {
        "id": str(fila.id), "nombre": fila.nombre, "id_externo": fila.id_externo, "estado": estado(fila),
        "linea": {"phone_number_id": fila.phone_number_id, "numero": fila.display_phone} if fila.phone_number_id else None,
        "creado_en": fila.creado_en.isoformat(),
        "conectado_en": fila.conectado_en.isoformat() if fila.conectado_en else None,
    }


def nuevo_token() -> tuple[str, str]:
    """(token para la URL, su sha256 hex). Mismo formato que crearInvitacion del panel."""
    token = secrets.token_urlsafe(24)
    return token, hashlib.sha256(token.encode()).hexdigest()


class RepoClientes(Protocol):
    async def crear(self, tenant_id: int, nombre: str, id_externo: str | None) -> tuple[dict[str, Any], bool]: ...
    async def obtener(self, tenant_id: int, id_: str) -> dict[str, Any] | None: ...
    async def listar(self, tenant_id: int, id_externo: str | None, limite: int) -> list[dict[str, Any]]: ...
    async def crear_enlace(self, tenant_id: int, id_: str, hash_: str, nombre_cliente: str) -> datetime: ...


class RepoClientesSql:
    async def crear(self, tenant_id: int, nombre: str, id_externo: str | None) -> tuple[dict[str, Any], bool]:
        """(cliente, creado). Con un id_externo que ya existe devuelve ese cliente sin crear otro (idempotente)."""
        async with sesion_tenant(tenant_id) as s:
            nuevo = (await s.execute(SQL_CREAR, {"tenant": tenant_id, "nombre": nombre, "externo": id_externo})).first()
            if nuevo:
                fila = (await s.execute(SQL_OBTENER, {"tenant": tenant_id, "id": str(nuevo.id)})).one()
            else:
                fila = (await s.execute(SQL_POR_EXTERNO, {"tenant": tenant_id, "externo": id_externo})).one()
        return vista(fila), nuevo is not None

    async def obtener(self, tenant_id: int, id_: str) -> dict[str, Any] | None:
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_OBTENER, {"tenant": tenant_id, "id": id_})).first()
        return vista(fila) if fila else None

    async def listar(self, tenant_id: int, id_externo: str | None, limite: int) -> list[dict[str, Any]]:
        async with sesion_tenant(tenant_id) as s:
            filas = (await s.execute(SQL_LISTAR, {"tenant": tenant_id, "externo": id_externo, "limite": limite})).all()
        return [vista(f) for f in filas]

    async def crear_enlace(self, tenant_id: int, id_: str, hash_: str, nombre_cliente: str) -> datetime:
        async with sesion_tenant(tenant_id) as s:
            nombre_developer = (await s.execute(SQL_NOMBRE_EMPRESA, {"tenant": tenant_id})).scalar() or "tu proveedor"
            await s.execute(SQL_ANULAR_ENLACES, {"tenant": tenant_id, "id": id_})
            return (await s.execute(SQL_ENLACE, {"hash": hash_, "tenant": tenant_id, "nombre_cliente": nombre_cliente,
                                                 "nombre_developer": nombre_developer, "id": id_})).scalar_one()


def get_repo_clientes() -> RepoClientes:
    return RepoClientesSql()
