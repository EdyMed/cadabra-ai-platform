"""Lo que rodea a un mensaje de una línea 'webhook': armar el envío, ventana de 24 h, historial, consumo y medios.

- Historial POR LÍNEA: un developer (p. ej. una agencia) conecta los números de varios clientes en una misma
  cuenta. Cada mensaje queda en platform.conversations (una por línea + contacto) y platform.messages, con su
  estado de entrega (sent → delivered → read / failed). Así un contacto que le escribe a dos clientes del mismo
  developer tiene dos conversaciones separadas.
- Convivencia: también se escribe en public.conversation_history (solo INSERT: es lo que el panel lee hoy).
- Ventana de 24 h: se calcula POR LÍNEA desde platform.messages. Fuera de ella Meta solo acepta plantillas; se
  revisa antes de llamar a Meta para dar un error claro (fuera_de_ventana).
- Medios: GET /v1/media/{id} solo entrega archivos que llegaron a una línea de la empresa de la llave
  (plat:media:{id} = tenant en Redis, 30 días, lo que Meta guarda los archivos).
"""
import json
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, Protocol

from pydantic import BaseModel, Field, HttpUrl, model_validator
from redis.asyncio import Redis
from sqlalchemy import text

from cadabra.db.session import sesion_tenant

VENTANA = timedelta(hours=24)
MEDIA_TTL = 30 * 86_400


def clave_media(media_id: str) -> str:
    return f"plat:media:{media_id}"


async def registrar_media(redis: Redis, tenant_id: int, media_id: str) -> None:
    if media_id:
        await redis.set(clave_media(media_id), str(tenant_id), ex=MEDIA_TTL)


async def media_de(redis: Redis, media_id: str) -> int | None:
    v = await redis.get(clave_media(media_id))
    return int(v) if v is not None else None


# ── Lo que manda el developer ───────────────────────────────────────────────────────────────────────────────

class Boton(BaseModel):
    id: str = Field(min_length=1, max_length=256)
    titulo: str = Field(min_length=1, max_length=20)


class Plantilla(BaseModel):
    nombre: str = Field(min_length=1, max_length=512)
    idioma: str = "es"
    variables: list[str] = []          # {{1}}, {{2}}… del cuerpo, en orden


class Mensaje(BaseModel):
    linea: str = Field(pattern=r"^\d{5,30}$", description="phone_number_id de la línea que envía")
    para: str = Field(pattern=r"^\d{8,15}$", description="Teléfono del destinatario, solo dígitos: 56912345678")
    tipo: Literal["texto", "plantilla", "imagen", "documento", "botones"] = "texto"
    texto: str | None = Field(None, max_length=4096)
    plantilla: Plantilla | None = None
    url: HttpUrl | None = None          # imagen / documento: dirección pública https del archivo
    nombre_archivo: str | None = Field(None, max_length=240)
    botones: list[Boton] = Field(default_factory=list, max_length=3)

    @model_validator(mode="after")
    def _campos_del_tipo(self) -> "Mensaje":
        faltan = {"texto": not self.texto, "plantilla": self.plantilla is None,
                  "imagen": self.url is None, "documento": self.url is None,
                  "botones": not self.texto or not self.botones}[self.tipo]
        if faltan:
            requeridos = {"texto": "texto", "plantilla": "plantilla", "imagen": "url", "documento": "url",
                          "botones": "texto y botones (1 a 3)"}[self.tipo]
            raise ValueError(f"El tipo '{self.tipo}' necesita: {requeridos}")
        return self


def cuerpo_meta(m: Mensaje) -> dict[str, Any]:
    base: dict[str, Any] = {"messaging_product": "whatsapp", "recipient_type": "individual", "to": m.para}
    if m.tipo == "texto":
        return {**base, "type": "text", "text": {"body": m.texto, "preview_url": True}}
    if m.tipo == "imagen":
        return {**base, "type": "image", "image": {"link": str(m.url), **({"caption": m.texto} if m.texto else {})}}
    if m.tipo == "documento":
        doc: dict[str, Any] = {"link": str(m.url)}
        if m.texto:
            doc["caption"] = m.texto
        if m.nombre_archivo:
            doc["filename"] = m.nombre_archivo
        return {**base, "type": "document", "document": doc}
    if m.tipo == "botones":
        return {**base, "type": "interactive", "interactive": {
            "type": "button", "body": {"text": m.texto},
            "action": {"buttons": [{"type": "reply", "reply": {"id": b.id, "title": b.titulo}} for b in m.botones]}}}
    p = m.plantilla
    assert p is not None
    plantilla: dict[str, Any] = {"name": p.nombre, "language": {"code": p.idioma}}
    if p.variables:
        plantilla["components"] = [{"type": "body",
                                    "parameters": [{"type": "text", "text": v} for v in p.variables]}]
    return {**base, "type": "template", "template": plantilla}


