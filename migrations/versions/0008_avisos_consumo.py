"""Avisos de consumo del plan Developer (80 % y 100 % de los 5.000 mensajes por número al mes).

- platform.avisos_consumo: un registro por número, mes y nivel ya avisado. La clave primaria asegura que cada correo
  salga UNA vez aunque lleguen envíos en paralelo (insert … on conflict do nothing returning).
- platform.tenants.correo_avisos: a qué correo se avisa al developer (lo envía el panel al registrar la cuenta o al
  activar el plan). NULL = solo se avisa a Cadabra.
- platform.uso_lineas: "enviados" cuenta solo lo enviado por la API (rol 'assistant'), igual que el tope
  (developers/consumo.py). Antes también contaba lo que el cliente responde a mano desde la app de WhatsApp Business
  (coexistencia, rol 'vendedor'), que no consume el plan.

No cambia el comportamiento de las líneas del agente (codigo / n8n): solo se usa en /v1/messages.
"""
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None

USO_LINEAS = """
create or replace function platform.uso_lineas(p_empresa int, p_mes text)
returns table (phone_number_id text, enviados bigint, recibidos bigint)
language plpgsql stable security definer set search_path = platform as $$
declare
  v_desde timestamptz := (to_date(p_mes || '-01', 'YYYY-MM-DD')::timestamp) at time zone 'America/Santiago';
  v_hasta timestamptz := ((to_date(p_mes || '-01', 'YYYY-MM-DD') + interval '1 month')::timestamp)
                         at time zone 'America/Santiago';
begin
  perform set_config('app.tenant_id', p_empresa::text, true);
  return query
    select c.phone_number_id,
           count(*) filter (where m.direccion = 'saliente' and m.rol = '{rol}'),
           count(*) filter (where m.direccion = 'entrante')
    from platform.messages m join platform.conversations c on c.id = m.conversation_id
    where c.tenant_id = p_empresa and m.creado_en >= v_desde and m.creado_en < v_hasta
    group by c.phone_number_id;
end
$$
"""


def upgrade() -> None:
    op.execute("alter table platform.tenants add column correo_avisos text")
    op.execute("""
        create table platform.avisos_consumo (
          tenant_id       int not null references platform.tenants(id),
          phone_number_id text not null,
          mes             text not null check (mes ~ '^[0-9]{4}-[0-9]{2}$'),
          nivel           int not null check (nivel in (80, 100)),
          enviados        int not null,
          creado_en       timestamptz not null default now(),
          primary key (tenant_id, phone_number_id, mes, nivel)
        )
    """)
    op.execute("alter table platform.avisos_consumo enable row level security")
    op.execute("alter table platform.avisos_consumo force row level security")
    op.execute(
        "create policy aislamiento_tenant on platform.avisos_consumo "
        "using (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int) "
        "with check (tenant_id = nullif(current_setting('app.tenant_id', true), '')::int)"
    )
    op.execute(USO_LINEAS.replace("m.rol = '{rol}'", "m.rol = 'assistant'"))


def downgrade() -> None:
    # Vuelve a la versión de 0005 (contaba todos los salientes).
    op.execute(USO_LINEAS.replace(" and m.rol = '{rol}'", ""))
    op.execute("drop table if exists platform.avisos_consumo")
    op.execute("alter table platform.tenants drop column if exists correo_avisos")
