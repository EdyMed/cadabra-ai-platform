"""Lectura de señales y guardado del estado de salud (migración 0009). Cada número se guarda en UNA transacción
con su tenant fijado (RLS): el estado y sus incidentes quedan siempre coherentes."""
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol

from sqlalchemy import text

from cadabra.db.session import sesion_sin_tenant, sesion_tenant
from cadabra.salud.reglas import Resultado, Senales

SQL_LINEAS = text("select phone_number_id, tenant_id, motor from platform.lineas_para_revisar()")

# Señales internas de un número. El destino propio de la línea manda sobre el de la cuenta (igual que entregas.py).
SQL_SENALES = text("""
    select
      (select not d.activo from platform.webhook_destinos d
        where d.tenant_id = :tenant and (d.phone_number_id = :pnid or d.phone_number_id is null)
        order by (d.phone_number_id is null) limit 1) as destino_pausado,
      (select count(*) from platform.webhook_entregas e
        where e.tenant_id = :tenant and e.creado_en > now() - interval '1 hour'
          and e.estado in ('error', 'fallido') and e.payload -> 'linea' ->> 'phone_number_id' = :pnid) as fallas,
      (select max(m.creado_en) from platform.messages m
        join platform.conversations c on c.id = m.conversation_id
        where c.tenant_id = :tenant and c.phone_number_id = :pnid and m.direccion = 'entrante') as ultimo_mensaje,
      (select count(*) from platform.messages m
        join platform.conversations c on c.id = m.conversation_id
        where c.tenant_id = :tenant and c.phone_number_id = :pnid
          and m.direccion = 'saliente' and m.rol = 'assistant'
          and m.creado_en >= (date_trunc('month', now() at time zone 'America/Santiago'))
                             at time zone 'America/Santiago') as enviados_mes,
      (select t.prueba_hasta from platform.tenants t where t.id = :tenant) as prueba_hasta
""")

SQL_ANTERIOR = text("select estado from platform.salud_lineas where phone_number_id = :pnid for update")

SQL_GUARDAR = text("""
    insert into platform.salud_lineas (phone_number_id, tenant_id, estado, motivos, calidad, limite, estado_meta,
                                       puede_enviar, ultimo_mensaje_en, revisado_en, cambio_estado_en)
    values (:pnid, :tenant, :estado, cast(:motivos as jsonb), :calidad, :limite, :estado_meta, :puede_enviar,
            :ultimo_mensaje, now(), now())
    on conflict (phone_number_id) do update set
      tenant_id = excluded.tenant_id, motivos = excluded.motivos, calidad = excluded.calidad,
      limite = excluded.limite, estado_meta = excluded.estado_meta, puede_enviar = excluded.puede_enviar,
      ultimo_mensaje_en = excluded.ultimo_mensaje_en, revisado_en = now(),
      cambio_estado_en = case when platform.salud_lineas.estado = excluded.estado
                              then platform.salud_lineas.cambio_estado_en else now() end,
      estado = excluded.estado
    returning cambio_estado_en
""")

# Incidentes que pueden necesitar aviso: abiertos, o cerrados ya avisados a los que falta el "resuelto".
SQL_PENDIENTES = text("""
    select id, codigo, severidad, texto, accion, cerrado_en, avisado_en, recordado_en, aviso_cierre_en
    from platform.incidentes_linea
    where tenant_id = :tenant and phone_number_id = :pnid
      and (cerrado_en is null or (avisado_en is not null and aviso_cierre_en is null))
    order by abierto_en
""")

SQL_MARCAR = text("""
    update platform.incidentes_linea set
      avisado_en      = case when :tipo = 'nuevo' then now() else avisado_en end,
      recordado_en    = case when :tipo = 'recordatorio' then now() else recordado_en end,
      aviso_cierre_en = case when :tipo = 'resuelto' then now() else aviso_cierre_en end
    where tenant_id = :tenant and id = any(cast(:ids as bigint[]))
""")

# Tablero de una empresa: estado de cada número + entregas fallidas de las últimas 24 h.
SQL_TABLERO = text("""
    select s.phone_number_id, s.estado, s.motivos, s.calidad, s.limite, s.estado_meta, s.puede_enviar,
           s.ultimo_mensaje_en, s.revisado_en, s.cambio_estado_en,
           (select count(*) from platform.webhook_entregas e
             where e.tenant_id = s.tenant_id and e.creado_en > now() - interval '24 hours'
               and e.estado in ('error', 'fallido') and e.payload -> 'linea' ->> 'phone_number_id' = s.phone_number_id
           ) as fallas_24h
    from platform.salud_lineas s
    where s.tenant_id = :tenant
    order by s.phone_number_id
""")

