"""API pública para developers ("Tu WhatsApp, conectado a tu propio sistema").

Con API key (Authorization: Bearer cbr_live_… / cbr_test_…):
  GET  /v1/lineas/estado                          estado de salud de tus números (?linea=<id> para uno)
  GET  /v1/ping                                   ¿funciona mi llave? → empresa y líneas
  POST /v1/messages                               enviar texto, plantilla, imagen, documento o botones
  GET  /v1/media/{media_id}                       descargar un archivo recibido en una línea de la empresa
  PUT  /v1/lineas/{pnid}/webhook                  a qué URL se entregan los eventos de la línea (+ secreto)
  POST /v1/lineas/{pnid}/webhook/rotar-secreto    nuevo secreto de firma (el anterior deja de valer)
  POST /v1/lineas/{pnid}/webhook/prueba           manda un evento de prueba firmado, sin reintentos
  GET  /v1/webhook/entregas                       log de las últimas entregas
  GET|PUT /v1/webhook                             webhook de la CUENTA: recibe lo de los números sin URL propia
  POST /v1/webhook/rotar-secreto | /prueba          y el aviso cliente.conectado
  POST /v1/clientes                               crea un cliente (con tu id_externo; repetirlo no duplica)
  GET  /v1/clientes[?id_externo=] · /{id}          clientes con su número y estado (pendiente/conectado)
  POST /v1/clientes/{id}/enlace                   enlace para que ese cliente conecte su WhatsApp (7 días, 1 uso)
  GET  /v1/bajas[?linea=]                         contactos que pidieron no recibir más mensajes (ver bajas.py)
  POST /v1/bajas                                  registrar una baja que el contacto pidió por otro canal
  DELETE /v1/bajas/{linea}/{telefono}             reactivar a un contacto (solo si volvió a aceptar)

Prueba gratis (14 días, 1 número; ver cuenta.py): /v1/ping informa "cuenta"; con la prueba vencida, /v1/messages,
/v1/clientes y el enlace responden 402 prueba_vencida, y no se entregan avisos. Con 1.000 enviados en la prueba,
/v1/messages responde 402 limite_prueba (las llaves de modo test no cuentan ni se bloquean).
Cuenta pagada (ver consumo.py): 5.000 enviados por número al mes; avisos por correo al 80 % y al 100 %, y al 100 %
/v1/messages responde 402 limite_mensajes para ese número hasta el mes siguiente (se sigue recibiendo).

Solo Cadabra (X-Cadabra-Admin):
  POST /v1/admin/api-keys                         crea una llave para una empresa (se muestra una sola vez)
  GET  /v1/admin/empresas/{e}/salud               tablero de salud de los números (estado, motivos, historial)
  GET  /v1/admin/salud                            vista de Cadabra: todas las empresas + alertas + huella

Toda consulta corre con el tenant de la llave (RLS); además cada SQL filtra por tenant explícitamente.
"""
import logging
import re
from typing import Annotated, Any, Literal

from fastapi import APIRouter, BackgroundTasks, Depends, HTTPException, Query, Request, Response
from pydantic import BaseModel, Field

from cadabra.administration.lineas import autorizar
from cadabra.core.config import Settings, get_settings
from cadabra.developers import bajas, clientes, consumo, cuenta, entregas, errores_meta
from cadabra.developers.eventos import evento_de_prueba
from cadabra.developers.firma import secreto_destino
from cadabra.developers.llaves import Llave, RepoLlaves, generar, get_repo_llaves, requiere
from cadabra.developers.mensajes import (
    Mensaje,
    RepoMensajes,
    cuerpo_meta,
    dentro_de_ventana,
    get_repo_mensajes,
    media_de,
    texto_para_historial,
)
from cadabra.messaging import media
from cadabra.messaging.whatsapp_api import ClienteWhatsApp
from cadabra.salud.repo import RepoSalud, RepoSaludSql

log = logging.getLogger(__name__)
router = APIRouter(prefix="/v1", tags=["developers"])


