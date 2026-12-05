"""POST /v1/lineas: alta de líneas desde el panel. Nunca deja una línea sin quien responda."""
import json

import fakeredis
import pytest
from fastapi.testclient import TestClient

from cadabra.administration import lineas
from cadabra.api import main
from cadabra.core.config import Settings, get_settings

CLAVE = "clave-admin"
ALTA = {"empresa": 7, "phone_number_id": "123456789012345", "nombre_empresa": "Lanantü SPA"}


class RegistroFalso:
    def __init__(self):
        self.motores: dict[str, str] = {}

    async def guardar(self, alta, motor):
        self.motores[alta.phone_number_id] = motor

    async def fijar_motor(self, empresa, pnid, motor):
        self.motores[pnid] = motor


class MetaFalsa:
    def __init__(self, falla=False):
        self.falla, self.apuntadas, self.quitadas = falla, [], []

    async def apuntar(self, pnid, url, verify_token):
        if self.falla:
            raise RuntimeError("Meta rechazó el webhook de la línea (403): sin permiso")
        self.apuntadas.append((pnid, url, verify_token))

    async def quitar(self, pnid):
        self.quitadas.append(pnid)


@pytest.fixture
def entorno():
    def armar(*, clave=CLAVE, ensayo=False, worker=True, meta_falla=False, motor_nuevas="codigo"):
        app = main.create_app()
        servidor = fakeredis.FakeServer()
        redis = fakeredis.FakeAsyncRedis(server=servidor)
        app.state.redis = redis
        ajustes = Settings(admin_clave=clave, meta_token="tok", meta_verify_token="verif",
                           motor_lineas_nuevas=motor_nuevas, modo_ensayo=True)
        registro, meta = RegistroFalso(), MetaFalsa(meta_falla)
        app.dependency_overrides[get_settings] = lambda: ajustes
        app.dependency_overrides[lineas.get_registro] = lambda: registro
        app.dependency_overrides[lineas.get_webhook_meta] = lambda: meta
        meta.avisos = []

        async def avisar(empresa, pnid, evento):
            meta.avisos.append((empresa, pnid, evento))
        app.dependency_overrides[lineas.get_avisador] = lambda: avisar
        if worker:
            fakeredis.FakeRedis(server=servidor).set(lineas.LATIDO, json.dumps({"modo_ensayo": ensayo}))
        return TestClient(app), registro, meta
    return armar


def _post(cliente, cuerpo=ALTA, clave=CLAVE):
    return cliente.post("/v1/lineas", json=cuerpo, headers={"X-Cadabra-Admin": clave})


def test_sin_clave_configurada_no_opera(entorno):
    c, _, _ = entorno(clave="")
    assert _post(c).status_code == 503


def test_clave_incorrecta(entorno):
    c, registro, _ = entorno()
    assert _post(c, clave="otra").status_code == 401
    assert registro.motores == {}


def test_linea_nueva_queda_en_la_plataforma_con_su_webhook(entorno):
    c, registro, meta = entorno()
    r = _post(c).json()
    assert (r["motor"], r["webhook"], r["aviso"]) == ("codigo", "plataforma", None)
    assert registro.motores == {ALTA["phone_number_id"]: "codigo"}
    assert meta.apuntadas == [(ALTA["phone_number_id"], "https://plataforma.appcadabra.cl/webhooks/whatsapp", "verif")]


def test_si_meta_rechaza_el_webhook_la_linea_vuelve_a_n8n(entorno):
    c, registro, _ = entorno(meta_falla=True)
    r = _post(c).json()
    assert (r["motor"], r["webhook"]) == ("n8n", "n8n")
    assert "sin permiso" in r["aviso"]
    assert registro.motores[ALTA["phone_number_id"]] == "n8n"


def test_worker_en_ensayo_deja_la_linea_en_n8n(entorno):
    c, registro, meta = entorno(ensayo=True)
    r = _post(c).json()
    assert r["motor"] == "n8n" and "ensayo" in r["aviso"]
    assert meta.apuntadas == [] and registro.motores[ALTA["phone_number_id"]] == "n8n"


