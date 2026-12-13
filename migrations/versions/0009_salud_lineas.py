"""Salud de cada número (tablero de salud, etapa 1).

- platform.salud_lineas: el estado actual de cada número (operativo / atencion / problema / desconectado), con los
  motivos en lenguaje simple y lo último que informó Meta (calidad, límite, estado, si puede enviar).
- platform.incidentes_linea: historial de problemas. Un problema abierto por número y código (índice único parcial):
  así una revisión repetida nunca duplica el incidente ni el aviso. avisado_en lo usa la etapa 2 (alertas).
- Alertas (etapa 2): avisado_en (primer aviso), recordado_en (último recordatorio, cada 24 h) y aviso_cierre_en
  (aviso de "resuelto"). Cada marca se pone después de enviar: si el correo falla, se reintenta en la próxima vuelta.
- Evento linea.estado (cambio de estado de un número) activado por defecto en los destinos nuevos y existentes.
- platform.lineas_para_revisar(): lista, sin tenant, los números que atiende la plataforma (motor codigo o webhook).
  Las líneas en n8n no se revisan acá (pueden usar el token propio del cliente y darían falsos "desconectado").
- platform.salud_todas(): vista de Cadabra (solo lectura, sin tenant) del estado de todos los números revisados, con
  el número de empresa y el motor (sin el nombre: platform.tenants tiene FORCE RLS y no se toca; el panel ya
  conoce los nombres). La usa solo el endpoint de administración (clave X-Cadabra-Admin).

Solo lectura hacia Meta: no cambia cómo se reciben ni se responden los mensajes.
"""
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None

EVENTOS = "{mensaje.recibido,mensaje.estado,mensaje.enviado_desde_app,cliente.conectado,linea.estado}"
EVENTOS_ANTES = "{mensaje.recibido,mensaje.estado,mensaje.enviado_desde_app,cliente.conectado}"

POLITICA = (
    "create policy aislamiento_tenant on platform.{tabla} "
    "using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int) "
    "with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int)"
)


def upgrade() -> None:
    op.execute("""
        create table platform.salud_lineas (
          phone_number_id   text primary key references platform.lineas(phone_number_id) on delete cascade,
          tenant_id         int not null references platform.tenants(id),
          estado            text not null check (estado in ('operativo','atencion','problema','desconectado')),
          motivos           jsonb not null default '[]'::jsonb,
          calidad           text,
          limite            text,
          estado_meta       text,
          puede_enviar      text,
          ultimo_mensaje_en timestamptz,
          revisado_en       timestamptz not null default now(),
          cambio_estado_en  timestamptz not null default now()
        )
    """)
    op.execute("create index on platform.salud_lineas (tenant_id)")
    op.execute("""
        create table platform.incidentes_linea (
          id               bigint generated always as identity primary key,
          tenant_id        int not null references platform.tenants(id),
          phone_number_id  text not null,
          codigo           text not null,
          severidad        text not null check (severidad in ('atencion','problema','desconectado')),
          texto            text not null,
          accion           text not null default '',
          abierto_en       timestamptz not null default now(),
          cerrado_en       timestamptz,
          avisado_en       timestamptz,
          recordado_en     timestamptz,
          aviso_cierre_en  timestamptz
        )
    """)
    op.execute("create unique index incidentes_linea_abierto_uq on platform.incidentes_linea "
               "(phone_number_id, codigo) where cerrado_en is null")
    op.execute("create index on platform.incidentes_linea (tenant_id, abierto_en desc)")
    for tabla in ("salud_lineas", "incidentes_linea"):
        op.execute(f"alter table platform.{tabla} enable row level security")
        op.execute(f"alter table platform.{tabla} force row level security")
        op.execute(POLITICA.format(tabla=tabla))
    op.execute("""
        create function platform.lineas_para_revisar()
        returns table (phone_number_id text, tenant_id int, motor text)
        language sql stable security definer set search_path = platform as $$
          select l.phone_number_id, l.tenant_id, l.motor from platform.lineas l
          where l.motor in ('codigo', 'webhook')
          order by l.tenant_id, l.phone_number_id
        $$
    """)
    op.execute("""
        create function platform.salud_todas()
        returns table (tenant_id int, motor text, phone_number_id text, estado text, motivos jsonb,
                       calidad text, ultimo_mensaje_en timestamptz, revisado_en timestamptz,
                       cambio_estado_en timestamptz)
        language sql stable security definer set search_path = platform as $$
          select s.tenant_id, l.motor, s.phone_number_id, s.estado, s.motivos, s.calidad,
                 s.ultimo_mensaje_en, s.revisado_en, s.cambio_estado_en
          from platform.salud_lineas s
          join platform.lineas l on l.phone_number_id = s.phone_number_id
          order by s.tenant_id, s.phone_number_id
        $$
    """)
    # Las dos funciones corren como dueño (platform_migrator): igual que lineas (0003) y api_keys (0004), el dueño
    # no queda sujeto a FORCE en salud_lineas, o salud_todas() solo vería la empresa fijada. platform_app sigue con RLS.
    op.execute("alter table platform.salud_lineas no force row level security")
    for f in ("lineas_para_revisar()", "salud_todas()"):
        op.execute(f"revoke execute on function platform.{f} from public")
        op.execute(f"grant execute on function platform.{f} to platform_app")
    op.execute(f"alter table platform.webhook_destinos alter column eventos set default '{EVENTOS}'")
    op.execute("update platform.webhook_destinos set eventos = array_append(eventos, 'linea.estado') "
               "where not ('linea.estado' = any(eventos))")


def downgrade() -> None:
    op.execute("update platform.webhook_destinos set eventos = array_remove(eventos, 'linea.estado')")
    op.execute(f"alter table platform.webhook_destinos alter column eventos set default '{EVENTOS_ANTES}'")
    op.execute("drop function if exists platform.salud_todas()")
    op.execute("drop function if exists platform.lineas_para_revisar()")
    op.execute("drop table if exists platform.incidentes_linea")
    op.execute("drop table if exists platform.salud_lineas")
