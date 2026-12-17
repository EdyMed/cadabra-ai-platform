# Manual de la Plataforma Cadabra — Conecta el WhatsApp de tus clientes a tu sistema

**Cadabra · versión 1 · diciembre 2026**

Con Cadabra, el WhatsApp de cada uno de tus clientes queda conectado a **tu** sistema (tu CRM, tu app, tu n8n, Make o
Zapier). Los mensajes que reciben tus clientes te llegan como un aviso web (webhook) y tú respondes llamando a la API.
No necesitas pelear con Meta: la conexión oficial, los permisos y la seguridad los resuelve Cadabra.

Este manual explica el recorrido completo con un ejemplo real, probado el 04-12-2026 contra la API en producción
usando n8n como sistema del developer, y con Python y Node (sección 17).

---

## Índice

1. [Cómo funciona (en 1 minuto)](#1-cómo-funciona-en-1-minuto)
2. [Lo que necesitas antes de empezar](#2-lo-que-necesitas-antes-de-empezar)
3. [Paso 1 — Tu llave de acceso](#3-paso-1--tu-llave-de-acceso)
4. [Paso 2 — Prepara la dirección donde recibirás los avisos](#4-paso-2--prepara-la-dirección-donde-recibirás-los-avisos)
5. [Paso 3 — Registra esa dirección en Cadabra](#5-paso-3--registra-esa-dirección-en-cadabra)
6. [Paso 4 — Crea a tu cliente](#6-paso-4--crea-a-tu-cliente)
7. [Paso 5 — Pide el enlace y envíaselo a tu cliente](#7-paso-5--pide-el-enlace-y-envíaselo-a-tu-cliente)
8. [Paso 6 — Tu cliente conecta su WhatsApp](#8-paso-6--tu-cliente-conecta-su-whatsapp)
9. [Paso 7 — Recibe mensajes y responde](#9-paso-7--recibe-mensajes-y-responde)
10. [Los avisos que recibirás (eventos)](#10-los-avisos-que-recibirás-eventos)
11. [Seguridad: verificar la firma](#11-seguridad-verificar-la-firma)
12. [Tipos de mensaje que puedes enviar](#12-tipos-de-mensaje-que-puedes-enviar)
13. [Errores frecuentes](#13-errores-frecuentes)
14. [Reglas de WhatsApp y costos](#14-reglas-de-whatsapp-y-costos)
15. [Referencia rápida de la API](#15-referencia-rápida-de-la-api)
16. [Ejemplo completo probado (n8n)](#16-ejemplo-completo-probado-n8n)
17. [Ejemplos en Python y Node](#17-ejemplos-en-python-y-node)
18. [Paso a paso con n8n, sin programar](#18-paso-a-paso-con-n8n-sin-programar)
19. [Problemas al conectar](#19-problemas-al-conectar)
20. [Estado de tus números](#20-estado-de-tus-números)
21. [Contactos que piden no recibir más mensajes (baja)](#21-contactos-que-piden-no-recibir-más-mensajes-baja)

---

## 1. Cómo funciona (en 1 minuto)

```
 Tu sistema                         Cadabra                           Tu cliente
 ──────────                         ───────                           ──────────
 1. Crea el cliente ──────────────▶ guarda tu ID (id_externo)
 2. Pide un enlace  ──────────────▶ entrega /conectar/…  ─────────▶  abre el enlace y conecta
                                                                      su WhatsApp con Meta
 3. ◀────────────── aviso "cliente.conectado" (con su número)
 4. ◀────────────── aviso "mensaje.recibido"  ◀──────────────────── un comprador le escribe
 5. Responde con POST /v1/messages ──▶ WhatsApp  ─────────────────▶ el comprador recibe la respuesta
```

- **Una sola dirección para todos tus clientes** (el "webhook de la cuenta"). Cada aviso trae el número y el cliente al
  que corresponde, así tu sistema sabe de quién es cada conversación.
- Si algún cliente necesita ir a otro sistema, puedes darle una **dirección propia** a ese número.
- Todo queda también en el **panel de Cadabra** (Conversaciones, Plantillas y Desarrolladores), útil para revisar.

---

## 2. Lo que necesitas antes de empezar

| Necesitas | Detalle |
|---|---|
| Cuenta Cadabra con **plan Developer** | Te la activa Cadabra. Entras en `https://agente.appcadabra.cl/crm` |
| Un sistema que reciba avisos web por **https** | n8n (Cloud o propio con dominio), Make, Zapier, Bubble, o tu propio servidor. `localhost` no sirve: Cadabra debe poder llegar desde internet |
| Que ese sistema pueda **llamar a una dirección web** (HTTP) con un encabezado | En n8n: nodo *HTTP Request*. En Make: módulo *HTTP*. En Zapier: *Webhooks by Zapier* |

Dirección de la API: **`https://plataforma.appcadabra.cl`**

---

## 3. Paso 1 — Tu llave de acceso

> **¿Pruebas con Postman?** Descarga la colección lista (21 peticiones) desde https://agente.appcadabra.cl/plataforma/descargas/cadabra-plataforma.postman_collection.json — está también en `ejemplos/postman/`. Impórtala, pega tu llave en la variable `llave` y parte por **Ping**. Con una llave `cbr_test_` los envíos son simulados.

1. Entra al panel → **Desarrolladores** → **Llaves de acceso** → **Crear llave**.
2. Copia la llave (`cbr_live_…`). **Se muestra una sola vez.** Guárdala como una contraseña.
3. En cada llamada a la API, envíala en el encabezado:

```
Authorization: Bearer cbr_live_XXXXXXXXXXXXXXXX
```

En n8n créala una vez como credencial **Header Auth**: *Name* = `Authorization`, *Value* = `Bearer cbr_live_…`.

**Comprueba que funciona:**

```bash
curl -s https://plataforma.appcadabra.cl/v1/ping -H "Authorization: Bearer cbr_live_..."
# → {"ok": true, "empresa": 4, "modo": "live", "permisos": [...], "lineas": [...],
#    "cuenta": {"estado": "prueba", "dias_restantes": 14, "max_lineas": 1, ...}}
```

> Si la llave queda expuesta (la pegaste en un chat, en un repositorio público…), anúlala en el panel y crea otra.

---

## 4. Paso 2 — Prepara la dirección donde recibirás los avisos

Tu sistema necesita una dirección https que acepte un `POST` con JSON y responda **200** rápido (menos de 10 segundos).

**En n8n (lo que hicimos en la prueba):**

1. Crea un workflow nuevo y agrega un nodo **Webhook**:
   - *HTTP Method*: `POST`
   - *Path*: un nombre a tu gusto, por ejemplo `cadabra-mis-clientes`
   - *Respond*: `Immediately` (responde 200 apenas recibe)
2. **Activa** el workflow (interruptor *Active*).
3. Copia la **Production URL** del nodo Webhook. Se ve así:
   `https://TU-N8N/webhook/cadabra-mis-clientes`

> Usa la *Production URL*, no la *Test URL*: la de prueba solo funciona mientras tienes el editor abierto escuchando.

**En Make:** módulo *Webhooks → Custom webhook* → copia la dirección. **En Zapier:** *Webhooks by Zapier → Catch Hook*.
(Make y Zapier usan el mismo mecanismo estándar; el ejemplo probado de este manual es n8n.)

---

## 5. Paso 3 — Registra esa dirección en Cadabra

**Opción A — desde el panel (sin código):** Desarrolladores → **Tu sistema (webhook de la cuenta)** → pega la dirección →
**Guardar**. Verás el **secreto de firma** (`whsec_…`): cópialo, lo usarás para verificar que los avisos vienen de
Cadabra (sección 11). Luego presiona **Enviar prueba**: en *Últimas entregas* debe aparecer una fila en verde.

**Opción B — por API:**

```bash
curl -s -X PUT https://plataforma.appcadabra.cl/v1/webhook \
  -H "Authorization: Bearer cbr_live_..." -H "Content-Type: application/json" \
  -d '{"url": "https://TU-N8N/webhook/cadabra-mis-clientes"}'
```

Respuesta (resumida):

```json
{"url": "https://TU-N8N/webhook/cadabra-mis-clientes", "activo": true, "cuenta": true,
 "phone_number_id": null, "secreto": "whsec_…",
 "eventos": ["mensaje.recibido", "mensaje.estado", "mensaje.enviado_desde_app", "cliente.conectado", "linea.estado",
             "contacto.baja", "contacto.alta"]}
```

Enviar un aviso de prueba y revisar si llegó:

```bash
curl -s -X POST https://plataforma.appcadabra.cl/v1/webhook/prueba -H "Authorization: Bearer cbr_live_..."
# → {"ok": true, "http_status": 200}

curl -s "https://plataforma.appcadabra.cl/v1/webhook/entregas?limite=5" -H "Authorization: Bearer cbr_live_..."
# → {"entregas": [{"tipo": "mensaje.recibido", "estado": "ok", "http_status": 200, ...}]}
```

---

## 6. Paso 4 — Crea a tu cliente

Registra al cliente con **tu propio ID** (`id_externo`): el que ya usa tu CRM para ese cliente. Así, cuando llegue un
aviso, sabrás a qué ficha de tu sistema corresponde.

```bash
curl -s -X POST https://plataforma.appcadabra.cl/v1/clientes \
  -H "Authorization: Bearer cbr_live_..." -H "Content-Type: application/json" \
  -d '{"nombre": "Ferretería Los Andes", "id_externo": "crm-00042"}'
```

Respuesta (**201** si es nuevo, **200** si ese `id_externo` ya existía — nunca se duplica):

```json
{"creado": true,
 "cliente": {"id": "3f1c…-uuid", "nombre": "Ferretería Los Andes", "id_externo": "crm-00042",
             "estado": "pendiente", "linea": null, "creado_en": "2026-12-04T…", "conectado_en": null}}
```

- `nombre`: 1 a 80 caracteres.
- `id_externo` (opcional pero recomendado): letras, números y `_ . : @ -`, hasta 100 caracteres, sin espacios.
- `estado`: `pendiente` (aún no conecta) · `conectado` · `desconectado`.

Consultar clientes:

```bash
curl -s "https://plataforma.appcadabra.cl/v1/clientes?id_externo=crm-00042" -H "Authorization: Bearer cbr_live_..."
curl -s "https://plataforma.appcadabra.cl/v1/clientes/3f1c…-uuid"         -H "Authorization: Bearer cbr_live_..."
```

> **Sin código:** en el panel → Desarrolladores, escribe el nombre del cliente y presiona **Crear enlace de
> invitación**. Hace lo mismo que los pasos 4 y 5 juntos (sin `id_externo`).

---

## 7. Paso 5 — Pide el enlace y envíaselo a tu cliente

```bash
curl -s -X POST https://plataforma.appcadabra.cl/v1/clientes/3f1c…-uuid/enlace -H "Authorization: Bearer cbr_live_..."
```

```json
{"url": "https://agente.appcadabra.cl/crm/conectar/AbC123…",
 "expira_en": "2026-12-11T…",
 "cliente": {"id": "3f1c…-uuid", "estado": "pendiente", ...}}
```

- El enlace **vence a los 7 días** y **sirve una sola vez**.
- Si pides otro, el anterior queda anulado.
- Si el cliente ya está conectado, la API responde `409 cliente_ya_conectado`.

Puedes enviarlo por correo o WhatsApp, o ponerlo como botón **"Conecta tu WhatsApp"** dentro de tu propio CRM.

---

## 8. Paso 6 — Tu cliente conecta su WhatsApp

Tu cliente abre el enlace y ve una página que dice que **tú** lo invitas a conectar su WhatsApp. Presiona el botón,
inicia sesión con **su propio Facebook** y sigue la ventana oficial de Meta:

- Elige o crea su portafolio comercial y su cuenta de WhatsApp Business.
- Elige el número:
  - **Número nuevo** (solo API): lo verifica por SMS.
  - **El número que ya usa en la app WhatsApp Business**: escribe ese número y queda en *coexistencia* (sigue usando
    la app en su celular y además los mensajes te llegan a ti).
- Agrega su medio de pago en Meta (Meta le cobra directamente a él; ver sección 14).

Al terminar, a tu dirección le llega el aviso **`cliente.conectado`**:

```json
{"evento": "cliente.conectado", "evento_id": "evt_…", "fecha": "2026-12-04T15:30:00Z",
 "linea": {"phone_number_id": "1234567890", "numero": "+56 9 1234 5678"},
 "cliente": {"id": "3f1c…-uuid", "id_externo": "crm-00042", "nombre": "Ferretería Los Andes"}}
```

**Guarda el `phone_number_id`** en la ficha de tu cliente (`id_externo`): lo necesitas para responder desde ese número.

> **Sin enlace:** si tienes acceso al Facebook del dueño del número (o es tu propio número), puedes conectarlo tú:
> en el panel, **Desarrolladores**, escribe el nombre del cliente y presiona **Conectar yo**. Se abre la misma ventana de Meta.

---

## 9. Paso 7 — Recibe mensajes y responde

Cuando un comprador escribe al WhatsApp de tu cliente, te llega:

```json
{"evento": "mensaje.recibido", "evento_id": "evt_…", "fecha": "2026-12-04T15:35:10Z",
 "linea":    {"phone_number_id": "1234567890", "numero": "+56 9 1234 5678"},
 "contacto": {"telefono": "56987654321", "nombre": "Carolina"},
 "mensaje":  {"id": "wamid.…", "tipo": "text", "texto": "Hola, ¿tienen taladros?",
              "media_id": "", "caption": "", "boton_id": ""},
 "meta_original": { … }}
```

Para responder, usa el **mismo número** (`linea.phone_number_id`) y el teléfono del contacto:

```bash
curl -s -X POST https://plataforma.appcadabra.cl/v1/messages \
  -H "Authorization: Bearer cbr_live_..." -H "Content-Type: application/json" \
  -d '{"linea": "1234567890", "para": "56987654321", "tipo": "texto", "texto": "¡Hola Carolina! Sí, tenemos 3 modelos."}'
```

**En n8n:** después del nodo Webhook agrega un nodo **HTTP Request**:

| Campo | Valor |
|---|---|
| Method | `POST` |
| URL | `https://plataforma.appcadabra.cl/v1/messages` |
| Authentication | *Generic Credential Type → Header Auth* (la credencial del paso 1) |
| Send Body | JSON |
| Body | `{"linea": "{{ $json.body.linea.phone_number_id }}", "para": "{{ $json.body.contacto.telefono }}", "tipo": "texto", "texto": "Tu respuesta"}` |

Entre medio pones tu lógica: buscar en tu CRM por `linea.phone_number_id`, llamar a una IA, aplicar reglas, etc.

> **Plantilla lista para n8n:** `ejemplos/n8n/cadabra-bot-base.json` (Webhook → verifica la firma → responde). Se importa
> en *Workflows → Import from file*. Hay ejemplos equivalentes en Python, Node y PHP en la misma carpeta.

---

## 10. Los avisos que recibirás (eventos)

Todos llegan por `POST` con JSON y los mismos campos base: `evento`, `evento_id`, `fecha` (UTC) y `linea`.

| Evento | Cuándo llega | Campos propios |
|---|---|---|
| `mensaje.recibido` | Un contacto escribe al número de tu cliente | `contacto`, `mensaje` (`tipo`: text, image, audio, video, document, sticker, interactive, button…) |
| `mensaje.estado` | Un mensaje que enviaste cambia de estado | `estado`: `{mensaje_id, estado: sent/delivered/read/failed, error}` |
| `mensaje.enviado_desde_app` | Tu cliente responde a mano desde la app WhatsApp Business (coexistencia) | `contacto`, `mensaje` |
| `cliente.conectado` | Un cliente tuyo terminó de conectar su WhatsApp | `cliente: {id, id_externo, nombre}` |
| `linea.estado` | Uno de tus números cambia de estado de salud (ver sección 20) | `estado`, `estado_anterior`, `motivos: [{codigo, severidad, texto, accion}]` |
| `contacto.baja` | Un contacto pidió no recibir más mensajes (ver sección 21) | `contacto`, `origen: "mensaje"` |
| `contacto.alta` | Un contacto que estaba de baja pidió volver a recibir mensajes | `contacto`, `origen: "mensaje"` |

**Recomendaciones:**

- **Usa `evento_id` para no procesar dos veces lo mismo.** Si tu sistema tarda o falla, Cadabra reintenta y el mismo
  aviso puede llegar de nuevo con el mismo `evento_id`.
- Para distinguir eventos en n8n, usa un nodo **Switch** sobre `{{ $json.body.evento }}`.
- **Archivos recibidos** (fotos, audios, documentos): vienen con `mensaje.media_id`. Descárgalos con
  `GET /v1/media/{media_id}` (con tu llave). Meta los guarda 30 días.
- El aviso de prueba del botón **Enviar prueba** trae `"prueba": true`.

**Si tu sistema no responde 200:** Cadabra reintenta a los 30 s, 2 min, 10 min, 1 h y 6 h. Tras 20 fallas seguidas la
dirección se pausa; la reactivas guardándola de nuevo. Todo queda en *Últimas entregas* del panel
(y en `GET /v1/webhook/entregas`).

---

## 11. Seguridad: verificar la firma

Cada aviso trae tres encabezados:

| Encabezado | Contenido |
|---|---|
| `X-Cadabra-Evento-Id` | El `evento_id` |
| `X-Cadabra-Timestamp` | Segundos desde 1970 (hora del envío) |
| `X-Cadabra-Firma` | `sha256=` + HMAC-SHA256 con tu secreto `whsec_…` |

**Cómo se calcula:** `HMAC_SHA256(secreto, "<X-Cadabra-Timestamp>.<cuerpo exacto recibido>")`, en hexadecimal.

Para aceptar un aviso:

1. Calcula la firma con tu secreto y compárala con `X-Cadabra-Firma`.
2. Rechaza si la hora tiene más de 5 minutos de diferencia (evita que alguien reenvíe un aviso viejo).

Ejemplo en Python:

```python
import hmac, hashlib, time

def es_de_cadabra(secreto: str, cuerpo: bytes, ts: str, firma: str) -> bool:
    esperada = "sha256=" + hmac.new(secreto.encode(), f"{ts}.".encode() + cuerpo, hashlib.sha256).hexdigest()
    return hmac.compare_digest(esperada, firma) and abs(time.time() - int(ts)) < 300
```

**En n8n:** la plantilla `cadabra-bot-base.json` ya lo hace con un nodo **Crypto** (HMAC SHA256 sobre
`{{ $json.headers["x-cadabra-timestamp"] }}.{{ JSON.stringify($json.body) }}`) y un nodo **IF** que solo deja pasar
los avisos con firma correcta. Solo debes pegar tu secreto en el nodo Crypto.

> Verificar la firma es opcional para que funcione, pero **muy recomendado**: sin ella, cualquiera que conozca tu
> dirección podría mandarte avisos falsos. Si cambias el secreto (*Rotar secreto*), el anterior deja de valer al tiro.

---

## 12. Tipos de mensaje que puedes enviar

Todos por `POST /v1/messages` con `linea` (phone_number_id que envía) y `para` (teléfono, solo dígitos, ej. `56912345678`).

| `tipo` | Campos | Ejemplo |
|---|---|---|
| `texto` | `texto` (hasta 4.096) | `{"tipo": "texto", "texto": "Hola"}` |
| `imagen` | `url` https pública, `texto` opcional como pie | `{"tipo": "imagen", "url": "https://…/foto.jpg"}` |
| `documento` | `url`, `nombre_archivo` opcional | `{"tipo": "documento", "url": "https://…/cotizacion.pdf", "nombre_archivo": "Cotización.pdf"}` |
| `botones` | `texto` + `botones` (1 a 3, `id` y `titulo` de hasta 20 caracteres) | `{"tipo": "botones", "texto": "¿Confirmas?", "botones": [{"id": "si", "titulo": "Sí"}, {"id": "no", "titulo": "No"}]}` |
| `plantilla` | `plantilla: {nombre, idioma, variables}` | `{"tipo": "plantilla", "plantilla": {"nombre": "recordatorio_pago", "idioma": "es", "variables": ["Carolina", "$25.000"]}}` |

Cuando el contacto toca un botón, te llega `mensaje.recibido` con `mensaje.boton_id` = el `id` del botón.

---

## 13. Errores frecuentes

Los errores vienen como `{"detail": {"error": "codigo", "mensaje": "explicación"}}`.

| Código HTTP | `error` | Qué significa / qué hacer |
|---|---|---|
| 401 | `llave_invalida` | Falta la llave, está mal copiada o fue anulada |
| 402 | `prueba_vencida` | Tu prueba gratis terminó: actívala con Cadabra (sección 14) |
| 402 | `limite_prueba` | Usaste los 1.000 mensajes de la prueba: ya no envías, pero sigues recibiendo (sección 14) |
| 402 | `limite_mensajes` | Ese número ya envió los 5.000 mensajes del mes: vuelve a enviar el 1 del próximo mes o escríbenos (sección 14) |
| 403 | — | La llave no tiene permiso para esa acción |
| 404 | `linea_no_encontrada` | Ese `phone_number_id` no es de tu cuenta |
| 404 | `cliente_no_encontrado` | Ese cliente no existe o no es tuyo |
| 404 | `webhook_no_configurado` | Aún no registras tu dirección (paso 3) |
| 409 | `linea_no_conectada` | El número está desconectado; tu cliente debe reconectarlo |
| 409 | `cliente_ya_conectado` | Ese cliente ya conectó; no necesita enlace |
| 409 | `limite_numeros` | Ya tienes los números que permite tu plan (la prueba gratis incluye 1) |
| 409 | `contacto_dado_de_baja` | Ese contacto pidió no recibir más mensajes en ese número: no se le envían plantillas (sección 21) |
| 404 | `baja_no_encontrada` | Ese contacto no estaba dado de baja en ese número |
| 422 | `telefono_invalido` | El teléfono debe tener entre 6 y 20 dígitos, con código de país |
| 422 | `fuera_de_ventana` | Pasaron más de 24 h desde el último mensaje del contacto: usa una **plantilla** |
| 422 | `url_invalida` | La dirección debe ser https y pública |
| 429 | — | Demasiados envíos seguidos; espera unos segundos |
| 502 | `whatsapp_rechazo` | WhatsApp rechazó el mensaje: trae `mensaje` y `que_hacer` en español y el `meta_codigo` (tabla de abajo) |

### Errores de WhatsApp (`whatsapp_rechazo`)

Cuando Meta rechaza un envío respondemos **502** con el motivo traducido:

```json
{"detail": {"error": "whatsapp_rechazo", "mensaje": "Pasaron más de 24 horas desde el último mensaje de este cliente.",
  "que_hacer": "Envíale una plantilla aprobada…", "meta_codigo": 131047}}
```

Usa `meta_codigo` para decidir en tu sistema (por ejemplo, con 131047 envía una plantilla). Si el código no está en la tabla, `mensaje` trae el texto original de Meta.

| meta_codigo | Qué pasó | Qué hacer |
|---|---|---|
| `131047` | Pasaron más de 24 horas desde el último mensaje de este cliente. | Envíale una plantilla aprobada (tipo "plantilla"); cuando responda se abre otra ventana de 24 h. |
| `131026` | WhatsApp no pudo entregar el mensaje a ese número. | Revisa que el número sea correcto y tenga WhatsApp (con código de país, solo dígitos: 569…). También pasa si la persona usa una versión muy antigua de WhatsApp. |
| `131021` | El destinatario es el mismo número que envía. | Usa como destinatario otro número. |
| `131049` | Meta decidió no entregar este mensaje de marketing para cuidar la experiencia del usuario. | No lo reintentes de inmediato. Espera unos días antes de volver a enviarle marketing. |
| `131050` | Esta persona pidió no recibir mensajes de marketing de tu empresa. | No le envíes más marketing. Sí puedes responderle si te escribe. |
| `131056` | Enviaste demasiados mensajes seguidos a la misma persona. | Espera unos segundos antes de volver a escribirle a ese número. |
| `130429` | Se superó el límite de envíos por segundo del número. | Envía más lento o usa una cola; reintenta en unos segundos. |
| `131048` | Meta limitó los envíos de este número por posible spam (muchos bloqueos o reportes). | Revisa la calidad del número en el panel (Desarrolladores → Estado de tus números) y envía solo a personas que aceptaron recibir mensajes. |
| `131042` | Hay un problema con el medio de pago de la cuenta de WhatsApp. | El dueño del número debe revisar Administrador de WhatsApp → Configuración de pagos. |
| `131031` | La cuenta de WhatsApp está bloqueada por Meta. | El dueño del número debe revisar el Administrador de WhatsApp; escríbenos si necesitas ayuda. |
| `368` | Meta bloqueó temporalmente este número por incumplir sus políticas. | Revisa el aviso en el Administrador de WhatsApp. No sigas enviando hasta resolverlo. |
| `133010` | El número no está registrado en WhatsApp Business Platform. | Vuelve a conectar el número desde el panel o escríbenos. |
| `131051` | WhatsApp no admite ese tipo de mensaje. | Usa uno de los tipos que acepta la API. |
| `131053` | WhatsApp no pudo descargar el archivo desde la URL. | Revisa que la URL sea pública (https, sin login), que el archivo exista y que pese menos de lo que permite WhatsApp (imágenes 5 MB, documentos 100 MB). |
| `131008` | Falta un dato obligatorio en el mensaje. | Revisa el cuerpo del envío. |
| `131009` | Uno de los datos del mensaje no es válido. | Revisa el cuerpo del envío. |
| `100` | Uno de los datos del mensaje no es válido. | Revisa el cuerpo del envío. |
| `132000` | La cantidad de variables no coincide con la plantilla. | Envía exactamente las variables que tiene el cuerpo de la plantilla ({{1}}, {{2}}…), en orden. |
| `132001` | La plantilla no existe con ese nombre e idioma, o aún no está aprobada. | Revisa el nombre exacto y el idioma (por ejemplo "es") en el panel → Plantillas. |
| `132005` | El texto de la plantilla con las variables es demasiado largo. | Acorta las variables. |
| `132007` | El contenido de las variables no cumple las reglas de Meta. | Evita saltos de línea, tabulaciones o más de 4 espacios seguidos dentro de las variables. |
| `132012` | El formato de una variable no coincide con el de la plantilla. | Revisa el tipo de cada variable (texto, fecha, moneda). |
| `132015` | La plantilla está pausada por baja calidad. | Revísala en el panel → Plantillas; usa otra mientras tanto. |
| `132016` | La plantilla fue desactivada por Meta. | Crea una plantilla nueva en el panel → Plantillas. |
| `190` | La conexión de Cadabra con WhatsApp venció. | No depende de ti: escríbenos y lo resolvemos. |

---

## 14. Reglas de WhatsApp y costos

- **Ventana de 24 horas:** puedes responder libremente durante 24 h desde el último mensaje del contacto. Fuera de ese
  plazo, solo con una **plantilla aprobada por Meta** (créala en el panel → Plantillas, eligiendo el número del cliente).
- **Meta cobra en la cuenta de tu cliente** (el dueño del número), según sus tarifas. Cadabra no agrega recargo.
- **Plan Developer (Cadabra), por número conectado y por tramos, más IVA:** los números 1 al 4 pagan $14.990 cada uno,
  del 5 al 19 $11.990 y del 20 en adelante $8.990. Ejemplo: 2 números = $29.980; 7 números = 4 × $14.990 + 3 × $11.990 =
  $95.930. Incluye 5.000 mensajes enviados por número al mes (mes calendario, hora de Chile). El consumo de cada número
  se ve en el panel. Te avisamos por correo al 80 % (4.000) y al 100 %. Al llegar a 5.000, la API responde
  `402 limite_mensajes` para ese número hasta el 1 del mes siguiente; los mensajes que le escriben te siguen llegando.
  Solo cuenta lo que envías por la API: lo que tu cliente responde a mano desde su app de WhatsApp Business no consume.
- **Prueba gratis de 14 días con 1 número y 1.000 mensajes enviados:** todo funciona igual que en el plan pagado.
  Los días y los mensajes que te quedan se ven en el panel (Desarrolladores) y en `GET /v1/ping` (campo `cuenta`:
  `enviados_prueba` de `mensajes_prueba`). Al llegar a 1.000 enviados, la API responde `402 limite_prueba`: ya no
  envías, pero los mensajes que te escriben te siguen llegando. Las llaves de modo prueba (`cbr_test_`) no cuentan. Al terminar, la cuenta queda **pausada** hasta
  que actives el plan: tu sistema deja de recibir avisos y la API responde `402 prueba_vencida`, pero no se pierde
  nada (conversaciones, clientes y configuración quedan guardados). Lo que Meta cobra por los mensajes se paga
  igual en la cuenta de tu cliente, también durante la prueba.

---

## 15. Referencia rápida de la API

Base: `https://plataforma.appcadabra.cl` · Encabezado: `Authorization: Bearer cbr_live_…`

| Método | Ruta | Para qué |
|---|---|---|
| GET | `/v1/ping` | Probar la llave; lista tus números |
| GET | `/v1/lineas/estado` | Estado de salud de tus números (`?linea=<phone_number_id>` para uno) |
| GET · PUT | `/v1/webhook` | Ver / guardar la dirección de tu cuenta |
| POST | `/v1/webhook/prueba` | Enviar un aviso de prueba |
| POST | `/v1/webhook/rotar-secreto` | Nuevo secreto de firma |
| GET | `/v1/webhook/entregas?limite=20&linea=` | Últimas entregas (llegó / falló y por qué) |
| PUT | `/v1/lineas/{phone_number_id}/webhook` | Dirección propia para un número (opcional) |
| POST | `/v1/clientes` | Crear cliente (`nombre`, `id_externo`) |
| GET | `/v1/clientes?id_externo=` · `/v1/clientes/{id}` | Consultar clientes y su estado |
| POST | `/v1/clientes/{id}/enlace` | Enlace para que el cliente conecte su WhatsApp |
| POST | `/v1/messages` | Enviar un mensaje |
| GET | `/v1/media/{media_id}` | Descargar un archivo recibido |
| GET | `/v1/bajas?linea=` | Contactos dados de baja (sección 21) |
| POST | `/v1/bajas` | Registrar una baja pedida por otro canal (`linea`, `telefono`) |
| DELETE | `/v1/bajas/{phone_number_id}/{telefono}` | Reactivar a un contacto que volvió a aceptar |

Documentación interactiva con todos los campos: `https://plataforma.appcadabra.cl/docs`

---

## 16. Ejemplo completo probado (n8n)

Prueba realizada el **04-12-2026** contra la API en producción, con una cuenta Developer de prueba y n8n como sistema
del developer. Así puedes replicarla paso a paso:

**1) Receptor en n8n.** Workflow con un solo nodo **Webhook** (`POST`, path `cadabra-dev-prueba-cuenta`,
*Respond: Immediately*), activado. Production URL: `https://TU-N8N/webhook/cadabra-dev-prueba-cuenta`.

**2) Registrar la dirección de la cuenta** — `PUT /v1/webhook` con esa URL →
`200`, `"cuenta": true`, `"phone_number_id": null`, secreto `whsec_…` entregado.

**3) Crear el cliente** — `POST /v1/clientes` con `{"nombre": "Cliente Prueba API", "id_externo": "prueba-e2e-001"}` →
`201`, `"estado": "pendiente"`.

**4) Repetir la misma creación** → `200` y **el mismo `id`**: no se duplica (puedes reintentar sin miedo).

**5) Buscarlo** — `GET /v1/clientes?id_externo=prueba-e2e-001` → 1 resultado; `GET /v1/clientes/{id}` → `200`.

**6) Pedir el enlace** — `POST /v1/clientes/{id}/enlace` → `200`, URL `https://agente.appcadabra.cl/crm/conectar/…`.
Al abrirla, la página muestra *"Cliente Prueba API"* invitado por el nombre de la cuenta del developer.

**7) Aviso de prueba** — `POST /v1/webhook/prueba` → `{"ok": true, "http_status": 200}`; en n8n aparece la ejecución
con el JSON de ejemplo (`"prueba": true`).

**8) Registro de entregas** — `GET /v1/webhook/entregas` → `mensaje.recibido · ok · 200`. En el panel, *Desarrolladores
→ Tu sistema (webhook de la cuenta) → Últimas entregas* muestra la misma fila en verde.

**Para que tu flujo quede productivo en n8n**, sobre ese receptor agrega:

```
Webhook (POST)
  └─ Crypto + IF  (verificar firma — copia los nodos de cadabra-bot-base.json)
       └─ Switch sobre {{ $json.body.evento }}
            ├─ cliente.conectado → actualiza tu CRM: id_externo ⇒ phone_number_id, estado "conectado"
            ├─ mensaje.recibido  → tu lógica (CRM / IA / reglas) → HTTP Request POST /v1/messages
            ├─ mensaje.estado    → marca enviado / entregado / leído / fallido en tu CRM
            └─ mensaje.enviado_desde_app → guarda en el historial lo que tu cliente respondió a mano
```

Y un segundo workflow (o un botón en tu CRM) para el alta:

```
Disparador (formulario / tu CRM: "nuevo cliente")
  └─ HTTP Request  POST /v1/clientes          body: {"nombre": "...", "id_externo": "..."}
       └─ HTTP Request  POST /v1/clientes/{{ $json.cliente.id }}/enlace
            └─ Enviar {{ $json.url }} al cliente (correo / WhatsApp / mostrar en tu CRM)
```

---

## 17. Ejemplos en Python y Node

Todos los pasos de este manual existen también en **Python** y en **Node** (en la documentación web, cada ejemplo tiene
pestañas *curl · Python · Node*). Fueron probados el **06-12-2026** contra la API en producción con una llave de prueba.
Son pruebas de conexión: comprueban que tu sistema habla con Cadabra. El agente (IA, reglas, CRM) lo pones tú.

**Descargas** (en agente.appcadabra.cl/plataforma/descargas/):

| Archivo | Qué es |
|---|---|
| `webhook.py` | Bot en Python (Flask): recibe el aviso, verifica la firma y responde por la API |
| `webhook.js` | El mismo bot en Node 18+ (Express) |
| `cadabra-bot-base.json` | Plantilla para importar en n8n |

**Los pasos en Python** (`pip install requests`). Antes, en la terminal: `export CADABRA_API_KEY="cbr_live_…"`.

```python
# Antes, en la terminal: export CADABRA_API_KEY="cbr_live_…"
import os
import requests

API = "https://plataforma.appcadabra.cl"
HEADERS = {"Authorization": f"Bearer {os.environ['CADABRA_API_KEY']}"}

print(requests.get(f"{API}/v1/ping", headers=HEADERS).json())

# Paso 4 — crear al cliente
r = requests.post(f"{API}/v1/clientes", headers=HEADERS,
                  json={"nombre": "Ferretería Los Andes", "id_externo": "crm-00042"})
cliente = r.json()["cliente"]
print(cliente["id"], cliente["estado"])

# Paso 5 — pedir el enlace
r = requests.post(f"{API}/v1/clientes/{cliente['id']}/enlace", headers=HEADERS)
print(r.json()["url"])   # envíaselo a tu cliente

# Paso 7 — responder un mensaje
r = requests.post(f"{API}/v1/messages", headers=HEADERS, json={
    "linea": "1234567890",
    "para": "56987654321",
    "tipo": "texto",
    "texto": "¡Hola Carolina! Sí, tenemos 3 modelos.",
})
print(r.json())
```

En Node 18 o superior es lo mismo con `fetch` (guárdalo como `.mjs`). Por ejemplo, el paso 4:

```js
// API y HEADERS como en el paso 1
const alta = await fetch(`${API}/v1/clientes`, {
  method: "POST",
  headers: HEADERS,
  body: JSON.stringify({ nombre: "Ferretería Los Andes", id_externo: "crm-00042" }),
});
const { cliente } = await alta.json();
console.log(cliente.id, cliente.estado);
```

**El bot completo en Python** (`webhook.py`). Cambia la línea del texto por tu propia lógica:

```python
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
```

**Cómo probarlo:**

1. `pip install flask requests` y arranca el bot con tu llave y tu secreto (`CADABRA_API_KEY`, `CADABRA_SECRETO`).
2. Publícalo con una dirección https que apunte a `/cadabra` (tu servidor, o un túnel como ngrok para probar).
3. Registra esa dirección (Paso 3) y presiona **Enviar prueba**: el bot responde `200` y la entrega se ve en verde.
4. Escribe al número de tu cliente: te llega *"Recibí tu mensaje: …"*.

Resultados de la prueba: sin firma → `401`; firma de hace 10 minutos → `401`; aviso de prueba y aviso real → `200`.


---

## 18. Paso a paso con n8n, sin programar

El recorrido completo con la plantilla lista (`ejemplos/n8n/cadabra-bot-base.json`), tal como lo probamos. Unos 15 minutos.

1. **Importa la plantilla.** En n8n: *Create workflow → menú ⋯ → Import from File*. Aparece *Cadabra – bot base* con
   4 nodos: **Mensaje de Cadabra** (recibe), **Calcular firma**, **¿Firma OK y es un mensaje?** y **Responder por WhatsApp**.
2. **Crea tu llave y tu credencial.** En el panel: *Desarrolladores → Llaves de acceso → Crear llave*. De **prueba**
   (`cbr_test_`) para ensayar sin enviar nada a WhatsApp, o **real** (`cbr_live_`) para que llegue. Se muestra una sola vez.
   En n8n abre **Responder por WhatsApp** → *Credential for Header Auth* → **Create new credential**:
   *Name* = `Authorization`, *Value* = `Bearer ` + tu llave (con un espacio después de *Bearer*). Nómbrala, por ejemplo, *Cadabra API*.
   > **Ojo:** si ya tienes otras credenciales Header Auth, n8n puede elegir una sola. Revisa que el nodo use la de Cadabra.
3. **Activa el flujo y copia su dirección.** Guarda y activa el flujo (*Active*, arriba a la derecha). En el nodo
   **Mensaje de Cadabra** copia la **Production URL**, no la *Test URL* (esa solo funciona con el editor abierto escuchando).
4. **Registra la dirección y copia el secreto.** En el panel: *Desarrolladores → Tu sistema (webhook de la cuenta)*, pega la
   Production URL y presiona **Guardar**. Copia el **secreto de firma** (`whsec_…`). En n8n, en el nodo **Calcular firma**,
   reemplaza `PEGA_AQUI_TU_SECRETO_whsec_` por tu secreto y guarda el flujo.
5. **Envía una prueba.** En el panel presiona **Enviar prueba**: debe decir *Tu sistema recibió la prueba ✓* y en
   *Últimas entregas* aparece una fila **Llegó**. En n8n la verás en *Executions*.
6. **Conecta un número.** En *Desarrolladores* escribe el nombre del cliente y elige **Crear enlace de invitación**
   (tu cliente lo conecta con su propio Facebook) o **Conectar yo** (lo haces tú con el Facebook del dueño). Si el número
   ya se usa en la app **WhatsApp Business** y debe seguir funcionando ahí (coexistencia), **escribe ese número** cuando
   Meta lo pida: no hay un botón aparte. Luego confirma con el código o QR que llega a la app.
7. **Escribe desde tu celular.** Manda «hola» al número conectado: la plantilla responde *Recibí tu mensaje: hola* y todo
   queda en **Conversaciones**. Después pon tu agente entre *¿Firma OK…?* y *Responder por WhatsApp* (por ejemplo, el nodo **AI Agent**).

---

## 19. Problemas al conectar

| Lo que ves | Por qué pasa | Qué hacer |
|---|---|---|
| «Ese número ya está conectado a un agente de Cadabra» | El número ya lo atiende otra cuenta de Cadabra (por ejemplo, el agente IA de Cadabra) | Escríbenos para traspasarlo a tu cuenta Developer |
| «Conectado con avisos» y una nota sobre la sincronización | En coexistencia Meta copia contactos e historial una sola vez; si ya se había sincronizado, lo rechaza (código `#135000`) | Nada: el número quedó conectado y funciona normal |
| La prueba falla con 404 | Usaste la *Test URL* o el flujo de n8n no está activo | Activa el flujo y registra la **Production URL** |
| La prueba llega a n8n pero no responde | El secreto del nodo *Calcular firma* no coincide | Copia de nuevo el secreto; si usaste *Cambiar secreto*, actualízalo también en n8n |
| *Responder por WhatsApp* da 401 | La credencial no es la de Cadabra, falta `Bearer ` o la llave fue anulada | Revisa la credencial: `Authorization` = `Bearer cbr_…` |
| Responde «ok» pero el mensaje no llega al celular | Usas una llave de **prueba** (`cbr_test_`): simula el envío | Crea una llave **real** (`cbr_live_`) y cámbiala en la credencial |
| No puedes conectar otro número | La prueba gratis incluye 1 número | Escríbenos para activar tu plan |

---

## 20. Estado de tus números

Cada 15 minutos revisamos cada número con Meta y con tu sistema, y le asignamos un estado: **operativo**,
**atención**, **problema** o **desconectado**. Lo ves en el panel, en **Desarrolladores → Estado de tus números**.

- **Por correo:** te avisamos cuando aparece un problema, te lo recordamos cada 24 horas si sigue y te avisamos
  cuando se resuelve.
- **En tu sistema:** recibes el evento `linea.estado` cada vez que un número cambia de estado. Si tu sistema no lo
  usa, simplemente ignóralo (responde 200 igual).
- **Por API:**

```bash
curl -s https://plataforma.appcadabra.cl/v1/lineas/estado -H "Authorization: Bearer cbr_live_..."
```

Respuesta (resumida):

```json
{"resumen": {"operativo": 3, "atencion": 1, "problema": 0, "desconectado": 0},
 "lineas": [{"phone_number_id": "1234567890", "estado": "atencion", "calidad": "YELLOW",
             "motivos": [{"codigo": "calidad_amarilla", "severidad": "atencion",
                          "texto": "La calidad del número bajó a amarillo.",
                          "accion": "Revisa qué mensajes envías antes de que pase a rojo."}],
             "fallas_24h": 0, "revisado_en": "2026-12-12T14:30:00+00:00", "historial": []}]}
```

| Estado | Código | Qué significa y qué hacer |
|---|---|---|
| Atención | `calidad_amarilla` | La calidad bajó a amarillo. Revisa qué mensajes envías antes de que pase a rojo. |
| Atención | `consumo_80` | El número usó el 80 % de los mensajes del mes. Si vas a necesitar más, escríbenos antes del tope. |
| Atención | `entregas_fallidas` | 3 o más avisos no llegaron a tu sistema en la última hora. Revisa la Actividad reciente en Desarrolladores. |
| Atención | `meta_limitado` · `meta_pendiente` | Meta limita los envíos o el número no terminó su registro. Sigue la indicación de Meta o termina la conexión. |
| Problema | `destino_pausado` | Tu sistema dejó de responder y pausamos los avisos. Revisa que esté activo y vuelve a guardar la URL en Desarrolladores → Tu sistema. |
| Problema | `calidad_roja` | La calidad está en rojo y Meta puede bloquear el número. Los bloqueos y reportes de los contactos bajan la calidad. |
| Problema | `consumo_100` | Se usaron los 5.000 mensajes del mes: los envíos se bloquean hasta el próximo mes (se siguen recibiendo). |
| Problema | `prueba_vencida` | Terminó tu prueba gratis. Escríbenos para activar tu plan. |
| Problema | `meta_bloqueado` · `meta_restricted` · `meta_flagged` · `meta_rate_limited` | Meta bloqueó o restringió los envíos. Revisa el Administrador de WhatsApp del cliente. |
| Desconectado | `sin_acceso` | Cadabra perdió el acceso al número (permiso retirado o token inválido). Vuelve a conectarlo desde Desarrolladores. |
| Desconectado | `meta_banned` · `meta_deleted` · `meta_disconnected` | Meta bloqueó, eliminó o desconectó el número. Revísalo en el Administrador de WhatsApp del cliente. |


---

## 21. Contactos que piden no recibir más mensajes (baja)

Las reglas de WhatsApp exigen respetar a quien pide no recibir más mensajes. Enviarle plantillas a esa persona genera
bloqueos y reportes, baja la calidad del número de tu cliente y puede terminar en una restricción de Meta. Cadabra lo
controla por ti:

- **Si el contacto escribe solo una palabra de baja**, queda dado de baja **en ese número**: `BAJA`, `STOP`,
  `dar de baja`, `no me escriban más`, `no quiero recibir más mensajes`, `desuscribir`… (sin importar mayúsculas,
  tildes ni signos). Se compara el mensaje completo: *"quiero dar de baja mi pedido"* **no** cuenta como baja.
- **Si después escribe `ALTA` o `START`**, vuelve a quedar habilitado.
- **Tu sistema recibe igual el mensaje** (`mensaje.recibido`) y además el evento `contacto.baja` (o `contacto.alta`).
  Es buena práctica responderle confirmando, por ejemplo: *"Listo, no te enviaremos más mensajes. Si cambias de idea,
  escribe ALTA."*
- **Con la baja activa, la API rechaza las plantillas** a ese contacto en ese número (`409 contacto_dado_de_baja`),
  también con llaves de prueba. **Las respuestas dentro de las 24 h sí se permiten**: si vuelve a escribir, es él
  quien está conversando.
- La baja es **por número**: si el mismo contacto es cliente de otro de tus clientes, en ese otro número sigue
  habilitado.

**Por API** (con tu llave):

```bash
# Ver los contactos dados de baja (todos, o solo de un número con ?linea=)
curl -s "https://plataforma.appcadabra.cl/v1/bajas?linea=PHONE_NUMBER_ID" -H "Authorization: Bearer cbr_live_..."

# Registrar una baja que te pidieron por otro canal (correo, llamada, tu web…)
curl -s -X POST https://plataforma.appcadabra.cl/v1/bajas -H "Authorization: Bearer cbr_live_..." \
  -H "Content-Type: application/json" -d '{"linea": "PHONE_NUMBER_ID", "telefono": "56912345678"}'

# Reactivar a un contacto (SOLO si volvió a aceptar recibir mensajes)
curl -s -X DELETE https://plataforma.appcadabra.cl/v1/bajas/PHONE_NUMBER_ID/56912345678 \
  -H "Authorization: Bearer cbr_live_..."
```

---

¿Dudas o quieres que revisemos tu integración? **Escríbenos al +56 9 9564 9108 o a contacto@cadabra.cl.**
