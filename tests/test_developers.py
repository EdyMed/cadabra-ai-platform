"""Developers: firma, eventos, API keys, /v1/messages, medios, entregas con reintentos y no-regresión de la entrada."""
import hashlib
import json
import re
import time
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import fakeredis
import httpx
import pytest
from fastapi.testclient import TestClient

from cadabra.api import main
from cadabra.conversations import entrada
from cadabra.core.config import Settings, get_settings
from cadabra.developers import api, bajas, clientes, consumo, cuenta, entregas, firma, llaves, mensajes
from cadabra.developers.eventos import evento_de_prueba, eventos_para_developer

MAESTRA = "maestra-de-prueba"
LLAVE_LIVE, LLAVE_TEST, LLAVE_SOLO_MEDIA = "cbr_live_aaaa", "cbr_test_bbbb", "cbr_live_cccc"
PN, PN_AJENO, PN_AGENTE = "111111111111111", "222222222222222", "333333333333333"
PN_OTRO_CLIENTE = "444444444444444"   # segunda línea del mismo developer (otro cliente suyo)


# ── Firma ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_firma_valida_y_rechaza_alteraciones():
    s = firma.secreto_destino(MAESTRA, "dest-1", 1)
    assert s.startswith("whsec_") and s == firma.secreto_destino(MAESTRA, "dest-1", 1)
    assert s != firma.secreto_destino(MAESTRA, "dest-1", 2)   # rotar = otro secreto
    ts, cuerpo = int(time.time()), b'{"a":1}'
    f = firma.firmar(s, ts, cuerpo)
    assert firma.firma_valida(s, str(ts), cuerpo, f)
    assert not firma.firma_valida(s, str(ts), b'{"a":2}', f)
    assert not firma.firma_valida("whsec_otro", str(ts), cuerpo, f)
    assert not firma.firma_valida(s, str(ts - 3600), cuerpo, firma.firmar(s, ts - 3600, cuerpo))   # repetición


# ── Eventos ─────────────────────────────────────────────────────────────────────────────────────────────────

def _evento_meta(campo="messages", **valor):
    return {"entry": [{"changes": [{"field": campo, "value": {
        "metadata": {"phone_number_id": PN, "display_phone_number": "+56 9 1111 1111"}, **valor}}]}]}


def test_eventos_mensaje_estado_y_eco():
    ev = _evento_meta(contacts=[{"wa_id": "569", "profile": {"name": "Carolina"}}],
                      messages=[{"id": "w1", "from": "569", "timestamp": "1764770700", "type": "text",
                                 "text": {"body": "hola"}},
                                {"id": "w2", "from": "569", "type": "image", "image": {"id": "M1", "caption": "foto"}}],
                      statuses=[{"id": "w0", "status": "read", "recipient_id": "569"}])
    salida = eventos_para_developer(ev)
    tipos = [e["evento"] for _, e in salida]
    assert tipos == ["mensaje.recibido", "mensaje.recibido", "mensaje.estado"]
    r = salida[0][1]
    assert (r["contacto"], r["mensaje"]["texto"], r["fecha"]) == (
        {"telefono": "569", "nombre": "Carolina"}, "hola", "2025-12-03T14:05:00Z")
    assert salida[1][1]["mensaje"]["media_id"] == "M1"
    assert salida[2][1]["estado"]["estado"] == "read"
    assert r["evento_id"] == eventos_para_developer(ev)[0][1]["evento_id"]   # estable: permite deduplicar
    eco = eventos_para_developer(_evento_meta("smb_message_echoes", message_echoes=[
        {"id": "e1", "to": "569", "type": "text", "text": {"body": "te respondo yo"}}]))
    assert eco[0][1]["evento"] == "mensaje.enviado_desde_app"


# ── Entorno de la API ───────────────────────────────────────────────────────────────────────────────────────

class LlavesFalsas:
    def __init__(self):
        self.creadas = []

    async def resolver(self, hash_):
        tabla = {llaves.hash_llave(LLAVE_LIVE): llaves.Llave("k1", 4, llaves.SCOPES, "live"),
                 llaves.hash_llave(LLAVE_TEST): llaves.Llave("k2", 4, llaves.SCOPES, "test"),
                 llaves.hash_llave(LLAVE_SOLO_MEDIA): llaves.Llave("k3", 4, ("media:read",), "live")}
        return tabla.get(hash_)

    async def crear(self, tenant_id, nombre, prefijo, hash_, modo):
        self.creadas.append((tenant_id, prefijo, hash_, modo))
        return "nueva"

    async def listar(self, tenant_id):
        return [{"id": "k1", "prefijo": "cbr_live_aaaa…", "tenant": tenant_id}] if tenant_id == 4 else []

    async def revocar(self, tenant_id, id_):
        return tenant_id == 4 and id_ == "k1"


class MensajesFalsos:
    def __init__(self):
        self.lineas_por_tenant = {4: {PN: "webhook", PN_AGENTE: "codigo", PN_OTRO_CLIENTE: "webhook"},
                                  9: {PN_AJENO: "webhook"}}
        self.ultimo: datetime | None = datetime.now(UTC) - timedelta(hours=1)   # último entrante en la línea PN
        self.salientes = []

    async def motor_linea(self, tenant_id, pnid):
        return self.lineas_por_tenant.get(tenant_id, {}).get(pnid)

    async def lineas(self, tenant_id):
        return [{"phone_number_id": p, "motor": m} for p, m in self.lineas_por_tenant.get(tenant_id, {}).items()]

    async def ultimo_entrante(self, tenant_id, pnid, tel):
        return self.ultimo if pnid == PN else None   # la ventana es por línea

    async def registrar_evento(self, *a):
        pass

    async def guardar_saliente(self, tenant_id, pnid, tel, texto, tipo, mid, metrica):
        self.salientes.append((tenant_id, pnid, tel, texto, mid, metrica))


class BajasFalsas:
    def __init__(self):
        self.filas: dict[tuple[int, str, str], str] = {}   # (tenant, línea, teléfono) → origen

    async def esta_de_baja(self, tenant_id, pnid, tel):
        return (tenant_id, pnid, bajas.telefono_limpio(tel)) in self.filas

    async def registrar(self, tenant_id, pnid, tel, origen, texto=""):
        clave = (tenant_id, pnid, bajas.telefono_limpio(tel))
        if clave in self.filas:
            return False
        self.filas[clave] = origen
        return True

    async def quitar(self, tenant_id, pnid, tel):
        return self.filas.pop((tenant_id, pnid, bajas.telefono_limpio(tel)), None) is not None

    async def listar(self, tenant_id, pnid):
        return [{"linea": p, "telefono": t, "origen": o, "fecha": "2026-12-16T00:00:00Z"}
                for (te, p, t), o in self.filas.items() if te == tenant_id and (pnid is None or p == pnid)]