def _error(status: int, codigo: str, mensaje: str) -> HTTPException:
    return HTTPException(status, detail={"error": codigo, "mensaje": mensaje})


# ── Piezas reemplazables en las pruebas ─────────────────────────────────────────────────────────────────────

def get_repo_destinos() -> entregas.RepoDestinos:
    return entregas.RepoDestinosSql()


def get_cliente_whatsapp(settings: Annotated[Settings, Depends(get_settings)]):  # type: ignore[no-untyped-def]
    def crear(simular: bool) -> ClienteWhatsApp:
        return ClienteWhatsApp(settings.meta_token.get_secret_value(), settings.meta_graph_version, ensayo=simular)
    return crear


def get_correo(settings: Annotated[Settings, Depends(get_settings)]) -> consumo.Correo:
    return consumo.correo_resend(settings)


def get_descargador(settings: Annotated[Settings, Depends(get_settings)]):  # type: ignore[no-untyped-def]
    async def bajar(media_id: str) -> media.Archivo:
        return await media.descargar(media_id, settings.meta_token.get_secret_value(), settings.meta_graph_version)
    return bajar


async def _linea_webhook(repo: RepoMensajes, llave: Llave, pnid: str) -> None:
    motor = await repo.motor_linea(llave.tenant_id, pnid)
    if motor is None:
        raise _error(404, "linea_no_encontrada", "Esa línea no existe o no pertenece a tu empresa")
    if motor != "webhook":
        raise _error(409, "linea_no_conectada",
                     "La línea aún no está conectada a tu sistema; pídele a Cadabra que la active en modo developer")


async def _cuenta_vigente(repo: cuenta.RepoCuenta, tenant_id: int) -> cuenta.Cuenta:
    c = await repo.obtener(tenant_id)
    if c.vencida():
        raise _error(402, "prueba_vencida",
                     "Tu prueba gratis terminó. Escríbenos al +56 9 9564 9108 o a contacto@cadabra.cl para activar tu plan")
    return c


def get_repo_salud() -> RepoSalud:
    return RepoSaludSql()


# ── Endpoints con API key ───────────────────────────────────────────────────────────────────────────────────

@router.get("/ping")
async def ping(llave: Annotated[Llave, Depends(requiere())],
               repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
               repo_cuenta: Annotated[cuenta.RepoCuenta, Depends(cuenta.get_repo_cuenta)]) -> dict[str, Any]:
    """Prueba de conexión: si responde, la llave funciona. "cuenta" dice si está activa, en prueba o vencida."""
    return {"ok": True, "empresa": llave.tenant_id, "modo": llave.modo, "permisos": list(llave.scopes),
            "lineas": await repo.lineas(llave.tenant_id),
            "cuenta": cuenta.vista(await repo_cuenta.obtener(llave.tenant_id))}


@router.get("/lineas/estado")
async def estado_lineas(llave: Annotated[Llave, Depends(requiere())],
                        repo: Annotated[RepoSalud, Depends(get_repo_salud)],
                        linea: Annotated[str | None, Query(max_length=40)] = None) -> dict[str, Any]:
    """Estado de salud de tus números (se revisa cada 15 min): motivos, qué hacer e historial de 30 días.

    Con ?linea=<phone_number_id> devuelve solo ese número (404 si no es tuyo o aún no se revisa).
    """
    tablero = await repo.tablero(llave.tenant_id)
    if linea is None:
        return tablero
    for fila in tablero["lineas"]:
        if fila["phone_number_id"] == linea:
            return {"linea": fila}
    raise HTTPException(404, detail={"error": "linea_no_encontrada",
                                     "mensaje": "Ese número no es tuyo o todavía no tiene su primera revisión"})