# Vista de Cadabra: todos los números revisados, de todas las empresas (función security definer de la 0009).
SQL_TODAS = text("""
    select tenant_id, motor, phone_number_id, estado, motivos, calidad,
           ultimo_mensaje_en, revisado_en, cambio_estado_en
    from platform.salud_todas()
""")

# Historial de problemas de los últimos 30 días (los abiertos primero).
SQL_HISTORIAL = text("""
    select id, phone_number_id, codigo, severidad, texto, accion, abierto_en, cerrado_en
    from platform.incidentes_linea
    where tenant_id = :tenant and (cerrado_en is null or abierto_en > now() - interval '30 days')
    order by (cerrado_en is null) desc, abierto_en desc
    limit :limite
""")

# Cierra los incidentes abiertos cuyo motivo ya no está.
SQL_CERRAR = text("""
    update platform.incidentes_linea set cerrado_en = now()
    where tenant_id = :tenant and phone_number_id = :pnid and cerrado_en is null
      and not (codigo = any(cast(:codigos as text[])))
""")

# Abre el incidente si no hay uno abierto con ese código; si ya está abierto, actualiza el texto.
SQL_ABRIR = text("""
    insert into platform.incidentes_linea (tenant_id, phone_number_id, codigo, severidad, texto, accion)
    values (:tenant, :pnid, :codigo, :severidad, :texto, :accion)
    on conflict (phone_number_id, codigo) where cerrado_en is null
    do update set severidad = excluded.severidad, texto = excluded.texto, accion = excluded.accion
""")


@dataclass(frozen=True)
class Linea:
    phone_number_id: str
    tenant_id: int
    motor: str


class RepoSalud(Protocol):
    async def lineas(self) -> list[Linea]: ...
    async def senales(self, linea: Linea, ahora: datetime) -> tuple[Senales, datetime | None]: ...
    async def guardar(self, linea: Linea, r: Resultado,
                      ultimo_mensaje: datetime | None) -> tuple[str | None, datetime]: ...
    async def tablero(self, tenant_id: int, limite_historial: int = 100) -> dict[str, Any]: ...
    async def vista_cadabra(self) -> dict[str, Any]: ...


def senales_de_fila(fila: dict, motor: str, ahora: datetime) -> Senales:
    """Pura: arma las señales desde la fila de SQL_SENALES. El destino y el consumo solo aplican a developers."""
    es_developer = motor == "webhook"
    prueba_hasta = fila.get("prueba_hasta")
    en_prueba = prueba_hasta is not None
    return Senales(
        destino_pausado=bool(es_developer and fila.get("destino_pausado")),
        cuenta_vencida=bool(es_developer and en_prueba and ahora >= prueba_hasta),
        fallas_ultima_hora=int(fila.get("fallas") or 0) if es_developer else 0,
        # En la prueba gratis el tope es otro (1.000 por cuenta) y ya lo informa la API: acá no se mide.
        enviados_mes=int(fila.get("enviados_mes") or 0) if es_developer and not en_prueba else None,
    )


def _iso(v: Any) -> Any:
    return v.isoformat() if isinstance(v, datetime) else v


def armar_tablero(lineas: list[dict[str, Any]], historial: list[dict[str, Any]]) -> dict[str, Any]:
    """Pura: respuesta del tablero (fechas en ISO, conteo por estado, historial agrupado por número)."""
    resumen = {"operativo": 0, "atencion": 0, "problema": 0, "desconectado": 0}
    por_linea: dict[str, list[dict[str, Any]]] = {}
    for h in historial:
        por_linea.setdefault(h["phone_number_id"], []).append(
            {k: _iso(v) for k, v in h.items() if k != "phone_number_id"})
    salida = []
    for f in lineas:
        resumen[f["estado"]] = resumen.get(f["estado"], 0) + 1
        motivos = f["motivos"] if isinstance(f["motivos"], list) else json.loads(f["motivos"] or "[]")
        salida.append({**{k: _iso(v) for k, v in f.items() if k != "motivos"}, "motivos": motivos,
                       "fallas_24h": int(f.get("fallas_24h") or 0),
                       "historial": por_linea.get(f["phone_number_id"], [])})
    return {"resumen": resumen, "lineas": salida}


ALERTA = ("problema", "desconectado")


