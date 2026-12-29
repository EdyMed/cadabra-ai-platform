"""API HTTP: gateway de webhooks (data plane) y, más adelante, la API /v1 del control plane."""
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi
from redis.asyncio import Redis
from redis.exceptions import RedisError

from cadabra.administration import lineas
from cadabra.core.config import get_settings
from cadabra.core.logging import configurar_logs
from cadabra.developers import api as developers
from cadabra.messaging import gateway


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    from cadabra.workers.broker import broker, broker_webhooks

    settings = get_settings()
    app.state.redis = Redis.from_url(settings.redis_url.get_secret_value())
    await broker.startup()
    await broker_webhooks.startup()
    try:
        yield
    finally:
        await broker_webhooks.shutdown()
        await broker.shutdown()
        await app.state.redis.aclose()


def _es_ruta_admin(ruta: str) -> bool:
    return ruta.startswith("/v1/admin/") or ruta == "/v1/lineas" or ruta.endswith("/motor")


def _openapi_publico(app: FastAPI) -> None:
    """/docs es la documentación para developers (ejemplos/MANUAL.md): se queda, pero sin las rutas de Cadabra."""
    def openapi() -> dict[str, object]:
        if app.openapi_schema is None:
            esquema = get_openapi(title=app.title, version=app.version, routes=app.routes)
            esquema["paths"] = {r: d for r, d in esquema["paths"].items() if not _es_ruta_admin(r)}
            app.openapi_schema = esquema
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


def create_app() -> FastAPI:
    configurar_logs(get_settings().log_level)
    app = FastAPI(title="Cadabra AI Platform", version="0.1.0", lifespan=lifespan)
    app.include_router(gateway.router)
    app.include_router(lineas.router)
    app.include_router(developers.router)
    _openapi_publico(app)

    @app.get("/healthz", tags=["operación"])
    async def healthz() -> dict[str, object]:
        """Lo revisa el health check de n8n cada 15 min.

        worker = hay un worker vivo (latido en Redis). modo_ensayo = el del WORKER (es quien responde); si no hay
        worker vivo, se informa el de la API.
        """
        ajustes = get_settings()
        latido = None
        try:
            redis_ok = bool(await app.state.redis.ping())
            latido = await app.state.redis.get("plat:worker:latido")
        except (RedisError, OSError):
            redis_ok = False
        try:
            modo_worker = json.loads(latido)["modo_ensayo"] if latido else None
        except (ValueError, KeyError, TypeError):
            modo_worker = None   # latido de una versión anterior ("1")
        worker_ok = latido is not None
        return {"estado": "ok" if redis_ok and worker_ok else "degradado", "redis": redis_ok, "worker": worker_ok,
                "modo_ensayo": ajustes.modo_ensayo if modo_worker is None else modo_worker,
                "puerta_entrada": ajustes.puerta_entrada}

    return app


app = create_app()