@router.post("/messages")
async def enviar_mensaje(
    mensaje: Mensaje,
    llave: Annotated[Llave, Depends(requiere("messages:send"))],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    crear_cliente: Annotated[Any, Depends(get_cliente_whatsapp)],
    repo_cuenta: Annotated[cuenta.RepoCuenta, Depends(cuenta.get_repo_cuenta)],
    repo_consumo: Annotated[consumo.RepoConsumo, Depends(consumo.get_repo_consumo)],
    repo_bajas: Annotated[bajas.RepoBajas, Depends(bajas.get_repo_bajas)],
    correo: Annotated[consumo.Correo, Depends(get_correo)],
    settings: Annotated[Settings, Depends(get_settings)],
    tareas: BackgroundTasks,
) -> dict[str, Any]:
    """Envía un mensaje por WhatsApp. Fuera de las 24 h desde el último mensaje del cliente, solo plantillas."""
    c = await _cuenta_vigente(repo_cuenta, llave.tenant_id)
    await _linea_webhook(repo, llave, mensaje.linea)
    if mensaje.tipo == "plantilla" and await repo_bajas.esta_de_baja(llave.tenant_id, mensaje.linea, mensaje.para):
        raise _error(409, "contacto_dado_de_baja",
                     "Este contacto pidió no recibir más mensajes en este número: no se le pueden enviar plantillas. "
                     "Si vuelve a escribir, puedes responderle dentro de las 24 h")
    if mensaje.tipo != "plantilla" and not dentro_de_ventana(await repo.ultimo_entrante(llave.tenant_id, mensaje.linea, mensaje.para)):
        raise _error(422, "fuera_de_ventana",
                     "Pasaron más de 24 h desde el último mensaje de este cliente (o nunca escribió): "
                     "WhatsApp solo permite enviarle una plantilla aprobada")
    simulado = llave.modo == "test"
    if not simulado and c.sin_mensajes_de_prueba():
        raise _error(402, "limite_prueba",
                     f"Usaste los {cuenta.MENSAJES_PRUEBA} mensajes de la prueba gratis. Escríbenos al +56 9 9564 9108 "
                     "o a contacto@cadabra.cl para activar tu plan. Los mensajes que te escriban te siguen llegando")
    pagada = c.estado() == "activa"
    mes, enviados = consumo.mes_actual(), 0
    if not simulado and pagada:
        enviados = await repo_consumo.enviados_mes(llave.tenant_id, mensaje.linea, mes)
        if consumo.sin_mensajes(enviados):
            raise _error(402, "limite_mensajes",
                         f"Este número ya envió los {consumo.MENSAJES_POR_NUMERO} mensajes que incluye tu plan este mes: "
                         "vuelve a enviar el 1 del próximo mes. Para ampliarlo, escríbenos al "
                         f"{consumo.CONTACTO_CADABRA}. Los mensajes que te escriban te siguen llegando")
    status, datos = await crear_cliente(simulado).enviar_y_responder(mensaje.linea, cuerpo_meta(mensaje))
    if status >= 400:
        # Error de Meta traducido al español, con qué hacer y el código original (errores_meta.py).
        raise HTTPException(502, detail=errores_meta.traducir(datos.get("error"), status))
    mid = ((datos.get("messages") or [{}])[0]).get("id")
    if not simulado:
        await repo.guardar_saliente(llave.tenant_id, mensaje.linea, mensaje.para, texto_para_historial(mensaje),
                                    mensaje.tipo, mid,
                                    "api_plantilla" if mensaje.tipo == "plantilla" else "api_mensaje")
        nivel = consumo.nivel_alcanzado(enviados + 1) if pagada else None
        if nivel and await repo_consumo.registrar_aviso(llave.tenant_id, mensaje.linea, mes, nivel, enviados + 1):
            tareas.add_task(consumo.avisar, repo_consumo, correo, settings, llave.tenant_id, mensaje.linea, nivel,
                            enviados + 1, mes)
    return {"ok": True, "mensaje_id": mid, "simulado": simulado}


class Baja(BaseModel):
    linea: str = Field(min_length=5, max_length=40)
    telefono: str = Field(min_length=6, max_length=25)


