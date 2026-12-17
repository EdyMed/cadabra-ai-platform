"""Baja (opt-out) de contactos en las líneas 'webhook' (plan Developer).

Por qué: las políticas de WhatsApp exigen respetar a quien pide no recibir más mensajes. Enviarle plantillas a
alguien que pidió la baja genera bloqueos y reportes, y baja la calidad del número (puede terminar restringido).

Cómo funciona (simple a propósito):
- Si un contacto escribe SOLO una palabra clara de baja ("BAJA", "STOP", "no me escriban más"…), queda dado de
  baja en ESA línea. Se compara el mensaje completo (normalizado), no si "contiene" la palabra: así "quiero dar de
  baja mi pedido" no cuenta como baja.
- Si escribe "ALTA" / "START", vuelve a quedar habilitado (él mismo lo pidió).
- Con la baja activa, /v1/messages rechaza las PLANTILLAS a ese contacto (409 contacto_dado_de_baja). Las respuestas
  dentro de las 24 h sí se permiten: es el contacto quien está conversando.
- El developer también puede dar de baja o reactivar por API (/v1/bajas), por ejemplo si el cliente lo pidió por
  otro canal. Cuando el contacto lo pide por WhatsApp, al sistema del developer le llegan los eventos
  contacto.baja y contacto.alta.
"""
import re
import unicodedata
from typing import Literal, Protocol

from sqlalchemy import text

from cadabra.db.session import sesion_tenant

Pedido = Literal["baja", "alta"]

PALABRAS_BAJA = frozenset({
    "baja", "dar de baja", "darme de baja", "dame de baja", "quiero darme de baja", "stop", "parar", "detener",
    "unsubscribe", "desuscribir", "desuscribirme", "cancelar suscripcion", "no me escriban", "no me escriban mas",
    "no me escribas mas", "no quiero recibir mas mensajes", "no quiero mas mensajes", "no mas mensajes",
    "no enviar mas mensajes", "no me envien mas mensajes", "eliminame", "borrame de la lista", "sacame de la lista",
})
PALABRAS_ALTA = frozenset({"alta", "start", "suscribir", "suscribirme", "darme de alta", "dar de alta",
                           "quiero recibir mensajes", "volver a recibir mensajes"})
LARGO_MAXIMO = 60   # un pedido de baja es corto; un mensaje largo es conversación, no un pedido


def normalizar(texto: str) -> str:
    """Minúsculas, sin tildes, sin signos ni espacios de más: "¡No me escriban MÁS!" → "no me escriban mas"."""
    sin_tildes = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode()
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", sin_tildes.lower()).split())


def pedido_en(texto: str) -> Pedido | None:
    """'baja', 'alta' o None según el mensaje completo."""
    if not texto or len(texto) > LARGO_MAXIMO:
        return None
    t = normalizar(texto)
    if t in PALABRAS_BAJA:
        return "baja"
    if t in PALABRAS_ALTA:
        return "alta"
    return None


def telefono_limpio(tel: str) -> str:
    return re.sub(r"\D", "", tel or "")


# ── Base de datos (reemplazable en las pruebas) ─────────────────────────────────────────────────────────────

SQL_ESTA = text("""
    select 1 from platform.bajas_contacto
    where tenant_id = :tenant and phone_number_id = :pnid and telefono = :tel
""")
SQL_REGISTRAR = text("""
    insert into platform.bajas_contacto (tenant_id, phone_number_id, telefono, origen, texto)
    values (:tenant, :pnid, :tel, :origen, :texto)
    on conflict (tenant_id, phone_number_id, telefono) do nothing
    returning 1
""")
SQL_QUITAR = text("""
    delete from platform.bajas_contacto
    where tenant_id = :tenant and phone_number_id = :pnid and telefono = :tel
    returning 1
""")
SQL_LISTAR = text("""
    select phone_number_id, telefono, origen, creada_en from platform.bajas_contacto
    where tenant_id = :tenant and (cast(:pnid as text) is null or phone_number_id = cast(:pnid as text))
    order by creada_en desc
    limit 1000
""")


class RepoBajas(Protocol):
    async def esta_de_baja(self, tenant_id: int, pnid: str, tel: str) -> bool: ...
    async def registrar(self, tenant_id: int, pnid: str, tel: str, origen: str, texto: str = "") -> bool: ...
    async def quitar(self, tenant_id: int, pnid: str, tel: str) -> bool: ...
    async def listar(self, tenant_id: int, pnid: str | None) -> list[dict[str, str]]: ...


class RepoBajasSql:
    async def esta_de_baja(self, tenant_id: int, pnid: str, tel: str) -> bool:
        async with sesion_tenant(tenant_id) as s:
            return (await s.execute(SQL_ESTA, {"tenant": tenant_id, "pnid": pnid,
                                               "tel": telefono_limpio(tel)})).first() is not None

    async def registrar(self, tenant_id: int, pnid: str, tel: str, origen: str, texto: str = "") -> bool:
        """True si es una baja nueva (False si ya estaba)."""
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_REGISTRAR, {"tenant": tenant_id, "pnid": pnid, "tel": telefono_limpio(tel),
                                                    "origen": origen, "texto": (texto or "")[:LARGO_MAXIMO]})).first()
        return fila is not None

    async def quitar(self, tenant_id: int, pnid: str, tel: str) -> bool:
        """True si estaba de baja y se reactivó."""
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_QUITAR, {"tenant": tenant_id, "pnid": pnid,
                                                 "tel": telefono_limpio(tel)})).first()
        return fila is not None

    async def listar(self, tenant_id: int, pnid: str | None) -> list[dict[str, str]]:
        async with sesion_tenant(tenant_id) as s:
            filas = (await s.execute(SQL_LISTAR, {"tenant": tenant_id, "pnid": pnid})).all()
        return [{"linea": f.phone_number_id, "telefono": f.telefono, "origen": f.origen,
                 "fecha": f.creada_en.strftime("%Y-%m-%dT%H:%M:%SZ")} for f in filas]


def get_repo_bajas() -> RepoBajas:
    return RepoBajasSql()