def armar_vista_cadabra(filas: list[dict[str, Any]]) -> dict[str, Any]:
    """Pura: vista de Cadabra. `alertas` = números en problema o desconectados; `huella` cambia solo cuando cambia
    ese conjunto (el chequeo de n8n avisa por WhatsApp solo si la huella es distinta a la anterior)."""
    resumen = {"operativo": 0, "atencion": 0, "problema": 0, "desconectado": 0}
    lineas = []
    for f in filas:
        resumen[f["estado"]] = resumen.get(f["estado"], 0) + 1
        motivos = f["motivos"] if isinstance(f["motivos"], list) else json.loads(f["motivos"] or "[]")
        lineas.append({**{k: _iso(v) for k, v in f.items() if k != "motivos"}, "motivos": motivos})
    alertas = [x for x in lineas if x["estado"] in ALERTA]
    huella = hashlib.sha256("|".join(sorted(f"{x['phone_number_id']}:{x['estado']}" for x in alertas))
                            .encode()).hexdigest()[:16] if alertas else ""
    return {"resumen": resumen, "alertas": alertas, "huella": huella, "lineas": lineas}


class RepoSaludSql:
    async def lineas(self) -> list[Linea]:
        async with sesion_sin_tenant() as s:
            return [Linea(str(f.phone_number_id), int(f.tenant_id), str(f.motor))
                    for f in (await s.execute(SQL_LINEAS)).all()]

    async def senales(self, linea: Linea, ahora: datetime) -> tuple[Senales, datetime | None]:
        async with sesion_tenant(linea.tenant_id) as s:
            fila = (await s.execute(SQL_SENALES, {"tenant": linea.tenant_id, "pnid": linea.phone_number_id})
                    ).mappings().one()
        return senales_de_fila(dict(fila), linea.motor, ahora), fila["ultimo_mensaje"]

    async def guardar(self, linea: Linea, r: Resultado,
                      ultimo_mensaje: datetime | None) -> tuple[str | None, datetime]:
        """Guarda el estado y sincroniza los incidentes. Devuelve (estado anterior o None si es nuevo, fecha del
        último cambio de estado)."""
        base = {"tenant": linea.tenant_id, "pnid": linea.phone_number_id}
        async with sesion_tenant(linea.tenant_id) as s:
            anterior = (await s.execute(SQL_ANTERIOR, {"pnid": linea.phone_number_id})).scalar()
            cambio = (await s.execute(SQL_GUARDAR, {
                **base, "estado": r.estado, "motivos": json.dumps([m.como_dict() for m in r.motivos],
                                                                  ensure_ascii=False),
                "calidad": r.calidad, "limite": r.limite, "estado_meta": r.estado_meta,
                "puede_enviar": r.puede_enviar, "ultimo_mensaje": ultimo_mensaje})).scalar_one()
            await s.execute(SQL_CERRAR, {**base, "codigos": [m.codigo for m in r.motivos]})
            for m in r.motivos:
                await s.execute(SQL_ABRIR, {**base, "codigo": m.codigo, "severidad": m.severidad,
                                            "texto": m.texto, "accion": m.accion})
        return anterior, cambio

    async def tablero(self, tenant_id: int, limite_historial: int = 100) -> dict[str, Any]:
        async with sesion_tenant(tenant_id) as s:
            lineas = (await s.execute(SQL_TABLERO, {"tenant": tenant_id})).mappings().all()
            historial = (await s.execute(SQL_HISTORIAL, {"tenant": tenant_id, "limite": limite_historial})
                         ).mappings().all()
        return armar_tablero([dict(f) for f in lineas], [dict(f) for f in historial])

    async def vista_cadabra(self) -> dict[str, Any]:
        async with sesion_sin_tenant() as s:
            filas = (await s.execute(SQL_TODAS)).mappings().all()
        return armar_vista_cadabra([dict(f) for f in filas])

    async def pendientes(self, linea: Linea) -> list[dict[str, Any]]:
        async with sesion_tenant(linea.tenant_id) as s:
            filas = (await s.execute(SQL_PENDIENTES, {"tenant": linea.tenant_id, "pnid": linea.phone_number_id})
                     ).mappings().all()
        return [dict(f) for f in filas]

    async def marcar(self, linea: Linea, tipo: str, ids: list[int]) -> None:
        if not ids:
            return
        async with sesion_tenant(linea.tenant_id) as s:
            await s.execute(SQL_MARCAR, {"tenant": linea.tenant_id, "tipo": tipo, "ids": ids})