class DestinosFalsos:
    """Destinos por (empresa, línea); línea None = el webhook de la cuenta."""
    def __init__(self, activo=True, url="https://dev.example.com/hook"):
        self.tabla = {(4, PN): entregas.Destino("dest-1", 4, PN, url, 1, entregas_tipos(), activo)}
        self.registros, self.fallas = [], 0

    async def obtener(self, tenant_id, pnid):
        return self.tabla.get((tenant_id, pnid))

    async def para_entrega(self, tenant_id, pnid):
        return self.tabla.get((tenant_id, pnid)) or self.tabla.get((tenant_id, None))

    async def guardar(self, tenant_id, pnid, url):
        id_ = "dest-1" if pnid == PN else f"dest-{pnid or 'cuenta'}"
        self.tabla[(tenant_id, pnid)] = entregas.Destino(id_, tenant_id, pnid, url, 1, entregas_tipos(), True)
        return self.tabla[(tenant_id, pnid)]

    async def rotar(self, tenant_id, pnid):
        d = self.tabla.get((tenant_id, pnid))
        if d is None:
            return None
        self.tabla[(tenant_id, pnid)] = entregas.Destino(d.id, d.tenant_id, d.phone_number_id, d.url,
                                                         d.version_secreto + 1, d.eventos, d.activo)
        return self.tabla[(tenant_id, pnid)]

    async def registrar(self, destino, evento, intento, estado, status, ms, error):
        self.registros.append((intento, estado, status))

    async def marcar_ok(self, destino):
        self.fallas = 0

    async def marcar_falla(self, destino, maximo):
        self.fallas += 1
        return self.fallas < maximo

    async def listar(self, tenant_id, limite, pnid=None):
        return [{"intento": i, "estado": e} for i, e, _ in self.registros][:limite]


class CuentasFalsas:
    """Estado de la cuenta (prueba gratis) por empresa; sin fila = cuenta activa."""
    def __init__(self):
        self.tabla = {}

    async def obtener(self, tenant_id):
        return self.tabla.get(tenant_id, cuenta.Cuenta())

    async def guardar(self, tenant_id, nombre, prueba_hasta, max_lineas):
        previa = self.tabla.get(tenant_id, cuenta.Cuenta())
        self.tabla[tenant_id] = cuenta.Cuenta(prueba_hasta, max_lineas, previa.lineas, previa.enviados_prueba)


class ConsumoFalso:
    """Enviados del mes por número (sin fila = 0), avisos ya dados y correos guardados."""
    def __init__(self):
        self.enviados = {}
        self.avisos = set()
        self.correos = {}

    async def enviados_mes(self, tenant_id, pnid, mes):
        return self.enviados.get((tenant_id, pnid), 0)

    async def registrar_aviso(self, tenant_id, pnid, mes, nivel, enviados):
        clave = (tenant_id, pnid, mes, nivel)
        if clave in self.avisos:
            return False
        self.avisos.add(clave)
        return True

    async def contacto(self, tenant_id, pnid):
        return consumo.Contacto("Agencia Uno", self.correos.get(tenant_id), "Ferretería Los Andes", "+56 9 1111 2222")

    async def guardar_correo(self, tenant_id, correo):
        self.correos[tenant_id] = correo


class ClientesFalsos:
    """Clientes por empresa; filtra por empresa como el SQL real."""
    def __init__(self):
        self.tabla, self.enlaces, self.n = {}, [], 0

    def _vista(self, c):
        return {**c, "estado": "conectado" if c.get("linea") else "pendiente"}

    async def crear(self, tenant_id, nombre, id_externo):
        for c in self.tabla.values():
            if c["empresa"] == tenant_id and id_externo and c["id_externo"] == id_externo:
                return self._vista(c), False
        self.n += 1
        id_ = f"00000000-0000-0000-0000-{self.n:012d}"
        self.tabla[id_] = {"id": id_, "empresa": tenant_id, "nombre": nombre, "id_externo": id_externo, "linea": None}
        return self._vista(self.tabla[id_]), True

    async def obtener(self, tenant_id, id_):
        c = self.tabla.get(id_)
        return self._vista(c) if c and c["empresa"] == tenant_id else None

    async def listar(self, tenant_id, id_externo, limite):
        return [self._vista(c) for c in self.tabla.values()
                if c["empresa"] == tenant_id and (id_externo is None or c["id_externo"] == id_externo)][:limite]

    async def crear_enlace(self, tenant_id, id_, hash_, nombre_cliente):
        self.enlaces.append((tenant_id, id_, hash_, nombre_cliente))
        return datetime.now(UTC) + timedelta(days=7)


def entregas_tipos():
    return ("mensaje.recibido", "mensaje.estado", "mensaje.enviado_desde_app", "cliente.conectado")


class WhatsAppFalso:
    def __init__(self, simular, status=200, datos=None):
        self.ensayo, self.status, self.datos, self.enviados = simular, status, datos, []

    async def enviar_y_responder(self, pnid, cuerpo):
        self.enviados.append((pnid, cuerpo))
        if self.ensayo:
            return 200, {"messages": [{"id": "wamid.SIMULADO.1"}]}
        return self.status, self.datos or {"messages": [{"id": "wamid.REAL"}]}


async def url_ok(url):
    return None


@pytest.fixture
def entorno(monkeypatch):
    monkeypatch.setattr(entregas, "problema_url", url_ok)

    def armar(limite=60, meta_status=200, meta_datos=None, http=None):
        app = main.create_app()
        servidor = fakeredis.FakeServer()
        app.state.redis = fakeredis.FakeAsyncRedis(server=servidor)
        ajustes = Settings(admin_clave="adm", firma_maestra=MAESTRA, limite_api_minuto=limite, meta_token="tok")
        estado = SimpleNamespace(llaves=LlavesFalsas(), msj=MensajesFalsos(), destinos=DestinosFalsos(),
                                 cli=ClientesFalsos(), cuentas=CuentasFalsas(), consumo=ConsumoFalso(), correos=[],
                                 bajas=BajasFalsas(),
                                 clientes=[], redis=fakeredis.FakeRedis(server=servidor))

        def crear(simular):
            c = WhatsAppFalso(simular, meta_status, meta_datos)
            estado.clientes.append(c)
            return c

        app.dependency_overrides[get_settings] = lambda: ajustes
        app.dependency_overrides[llaves.get_repo_llaves] = lambda: estado.llaves
        app.dependency_overrides[mensajes.get_repo_mensajes] = lambda: estado.msj
        app.dependency_overrides[api.get_repo_destinos] = lambda: estado.destinos
        app.dependency_overrides[api.get_cliente_whatsapp] = lambda: crear
        app.dependency_overrides[clientes.get_repo_clientes] = lambda: estado.cli
        app.dependency_overrides[cuenta.get_repo_cuenta] = lambda: estado.cuentas
        app.dependency_overrides[consumo.get_repo_consumo] = lambda: estado.consumo
        app.dependency_overrides[bajas.get_repo_bajas] = lambda: estado.bajas

        async def correo(para, asunto, cuerpo):
            estado.correos.append((para, asunto, cuerpo))
            return True
        app.dependency_overrides[api.get_correo] = lambda: correo

        async def bajar(media_id):
            from cadabra.messaging.media import Archivo
            return Archivo(b"JPEG", "image/jpeg")
        app.dependency_overrides[api.get_descargador] = lambda: bajar
        return TestClient(app), estado
    return armar


