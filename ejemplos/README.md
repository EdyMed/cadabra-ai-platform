# Ejemplos para developers — "Tu WhatsApp, conectado a tu propio sistema"

Los mismos que muestra la página Desarrolladores de la landing (agente.appcadabra.cl/desarrolladores.html).
**Antes de publicar la página, cada ejemplo se prueba contra la API real con una llave `cbr_test_` de la empresa 4.**

| Archivo | Qué hace |
|---|---|
| `curl.sh` | Ping de la llave + envío de un texto |
| `python/webhook.py` | Flask: verifica la firma y responde por `/v1/messages` |
| `node/webhook.js` | Express: ídem (usa `express.raw` para firmar sobre el cuerpo exacto) |
| `php/webhook.php` | PHP plano con curl: ídem |
| `n8n/cadabra-bot-base.json` | Workflow importable: Webhook → nodo Crypto (HMAC) → IF → HTTP Request |

Firma: `X-Cadabra-Firma = sha256=HMAC_SHA256(secreto, "<X-Cadabra-Timestamp>.<cuerpo crudo>")`.
El cuerpo se envía como JSON compacto, por eso en n8n `JSON.stringify($json.body)` reproduce los bytes firmados.

Estado de las pruebas: ⏳ pendiente (requiere migración 0004 aplicada + despliegue + línea de prueba en `webhook`).
