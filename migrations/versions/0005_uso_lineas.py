"""Uso mensual por línea (plan Developer).

- platform.uso_lineas(p_empresa, p_mes): mensajes enviados y recibidos por cada número de la empresa en el mes
  'YYYY-MM' (hora de Chile). El panel la usa para mostrar el consumo de cada número contra lo incluido en el
  plan Developer (5.000 mensajes enviados por número al mes).
- Igual que contactos_linea / mensajes_linea (0004): SECURITY DEFINER que fija app.tenant_id = la empresa
  recibida, sin EXECUTE para PUBLIC. EXECUTE solo para dashboard_ro (rol de lectura del panel), que siempre pasa
  la empresa de la sesión.

Solo agrega una función de lectura: no cambia datos ni el comportamiento de ninguna línea.
"""
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None

FUNCION = """
create function platform.uso_lineas(p_empresa int, p_mes text)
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
           count(*) filter (where m.direccion = 'saliente'),
           count(*) filter (where m.direccion = 'entrante')
    from platform.messages m join platform.conversations c on c.id = m.conversation_id
    where c.tenant_id = p_empresa and m.creado_en >= v_desde and m.creado_en < v_hasta
    group by c.phone_number_id;
end
$$
"""


def upgrade() -> None:
    op.execute(FUNCION)
    op.execute("revoke execute on function platform.uso_lineas(int, text) from public")
    op.execute("grant execute on function platform.uso_lineas(int, text) to dashboard_ro")


def downgrade() -> None:
    op.execute("drop function if exists platform.uso_lineas(int, text)")