def texto_para_historial(m: Mensaje) -> str:
    if m.tipo == "plantilla" and m.plantilla:
        return f"[plantilla {m.plantilla.nombre}] " + " | ".join(m.plantilla.variables)
    if m.tipo in ("imagen", "documento"):
        return f"[{m.tipo}] {m.texto or ''} {m.url}".strip()
    if m.tipo == "botones":
        return f"{m.texto} [" + " / ".join(b.titulo for b in m.botones) + "]"
    return m.texto or ""


def texto_entrante(evento: dict[str, Any]) -> str:
    """Lo que se guarda en el historial por un mensaje.recibido."""
    msg = evento.get("mensaje") or {}
    if msg.get("texto"):
        return str(msg["texto"])
    if msg.get("media_id"):
        return f"[{msg.get('tipo')}] {msg.get('caption') or ''}".strip()
    return f"[{msg.get('tipo') or 'mensaje'}]"


def dentro_de_ventana(ultimo_entrante: datetime | None, ahora: datetime | None = None) -> bool:
    if ultimo_entrante is None:
        return False
    if ultimo_entrante.tzinfo is None:
        ultimo_entrante = ultimo_entrante.replace(tzinfo=UTC)
    return (ahora or datetime.now(UTC)) - ultimo_entrante < VENTANA


# ── Base de datos (reemplazable en las pruebas) ─────────────────────────────────────────────────────────────

SQL_LINEA_DEL_TENANT = text("""
    select motor from platform.lineas where phone_number_id = :pnid and tenant_id = :tenant
""")
SQL_LINEAS = text("""
    select phone_number_id, motor from platform.lineas where tenant_id = :tenant order by phone_number_id
""")
SQL_CONVERSACION = text("""
    insert into platform.conversations (tenant_id, phone_number_id, contacto, ultimo_mensaje_en)
    values (:tenant, :pnid, :tel, now())
    on conflict (tenant_id, phone_number_id, contacto) do update set ultimo_mensaje_en = now()
    returning id
""")
SQL_MENSAJE = text("""
    insert into platform.messages
      (tenant_id, conversation_id, direccion, rol, tipo, contenido, message_id, estado_entrega, payload)
    values (:tenant, cast(:conversacion as uuid), :direccion, :rol, :tipo, :texto, :mid, :estado,
            cast(:payload as jsonb))
    on conflict (message_id) where message_id is not null do nothing
""")
# El estado solo avanza (Meta puede mandar 'delivered' después de 'read'); 'failed' siempre se registra.
SQL_ESTADO = text("""
    update platform.messages set estado_entrega = cast(:estado as text)
    where tenant_id = :tenant and message_id = :mid
      and (estado_entrega is null or cast(:estado as text) = 'failed'
           or coalesce(array_position(array['sent','delivered','read'], cast(:estado as text)), 0)
              > coalesce(array_position(array['sent','delivered','read'], estado_entrega), 0))
""")
SQL_ULTIMO_ENTRANTE = text("""
    select max(m.creado_en) from platform.messages m
    join platform.conversations c on c.id = m.conversation_id
    where c.tenant_id = :tenant and c.phone_number_id = :pnid and c.contacto = :tel and m.direccion = 'entrante'
""")
SQL_HISTORIAL_PANEL = text("""
    insert into public.conversation_history (empresa, phone_number, role, content, message_id, recibido_at)
    values (:empresa, :tel, :rol, :texto, :mid, :recibido)
    on conflict (message_id) where message_id is not null do nothing
""")
SQL_USO = text("""
    insert into platform.usage_records (tenant_id, periodo, metrica, cantidad)
    values (:tenant, date_trunc('month', now())::date, :metrica, 1)
""")

