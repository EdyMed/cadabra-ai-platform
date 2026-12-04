"""Developers: motor 'webhook' (la línea la responde el sistema del developer), API keys y webhooks salientes

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-03

- platform.lineas.motor acepta 'webhook': los mensajes de esa línea se entregan al sistema del developer
  (n8n, Python, Node…) y él responde con POST /v1/messages. El agente Cadabra no contesta en esa línea.
- platform.api_keys: llaves de los developers. Se guarda SOLO el hash SHA-256; la llave se muestra una vez.
- platform.webhook_destinos: a qué URL se entregan los eventos de cada línea. El secreto de firma NO se guarda:
  se deriva con HMAC(CADABRA_FIRMA_MAESTRA, id:version) y rotarlo = subir version.
- platform.webhook_entregas: un registro por intento (log que verá el developer y reenvío manual).
- platform.resolver_api_key(hash): SECURITY DEFINER, igual que resolver_linea. La llave llega sin tenant;
  esta función lo resuelve sin abrir RLS al resto de la tabla.

- platform.contactos_linea / platform.mensajes_linea: lectura del historial POR LÍNEA para el panel (filtro por
  cliente del developer). SECURITY DEFINER que fijan app.tenant_id = la empresa recibida; sin EXECUTE para PUBLIC.
  El panel (rol dashboard_ro) recibe EXECUTE en "CRM Whatsap/sql/13_developers.sql" y siempre pasa la empresa
  de la sesión, nunca una que venga del navegador.

Nada cambia en producción al aplicarla: ninguna línea pasa a 'webhook' sola.
"""
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None

TABLAS_NUEVAS = ["api_keys", "webhook_destinos", "webhook_entregas"]

SQL = """
alter table platform.lineas drop constraint if exists lineas_motor_check;
alter table platform.lineas add constraint lineas_motor_check check (motor in ('n8n','codigo','webhook'));

create table platform.api_keys (
  id           uuid primary key default gen_random_uuid(),
  tenant_id    int not null references platform.tenants(id),
  nombre       text not null,
  prefijo      text not null,                          -- cbr_live_ab12… (lo visible en el panel)
  hash         text not null unique,                   -- sha256 hex de la llave completa
  scopes       text[] not null default '{messages:send,media:read,webhooks:manage}',
  modo         text not null default 'live' check (modo in ('live','test')),
  creado_en    timestamptz not null default now(),
  ultimo_uso   timestamptz,
  revocada_en  timestamptz
);
create index on platform.api_keys (tenant_id);

create table platform.webhook_destinos (
  id               uuid primary key default gen_random_uuid(),
  tenant_id        int not null references platform.tenants(id),
  phone_number_id  text not null unique references platform.lineas(phone_number_id),
  url              text not null check (url like 'https://%'),
  version_secreto  int not null default 1,
  eventos          text[] not null default '{mensaje.recibido,mensaje.estado,mensaje.enviado_desde_app}',
  activo           boolean not null default true,
  fallas_seguidas  int not null default 0,
  creado_en        timestamptz not null default now(),
  actualizado_en   timestamptz not null default now()
);
create index on platform.webhook_destinos (tenant_id);

create table platform.webhook_entregas (
  id           bigint generated always as identity primary key,
  tenant_id    int not null references platform.tenants(id),
  destino_id   uuid not null references platform.webhook_destinos(id),
  evento_id    text not null,
  tipo         text not null,
  intento      int not null,
  estado       text not null check (estado in ('ok','error','fallido')),
  http_status  int,
  ms           int,
  error        text,
  payload      jsonb not null,
  creado_en    timestamptz not null default now()
);
create index on platform.webhook_entregas (tenant_id, creado_en desc);
create index on platform.webhook_entregas (evento_id);

create function platform.resolver_api_key(p_hash text)
returns table (id uuid, tenant_id int, scopes text[], modo text)
language sql stable security definer set search_path = platform as $$
  select k.id, k.tenant_id, k.scopes, k.modo from platform.api_keys k
  where k.hash = p_hash and k.revocada_en is null
$$
"""


# plpgsql con ";" dentro: se ejecutan aparte del split de SQL.
FUNCIONES_LINEA = [
    """
create function platform.contactos_linea(p_empresa int, p_pnid text)
returns table (contacto text, ultimo_mensaje_en timestamptz)
language plpgsql stable security definer set search_path = platform as $$
begin
  perform set_config('app.tenant_id', p_empresa::text, true);
  return query
    select c.contacto, c.ultimo_mensaje_en from platform.conversations c
    where c.tenant_id = p_empresa and c.phone_number_id = p_pnid
    order by c.ultimo_mensaje_en desc nulls last;
end
$$
""",
    """
create function platform.mensajes_linea(p_empresa int, p_pnid text, p_contacto text)
returns table (direccion text, rol text, contenido text, estado_entrega text, creado_en timestamptz)
language plpgsql stable security definer set search_path = platform as $$
begin
  perform set_config('app.tenant_id', p_empresa::text, true);
  return query
    select m.direccion, m.rol, m.contenido, m.estado_entrega, m.creado_en
    from platform.messages m join platform.conversations c on c.id = m.conversation_id
    where c.tenant_id = p_empresa and c.phone_number_id = p_pnid and c.contacto = p_contacto
    order by m.creado_en;
end
$$
""",
]


def upgrade() -> None:
    # asyncpg no admite varias sentencias en una llamada (el cuerpo de la función no contiene ";").
    for sentencia in SQL.split(";"):
        if sentencia.strip():
            op.execute(sentencia)
    for tabla in TABLAS_NUEVAS:
        op.execute(f"alter table platform.{tabla} enable row level security")
        op.execute(f"alter table platform.{tabla} force row level security")
        op.execute(
            f"create policy aislamiento_tenant on platform.{tabla} "
            f"using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int) "
            f"with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int)"
        )
    # resolver_api_key corre como dueño de la tabla: igual que lineas (0003), el dueño no queda sujeto a FORCE.
    op.execute("alter table platform.api_keys no force row level security")
    for funcion in FUNCIONES_LINEA:
        op.execute(funcion)
    op.execute("revoke execute on function platform.contactos_linea(int, text) from public")
    op.execute("revoke execute on function platform.mensajes_linea(int, text, text) from public")


def downgrade() -> None:
    op.execute("drop function if exists platform.mensajes_linea(int, text, text)")
    op.execute("drop function if exists platform.contactos_linea(int, text)")
    op.execute("drop function if exists platform.resolver_api_key(text)")
    for tabla in reversed(TABLAS_NUEVAS):
        op.execute(f"drop table if exists platform.{tabla} cascade")
    op.execute("update platform.lineas set motor = 'n8n' where motor = 'webhook'")
    op.execute("alter table platform.lineas drop constraint if exists lineas_motor_check")
    op.execute("alter table platform.lineas add constraint lineas_motor_check check (motor in ('n8n','codigo'))")