def _auth(llave=LLAVE_LIVE):
    return {"Authorization": f"Bearer {llave}"}


TEXTO = {"linea": PN, "para": "56912345678", "tipo": "texto", "texto": "hola"}


# ── API keys ────────────────────────────────────────────────────────────────────────────────────────────────

def test_ping_con_y_sin_llave(entorno):
    c, _ = entorno()
    assert c.get("/v1/ping").status_code == 401
    assert c.get("/v1/ping", headers=_auth("cbr_live_noexiste")).json()["detail"]["error"] == "llave_invalida"
    r = c.get("/v1/ping", headers=_auth()).json()
    assert r["ok"] and r["empresa"] == 4 and {x["phone_number_id"] for x in r["lineas"]} == {PN, PN_AGENTE, PN_OTRO_CLIENTE}


def test_estado_lineas_usa_el_tenant_de_la_llave(entorno):
    pedidos = []

    class RepoTablero:
        async def tablero(self, tenant_id, limite_historial=100):
            pedidos.append(tenant_id)
            return {"resumen": {"operativo": 1}, "lineas": [{"phone_number_id": PN, "estado": "operativo"}]}

    c, _ = entorno()
    c.app.dependency_overrides[api.get_repo_salud] = lambda: RepoTablero()
    assert c.get("/v1/lineas/estado").status_code == 401
    assert c.get("/v1/lineas/estado", headers=_auth()).json()["resumen"] == {"operativo": 1}
    assert c.get(f"/v1/lineas/estado?linea={PN}", headers=_auth()).json()["linea"]["estado"] == "operativo"
    r = c.get("/v1/lineas/estado?linea=999", headers=_auth())
    assert r.status_code == 404 and r.json()["detail"]["error"] == "linea_no_encontrada"
    assert pedidos == [4, 4, 4]          # siempre la empresa de la llave, nunca una pedida por el cliente


def test_scope_y_limite_por_minuto(entorno):
    c, _ = entorno(limite=2)
    assert c.post("/v1/messages", json=TEXTO, headers=_auth(LLAVE_SOLO_MEDIA)).status_code == 403
    c2, _ = entorno(limite=2)
    codigos = [c2.get("/v1/ping", headers=_auth()).status_code for _ in range(3)]
    assert codigos == [200, 200, 429]


def test_admin_crea_llave_y_solo_guarda_el_hash(entorno):
    c, e = entorno()
    assert c.post("/v1/admin/api-keys", json={"empresa": 4, "nombre": "n8n"}).status_code == 401
    r = c.post("/v1/admin/api-keys", json={"empresa": 4, "nombre": "n8n", "modo": "test"},
               headers={"X-Cadabra-Admin": "adm"}).json()
    assert r["llave"].startswith("cbr_test_")
    [(tenant, prefijo, hash_, modo)] = e.llaves.creadas
    assert (tenant, modo, hash_) == (4, "test", llaves.hash_llave(r["llave"])) and r["llave"] not in prefijo


# ── /v1/messages ────────────────────────────────────────────────────────────────────────────────────────────

def test_envia_texto_y_queda_en_historial(entorno):
    c, e = entorno()
    r = c.post("/v1/messages", json=TEXTO, headers=_auth()).json()
    assert (r["mensaje_id"], r["simulado"]) == ("wamid.REAL", False)
    [(pnid, cuerpo)] = e.clientes[0].enviados
    assert pnid == PN and cuerpo["text"]["body"] == "hola" and cuerpo["to"] == "56912345678"
    assert e.msj.salientes == [(4, PN, "56912345678", "hola", "wamid.REAL", "api_mensaje")]


def test_ventana_de_24h_es_por_linea(entorno):
    """El contacto le escribió al cliente A (PN): eso no abre la ventana del cliente B del mismo developer."""
    c, _e = entorno()
    r = c.post("/v1/messages", json={**TEXTO, "linea": PN_OTRO_CLIENTE}, headers=_auth())
    assert r.status_code == 422 and r.json()["detail"]["error"] == "fuera_de_ventana"
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200


def test_llave_test_simula_y_no_guarda(entorno):
    c, e = entorno()
    r = c.post("/v1/messages", json=TEXTO, headers=_auth(LLAVE_TEST)).json()
    assert r["simulado"] is True and e.clientes[0].ensayo is True and e.msj.salientes == []


def test_linea_de_otra_empresa_o_del_agente_no_se_puede_usar(entorno):
    c, e = entorno()
    r = c.post("/v1/messages", json={**TEXTO, "linea": PN_AJENO}, headers=_auth())
    assert r.status_code == 404
    r = c.post("/v1/messages", json={**TEXTO, "linea": PN_AGENTE}, headers=_auth())
    assert r.status_code == 409   # línea atendida por el agente Cadabra: el developer no la toca
    assert e.clientes == []


def test_fuera_de_24h_solo_plantillas(entorno):
    c, e = entorno()
    e.msj.ultimo = datetime.now(UTC) - timedelta(hours=25)
    r = c.post("/v1/messages", json=TEXTO, headers=_auth())
    assert r.status_code == 422 and r.json()["detail"]["error"] == "fuera_de_ventana"
    e.msj.ultimo = None
    plantilla = {"linea": PN, "para": "56912345678", "tipo": "plantilla",
                 "plantilla": {"nombre": "bienvenida", "variables": ["Ana"]}}
    assert c.post("/v1/messages", json=plantilla, headers=_auth()).status_code == 200
    cuerpo = e.clientes[0].enviados[0][1]
    assert cuerpo["template"]["components"][0]["parameters"] == [{"type": "text", "text": "Ana"}]


