"""Firma de los webhooks que Cadabra envía al sistema del developer.

Encabezados de cada entrega:
  X-Cadabra-Evento-Id   id estable del evento (si llega dos veces, el developer lo ignora)
  X-Cadabra-Timestamp   segundos Unix del envío
  X-Cadabra-Firma       sha256=HMAC_SHA256(secreto, "<timestamp>.<cuerpo crudo>") en hexadecimal

El secreto de cada destino no se guarda en la base: se deriva de CADABRA_FIRMA_MAESTRA, el id del destino y su
versión. Rotarlo = subir la versión del destino. El developer recibe el secreto al configurar su webhook.
"""
import base64
import hashlib
import hmac
import time

TOLERANCIA_SEGUNDOS = 300   # lo que recomendamos al developer: rechazar firmas de más de 5 min (repetición)


def secreto_destino(maestra: str, destino_id: str, version: int) -> str:
    if not maestra:
        raise RuntimeError("Falta CADABRA_FIRMA_MAESTRA")
    crudo = hmac.new(maestra.encode(), f"webhook:{destino_id}:{version}".encode(), hashlib.sha256).digest()
    return "whsec_" + base64.urlsafe_b64encode(crudo).decode().rstrip("=")


def firmar(secreto: str, timestamp: int, cuerpo: bytes) -> str:
    mac = hmac.new(secreto.encode(), f"{timestamp}.".encode() + cuerpo, hashlib.sha256).hexdigest()
    return f"sha256={mac}"


def firma_valida(secreto: str, timestamp: str, cuerpo: bytes, firma: str, ahora: float | None = None) -> bool:
    """Lo mismo que hacen los ejemplos para developers (Python, Node, PHP, n8n)."""
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False
    if abs((ahora if ahora is not None else time.time()) - ts) > TOLERANCIA_SEGUNDOS:
        return False
    return hmac.compare_digest(firmar(secreto, ts, cuerpo), firma or "")
