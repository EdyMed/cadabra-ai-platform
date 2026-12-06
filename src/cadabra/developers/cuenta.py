"""Estado de la cuenta Developer: activa, en prueba gratis o con la prueba vencida (migración 0007).

Prueba gratis = 14 días, 1 número y 1.000 mensajes enviados por la API (se inicia sola al registrarse en /crm/registro,
o la da Cadabra desde el panel, Empresas). Mientras dura, todo funciona igual; al llegar a 1.000 enviados, la API deja
de enviar (402 limite_prueba) pero se siguen recibiendo los mensajes.
Al vencer, la cuenta queda PAUSADA hasta que Cadabra la active:
  - la API no envía mensajes ni crea enlaces (402 prueba_vencida);
  - no se entregan avisos a su sistema (los mensajes siguen guardados en el panel);
  - no puede conectar números nuevos.
Con max_lineas, no se pueden conectar más números que ese tope (409 limite_numeros).
"""
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Protocol

from sqlalchemy import text

from cadabra.db.session import sesion_tenant

DIAS_PRUEBA = 14
NUMEROS_PRUEBA = 1
MENSAJES_PRUEBA = 1000          # enviados por la API (mensajes + plantillas) durante la prueba
METRICAS_ENVIO = ("api_mensaje", "api_plantilla")

SQL_CUENTA = text("""
    select t.prueba_hasta, t.max_lineas,
           (select count(*) from public.developer_lineas l
             where l.empresa = t.id and l.estado = 'conectado') as lineas,
           -- Enviados durante la prueba: desde su inicio (prueba_hasta - 14 días). Con una prueba más larga dada a mano
           -- se cuentan solo los últimos 14 días, lo que solo la hace más holgada.
           (select coalesce(sum(u.cantidad), 0) from platform.usage_records u
             where u.tenant_id = t.id and u.metrica in ('api_mensaje', 'api_plantilla')
               and t.prueba_hasta is not null
               and u.creado_en >= t.prueba_hasta - make_interval(days => :dias)) as enviados_prueba
    from platform.tenants t where t.id = :tenant
""")
SQL_GUARDAR = text("""
    insert into platform.tenants (id, nombre, prueba_hasta, max_lineas)
    values (:tenant, :nombre, :prueba_hasta, :max_lineas)
    on conflict (id) do update set prueba_hasta = excluded.prueba_hasta, max_lineas = excluded.max_lineas,
                                   actualizado_en = now()
""")


@dataclass(frozen=True)
class Cuenta:
    prueba_hasta: datetime | None = None
    max_lineas: int | None = None
    lineas: int = 0
    enviados_prueba: int = 0

    def vencida(self, ahora: datetime | None = None) -> bool:
        return self.prueba_hasta is not None and (ahora or datetime.now(UTC)) >= self.prueba_hasta

    def estado(self, ahora: datetime | None = None) -> str:
        if self.prueba_hasta is None:
            return "activa"
        return "vencida" if self.vencida(ahora) else "prueba"

    def sin_mensajes_de_prueba(self, ahora: datetime | None = None) -> bool:
        """En prueba y ya envió los 1.000 mensajes que incluye."""
        return self.estado(ahora) == "prueba" and self.enviados_prueba >= MENSAJES_PRUEBA

    def puede_conectar(self, ahora: datetime | None = None) -> bool:
        return not self.vencida(ahora) and (self.max_lineas is None or self.lineas < self.max_lineas)


def vista(c: Cuenta, ahora: datetime | None = None) -> dict[str, Any]:
    ahora = ahora or datetime.now(UTC)
    dias = None
    if c.prueba_hasta is not None and not c.vencida(ahora):
        dias = max(1, -(-int((c.prueba_hasta - ahora).total_seconds()) // 86400))   # redondeo hacia arriba
    return {"estado": c.estado(ahora), "prueba_hasta": c.prueba_hasta.isoformat() if c.prueba_hasta else None,
            "dias_restantes": dias, "max_lineas": c.max_lineas, "lineas": c.lineas,
            "puede_conectar": c.puede_conectar(ahora),
            "mensajes_prueba": MENSAJES_PRUEBA if c.prueba_hasta is not None else None,
            "enviados_prueba": c.enviados_prueba if c.prueba_hasta is not None else None}


def fin_de_prueba(ahora: datetime | None = None, dias: int = DIAS_PRUEBA) -> datetime:
    return (ahora or datetime.now(UTC)) + timedelta(days=dias)


class RepoCuenta(Protocol):
    async def obtener(self, tenant_id: int) -> Cuenta: ...
    async def guardar(self, tenant_id: int, nombre: str, prueba_hasta: datetime | None, max_lineas: int | None) -> None: ...


class RepoCuentaSql:
    async def obtener(self, tenant_id: int) -> Cuenta:
        async with sesion_tenant(tenant_id) as s:
            fila = (await s.execute(SQL_CUENTA, {"tenant": tenant_id, "dias": DIAS_PRUEBA})).first()
        if not fila:
            return Cuenta()
        return Cuenta(fila.prueba_hasta, fila.max_lineas, int(fila.lineas or 0), int(fila.enviados_prueba or 0))

    async def guardar(self, tenant_id: int, nombre: str, prueba_hasta: datetime | None, max_lineas: int | None) -> None:
        async with sesion_tenant(tenant_id) as s:
            await s.execute(SQL_GUARDAR, {"tenant": tenant_id, "nombre": nombre, "prueba_hasta": prueba_hasta,
                                          "max_lineas": max_lineas})


def get_repo_cuenta() -> RepoCuenta:
    return RepoCuentaSql()