def test_validacion_por_tipo_y_rechazo_de_meta(entorno):
    c, _ = entorno()
    assert c.post("/v1/messages", json={**TEXTO, "tipo": "botones"}, headers=_auth()).status_code == 422
    c2, _ = entorno(meta_status=400, meta_datos={"error": {"message": "Invalid parameter", "code": 100}})
    r = c2.post("/v1/messages", json=TEXTO, headers=_auth())
    d = r.json()["detail"]
    assert r.status_code == 502 and d["meta_codigo"] == 100 and "Invalid parameter" in d["mensaje"]


def test_cuerpos_meta_de_cada_tipo():
    def m(**k):
        return mensajes.cuerpo_meta(mensajes.Mensaje(linea=PN, para="56912345678", **k))
    assert m(tipo="imagen", url="https://x.cl/a.jpg", texto="mira")["image"] == {"link": "https://x.cl/a.jpg",
                                                                                   "caption": "mira"}
    assert m(tipo="documento", url="https://x.cl/a.pdf", nombre_archivo="a.pdf")["document"]["filename"] == "a.pdf"
    b = m(tipo="botones", texto="¿Sí?", botones=[{"id": "si", "titulo": "Sí"}])["interactive"]
    assert b["action"]["buttons"][0]["reply"] == {"id": "si", "title": "Sí"}


# ── Medios ──────────────────────────────────────────────────────────────────────────────────────────────────

def test_media_solo_de_la_propia_empresa(entorno):
    c, e = entorno()
    assert c.get("/v1/media/M1", headers=_auth()).status_code == 404
    e.redis.set(
        mensajes.clave_media("M1"), "9")
    assert c.get("/v1/media/M1", headers=_auth()).status_code == 404   # es de la empresa 9
    e.redis.set(
        mensajes.clave_media("M2"), "4")
    r = c.get("/v1/media/M2", headers=_auth())
    assert r.status_code == 200 and r.content == b"JPEG" and r.headers["content-type"] == "image/jpeg"
    assert r.headers["x-content-type-options"] == "nosniff" and r.headers["content-disposition"] == "attachment"


# ── Entregas ────────────────────────────────────────────────────────────────────────────────────────────────

def _http(status, capturar=None):
    def manejar(req):
        if capturar is not None:
            capturar.append(req)
        return httpx.Response(status)
    return httpx.AsyncClient(transport=httpx.MockTransport(manejar))


async def test_entrega_firmada_que_el_developer_puede_verificar(monkeypatch):
    monkeypatch.setattr(entregas, "problema_url", url_ok)
    repo, pedidos, agenda = DestinosFalsos(), [], []
    ev = evento_de_prueba(PN)

    async def programar(espera, trabajo):
        agenda.append(espera)
    r = await entregas.entregar(4, PN, ev, 1, repo, MAESTRA, 5, 20, programar, _http(200, pedidos))
    assert r.ok and repo.registros == [(1, "ok", 200)] and agenda == []
    req = pedidos[0]
    secreto = firma.secreto_destino(MAESTRA, "dest-1", 1)
    assert firma.firma_valida(secreto, req.headers["X-Cadabra-Timestamp"], req.content, req.headers["X-Cadabra-Firma"])
    assert req.headers["X-Cadabra-Evento-Id"] == ev["evento_id"]


async def test_reintentos_y_estado_fallido(monkeypatch):
    monkeypatch.setattr(entregas, "problema_url", url_ok)
    repo, agenda = DestinosFalsos(), []

    async def programar(espera, trabajo):
        agenda.append((espera, trabajo["intento"]))
    await entregas.entregar(4, PN, evento_de_prueba(PN), 1, repo, MAESTRA, 5, 20, programar, _http(500))
    assert agenda == [(30, 2)] and repo.registros[-1] == (1, "error", 500)
    ultimo = len(entregas.REINTENTOS) + 1
    await entregas.entregar(4, PN, evento_de_prueba(PN), ultimo, repo, MAESTRA, 5, 20, programar, _http(500))
    assert repo.registros[-1] == (ultimo, "fallido", 500) and len(agenda) == 1   # sin más reintentos


async def test_destino_se_pausa_tras_fallas_seguidas(monkeypatch):
    monkeypatch.setattr(entregas, "problema_url", url_ok)
    repo, agenda = DestinosFalsos(), []

    async def programar(espera, trabajo):
        agenda.append(espera)
    repo.fallas = 19
    await entregas.entregar(4, PN, evento_de_prueba(PN), 1, repo, MAESTRA, 5, 20, programar, _http(503))
    assert agenda == []   # pausado: no se agenda reintento


async def test_url_privada_no_se_llama():
    for url in ("http://dev.example.com/h", "https://127.0.0.1/h", "https://user:clave@example.com/h"):
        assert await entregas.problema_url(url)


async def test_reintentos_en_redis_se_toman_una_sola_vez():
    redis = fakeredis.FakeAsyncRedis()
    await entregas.programar_en_redis(redis, 30, {"tenant_id": 4, "pnid": PN, "evento": {}, "intento": 2})
    assert await entregas.reintentos_vencidos(redis) == []
    vencidos = await entregas.reintentos_vencidos(redis, ahora=time.time() + 31)
    assert [t["intento"] for t in vencidos] == [2]
    assert await entregas.reintentos_vencidos(redis, ahora=time.time() + 31) == []


def test_prueba_de_webhook_desde_la_api(entorno, monkeypatch):
    c, _e = entorno()
    pedidos = []
    original = entregas.enviar

    async def enviar(destino, evento, maestra, timeout, http=None):
        return await original(destino, evento, maestra, timeout, _http(200, pedidos))
    monkeypatch.setattr(entregas, "enviar", enviar)
    r = c.post(f"/v1/lineas/{PN}/webhook/prueba", headers=_auth()).json()
    assert r["ok"] and json.loads(pedidos[0].content)["prueba"] is True
    v1 = c.put(f"/v1/lineas/{PN}/webhook", json={"url": "https://dev.example.com/otro"}, headers=_auth()).json()
    v2 = c.post(f"/v1/lineas/{PN}/webhook/rotar-secreto", headers=_auth()).json()
    assert v1["secreto"] != v2["secreto"] and v1["url"] == "https://dev.example.com/otro"
    assert c.put(f"/v1/lineas/{PN_AJENO}/webhook", json={"url": "https://x.example.com/h"},
                 headers=_auth()).status_code == 404


# ── Entrada: no-regresión de las líneas del agente ──────────────────────────────────────────────────────────

def _sesion_falsa(motores):
    class Res:
        def __init__(self, fila):
            self.fila = fila

        def first(self):
            return self.fila

    class Sesion:
        async def execute(self, _sql, params):
            m = motores.get(params.get("pnid"))
            return Res(SimpleNamespace(tenant_id=4, motor=m) if m else None)

    @asynccontextmanager
    async def fabrica():
        yield Sesion()
    return fabrica