# evento simple → (dirección, rol) en platform.messages
DIRECCIONES = {"mensaje.recibido": ("entrante", "user"), "mensaje.enviado_desde_app": ("saliente", "vendedor")}


class RepoMensajes(Protocol):
    async def motor_linea(self, tenant_id: int, pnid: str) -> str | None: ...
    async def lineas(self, tenant_id: int) -> list[dict[str, str]]: ...
    async def ultimo_entrante(self, tenant_id: int, pnid: str, tel: str) -> datetime | None: ...
    async def registrar_evento(self, tenant_id: int, pnid: str, evento: dict[str, Any]) -> None: ...
    async def guardar_saliente(self, tenant_id: int, pnid: str, tel: str, texto: str, tipo: str, mid: str | None,
                               metrica: str) -> None: ...


class RepoMensajesSql:
    async def motor_linea(self, tenant_id: int, pnid: str) -> str | None:
        async with sesion_tenant(tenant_id) as s:
            return (await s.execute(SQL_LINEA_DEL_TENANT, {"pnid": pnid, "tenant": tenant_id})).scalar()

    async def lineas(self, tenant_id: int) -> list[dict[str, str]]:
        async with sesion_tenant(tenant_id) as s:
            filas = (await s.execute(SQL_LINEAS, {"tenant": tenant_id})).all()
        return [{"phone_number_id": f.phone_number_id, "motor": f.motor} for f in filas]

    async def ultimo_entrante(self, tenant_id: int, pnid: str, tel: str) -> datetime | None:
        async with sesion_tenant(tenant_id) as s:
            return (await s.execute(SQL_ULTIMO_ENTRANTE, {"tenant": tenant_id, "pnid": pnid, "tel": tel})).scalar()

    async def registrar_evento(self, tenant_id: int, pnid: str, evento: dict[str, Any]) -> None:
        """Lo que llega de Meta para una línea 'webhook': mensajes y ecos al historial, estados a su mensaje."""
        async with sesion_tenant(tenant_id) as s:
            if evento["evento"] == "mensaje.estado":
                e = evento["estado"]
                await s.execute(SQL_ESTADO, {"tenant": tenant_id, "mid": e["mensaje_id"], "estado": e["estado"]})
                return
            direccion, rol = DIRECCIONES[evento["evento"]]
            tel, msg = evento["contacto"]["telefono"], evento["mensaje"]
            texto = texto_entrante(evento)
            conversacion = (await s.execute(SQL_CONVERSACION, {"tenant": tenant_id, "pnid": pnid, "tel": tel})).scalar()
            await s.execute(SQL_MENSAJE, {
                "tenant": tenant_id, "conversacion": str(conversacion), "direccion": direccion, "rol": rol,
                "tipo": msg["tipo"] or "text", "texto": texto, "mid": msg["id"] or None, "estado": None,
                "payload": json.dumps(msg, ensure_ascii=False)})
            if direccion == "entrante":
                await s.execute(SQL_HISTORIAL_PANEL, {"empresa": tenant_id, "tel": tel, "rol": "user", "texto": texto,
                                                      "mid": msg["id"] or None, "recibido": datetime.now(UTC)})

    async def guardar_saliente(self, tenant_id: int, pnid: str, tel: str, texto: str, tipo: str, mid: str | None,
                               metrica: str) -> None:
        async with sesion_tenant(tenant_id) as s:
            conversacion = (await s.execute(SQL_CONVERSACION, {"tenant": tenant_id, "pnid": pnid, "tel": tel})).scalar()
            await s.execute(SQL_MENSAJE, {
                "tenant": tenant_id, "conversacion": str(conversacion), "direccion": "saliente", "rol": "assistant",
                "tipo": tipo, "texto": texto, "mid": mid, "estado": "sent" if mid else None, "payload": None})
            # En public.conversation_history el message_id del saliente va nulo, igual que el agente (turno.py).
            await s.execute(SQL_HISTORIAL_PANEL, {"empresa": tenant_id, "tel": tel, "rol": "assistant", "texto": texto,
                                                  "mid": None, "recibido": None})
            await s.execute(SQL_USO, {"tenant": tenant_id, "metrica": metrica})


def get_repo_mensajes() -> RepoMensajes:
    return RepoMensajesSql()
