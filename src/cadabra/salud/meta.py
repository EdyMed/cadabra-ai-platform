"""Consulta a Meta del estado de un número (solo lectura). Usa el token del usuario del sistema de Cadabra, el mismo
con el que la plataforma envía: si Meta no nos deja leer el número, tampoco nos dejaría enviar."""
import logging
from typing import Any

import httpx

from cadabra.salud.reglas import ErrorMeta, clasificar_error

log = logging.getLogger(__name__)

CAMPOS = "id,quality_rating,messaging_limit_tier,status,health_status"


async def consultar_numero(http: httpx.AsyncClient, base: str, token: str,
                           pnid: str) -> tuple[dict[str, Any] | None, ErrorMeta | None]:
    """(datos, None) si Meta respondió bien; (None, error) si no. Nunca lanza excepciones."""
    try:
        r = await http.get(f"{base}/{pnid}", params={"fields": CAMPOS},
                           headers={"Authorization": f"Bearer {token}"})
    except httpx.HTTPError as e:
        log.warning("no se pudo consultar el número a Meta", extra={"datos": {"pnid": pnid, "error": type(e).__name__}})
        return None, clasificar_error(None, None)
    try:
        cuerpo = r.json()
    except ValueError:
        cuerpo = None
    if r.is_success and isinstance(cuerpo, dict) and cuerpo.get("id"):
        return cuerpo, None
    error = clasificar_error(r.status_code, cuerpo if isinstance(cuerpo, dict) else None)
    log.warning("Meta respondió con error al revisar el número", extra={"datos": {
        "pnid": pnid, "status": r.status_code, "codigo": error.codigo, "subcodigo": error.subcodigo,
        "transitorio": error.transitorio}})
    return None, error
