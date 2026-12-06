"""Prueba gratis del plan Developer: fecha de término y máximo de números por empresa.

- platform.tenants.prueba_hasta: si tiene fecha, la empresa está EN PRUEBA hasta ese momento; pasada la fecha, la
  prueba VENCIÓ (no envía por la API, no recibe avisos y no conecta números nuevos, pero conserva sus datos).
  NULL = cuenta normal (pagada / sin prueba).
- platform.tenants.max_lineas: tope de números conectados (la prueba usa 1). NULL = sin tope.

Nada cambia en producción al aplicarla: todas las empresas quedan con NULL (como hoy).
"""
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("alter table platform.tenants add column prueba_hasta timestamptz")
    op.execute("alter table platform.tenants add column max_lineas int check (max_lineas > 0)")


def downgrade() -> None:
    op.execute("alter table platform.tenants drop column if exists max_lineas")
    op.execute("alter table platform.tenants drop column if exists prueba_hasta")