async def test_linea_webhook_va_al_developer_y_no_al_agente(monkeypatch):
    monkeypatch.setattr(entrada, "sesion_sin_tenant", _sesion_falsa({PN: "webhook"}))
    entregados, registrados, turnos = [], [], []

    async def agendar(*a):
        turnos.append(a)

    async def entregar(t, p, ev):
        entregados.append(ev["evento"])

    async def registrar(tenant, pnid, ev):
        registrados.append((tenant, pnid, ev["evento"]))
    dep = entrada.Dependencias(buzon=None, redis=fakeredis.FakeAsyncRedis(), settings=Settings(modo_ensayo=True),
                               whatsapp=None, n8n=None, agendar_turno=agendar, leer_medio=None,
                               entregar_a_developer=entregar, registrar_developer=registrar)
    ev = _evento_meta(messages=[{"id": "w1", "from": "569", "type": "image", "image": {"id": "M9"}}],
                      statuses=[{"id": "wamid.X", "status": "delivered", "recipient_id": "569"}])
    await entrada.procesar_evento(ev, dep)
    assert entregados == ["mensaje.recibido", "mensaje.estado"] and turnos == []
    assert registrados == [(4, PN, "mensaje.recibido"), (4, PN, "mensaje.estado")]   # historial de ESA línea
    assert await mensajes.media_de(dep.redis, "M9") == 4


async def test_linea_del_agente_no_se_entrega_a_developers(monkeypatch):
    monkeypatch.setattr(entrada, "sesion_sin_tenant", _sesion_falsa({PN: "codigo"}))
    entregados = []

    async def entregar(t, p, ev):
        entregados.append(ev)
    dep = entrada.Dependencias(buzon=None, redis=None, settings=Settings(modo_ensayo=True), whatsapp=None, n8n=None,
                               agendar_turno=None, leer_medio=None, entregar_a_developer=entregar)
    assert await entrada.lineas_webhook(_evento_meta(messages=[{"id": "w1", "from": "569", "type": "text",
                                                                  "text": {"body": "hola"}}]), dep) == set()
    assert entregados == []


async def test_avisos_repetidos_de_meta_se_entregan_una_vez(monkeypatch):
    monkeypatch.setattr(entrada, "sesion_sin_tenant", _sesion_falsa({PN: "webhook"}))
    entregados, registrados = [], []

    async def entregar(t, p, ev):
        entregados.append(ev["estado"]["estado"])

    async def registrar(t, p, ev):
        registrados.append(ev["evento"])
    dep = entrada.Dependencias(buzon=None, redis=fakeredis.FakeAsyncRedis(), settings=Settings(modo_ensayo=True),
                               whatsapp=None, n8n=None, agendar_turno=None, leer_medio=None,
                               entregar_a_developer=entregar, registrar_developer=registrar)

    def estado(s):
        return _evento_meta(statuses=[{"id": "wamid.X", "status": s, "recipient_id": "569"}])
    for s in ("sent", "delivered", "delivered", "read", "delivered"):   # lo que manda Meta en coexistencia
        await entrada.procesar_evento(estado(s), dep)
    assert entregados == ["sent", "delivered", "read"]
    assert len(registrados) == 3


async def test_si_redis_falla_el_aviso_se_entrega_igual():
    class RedisCaido:
        async def set(self, *a, **k):
            raise entrada.RedisError("caído")
    assert await entrada.primera_vez(RedisCaido(), PN, "evt_1") is True
    assert await entrada.primera_vez(None, PN, "evt_1") is True


# ── Administración desde el panel (X-Cadabra-Admin + empresa de la sesión) ─────────────────────────────────────

ADM = {"X-Cadabra-Admin": "adm"}


def test_admin_llaves_listar_y_revocar(entorno):
    c, _ = entorno()
    assert c.get("/v1/admin/empresas/4/api-keys").status_code == 401
    assert [k["id"] for k in c.get("/v1/admin/empresas/4/api-keys", headers=ADM).json()["llaves"]] == ["k1"]
    assert c.get("/v1/admin/empresas/9/api-keys", headers=ADM).json()["llaves"] == []
    assert c.delete("/v1/admin/empresas/9/api-keys/k1", headers=ADM).status_code == 404   # llave de otra empresa
    assert c.delete("/v1/admin/empresas/4/api-keys/k1", headers=ADM).json()["ok"] is True


def test_admin_webhook_por_empresa(entorno, monkeypatch):
    c, _ = entorno()
    assert c.get(f"/v1/admin/empresas/4/lineas/{PN}/webhook").status_code == 401
    w = c.get(f"/v1/admin/empresas/4/lineas/{PN}/webhook", headers=ADM).json()["webhook"]
    assert w["url"] == "https://dev.example.com/hook" and w["secreto"].startswith("whsec_")
    assert c.get(f"/v1/admin/empresas/9/lineas/{PN}/webhook", headers=ADM).json()["webhook"] is None
    r = c.put(f"/v1/admin/empresas/9/lineas/{PN}/webhook", json={"url": "https://x.example.com/h"}, headers=ADM)
    assert r.status_code == 404   # la línea no es de la empresa 9
    r = c.put(f"/v1/admin/empresas/4/lineas/{PN}/webhook", json={"url": "https://nuevo.example.com/h"}, headers=ADM)
    assert r.json()["url"] == "https://nuevo.example.com/h"
    pedidos = []
    original = entregas.enviar

    async def enviar(destino, evento, maestra, timeout, http=None):
        return await original(destino, evento, maestra, timeout, _http(200, pedidos))
    monkeypatch.setattr(entregas, "enviar", enviar)
    assert c.post(f"/v1/admin/empresas/4/lineas/{PN}/webhook/prueba", headers=ADM).json()["ok"] is True
    assert c.get("/v1/admin/empresas/4/webhook/entregas", headers=ADM).json()["entregas"][0]["estado"] == "ok"



# ── Clientes por API y webhook de la cuenta ──────────────────────────────────────────────────────────────────

def test_crear_cliente_es_idempotente_por_id_externo(entorno):
    c, _ = entorno()
    r = c.post("/v1/clientes", json={"nombre": "Acme", "id_externo": "acme-123"}, headers=_auth())
    assert r.status_code == 201 and r.json()["creado"] is True
    cliente = r.json()["cliente"]
    assert (cliente["nombre"], cliente["id_externo"], cliente["estado"]) == ("Acme", "acme-123", "pendiente")
    r = c.post("/v1/clientes", json={"nombre": "Acme SpA", "id_externo": "acme-123"}, headers=_auth())
    assert r.status_code == 200 and r.json()["cliente"]["id"] == cliente["id"]   # no duplica
    assert c.get("/v1/clientes", params={"id_externo": "acme-123"}, headers=_auth()).json()["clientes"] == [cliente]
    assert c.get(f"/v1/clientes/{cliente['id']}", headers=_auth()).json()["cliente"] == cliente


