"""Revisión periódica de la salud de todos los números que atiende la plataforma.

La corre el worker de webhooks cada CADABRA_SALUD_CADA_SEGUNDOS (15 min), solo con CADABRA_SALUD_ACTIVA=true.
- Un candado en Redis evita que dos procesos revisen a la vez (el worker corre en varios procesos).
- Cada número se revisa aparte: si uno falla, se registra y se sigue con el resto.
- Si Meta no responde de forma confiable (caída, límite de consultas), ese número no cambia en esta vuelta.
"""
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from redis.asyncio import Redis

from cadabra.salud.reglas import ErrorMeta, Resultado, evaluar
from cadabra.salud.repo import Linea, RepoSalud

log = logging.getLogger(__name__)

CANDADO = "plat:salud:candado"

Consultar = Callable[[str], Awaitable[tuple[dict[str, Any] | None, ErrorMeta | None]]]   # pnid → (datos, error)
# Tras guardar: (línea, estado anterior, resultado, fecha del último cambio) → avisos (salud/avisos.py).
AlGuardar = Callable[[Linea, str | None, Resultado, datetime], Awaitable[None]]


@dataclass
class Resumen:
    revisados: int = 0
    sin_cambio: int = 0       # Meta no respondió de forma confiable
    errores: int = 0


async def revisar_todas(repo: RepoSalud, consultar: Consultar, ahora: datetime | None = None,
                        al_guardar: AlGuardar | None = None) -> Resumen:
    ahora = ahora or datetime.now(UTC)
    resumen = Resumen()
    for linea in await repo.lineas():
        try:
            datos, error = await consultar(linea.phone_number_id)
            senales, ultimo_mensaje = await repo.senales(linea, ahora)
            resultado = evaluar(datos, error, senales)
            if resultado is None:
                resumen.sin_cambio += 1
                continue
            anterior, cambio = await repo.guardar(linea, resultado, ultimo_mensaje)
            resumen.revisados += 1
            if al_guardar is not None:
                await al_guardar(linea, anterior, resultado, cambio)
        except Exception:  # un número con problemas no detiene la revisión de los demás
            resumen.errores += 1
            log.exception("no se pudo revisar la salud del número", extra={"datos": {"pnid": linea.phone_number_id}})
    log.info("revisión de salud terminada", extra={"datos": vars(resumen)})
    return resumen


async def tomar_candado(redis: Redis, segundos: int) -> bool:
    """True si este proceso hace la revisión de esta vuelta. Vence solo: si el proceso muere, no queda trabado."""
    return bool(await redis.set(CANDADO, "1", nx=True, ex=max(60, segundos - 60)))