def _telefono_valido(tel: str) -> str:
    limpio = bajas.telefono_limpio(tel)
    if not 6 <= len(limpio) <= 20:
        raise _error(422, "telefono_invalido", "El teléfono debe tener entre 6 y 20 dígitos, con código de país")
    return limpio


@router.get("/bajas")
async def listar_bajas(
    llave: Annotated[Llave, Depends(requiere("messages:send"))],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    repo_bajas: Annotated[bajas.RepoBajas, Depends(bajas.get_repo_bajas)],
    linea: Annotated[str | None, Query(max_length=40)] = None,
) -> dict[str, Any]:
    """Contactos dados de baja (los más recientes primero, hasta 1.000). Con ?linea= solo los de ese número."""
    if linea:
        await _linea_webhook(repo, llave, linea)
    return {"bajas": await repo_bajas.listar(llave.tenant_id, linea)}


@router.post("/bajas")
async def registrar_baja(
    baja: Baja,
    llave: Annotated[Llave, Depends(requiere("messages:send"))],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    repo_bajas: Annotated[bajas.RepoBajas, Depends(bajas.get_repo_bajas)],
) -> dict[str, Any]:
    """Registra la baja de un contacto que la pidió por otro canal (correo, llamada, tu web…)."""
    await _linea_webhook(repo, llave, baja.linea)
    tel = _telefono_valido(baja.telefono)
    nueva = await repo_bajas.registrar(llave.tenant_id, baja.linea, tel, "api")
    return {"ok": True, "nueva": nueva, "linea": baja.linea, "telefono": tel}


@router.delete("/bajas/{linea}/{telefono}")
async def reactivar_contacto(
    linea: str, telefono: str,
    llave: Annotated[Llave, Depends(requiere("messages:send"))],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    repo_bajas: Annotated[bajas.RepoBajas, Depends(bajas.get_repo_bajas)],
) -> dict[str, Any]:
    """Quita la baja. Úsalo SOLO si el contacto volvió a aceptar recibir mensajes."""
    await _linea_webhook(repo, llave, linea)
    tel = _telefono_valido(telefono)
    if not await repo_bajas.quitar(llave.tenant_id, linea, tel):
        raise _error(404, "baja_no_encontrada", "Ese contacto no estaba dado de baja en ese número")
    return {"ok": True, "linea": linea, "telefono": tel}


@router.get("/media/{media_id}")
async def descargar_media(
    media_id: str, request: Request,
    llave: Annotated[Llave, Depends(requiere("media:read"))],
    bajar: Annotated[Any, Depends(get_descargador)],
) -> Response:
    if await media_de(request.app.state.redis, media_id) != llave.tenant_id:
        raise _error(404, "media_no_encontrado", "Ese archivo no existe, venció (30 días) o no es de tu empresa")
    try:
        archivo = await bajar(media_id)
    except media.ArchivoMuyGrande:
        raise _error(413, "media_muy_grande", "El archivo supera 25 MB") from None
    except Exception:
        log.exception("no se pudo descargar el archivo desde Meta")
        raise _error(502, "media_no_disponible", "WhatsApp no entregó el archivo; reintenta en unos segundos") from None
    return Response(archivo.contenido, media_type=archivo.mime or "application/octet-stream",
                    headers={"X-Content-Type-Options": "nosniff", "Content-Disposition": "attachment"})


class ConfigWebhook(BaseModel):
    url: str = Field(min_length=10, max_length=2000)


def _vista_destino(d: entregas.Destino, settings: Settings) -> dict[str, Any]:
    return {"phone_number_id": d.phone_number_id, "cuenta": d.phone_number_id is None, "url": d.url, "activo": d.activo, "eventos": list(d.eventos),
            "secreto": secreto_destino(settings.firma_maestra.get_secret_value(), d.id, d.version_secreto)}


# Lógica de webhooks por tenant: la usan las rutas con API key (el developer) y las de administración (el panel,
# que pasa la empresa de la sesión del usuario).

def _sin_destino(pnid: str | None) -> HTTPException:
    return _error(404, "webhook_no_configurado",
                  "La cuenta aún no tiene URL de webhook" if pnid is None else "Esta línea aún no tiene URL de webhook")


