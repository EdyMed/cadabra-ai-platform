"""Bot mínimo en Python: recibe los mensajes de Cadabra, verifica la firma y responde por la API.

pip install flask requests
CADABRA_API_KEY=cbr_live_... CADABRA_SECRETO=whsec_... python webhook.py
Tu URL pública (https) debe apuntar a /cadabra, p. ej. https://mi-servidor.cl/cadabra
"""
import hashlib
import hmac
import os
import time

import requests
from flask import Flask, abort, request

API = "https://plataforma.appcadabra.cl"
API_KEY = os.environ["CADABRA_API_KEY"]
SECRETO = os.environ["CADABRA_SECRETO"]

app = Flask(__name__)


def firma_valida(cuerpo: bytes, timestamp: str, firma: str) -> bool:
    if not timestamp or abs(time.time() - int(timestamp)) > 300:   # más de 5 min: posible repetición
        return False
    esperada = "sha256=" + hmac.new(SECRETO.encode(), f"{timestamp}.".encode() + cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, firma or "")


@app.post("/cadabra")
def recibir():
    if not firma_valida(request.get_data(), request.headers.get("X-Cadabra-Timestamp", ""),
                        request.headers.get("X-Cadabra-Firma", "")):
        abort(401)
    evento = request.get_json()
    if evento["evento"] == "mensaje.recibido" and not evento.get("prueba"):
        texto = evento["mensaje"]["texto"]
        requests.post(f"{API}/v1/messages", timeout=15, headers={"Authorization": f"Bearer {API_KEY}"}, json={
            "linea": evento["linea"]["phone_number_id"],
            "para": evento["contacto"]["telefono"],
            "tipo": "texto",
            "texto": f"Recibí tu mensaje: {texto}",
        })
    return "", 200   # responde rápido: Cadabra reintenta si no recibe un 2xx en 10 s


if __name__ == "__main__":
    app.run(port=8000)
