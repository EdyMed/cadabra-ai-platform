"""Worker de entregas a developers. Comando:
  taskiq worker cadabra.workers.broker:broker_webhooks cadabra.workers.tareas_webhooks

webhook.entregar   → developers/entregas.py (firma, POST, registro). Los reintentos NO usan los de Taskiq: esperan
                     en un ZSET de Redis y un bucle de este worker los vuelve a encolar cuando les toca.
Salud de números   → salud/revisar.py: con CADABRA_SALUD_ACTIVA=true, un bucle revisa cada número cada 15 min
                     (consulta de solo lectura a Meta + señales internas). No toca la recepción ni el envío.
                     salud/avisos.py: evento linea.estado al sistema del developer + correo (copia a Cadabra).
"""
import asyncio
import contextlib
import logging
from functools import lru_cache
from typing import Any

import httpx
from redis.asyncio import Redis
from taskiq import TaskiqEvents, TaskiqState

from cadabra.core.config import get_settings
from cadabra.core.logging import configurar_logs
from cadabra.developers import consumo, entregas
from cadabra.salud import avisos as salud_avisos
from cadabra.salud import meta as salud_meta
from cadabra.salud import revisar as salud
from cadabra.salud.repo import RepoSaludSql
from cadabra.workers.broker import broker_webhooks

log = logging.getLogger(__name__)
CADA_SEGUNDOS = 10
ESPERA_INICIAL_SALUD = 60        # tras un despliegue, deja arrancar todo antes de la primera revisión


@lru_cache
def _redis() -> Redis:
    return Redis.from_url(get_settings().redis_url.get_secret_value())


async def _programar(espera: float, trabajo: dict[str, Any]) -> None:
    await entregas.programar_en_redis(_redis(), espera, trabajo)


@broker_webhooks.task(task_name="webhook.entregar")
async def entregar(tenant_id: int, pnid: str, evento: dict[str, Any], intento: int = 1) -> None:
    s = get_settings()
    await entregas.entregar(tenant_id, pnid, evento, intento, entregas.RepoDestinosSql(),
                            s.firma_maestra.get_secret_value(), s.webhook_timeout_segundos, s.webhook_max_fallas,
                            _programar)


async def _despachar_reintentos() -> None:
    while True:
        try:
            for t in await entregas.reintentos_vencidos(_redis()):
                await entregar.kiq(t["tenant_id"], t["pnid"], t["evento"], t["intento"])
        except Exception:  # el bucle nunca debe botar al worker
            log.exception("no se pudieron despachar los reintentos de webhooks")
        await asyncio.sleep(CADA_SEGUNDOS)


async def _encolar_evento(tenant_id: int, pnid: str, evento: dict[str, Any]) -> None:
    await entregar.kiq(tenant_id, pnid, evento, 1)


async def _revisar_salud() -> None:
    s = get_settings()
    base = f"https://graph.facebook.com/{s.meta_graph_version}"
    token = s.meta_token.get_secret_value()
    repo = RepoSaludSql()
    deps = salud_avisos.Dependencias(repo=repo, contacto=consumo.RepoConsumoSql().contacto,
                                     enviar=consumo.correo_resend(s), encolar=_encolar_evento,
                                     correo_cadabra=s.aviso_cadabra_email)

    async def al_guardar(linea: Any, anterior: Any, resultado: Any, cambio: Any) -> None:
        await salud_avisos.despues_de_guardar(linea, anterior, resultado, cambio, deps)

    await asyncio.sleep(ESPERA_INICIAL_SALUD)
    while True:
        try:
            if await salud.tomar_candado(_redis(), s.salud_cada_segundos):
                async with httpx.AsyncClient(timeout=15) as http:
                    async def consultar(pnid: str, http: httpx.AsyncClient = http) -> Any:
                        return await salud_meta.consultar_numero(http, base, token, pnid)
                    await salud.revisar_todas(repo, consultar, al_guardar=al_guardar)
        except Exception:  # el bucle nunca debe botar al worker
            log.exception("falló la revisión de salud de los números")
        await asyncio.sleep(s.salud_cada_segundos)


@broker_webhooks.on_event(TaskiqEvents.WORKER_STARTUP)
async def al_iniciar(state: TaskiqState) -> None:
    configurar_logs(get_settings().log_level)
    if not get_settings().firma_maestra.get_secret_value():
        log.error("falta CADABRA_FIRMA_MAESTRA: las entregas a developers van a fallar")
    state.reintentos = asyncio.create_task(_despachar_reintentos())
    state.salud = None
    if get_settings().salud_activa:
        if not get_settings().meta_token.get_secret_value():
            log.error("falta CADABRA_META_TOKEN: no se puede revisar la salud de los números")
        else:
            state.salud = asyncio.create_task(_revisar_salud())
    log.info("worker de webhooks iniciado")


@broker_webhooks.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def al_detener(state: TaskiqState) -> None:
    for nombre in ("reintentos", "salud"):
        tarea = getattr(state, nombre, None)
        if tarea:
            tarea.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await tarea