# pnid None = el webhook de la cuenta.
async def _webhook_guardar(tenant: int, pnid: str | None, url: str, settings: Settings, repo: RepoMensajes,
                           destinos: entregas.RepoDestinos) -> dict[str, Any]:
    if pnid is not None and await repo.motor_linea(tenant, pnid) is None:
        raise _error(404, "linea_no_encontrada", "Esa línea no existe o no pertenece a tu empresa")
    problema = await entregas.problema_url(url)
    if problema:
        raise _error(422, "url_invalida", problema)
    return _vista_destino(await destinos.guardar(tenant, pnid, url), settings)


async def _webhook_rotar(tenant: int, pnid: str | None, settings: Settings,
                         destinos: entregas.RepoDestinos) -> dict[str, Any]:
    d = await destinos.rotar(tenant, pnid)
    if d is None:
        raise _sin_destino(pnid)
    return _vista_destino(d, settings)


async def _webhook_probar(tenant: int, pnid: str | None, settings: Settings,
                          destinos: entregas.RepoDestinos) -> dict[str, Any]:
    async def sin_reintentos(_espera: float, _trabajo: dict[str, Any]) -> None:
        return None

    r = await entregas.entregar(tenant, pnid, evento_de_prueba(pnid or ""), 1, destinos,
                                settings.firma_maestra.get_secret_value(), settings.webhook_timeout_segundos,
                                settings.webhook_max_fallas, sin_reintentos)
    if r is None:
        raise _error(404, "webhook_no_configurado",
                     "No hay una URL de webhook activa" + ("" if pnid is None else " para esta línea ni para la cuenta"))
    return {"ok": r.ok, "http_status": r.status, "ms": r.ms, "error": r.error}


