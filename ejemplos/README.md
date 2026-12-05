# Ejemplos para developers — "Tu WhatsApp, conectado a tu propio sistema"

Los mismos que muestra la página Desarrolladores de la landing (agente.appcadabra.cl/desarrolladores.html).
**Antes de publicar la página, cada ejemplo se prueba contra la API real con una llave `cbr_test_` de la empresa 4.**

| Archivo | Qué hace |
|---|---|
| `MANUAL.md` | **Manual de la Plataforma** para developers: recorrido completo (llave → webhook de la cuenta → clientes → enlace → mensajes), eventos, firma, errores, costos y el ejemplo probado en n8n |
| `curl.sh` | Ping de la llave + envío de un texto |
| `python/webhook.py` | Flask: verifica la firma y responde por `/v1/messages` |
| `node/webhook.js` | Express: ídem (usa `express.raw` para firmar sobre el cuerpo exacto) |
| `php/webhook.php` | PHP plano con curl: ídem |
| `n8n/cadabra-bot-base.json` | Workflow importable: Webhook → nodo Crypto (HMAC) → IF → HTTP Request |

Firma: `X-Cadabra-Firma = sha256=HMAC_SHA256(secreto, "<X-Cadabra-Timestamp>.<cuerpo crudo>")`.
El cuerpo se envía como JSON compacto, por eso en n8n `JSON.stringify($json.body)` reproduce los bytes firmados.

Estado de las pruebas (03-12-2026, contra la API real, empresa 4): ✅ curl (ping + regla 24 h), ✅ n8n (importado tal cual: firma OK, respondió un mensaje real), ✅ Python y ✅ Node (firma válida/alterada/vieja + respuesta por la API con llave test). ⏸️ PHP sin probar (no había PHP en la PC). Plantilla por API sin probar en vivo.