def test_sin_worker_deja_la_linea_en_n8n(entorno):
    c, _, meta = entorno(worker=False)
    r = _post(c).json()
    assert r["motor"] == "n8n" and "worker" in r["aviso"] and meta.apuntadas == []


def test_motor_n8n_quita_el_webhook_propio(entorno):
    c, _, meta = entorno(motor_nuevas="n8n")
    r = _post(c).json()
    assert (r["motor"], r["aviso"]) == ("n8n", None)
    assert meta.quitadas == [ALTA["phone_number_id"]] and meta.apuntadas == []


def test_valida_el_phone_number_id(entorno):
    c, _, _ = entorno()
    assert _post(c, {**ALTA, "phone_number_id": "abc"}).status_code == 422


def test_clave_con_caracteres_no_ascii_da_401(entorno):
    c, _, _ = entorno()
    # PowerShell puede mandar el encabezado con bytes latin-1; Starlette lo decodifica a un str no ASCII
    r = c.post("/v1/lineas", json=ALTA, headers={"X-Cadabra-Admin": "clave-\u00e1dmin".encode("latin-1")})
    assert r.status_code == 401


def test_linea_de_developer_se_conecta_aunque_el_worker_este_en_ensayo(entorno):
    c, registro, meta = entorno(ensayo=True)
    r = _post(c, {**ALTA, "motor": "webhook"}).json()
    assert (r["motor"], r["webhook"], r["aviso"]) == ("webhook", "plataforma", None)
    assert meta.apuntadas and registro.motores == {ALTA["phone_number_id"]: "webhook"}


def test_linea_del_agente_sigue_exigiendo_worker_sin_ensayo(entorno):
    c, _, _ = entorno(ensayo=True)
    assert _post(c).json()["motor"] == "n8n"


def test_otras_lineas_de_developer_no_vuelven_a_n8n():
    assert "not in ('n8n', 'webhook')" in str(lineas.SQL_OTRAS_A_N8N)


def test_cambiar_motor_de_una_linea(entorno):
    c, registro, meta = entorno()
    pnid = ALTA["phone_number_id"]
    r = c.put(f"/v1/lineas/{pnid}/motor", json={"empresa": 4, "motor": "webhook"},
              headers={"X-Cadabra-Admin": CLAVE}).json()
    assert r["motor"] == "webhook" and registro.motores[pnid] == "webhook" and meta.apuntadas
    r = c.put(f"/v1/lineas/{pnid}/motor", json={"empresa": 4, "motor": "n8n"},
              headers={"X-Cadabra-Admin": CLAVE}).json()
    assert r["motor"] == "n8n" and meta.quitadas == [pnid]
    assert c.put(f"/v1/lineas/{pnid}/motor", json={"empresa": 4, "motor": "webhook"}).status_code == 401


CLIENTE = {"id": "c-1", "id_externo": "acme-123", "nombre": "Acme", "numero": "+56 9 1234 5678"}


def test_cliente_de_developer_conectado_genera_aviso(entorno):
    c, _, meta = entorno()
    r = _post(c, {**ALTA, "motor": "webhook", "cliente": CLIENTE}).json()
    assert r["motor"] == "webhook"
    [(empresa, pnid, ev)] = meta.avisos
    assert (empresa, pnid, ev["evento"]) == (ALTA["empresa"], ALTA["phone_number_id"], "cliente.conectado")
    assert ev["cliente"] == {"id": "c-1", "id_externo": "acme-123", "nombre": "Acme"}
    assert ev["linea"] == {"phone_number_id": ALTA["phone_number_id"], "numero": "+56 9 1234 5678"}


def test_sin_aviso_si_la_linea_no_quedo_en_webhook(entorno):
    c, _, meta = entorno(meta_falla=True)
    assert _post(c, {**ALTA, "motor": "webhook", "cliente": CLIENTE}).json()["motor"] == "n8n"
    assert meta.avisos == []
    c, _, meta = entorno()
    _post(c, {**ALTA, "motor": "webhook"})   # sin cliente registrado: tampoco
    assert meta.avisos == []