@router.put("/lineas/{pnid}/webhook")
async def configurar_webhook(
    pnid: str, cfg: ConfigWebhook,
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    """Guarda la URL de tu sistema para esta línea y devuelve el secreto con que se firman los eventos."""
    return await _webhook_guardar(llave.tenant_id, pnid, cfg.url, settings, repo, destinos)


@router.post("/lineas/{pnid}/webhook/rotar-secreto")
async def rotar_secreto(
    pnid: str,
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_rotar(llave.tenant_id, pnid, settings, destinos)


@router.post("/lineas/{pnid}/webhook/prueba")
async def probar_webhook(
    pnid: str,
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    """Envía ahora un mensaje.recibido de ejemplo (con "prueba": true), firmado igual que los reales."""
    return await _webhook_probar(llave.tenant_id, pnid, settings, destinos)


@router.get("/webhook/entregas")
async def listar_entregas(
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
    limite: Annotated[int, Query(ge=1, le=200)] = 50,
    linea: Annotated[str | None, Query(description="phone_number_id: solo las entregas de esa línea")] = None,
) -> dict[str, Any]:
    return {"entregas": await destinos.listar(llave.tenant_id, limite, linea)}


# Webhook de la CUENTA: una URL y un secreto para todos los números que no tengan URL propia, más el aviso
# cliente.conectado. Es lo práctico cuando un developer conecta muchos clientes.

@router.get("/webhook")
async def ver_webhook_cuenta(
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    d = await destinos.obtener(llave.tenant_id, None)
    return {"webhook": _vista_destino(d, settings) if d else None}


@router.put("/webhook")
async def configurar_webhook_cuenta(
    cfg: ConfigWebhook,
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    """URL de tu sistema para TODOS tus números (los que no tengan una propia) y el secreto de firma."""
    return await _webhook_guardar(llave.tenant_id, None, cfg.url, settings, repo, destinos)


@router.post("/webhook/rotar-secreto")
async def rotar_secreto_cuenta(
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_rotar(llave.tenant_id, None, settings, destinos)


@router.post("/webhook/prueba")
async def probar_webhook_cuenta(
    llave: Annotated[Llave, Depends(requiere("webhooks:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_probar(llave.tenant_id, None, settings, destinos)


# ── Clientes del developer (developers/clientes.py) ─────────────────────────────────────────────────────────

UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


class NuevoCliente(BaseModel):
    nombre: str = Field(min_length=1, max_length=80)
    id_externo: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.:@-]{1,100}$",
                                   description="El ID de este cliente en tu sistema")


def _no_existe_cliente() -> HTTPException:
    return _error(404, "cliente_no_encontrado", "Ese cliente no existe o no es de tu empresa")


@router.post("/clientes")
async def crear_cliente(
    nuevo: NuevoCliente, response: Response,
    llave: Annotated[Llave, Depends(requiere("clientes:manage"))],
    repo: Annotated[clientes.RepoClientes, Depends(clientes.get_repo_clientes)],
    repo_cuenta: Annotated[cuenta.RepoCuenta, Depends(cuenta.get_repo_cuenta)],
) -> dict[str, Any]:
    """Crea un cliente. Con un id_externo que ya existe devuelve ese mismo cliente (no lo duplica)."""
    await _cuenta_vigente(repo_cuenta, llave.tenant_id)
    cliente, creado = await repo.crear(llave.tenant_id, nuevo.nombre.strip(), nuevo.id_externo)
    response.status_code = 201 if creado else 200
    return {"cliente": cliente, "creado": creado}


@router.get("/clientes")
async def listar_clientes(
    llave: Annotated[Llave, Depends(requiere("clientes:manage"))],
    repo: Annotated[clientes.RepoClientes, Depends(clientes.get_repo_clientes)],
    id_externo: Annotated[str | None, Query(max_length=100)] = None,
    limite: Annotated[int, Query(ge=1, le=500)] = 100,
) -> dict[str, Any]:
    return {"clientes": await repo.listar(llave.tenant_id, id_externo, limite)}


@router.get("/clientes/{cliente_id}")
async def ver_cliente(
    cliente_id: str,
    llave: Annotated[Llave, Depends(requiere("clientes:manage"))],
    repo: Annotated[clientes.RepoClientes, Depends(clientes.get_repo_clientes)],
) -> dict[str, Any]:
    cliente = await repo.obtener(llave.tenant_id, cliente_id) if UUID_RE.match(cliente_id) else None
    if cliente is None:
        raise _no_existe_cliente()
    return {"cliente": cliente}


@router.post("/clientes/{cliente_id}/enlace")
async def enlace_cliente(
    cliente_id: str,
    llave: Annotated[Llave, Depends(requiere("clientes:manage"))],
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[clientes.RepoClientes, Depends(clientes.get_repo_clientes)],
    repo_cuenta: Annotated[cuenta.RepoCuenta, Depends(cuenta.get_repo_cuenta)],
) -> dict[str, Any]:
    """Enlace para que el cliente conecte su WhatsApp desde su propio Facebook. Vence en 7 días y sirve una vez;
    pedir otro anula el anterior."""
    c = await _cuenta_vigente(repo_cuenta, llave.tenant_id)
    cliente = await repo.obtener(llave.tenant_id, cliente_id) if UUID_RE.match(cliente_id) else None
    if cliente is None:
        raise _no_existe_cliente()
    if cliente["estado"] == "conectado":
        raise _error(409, "cliente_ya_conectado", "Este cliente ya tiene su WhatsApp conectado")
    if not c.puede_conectar():
        raise _error(409, "limite_numeros",
                     f"Tu plan permite {c.max_lineas} número(s) conectado(s) y ya los tienes. "
                     "Escríbenos para activar tu plan y sumar más")
    token, hash_ = clientes.nuevo_token()
    expira = await repo.crear_enlace(llave.tenant_id, cliente_id, hash_, cliente["nombre"])
    log.info("enlace de cliente creado", extra={"datos": {"empresa": llave.tenant_id, "cliente": cliente_id}})
    return {"url": f"{settings.url_panel.rstrip('/')}/conectar/{token}", "expira_en": expira.isoformat(),
            "cliente": cliente}


# ── Solo Cadabra ────────────────────────────────────────────────────────────────────────────────────────────

class NuevaLlave(BaseModel):
    empresa: int = Field(gt=0)
    nombre: str = Field(min_length=1, max_length=100)
    modo: Literal["live", "test"] = "live"


@router.post("/admin/api-keys", dependencies=[Depends(autorizar)], tags=["administración"])
async def crear_llave(nueva: NuevaLlave, repo: Annotated[RepoLlaves, Depends(get_repo_llaves)]) -> dict[str, Any]:
    """La llave completa aparece SOLO en esta respuesta; en la base queda el hash."""
    llave, prefijo, hash_ = generar(nueva.modo)
    id_ = await repo.crear(nueva.empresa, nueva.nombre, prefijo, hash_, nueva.modo)
    log.info("api key creada", extra={"datos": {"empresa": nueva.empresa, "prefijo": prefijo, "modo": nueva.modo}})
    return {"id": id_, "llave": llave, "prefijo": prefijo, "modo": nueva.modo,
            "aviso": "Guárdala ahora: no se vuelve a mostrar"}


@router.get("/admin/empresas/{empresa}/api-keys", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_listar_llaves(empresa: int, repo: Annotated[RepoLlaves, Depends(get_repo_llaves)]) -> dict[str, Any]:
    """Llaves vigentes (sin la llave: solo el prefijo)."""
    return {"llaves": await repo.listar(empresa)}


@router.delete("/admin/empresas/{empresa}/api-keys/{id_}", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_revocar_llave(empresa: int, id_: str,
                              repo: Annotated[RepoLlaves, Depends(get_repo_llaves)]) -> dict[str, Any]:
    if not await repo.revocar(empresa, id_):
        raise _error(404, "llave_no_encontrada", "La llave no existe o ya estaba revocada")
    log.info("api key revocada", extra={"datos": {"empresa": empresa, "id": id_}})
    return {"ok": True}


# Webhook por línea, operado desde el panel (sección Desarrolladores). El panel valida que la línea sea de la
# empresa del usuario antes de llamar; aquí además cada consulta filtra por esa empresa.

@router.get("/admin/empresas/{empresa}/lineas/{pnid}/webhook", dependencies=[Depends(autorizar)],
            tags=["administración"])
async def admin_ver_webhook(
    empresa: int, pnid: str,
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    d = await destinos.obtener(empresa, pnid)
    return {"webhook": _vista_destino(d, settings) if d else None}


@router.put("/admin/empresas/{empresa}/lineas/{pnid}/webhook", dependencies=[Depends(autorizar)],
            tags=["administración"])
async def admin_configurar_webhook(
    empresa: int, pnid: str, cfg: ConfigWebhook,
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_guardar(empresa, pnid, cfg.url, settings, repo, destinos)


@router.post("/admin/empresas/{empresa}/lineas/{pnid}/webhook/rotar-secreto", dependencies=[Depends(autorizar)],
             tags=["administración"])
async def admin_rotar_secreto(
    empresa: int, pnid: str,
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_rotar(empresa, pnid, settings, destinos)


@router.post("/admin/empresas/{empresa}/lineas/{pnid}/webhook/prueba", dependencies=[Depends(autorizar)],
             tags=["administración"])
async def admin_probar_webhook(
    empresa: int, pnid: str,
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_probar(empresa, pnid, settings, destinos)


# Webhook de la cuenta, operado desde el panel.

@router.get("/admin/empresas/{empresa}/webhook", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_ver_webhook_cuenta(
    empresa: int,
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    d = await destinos.obtener(empresa, None)
    return {"webhook": _vista_destino(d, settings) if d else None}


@router.put("/admin/empresas/{empresa}/webhook", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_configurar_webhook_cuenta(
    empresa: int, cfg: ConfigWebhook,
    settings: Annotated[Settings, Depends(get_settings)],
    repo: Annotated[RepoMensajes, Depends(get_repo_mensajes)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_guardar(empresa, None, cfg.url, settings, repo, destinos)


@router.post("/admin/empresas/{empresa}/webhook/rotar-secreto", dependencies=[Depends(autorizar)],
             tags=["administración"])
async def admin_rotar_secreto_cuenta(
    empresa: int,
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_rotar(empresa, None, settings, destinos)


@router.post("/admin/empresas/{empresa}/webhook/prueba", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_probar_webhook_cuenta(
    empresa: int,
    settings: Annotated[Settings, Depends(get_settings)],
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
) -> dict[str, Any]:
    return await _webhook_probar(empresa, None, settings, destinos)


@router.get("/admin/empresas/{empresa}/webhook/entregas", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_listar_entregas(
    empresa: int,
    destinos: Annotated[entregas.RepoDestinos, Depends(get_repo_destinos)],
    limite: Annotated[int, Query(ge=1, le=200)] = 30,
    linea: Annotated[str | None, Query()] = None,
) -> dict[str, Any]:
    return {"entregas": await destinos.listar(empresa, limite, linea)}


# Tablero de salud de los números (salud/, migración 0009): lo muestra el panel en Desarrolladores.

@router.get("/admin/salud", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_salud_todas(repo: Annotated[RepoSalud, Depends(get_repo_salud)]) -> dict[str, Any]:
    """Vista de Cadabra: todos los números de todas las empresas (developers y agente). La usa el panel (Empresas)
    y el chequeo de salud de n8n, que avisa por WhatsApp cuando cambia `huella`."""
    return await repo.vista_cadabra()


@router.get("/admin/empresas/{empresa}/salud", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_salud(empresa: int, repo: Annotated[RepoSalud, Depends(get_repo_salud)]) -> dict[str, Any]:
    return await repo.tablero(empresa)


# Prueba gratis del plan Developer (la inicia o termina Cadabra desde el panel, Empresas).

class ConfigCuenta(BaseModel):
    prueba: bool = Field(description="true: inicia la prueba gratis (hoy + dias); false: cuenta activa, sin prueba ni tope")
    nombre: str = Field("", max_length=200, description="Nombre de la empresa (si aún no existe en la plataforma)")
    dias: int = Field(cuenta.DIAS_PRUEBA, ge=1, le=90)
    max_lineas: int | None = Field(cuenta.NUMEROS_PRUEBA, ge=1, le=1000)
    correo: str | None = Field(None, max_length=200, pattern=r"^[^\s@]+@[^\s@]+\.[^\s@]{2,}$",
                               description="Correo para los avisos de consumo (80 % y 100 %); si no viene, no se cambia")


@router.get("/admin/empresas/{empresa}/cuenta", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_ver_cuenta(
    empresa: int, repo: Annotated[cuenta.RepoCuenta, Depends(cuenta.get_repo_cuenta)],
) -> dict[str, Any]:
    return {"cuenta": cuenta.vista(await repo.obtener(empresa))}


@router.put("/admin/empresas/{empresa}/cuenta", dependencies=[Depends(autorizar)], tags=["administración"])
async def admin_configurar_cuenta(
    empresa: int, cfg: ConfigCuenta, repo: Annotated[cuenta.RepoCuenta, Depends(cuenta.get_repo_cuenta)],
    repo_consumo: Annotated[consumo.RepoConsumo, Depends(consumo.get_repo_consumo)],
) -> dict[str, Any]:
    hasta = cuenta.fin_de_prueba(dias=cfg.dias) if cfg.prueba else None
    await repo.guardar(empresa, cfg.nombre.strip() or f"Empresa {empresa}", hasta, cfg.max_lineas if cfg.prueba else None)
    if cfg.correo:
        await repo_consumo.guardar_correo(empresa, cfg.correo.strip().lower())
    log.info("cuenta developer", extra={"datos": {"empresa": empresa, "prueba": cfg.prueba, "hasta": str(hasta)}})
    return {"cuenta": cuenta.vista(await repo.obtener(empresa))}
