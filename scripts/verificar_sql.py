"""Prepara (sin ejecutar) todas las consultas SQL del código contra la base real.

Postgres valida tipos, columnas y políticas al preparar, así que esto detecta errores antes de desplegar.
Uso (con CADABRA_DATABASE_URL en .env):  .venv/Scripts/python scripts/verificar_sql.py
"""
import asyncio

from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.ext.asyncio import create_async_engine

from cadabra.administration import lineas
from cadabra.agents import contexto
from cadabra.conversations import entrada, puntaje, turno
from cadabra.core.config import get_settings
from cadabra.developers import bajas as dev_bajas
from cadabra.developers import clientes as dev_clientes
from cadabra.developers import consumo as dev_consumo
from cadabra.developers import cuenta as dev_cuenta
from cadabra.developers import entregas as dev_entregas
from cadabra.developers import llaves as dev_llaves
from cadabra.developers import mensajes as dev_mensajes
from cadabra.messaging import ruteo
from cadabra.salud import repo as salud_repo
from cadabra.tools import catalogo, crm, gestion

CONSULTAS = {
    "stock_producto": catalogo.SQL, "ventas_periodo": gestion.SQL_VENTAS, "top_productos": gestion.SQL_TOP,
    "saldo_cliente": gestion.SQL_SALDO, "crm_buscar": crm.SQL_BUSCAR, "contexto_empresa": contexto.SQL_EMPRESA,
    "contexto_rol": contexto.SQL_ROL_Y_LEAD, "contexto_historial": contexto.SQL_HISTORIAL,
    "resolver_linea": entrada.SQL_LINEA, "ruteo_motor": ruteo.SQL_MOTOR, "control_entrada": entrada.SQL_CONTROL,
    "guardar_puntaje": puntaje.SQL_GUARDAR,
    "alta_tenant": lineas.SQL_TENANT, "alta_linea": lineas.SQL_LINEA, "alta_otras_n8n": lineas.SQL_OTRAS_A_N8N,
    "alta_motor": lineas.SQL_MOTOR,
    "guardar_turno": turno.SQL_GUARDAR_TURNO, "registrar_ejecucion": turno.SQL_EJECUCION,
    "registrar_evento": turno.SQL_EVENTO,
    # Developers (requieren la migración 0004)
    "dev_resolver_llave": dev_llaves.SQL_RESOLVER, "dev_uso_llave": dev_llaves.SQL_USO,
    "dev_crear_llave": dev_llaves.SQL_CREAR, "dev_listar_llaves": dev_llaves.SQL_LISTAR,
    "dev_revocar_llave": dev_llaves.SQL_REVOCAR, "dev_destino_obtener": dev_entregas.SQL_OBTENER,
    "dev_destino_guardar": dev_entregas.SQL_GUARDAR, "dev_destino_rotar": dev_entregas.SQL_ROTAR,
    "dev_entrega": dev_entregas.SQL_ENTREGA, "dev_destino_ok": dev_entregas.SQL_OK,
    "dev_destino_falla": dev_entregas.SQL_FALLA, "dev_entregas_listar": dev_entregas.SQL_LISTAR,
    "dev_destino_para_entrega": dev_entregas.SQL_PARA_ENTREGA, "dev_destino_guardar_cuenta": dev_entregas.SQL_GUARDAR_CUENTA,
    "dev_cliente_crear": dev_clientes.SQL_CREAR, "dev_cliente_por_externo": dev_clientes.SQL_POR_EXTERNO,
    "dev_cliente_obtener": dev_clientes.SQL_OBTENER, "dev_clientes_listar": dev_clientes.SQL_LISTAR,
    "dev_cliente_anular_enlaces": dev_clientes.SQL_ANULAR_ENLACES, "dev_cliente_enlace": dev_clientes.SQL_ENLACE,
    "dev_nombre_empresa": dev_clientes.SQL_NOMBRE_EMPRESA,
    "dev_cuenta": dev_cuenta.SQL_CUENTA, "dev_cuenta_guardar": dev_cuenta.SQL_GUARDAR,
    # Avisos de consumo (dev_consumo_enviados funciona ya; los otros 3 requieren la migración 0008)
    "dev_consumo_enviados": dev_consumo.SQL_ENVIADOS_MES, "dev_consumo_aviso": dev_consumo.SQL_REGISTRAR_AVISO,
    "dev_consumo_contacto": dev_consumo.SQL_CONTACTO, "dev_consumo_correo": dev_consumo.SQL_GUARDAR_CORREO,
    "dev_linea_tenant": dev_mensajes.SQL_LINEA_DEL_TENANT, "dev_lineas": dev_mensajes.SQL_LINEAS,
    "dev_ultimo_entrante": dev_mensajes.SQL_ULTIMO_ENTRANTE, "dev_conversacion": dev_mensajes.SQL_CONVERSACION,
    "dev_mensaje": dev_mensajes.SQL_MENSAJE, "dev_estado": dev_mensajes.SQL_ESTADO,
    "dev_historial_panel": dev_mensajes.SQL_HISTORIAL_PANEL, "dev_uso": dev_mensajes.SQL_USO,
    # Tablero de salud (salud_senales funciona ya; los otros 10 requieren la migración 0009)
    "salud_senales": salud_repo.SQL_SENALES, "salud_lineas": salud_repo.SQL_LINEAS,
    "salud_guardar": salud_repo.SQL_GUARDAR, "salud_cerrar": salud_repo.SQL_CERRAR, "salud_abrir": salud_repo.SQL_ABRIR,
    "salud_anterior": salud_repo.SQL_ANTERIOR, "salud_pendientes": salud_repo.SQL_PENDIENTES,
    "salud_marcar": salud_repo.SQL_MARCAR, "salud_tablero": salud_repo.SQL_TABLERO,
    "salud_historial": salud_repo.SQL_HISTORIAL, "salud_todas": salud_repo.SQL_TODAS,
    # Baja de contactos (requieren la migración 0010)
    "dev_baja_esta": dev_bajas.SQL_ESTA, "dev_baja_registrar": dev_bajas.SQL_REGISTRAR,
    "dev_baja_quitar": dev_bajas.SQL_QUITAR, "dev_baja_listar": dev_bajas.SQL_LISTAR,
    # guardar_en_crm arma su SQL según los campos: se verifica con todas las columnas permitidas.
    "crm_insertar": text("insert into crm.crm_leads (" + ", ".join(crm.COLUMNAS) + ", empresa, contact_id, phone) values ("
                         + ", ".join(f":{c}" for c in crm.COLUMNAS) + ", :empresa, :contact_id, :phone) returning id"),
    "crm_actualizar": text("update crm.crm_leads set " + ", ".join(f"{c} = :{c}" for c in crm.COLUMNAS)
                           + " where id = :id and empresa = :empresa"),
    "crm_estado_suave": text("update crm.crm_leads set " + crm.SQL_ESTADO_SUAVE + " where id = :id and empresa = :empresa"),
}


async def main() -> int:
    url = get_settings().database_url
    if url is None:
        raise SystemExit("Falta CADABRA_DATABASE_URL")
    engine = create_async_engine(url.get_secret_value())
    fallas = 0
    async with engine.connect() as conexion:
        crudo = (await conexion.get_raw_connection()).driver_connection
        for nombre, consulta in CONSULTAS.items():
            sql = str(consulta.compile(dialect=postgresql.asyncpg.dialect()))
            try:
                await crudo.prepare(sql)
                print(f"OK     {nombre}")
            except Exception as e:  # noqa: BLE001 — se informa y se sigue con la siguiente
                fallas += 1
                print(f"FALLA  {nombre}: {type(e).__name__}: {str(e)[:160]}")
    await engine.dispose()
    return fallas


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