def test_clientes_validan_permiso_datos_y_empresa(entorno):
    c, estado = entorno()
    assert c.post("/v1/clientes", json={"nombre": "Acme"}, headers=_auth(LLAVE_SOLO_MEDIA)).status_code == 403
    assert c.post("/v1/clientes", json={"nombre": "", "id_externo": "x"}, headers=_auth()).status_code == 422
    assert c.post("/v1/clientes", json={"nombre": "A", "id_externo": "con espacio"}, headers=_auth()).status_code == 422
    assert c.get("/v1/clientes/no-es-uuid", headers=_auth()).status_code == 404
    estado.cli.tabla["X"] = {"id": "X", "empresa": 9, "nombre": "Ajeno", "id_externo": None, "linea": None}
    assert c.get("/v1/clientes", headers=_auth()).json()["clientes"] == []   # no ve clientes de otra empresa


def test_enlace_para_que_el_cliente_conecte_su_whatsapp(entorno):
    c, estado = entorno()
    id_ = c.post("/v1/clientes", json={"nombre": "Acme"}, headers=_auth()).json()["cliente"]["id"]
    r = c.post(f"/v1/clientes/{id_}/enlace", headers=_auth())
    assert r.status_code == 200
    url = r.json()["url"]
    assert url.startswith("https://agente.appcadabra.cl/crm/conectar/")
    token = url.rsplit("/", 1)[1]
    [(tenant, cliente_id, hash_, nombre)] = estado.cli.enlaces
    assert (tenant, cliente_id, nombre) == (4, id_, "Acme")
    assert hash_ == hashlib.sha256(token.encode()).hexdigest()   # se guarda solo el hash
    assert re.fullmatch(r"[A-Za-z0-9_-]{20,64}", token)          # el formato que acepta la página del panel
    estado.cli.tabla[id_]["linea"] = {"phone_number_id": PN, "numero": "+56 9"}
    assert c.post(f"/v1/clientes/{id_}/enlace", headers=_auth()).status_code == 409
    assert c.post("/v1/clientes/00000000-0000-0000-0000-000000000999/enlace", headers=_auth()).status_code == 404


def test_webhook_de_la_cuenta(entorno):
    c, _ = entorno()
    assert c.get("/v1/webhook", headers=_auth()).json()["webhook"] is None
    w = c.put("/v1/webhook", json={"url": "https://cuenta.example.com/h"}, headers=_auth()).json()
    assert w["cuenta"] is True and w["phone_number_id"] is None and w["secreto"].startswith("whsec_")
    assert w["secreto"] != c.post("/v1/webhook/rotar-secreto", headers=_auth()).json()["secreto"]
    assert c.get("/v1/admin/empresas/4/webhook", headers=ADM).json()["webhook"]["url"] == "https://cuenta.example.com/h"
    assert c.get("/v1/admin/empresas/9/webhook", headers=ADM).json()["webhook"] is None


async def test_linea_sin_url_propia_usa_el_webhook_de_la_cuenta(monkeypatch):
    monkeypatch.setattr(entregas, "problema_url", url_ok)
    repo, pedidos = DestinosFalsos(), []
    await repo.guardar(4, None, "https://cuenta.example.com/h")

    async def nada(*a):
        return None
    for pnid in (PN_OTRO_CLIENTE, PN):
        await entregas.entregar(4, pnid, evento_de_prueba(pnid), 1, repo, MAESTRA, 5, 20, nada, _http(200, pedidos))
    assert [str(p.url) for p in pedidos] == ["https://cuenta.example.com/h", "https://dev.example.com/hook"]


# ── Prueba gratis (14 días, 1 número) ───────────────────────────────────────────────────────────────────────────

def test_cuenta_estados_y_dias_restantes():
    ahora = datetime(2026, 12, 5, 12, tzinfo=UTC)
    assert cuenta.vista(cuenta.Cuenta(), ahora)["estado"] == "activa"
    v = cuenta.vista(cuenta.Cuenta(cuenta.fin_de_prueba(ahora), 1, 0), ahora)
    assert (v["estado"], v["dias_restantes"], v["puede_conectar"]) == ("prueba", 14, True)
    lleno = cuenta.Cuenta(ahora + timedelta(hours=3), 1, 1)
    assert cuenta.vista(lleno, ahora)["dias_restantes"] == 1 and not lleno.puede_conectar(ahora)
    vencida = cuenta.Cuenta(ahora - timedelta(seconds=1), 1, 0)
    assert vencida.estado(ahora) == "vencida" and not vencida.puede_conectar(ahora)


def test_admin_inicia_y_termina_la_prueba(entorno):
    c, _ = entorno()
    assert c.put("/v1/admin/empresas/4/cuenta", json={"prueba": True}).status_code == 401   # sin clave admin
    r = c.put("/v1/admin/empresas/4/cuenta", json={"prueba": True, "nombre": "Dev"}, headers=ADM).json()["cuenta"]
    assert (r["estado"], r["dias_restantes"], r["max_lineas"]) == ("prueba", 14, 1)
    assert c.get("/v1/ping", headers=_auth()).json()["cuenta"]["estado"] == "prueba"
    r = c.put("/v1/admin/empresas/4/cuenta", json={"prueba": False}, headers=ADM).json()["cuenta"]
    assert (r["estado"], r["max_lineas"]) == ("activa", None)


def test_prueba_vencida_bloquea_envios_clientes_y_enlaces(entorno):
    c, estado = entorno()
    id_ = c.post("/v1/clientes", json={"nombre": "Acme"}, headers=_auth()).json()["cliente"]["id"]
    estado.cuentas.tabla[4] = cuenta.Cuenta(datetime.now(UTC) - timedelta(minutes=1), 1, 0)
    for r in (c.post("/v1/messages", json=TEXTO, headers=_auth()),
              c.post("/v1/clientes", json={"nombre": "Otro"}, headers=_auth()),
              c.post(f"/v1/clientes/{id_}/enlace", headers=_auth())):
        assert r.status_code == 402 and r.json()["detail"]["error"] == "prueba_vencida"
    assert estado.clientes == []                                   # no llegó a llamar a WhatsApp
    assert c.get("/v1/ping", headers=_auth()).json()["cuenta"]["estado"] == "vencida"   # el ping sigue respondiendo


