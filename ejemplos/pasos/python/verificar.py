import hmac, hashlib, time

def es_de_cadabra(secreto, cuerpo, ts, firma):
    base = f"{ts}.".encode() + cuerpo
    esperada = "sha256=" + hmac.new(secreto.encode(), base, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, firma) and abs(time.time() - int(ts)) < 300
