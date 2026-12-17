"""Baja (opt-out) de contactos en las líneas del plan Developer.

- platform.bajas_contacto: quién pidió no recibir más mensajes, por empresa y por línea (cada línea es el negocio de
  un cliente distinto del developer). origen = 'mensaje' (escribió BAJA/STOP…) o 'api' (lo registró el developer).
  Con RLS por empresa, como el resto del esquema.
- Eventos contacto.baja y contacto.alta: activados por defecto en los destinos nuevos y en los existentes.
- Corrige la 0009: webhook_destinos tiene FORCE RLS y la migración corre sin empresa fijada, así que su UPDATE no veía
  ninguna fila y los destinos existentes quedaron sin linea.estado. Acá se quita FORCE solo durante los UPDATE (el
  dueño, platform_migrator, ve todas las filas) y se vuelve a poner en la misma transacción.

No cambia cómo se reciben ni se responden los mensajes de Sofía ni de Sonia (solo líneas 'webhook').
"""
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None

EVENTOS = ("{mensaje.recibido,mensaje.estado,mensaje.enviado_desde_app,cliente.conectado,linea.estado,"
           "contacto.baja,contacto.alta}")
EVENTOS_ANTES = "{mensaje.recibido,mensaje.estado,mensaje.enviado_desde_app,cliente.conectado,linea.estado}"

POLITICA = (
    "create policy aislamiento_tenant on platform.bajas_contacto "
    "using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int) "
    "with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int)"
)


def upgrade() -> None:
    op.execute("""
        create table platform.bajas_contacto (
          tenant_id        int not null references platform.tenants(id),
          phone_number_id  text not null references platform.lineas(phone_number_id) on delete cascade,
          telefono         text not null check (telefono ~ '^[0-9]{6,20}$'),
          origen           text not null check (origen in ('mensaje','api')),
          texto            text not null default '',
          creada_en        timestamptz not null default now(),
          primary key (tenant_id, phone_number_id, telefono)
        )
    """)
    op.execute("alter table platform.bajas_contacto enable row level security")
    op.execute("alter table platform.bajas_contacto force row level security")
    op.execute(POLITICA)
    op.execute(f"alter table platform.webhook_destinos alter column eventos set default '{EVENTOS}'")
    _en_todos_los_destinos(lambda ev: f"update platform.webhook_destinos set eventos = array_append(eventos, '{ev}') "
                                      f"where not ('{ev}' = any(eventos))", ("linea.estado", "contacto.baja", "contacto.alta"))


def _en_todos_los_destinos(sentencia, eventos: tuple[str, ...]) -> None:
    """Corre la sentencia para cada evento sobre TODOS los destinos (sin FORCE RLS solo mientras dura)."""
    op.execute("alter table platform.webhook_destinos no force row level security")
    for ev in eventos:
        op.execute(sentencia(ev))
    op.execute("alter table platform.webhook_destinos force row level security")


def downgrade() -> None:
    _en_todos_los_destinos(lambda ev: f"update platform.webhook_destinos set eventos = array_remove(eventos, '{ev}')",
                           ("contacto.baja", "contacto.alta"))
    op.execute(f"alter table platform.webhook_destinos alter column eventos set default '{EVENTOS_ANTES}'")
    op.execute("drop table if exists platform.bajas_contacto")