def test_prueba_con_un_numero_no_da_enlace_para_un_segundo(entorno):
    c, estado = entorno()
    id_ = c.post("/v1/clientes", json={"nombre": "Segundo"}, headers=_auth()).json()["cliente"]["id"]
    estado.cuentas.tabla[4] = cuenta.Cuenta(datetime.now(UTC) + timedelta(days=10), 1, 1)
    r = c.post(f"/v1/clientes/{id_}/enlace", headers=_auth())
    assert r.status_code == 409 and r.json()["detail"]["error"] == "limite_numeros"
    estado.cuentas.tabla[4] = cuenta.Cuenta(datetime.now(UTC) + timedelta(days=10), 1, 0)
    assert c.post(f"/v1/clientes/{id_}/enlace", headers=_auth()).status_code == 200


def test_prueba_con_1000_enviados_no_envia_mas_pero_la_llave_test_si(entorno):
    c, estado = entorno()
    hasta = datetime.now(UTC) + timedelta(days=10)
    estado.cuentas.tabla[4] = cuenta.Cuenta(hasta, 1, 1, cuenta.MENSAJES_PRUEBA - 1)
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200          # el 1.000 aún pasa
    estado.cuentas.tabla[4] = cuenta.Cuenta(hasta, 1, 1, cuenta.MENSAJES_PRUEBA)
    r = c.post("/v1/messages", json=TEXTO, headers=_auth())
    assert r.status_code == 402 and r.json()["detail"]["error"] == "limite_prueba"
    assert c.post("/v1/messages", json=TEXTO, headers=_auth(LLAVE_TEST)).status_code == 200  # simulado: no cuenta
    v = c.get("/v1/ping", headers=_auth()).json()["cuenta"]
    assert (v["mensajes_prueba"], v["enviados_prueba"]) == (cuenta.MENSAJES_PRUEBA, cuenta.MENSAJES_PRUEBA)
    estado.cuentas.tabla[4] = cuenta.Cuenta(None, None, 1, 5000)                          # cuenta activa: sin tope
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200
    assert c.get("/v1/ping", headers=_auth()).json()["cuenta"]["mensajes_prueba"] is None


def test_niveles_de_consumo():
    assert consumo.nivel_alcanzado(3999) is None
    assert consumo.nivel_alcanzado(4000) == 80 and consumo.nivel_alcanzado(4999) == 80
    assert consumo.nivel_alcanzado(5000) == 100 and consumo.sin_mensajes(5000) and not consumo.sin_mensajes(4999)
    assert consumo.mes_actual(datetime(2026, 12, 1, 2, 0, tzinfo=UTC)) == "2026-11"   # 23:00 del 30-11 en Chile


def test_avisos_al_80_y_100_una_sola_vez_con_copia_a_cadabra(entorno):
    c, estado = entorno()
    estado.consumo.correos[4] = "dev@agencia.cl"
    estado.consumo.enviados[(4, PN)] = 3998
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200        # el 3.999: sin aviso
    assert estado.correos == []
    estado.consumo.enviados[(4, PN)] = 3999
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200        # el 4.000: aviso 80 %
    para = [x[0] for x in estado.correos]
    assert para == ["dev@agencia.cl", "contacto@cadabra.cl"]
    assert "80 %" in estado.correos[0][1] and "Ferretería Los Andes" in estado.correos[0][1]
    estado.consumo.enviados[(4, PN)] = 4000
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200        # el 4.001: no repite
    assert len(estado.correos) == 2
    estado.consumo.enviados[(4, PN)] = 4999
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200        # el 5.000 pasa y avisa 100 %
    assert len(estado.correos) == 4 and "5.000" in estado.correos[2][1]
    assert "bloqueado" in estado.correos[3][2]


def test_al_100_por_ciento_bloquea_ese_numero_hasta_el_mes_siguiente(entorno):
    c, estado = entorno()
    estado.consumo.enviados[(4, PN)] = consumo.MENSAJES_POR_NUMERO
    r = c.post("/v1/messages", json=TEXTO, headers=_auth())
    assert r.status_code == 402 and r.json()["detail"]["error"] == "limite_mensajes"
    assert estado.msj.salientes == [] and estado.clientes == []                    # no llegó a llamar a WhatsApp
    assert c.post("/v1/messages", json=TEXTO, headers=_auth(LLAVE_TEST)).status_code == 200   # llave test: no cuenta


def test_sin_correo_del_developer_solo_avisa_a_cadabra(entorno):
    c, estado = entorno()
    estado.consumo.enviados[(4, PN)] = 3999
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200
    assert [x[0] for x in estado.correos] == ["contacto@cadabra.cl"]
    assert "SIN CORREO" in estado.correos[0][2]


def test_en_prueba_no_aplica_el_tope_mensual(entorno):
    c, estado = entorno()
    estado.cuentas.tabla[4] = cuenta.Cuenta(datetime.now(UTC) + timedelta(days=10), 1, 1, 10)
    estado.consumo.enviados[(4, PN)] = consumo.MENSAJES_POR_NUMERO               # no se consulta en la prueba
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200
    assert estado.correos == []


def test_admin_guarda_el_correo_de_avisos(entorno):
    c, estado = entorno()
    r = c.put("/v1/admin/empresas/4/cuenta", json={"prueba": False, "correo": "Dev@Agencia.cl"},
              headers={"X-Cadabra-Admin": "adm"})
    assert r.status_code == 200 and estado.consumo.correos[4] == "dev@agencia.cl"
    r = c.put("/v1/admin/empresas/4/cuenta", json={"prueba": False, "correo": "no-es-correo"},
              headers={"X-Cadabra-Admin": "adm"})
    assert r.status_code == 422


# ── Errores de Meta traducidos (errores_meta.py) ────────────────────────────────────────────────────────────

def test_error_de_meta_conocido_se_traduce(entorno):
    c, _ = entorno(meta_status=400, meta_datos={"error": {"code": 131047, "message": "Re-engagement message"}})
    r = c.post("/v1/messages", json=TEXTO, headers=_auth())
    d = r.json()["detail"]
    assert r.status_code == 502 and d["error"] == "whatsapp_rechazo" and d["meta_codigo"] == 131047
    assert "24 horas" in d["mensaje"] and "plantilla" in d["que_hacer"]


def test_error_de_meta_desconocido_conserva_el_original(entorno):
    c, _ = entorno(meta_status=400, meta_datos={"error": {"code": 999999, "message": "Something odd",
                                                          "error_data": {"details": "Detalle de Meta"}}})
    d = c.post("/v1/messages", json=TEXTO, headers=_auth()).json()["detail"]
    assert d["meta_codigo"] == 999999 and "Detalle de Meta" in d["mensaje"] and d["que_hacer"]


