"""Webhook de la cuenta + permiso para gestionar clientes por API (plan Developer).

- webhook_destinos admite una fila SIN línea (phone_number_id NULL): el webhook de la cuenta. Recibe los eventos de
  todos los números de la empresa que no tengan URL propia, y el aviso cliente.conectado. Un solo destino de cuenta
  por empresa (índice único parcial).
- Eventos por defecto de un destino nuevo: suma cliente.conectado.
- Llaves: nuevo permiso clientes:manage (crear clientes y sus enlaces por API). Se agrega a las llaves existentes y
  queda por defecto en las nuevas.

Los clientes viven en public.developer_clientes ("CRM Whatsap/sql/14_developers_clientes.sql"), junto a las demás
tablas del plan Developer, que maneja el panel.

Nada cambia en producción al aplicarla: no hay destinos de cuenta hasta que un developer configure uno.
"""
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None

EVENTOS = "{mensaje.recibido,mensaje.estado,mensaje.enviado_desde_app,cliente.conectado}"
EVENTOS_ANTES = "{mensaje.recibido,mensaje.estado,mensaje.enviado_desde_app}"
SCOPES = "{messages:send,media:read,webhooks:manage,clientes:manage}"
SCOPES_ANTES = "{messages:send,media:read,webhooks:manage}"


def upgrade() -> None:
    op.execute("alter table platform.webhook_destinos alter column phone_number_id drop not null")
    op.execute("create unique index webhook_destinos_cuenta_uq on platform.webhook_destinos (tenant_id) "
               "where phone_number_id is null")
    op.execute(f"alter table platform.webhook_destinos alter column eventos set default '{EVENTOS}'")
    op.execute(f"alter table platform.api_keys alter column scopes set default '{SCOPES}'")
    op.execute("update platform.api_keys set scopes = array_append(scopes, 'clientes:manage') "
               "where not ('clientes:manage' = any(scopes))")


def downgrade() -> None:
    op.execute("update platform.api_keys set scopes = array_remove(scopes, 'clientes:manage')")
    op.execute(f"alter table platform.api_keys alter column scopes set default '{SCOPES_ANTES}'")
    op.execute(f"alter table platform.webhook_destinos alter column eventos set default '{EVENTOS_ANTES}'")
    op.execute("delete from platform.webhook_entregas where destino_id in "
               "(select id from platform.webhook_destinos where phone_number_id is null)")
    op.execute("delete from platform.webhook_destinos where phone_number_id is null")
    op.execute("drop index if exists platform.webhook_destinos_cuenta_uq")
    op.execute("alter table platform.webhook_destinos alter column phone_number_id set not null")
