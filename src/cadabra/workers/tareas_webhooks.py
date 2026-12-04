"""Worker de entregas a developers. Comando:
  taskiq worker cadabra.workers.broker:broker_webhooks cadabra.workers.tareas_webhooks

webhook.entregar   → developers/entregas.py (firma, POST, registro). Los reintentos NO usan los de Taskiq: esperan
                     en un ZSET de Redis y un bucle de este worker los vuelve a encolar cuando les toca.
"""
import asyncio
import contextlib
import logging
from functools import lru_cache
from typing import Any

from redis.asyncio import Redis
from taskiq import TaskiqEvents, TaskiqState

from cadabra.core.config import get_settings
from cadabra.core.logging import configurar_logs
from cadabra.developers import entregas
from cadabra.workers.broker import broker_webhooks

log = logging.getLogger(__name__)
CADA_SEGUNDOS = 10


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


@broker_webhooks.on_event(TaskiqEvents.WORKER_STARTUP)
async def al_iniciar(state: TaskiqState) -> None:
    configurar_logs(get_settings().log_level)
    if not get_settings().firma_maestra.get_secret_value():
        log.error("falta CADABRA_FIRMA_MAESTRA: las entregas a developers van a fallar")
    state.reintentos = asyncio.create_task(_despachar_reintentos())
    log.info("worker de webhooks iniciado")


@broker_webhooks.on_event(TaskiqEvents.WORKER_SHUTDOWN)
async def al_detener(state: TaskiqState) -> None:
    tarea = getattr(state, "reintentos", None)
    if tarea:
        tarea.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await tarea