def test_traducir_sin_codigo_no_falla():
    from cadabra.developers import errores_meta
    d = errores_meta.traducir(None, 500)
    assert d["meta_codigo"] is None and "estado 500" in d["mensaje"]
    assert errores_meta.traducir({"code": "131026"}, 400)["meta_codigo"] == 131026


# ── Baja (opt-out) de contactos ─────────────────────────────────────────────────────────────────────────────

PLANTILLA = {"linea": PN, "para": "56912345678", "tipo": "plantilla", "plantilla": {"nombre": "promo", "variables": []}}


def test_palabras_de_baja_y_alta():
    for t in ("BAJA", "baja.", "Stop", "¡No me escriban MÁS!", "  dar de baja  ", "Desuscribirme"):
        assert bajas.pedido_en(t) == "baja", t
    for t in ("ALTA", "start", "Quiero recibir mensajes"):
        assert bajas.pedido_en(t) == "alta", t
    # Frases que solo CONTIENEN la palabra no cuentan: es conversación, no un pedido.
    for t in ("quiero dar de baja mi pedido", "hola, stop de precios?", "", "baja " * 20, "bajar el precio"):
        assert bajas.pedido_en(t) is None, t


def test_plantilla_a_contacto_de_baja_se_rechaza_pero_la_respuesta_en_24h_si(entorno):
    c, e = entorno()
    e.bajas.filas[(4, PN, "56912345678")] = "mensaje"
    r = c.post("/v1/messages", json=PLANTILLA, headers=_auth())
    assert r.status_code == 409 and r.json()["detail"]["error"] == "contacto_dado_de_baja"
    r = c.post("/v1/messages", json=PLANTILLA, headers=_auth(LLAVE_TEST))
    assert r.status_code == 409   # también con la llave de prueba: así se nota antes de salir a producción
    assert e.clientes == []
    assert c.post("/v1/messages", json=TEXTO, headers=_auth()).status_code == 200   # él está conversando


def test_la_baja_es_por_linea_y_por_empresa(entorno):
    c, e = entorno()
    e.bajas.filas[(4, PN_OTRO_CLIENTE, "56912345678")] = "mensaje"   # se dio de baja con OTRO cliente del developer
    e.bajas.filas[(9, PN, "56912345678")] = "mensaje"                 # o con otra empresa
    assert c.post("/v1/messages", json=PLANTILLA, headers=_auth()).status_code == 200


def test_api_de_bajas_registrar_listar_y_reactivar(entorno):
    c, e = entorno()
    r = c.post("/v1/bajas", json={"linea": PN, "telefono": "+56 9 1234 5678"}, headers=_auth()).json()
    assert r == {"ok": True, "nueva": True, "linea": PN, "telefono": "56912345678"}
    assert c.post("/v1/bajas", json={"linea": PN, "telefono": "56912345678"}, headers=_auth()).json()["nueva"] is False
    assert e.bajas.filas == {(4, PN, "56912345678"): "api"}
    assert [b["telefono"] for b in c.get("/v1/bajas", headers=_auth()).json()["bajas"]] == ["56912345678"]
    assert c.get(f"/v1/bajas?linea={PN_OTRO_CLIENTE}", headers=_auth()).json()["bajas"] == []
    assert c.delete(f"/v1/bajas/{PN}/56912345678", headers=_auth()).json()["ok"] is True
    r = c.delete(f"/v1/bajas/{PN}/56912345678", headers=_auth())
    assert r.status_code == 404 and r.json()["detail"]["error"] == "baja_no_encontrada"


def test_api_de_bajas_valida_linea_telefono_y_permiso(entorno):
    c, e = entorno()
    assert c.post("/v1/bajas", json={"linea": PN_AJENO, "telefono": "56912345678"}, headers=_auth()).status_code == 404
    assert c.get(f"/v1/bajas?linea={PN_AJENO}", headers=_auth()).status_code == 404
    assert c.post("/v1/bajas", json={"linea": PN_AGENTE, "telefono": "56912345678"}, headers=_auth()).status_code == 409
    r = c.post("/v1/bajas", json={"linea": PN, "telefono": "abc-def-ghi"}, headers=_auth())
    assert r.status_code == 422 and r.json()["detail"]["error"] == "telefono_invalido"
    assert c.get("/v1/bajas", headers=_auth(LLAVE_SOLO_MEDIA)).status_code == 403
    assert c.get("/v1/bajas").status_code == 401
    assert e.bajas.filas == {}


def _dep_bajas(entregados, repo):
    async def entregar(t, p, ev):
        entregados.append(ev)
    return entrada.Dependencias(buzon=None, redis=fakeredis.FakeAsyncRedis(), settings=Settings(modo_ensayo=True),
                                whatsapp=None, n8n=None, agendar_turno=None, leer_medio=None,
                                entregar_a_developer=entregar, bajas=repo)


async def test_contacto_escribe_baja_y_luego_alta(monkeypatch):
    monkeypatch.setattr(entrada, "sesion_sin_tenant", _sesion_falsa({PN: "webhook"}))
    entregados, repo = [], BajasFalsas()
    dep = _dep_bajas(entregados, repo)
    texto = lambda mid, t: _evento_meta(messages=[{"id": mid, "from": "56912345678", "type": "text",  # noqa: E731
                                                   "text": {"body": t}}])
    await entrada.procesar_evento(texto("w1", "BAJA"), dep)
    assert [x["evento"] for x in entregados] == ["mensaje.recibido", "contacto.baja"]   # el mensaje igual llega
    assert entregados[1]["contacto"]["telefono"] == "56912345678" and entregados[1]["origen"] == "mensaje"
    assert repo.filas == {(4, PN, "56912345678"): "mensaje"}
    await entrada.procesar_evento(texto("w2", "stop"), dep)   # ya estaba de baja: no se repite el aviso
    assert [x["evento"] for x in entregados][-1] == "mensaje.recibido"
    await entrada.procesar_evento(texto("w3", "Alta"), dep)
    assert entregados[-1]["evento"] == "contacto.alta" and repo.filas == {}


async def test_si_falla_la_base_de_bajas_el_mensaje_igual_se_entrega(monkeypatch):
    monkeypatch.setattr(entrada, "sesion_sin_tenant", _sesion_falsa({PN: "webhook"}))

    class Rota(BajasFalsas):
        async def registrar(self, *a, **k):
            raise RuntimeError("base caída")
    entregados = []
    await entrada.procesar_evento(_evento_meta(messages=[{"id": "w1", "from": "569", "type": "text",
                                                          "text": {"body": "BAJA"}}]), _dep_bajas(entregados, Rota()))
    assert [x["evento"] for x in entregados] == ["mensaje.recibido"]
