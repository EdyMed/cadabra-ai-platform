"""Tablero de salud (etapa 1): reglas, consulta a Meta, señales internas y revisión de todos los números."""
from datetime import UTC, datetime, timedelta

import fakeredis
import httpx

from cadabra.developers.consumo import Contacto
from cadabra.salud import avisos, meta, revisar
from cadabra.salud.reglas import Senales, clasificar_error, evaluar
from cadabra.salud.repo import Linea, senales_de_fila

AHORA = datetime(2026, 12, 12, 15, 0, tzinfo=UTC)
VERDE = {"id": "1", "quality_rating": "GREEN", "messaging_limit_tier": "TIER_1K", "status": "CONNECTED",
         "health_status": {"can_send_message": "AVAILABLE"}}


def codigos(r):
    return [m.codigo for m in r.motivos]


# ── Reglas ───────────────────────────────────────────────────────────────────────────────────────────────────

def test_numero_sano_queda_operativo_y_guarda_lo_que_dice_meta():
    r = evaluar(VERDE, None, Senales())
    assert r.estado == "operativo" and r.motivos == []
    assert (r.calidad, r.limite, r.estado_meta, r.puede_enviar) == ("GREEN", "TIER_1K", "CONNECTED", "AVAILABLE")


def test_calidad_amarilla_y_roja():
    assert evaluar({**VERDE, "quality_rating": "YELLOW"}, None, Senales()).estado == "atencion"
    r = evaluar({**VERDE, "quality_rating": "RED"}, None, Senales())
    assert r.estado == "problema" and codigos(r) == ["calidad_roja"]


def test_estados_de_meta():
    assert evaluar({**VERDE, "status": "BANNED"}, None, Senales()).estado == "desconectado"
    assert evaluar({**VERDE, "status": "RESTRICTED"}, None, Senales()).estado == "problema"
    assert evaluar({**VERDE, "status": "PENDING"}, None, Senales()).estado == "atencion"
    assert evaluar({**VERDE, "status": "ALGO_NUEVO"}, None, Senales()).estado == "operativo"   # desconocido: no alarma


def test_meta_bloquea_envios_y_muestra_su_indicacion():
    # Respuesta real de Meta (12-12): el número trae un aviso de llamadas SIP aunque sí puede enviar. Ese aviso no
    # debe aparecer como motivo; sí el de la entidad bloqueada.
    sip = {"error_code": 138024, "error_description": "WhatsApp Business calling cannot use SIP"}
    datos = {**VERDE, "health_status": {"can_send_message": "BLOCKED", "entities": [
        {"entity_type": "PHONE_NUMBER", "can_send_message": "AVAILABLE", "errors": [sip]},
        {"entity_type": "WABA", "can_send_message": "BLOCKED",
         "errors": [{"error_code": 141000, "error_description": "Payment issue"}]}]}}
    r = evaluar(datos, None, Senales())
    assert r.estado == "problema" and "Payment issue" in r.motivos[0].texto and "SIP" not in r.motivos[0].texto
    sano = {**VERDE, "health_status": {"can_send_message": "AVAILABLE", "entities": [
        {"entity_type": "PHONE_NUMBER", "can_send_message": "AVAILABLE", "errors": [sip]}]}}
    assert evaluar(sano, None, Senales()).estado == "operativo"
    assert evaluar({**VERDE, "health_status": {"can_send_message": "LIMITED"}}, None, Senales()).estado == "atencion"


def test_respuesta_real_13_12_medio_de_pago_y_no_sip():
    # Respuesta real de Meta en producción (13-12): el número sale LIMITED por SIP (ajeno al envío), la WABA BLOCKED
    # por el medio de pago y la empresa LIMITED por verificación. El motivo debe decir lo del pago, en español.
    datos = {**VERDE, "health_status": {"can_send_message": "BLOCKED", "entities": [
        {"entity_type": "PHONE_NUMBER", "can_send_message": "LIMITED",
         "errors": [{"error_code": 138024, "error_description": "WhatsApp Business calling cannot use SIP because it is not enabled"}]},
        {"entity_type": "WABA", "can_send_message": "BLOCKED",
         "errors": [{"error_code": 141006, "error_description": "There is an error with the payment method."}]},
        {"entity_type": "BUSINESS", "can_send_message": "LIMITED",
         "errors": [{"error_code": 141010, "error_description": "The Business has not passed business verification."}]},
        {"entity_type": "APP", "can_send_message": "AVAILABLE",
         "errors": [{"error_code": 138025, "error_description": "This app cannot use SIP"}]}]}}
    r = evaluar(datos, None, Senales())
    texto = r.motivos[0].texto
    assert r.estado == "problema" and r.motivos[0].codigo == "meta_bloqueado"
    assert "medio de pago" in texto and "verificación de negocio" in texto
    assert "SIP" not in texto and texto.index("medio de pago") < texto.index("verificación")
    # Solo el aviso de SIP en una entidad limitada: no inventa una causa
    solo_sip = {**VERDE, "health_status": {"can_send_message": "LIMITED", "entities": [
        {"entity_type": "PHONE_NUMBER", "can_send_message": "LIMITED",
         "errors": [{"error_code": 138024, "error_description": "SIP"}]}]}}
    assert evaluar(solo_sip, None, Senales()).motivos[0].texto == "Meta limita los envíos de este número."


def test_el_peor_motivo_manda_y_van_ordenados():
    r = evaluar({**VERDE, "quality_rating": "YELLOW", "status": "BANNED"}, None, Senales(destino_pausado=True))
    assert r.estado == "desconectado"
    assert codigos(r) == ["meta_banned", "destino_pausado", "calidad_amarilla"]


def test_error_transitorio_de_meta_no_cambia_nada():
    for status, cuerpo in [(None, None), (500, {}), (429, {"error": {"code": 4}}), (400, {"error": {"code": 80008}})]:
        assert evaluar(None, clasificar_error(status, cuerpo), Senales(destino_pausado=True)) is None


def test_sin_acceso_a_meta_es_desconectado():
    for cuerpo in ({"error": {"code": 190}}, {"error": {"code": 200}}, {"error": {"code": 100, "error_subcode": 33}}):
        r = evaluar(None, clasificar_error(400, cuerpo), Senales())
        assert r.estado == "desconectado" and codigos(r) == ["sin_acceso"]


def test_senales_internas():
    assert codigos(evaluar(VERDE, None, Senales(destino_pausado=True))) == ["destino_pausado"]
    assert evaluar(VERDE, None, Senales(fallas_ultima_hora=2)).estado == "operativo"
    assert codigos(evaluar(VERDE, None, Senales(fallas_ultima_hora=3))) == ["entregas_fallidas"]
    # Con el destino pausado no se suma además el aviso de fallas (sería el mismo problema dos veces).
    assert codigos(evaluar(VERDE, None, Senales(destino_pausado=True, fallas_ultima_hora=9))) == ["destino_pausado"]
    assert evaluar(VERDE, None, Senales(enviados_mes=3999)).estado == "operativo"
    assert codigos(evaluar(VERDE, None, Senales(enviados_mes=4000))) == ["consumo_80"]
    assert codigos(evaluar(VERDE, None, Senales(enviados_mes=5000))) == ["consumo_100"]
    assert codigos(evaluar(VERDE, None, Senales(cuenta_vencida=True))) == ["prueba_vencida"]


def test_senales_de_fila_solo_aplican_a_developers_y_no_miden_consumo_en_prueba():
    fila = {"destino_pausado": True, "fallas": 7, "enviados_mes": 4500, "prueba_hasta": None}
    assert senales_de_fila(fila, "codigo", AHORA) == Senales()
    dev = senales_de_fila(fila, "webhook", AHORA)
    assert dev == Senales(destino_pausado=True, fallas_ultima_hora=7, enviados_mes=4500)
    en_prueba = senales_de_fila({**fila, "prueba_hasta": AHORA + timedelta(days=3)}, "webhook", AHORA)
    assert en_prueba.enviados_mes is None and not en_prueba.cuenta_vencida
    vencida = senales_de_fila({**fila, "prueba_hasta": AHORA - timedelta(hours=1)}, "webhook", AHORA)
    assert vencida.cuenta_vencida
    assert senales_de_fila({"destino_pausado": None}, "webhook", AHORA) == Senales(enviados_mes=0)


# ── Consulta a Meta ──────────────────────────────────────────────────────────────────────────────────────────

async def _consultar(respuesta):
    def manejar(req: httpx.Request) -> httpx.Response:
        assert req.headers["authorization"] == "Bearer tk" and "quality_rating" in req.url.params["fields"]
        if isinstance(respuesta, Exception):
            raise respuesta
        return respuesta
    async with httpx.AsyncClient(transport=httpx.MockTransport(manejar)) as http:
        return await meta.consultar_numero(http, "https://graph.test/v21.0", "tk", "123")


async def test_consulta_a_meta():
    datos, error = await _consultar(httpx.Response(200, json=VERDE))
    assert datos == VERDE and error is None
    _, error = await _consultar(httpx.Response(401, json={"error": {"code": 190, "message": "expired"}}))
    assert error is not None and not error.transitorio and error.codigo == 190
    for r in (httpx.Response(500, text="caído"), httpx.Response(200, json={}), httpx.ConnectTimeout("lento")):
        datos, error = await _consultar(r)
        assert datos is None and error is not None and error.transitorio


# ── Revisión de todos los números ────────────────────────────────────────────────────────────────────────────

class RepoFalso:
    def __init__(self, lineas, falla_en=None):
        self._lineas, self.falla_en, self.guardados = lineas, falla_en, {}

    async def lineas(self):
        return self._lineas

    async def senales(self, linea, ahora):
        if linea.phone_number_id == self.falla_en:
            raise RuntimeError("base caída para este número")
        return Senales(), None

    async def guardar(self, linea, r, ultimo):
        self.guardados[linea.phone_number_id] = r.estado
        return None, AHORA


async def test_un_numero_con_error_no_detiene_a_los_demas_y_lo_transitorio_no_se_guarda():
    lineas = [Linea("a", 1, "webhook"), Linea("b", 1, "webhook"), Linea("c", 2, "codigo"), Linea("d", 2, "codigo")]
    repo = RepoFalso(lineas, falla_en="b")
    respuestas = {"a": (VERDE, None), "b": (VERDE, None), "c": (None, clasificar_error(500, {})),
                  "d": ({**VERDE, "quality_rating": "RED"}, None)}

    async def consultar(pnid):
        return respuestas[pnid]

    resumen = await revisar.revisar_todas(repo, consultar, AHORA)
    assert (resumen.revisados, resumen.sin_cambio, resumen.errores) == (2, 1, 1)
    assert repo.guardados == {"a": "operativo", "d": "problema"}


async def test_candado_una_sola_revision_a_la_vez():
    redis = fakeredis.aioredis.FakeRedis()
    assert await revisar.tomar_candado(redis, 900) is True
    assert await revisar.tomar_candado(redis, 900) is False
    assert 0 < await redis.ttl(revisar.CANDADO) <= 840


# ── Alertas (etapa 2) ────────────────────────────────────────────────────────────────────────────────────────

def inc(id_, codigo="calidad_roja", cerrado=None, avisado=None, recordado=None, cierre=None, texto="La calidad bajó"):
    return {"id": id_, "codigo": codigo, "severidad": "problema", "texto": texto, "accion": "Revisa tus mensajes",
            "cerrado_en": cerrado, "avisado_en": avisado, "recordado_en": recordado, "aviso_cierre_en": cierre}


def test_cuando_se_avisa_el_evento_de_cambio_de_estado():
    assert avisos.debe_avisar_evento(None, "operativo") is False      # primera revisión de un número sano
    assert avisos.debe_avisar_evento(None, "problema") is True
    assert avisos.debe_avisar_evento("operativo", "operativo") is False
    assert avisos.debe_avisar_evento("problema", "operativo") is True


def test_clasificar_nuevos_recordatorios_y_resueltos():
    hace = lambda h: AHORA - timedelta(hours=h)   # noqa: E731
    g = avisos.clasificar([
        inc(1),                                                        # nuevo
        inc(2, avisado=hace(2)),                                       # avisado hace poco: nada
        inc(3, avisado=hace(30)),                                      # recordatorio
        inc(4, avisado=hace(50), recordado=hace(5)),                   # recordado hace poco: nada
        inc(5, cerrado=hace(1), avisado=hace(3)),                      # resuelto
        inc(6, codigo="consumo_100"),                                  # lo avisa consumo.py
        inc(7, codigo="entregas_fallidas"),                            # pasajero
    ], AHORA)
    assert {t: [i["id"] for i in v] for t, v in g.items()} == {"nuevo": [1], "recordatorio": [3], "resuelto": [5]}


def test_correo_escapa_lo_que_viene_de_afuera():
    c = Contacto("Agencia <b>Uno</b>", "dev@agencia.cl", "Carnicería <script>", "+56 9 1111 2222")
    asunto, dev, interno = avisos.textos_correo(
        c, "123", "problema", {"nuevo": [inc(1, texto="Meta indica: <img src=x>")], "recordatorio": [],
                               "resuelto": []})
    assert asunto.startswith("⚠️ Problema con el WhatsApp de Carnicería")
    for cuerpo in (dev, interno):
        assert "<script>" not in cuerpo and "<img" not in cuerpo and "&lt;img src=x&gt;" in cuerpo
    assert "Qué hacer" in dev and "dev@agencia.cl" in interno
    asunto, _, _ = avisos.textos_correo(c, "123", "operativo",
                                        {"nuevo": [], "recordatorio": [], "resuelto": [inc(1)]})
    assert asunto.startswith("✅ Resuelto")


class RepoAvisos:
    def __init__(self, incidentes):
        self.incidentes, self.marcados = incidentes, []

    async def pendientes(self, linea):
        return self.incidentes

    async def marcar(self, linea, tipo, ids):
        if ids:
            self.marcados.append((tipo, ids))


def deps_falsas(incidentes, correo="dev@agencia.cl", envio_ok=True):
    enviados, eventos = [], []

    async def contacto(tenant, pnid):
        return Contacto("Agencia Uno", correo, "Carnicería del Sur", "+56 9 1111 2222")

    async def enviar(para, asunto, cuerpo):
        enviados.append(para)
        return envio_ok

    async def encolar(tenant, pnid, evento):
        eventos.append(evento)

    d = avisos.Dependencias(repo=RepoAvisos(incidentes), contacto=contacto, enviar=enviar, encolar=encolar,
                            correo_cadabra="contacto@cadabra.cl")
    return d, enviados, eventos


ROJO = evaluar({**VERDE, "quality_rating": "RED"}, None, Senales())
DEV = Linea("123", 7, "webhook")


async def test_cambio_de_estado_manda_evento_y_correo_y_marca_lo_avisado():
    d, enviados, eventos = deps_falsas([inc(1)])
    await avisos.despues_de_guardar(DEV, "operativo", ROJO, AHORA, d, AHORA)
    assert [e["evento"] for e in eventos] == ["linea.estado"]
    e = eventos[0]
    assert (e["estado"], e["estado_anterior"], e["linea"]["numero"]) == ("problema", "operativo", "+56 9 1111 2222")
    assert e["motivos"][0]["codigo"] == "calidad_roja" and e["evento_id"].startswith("evt_")
    assert enviados == ["dev@agencia.cl", "contacto@cadabra.cl"]
    assert d.repo.marcados == [("nuevo", [1])]


async def test_sin_cambio_de_estado_no_hay_evento_y_sin_pendientes_no_hay_correo():
    d, enviados, eventos = deps_falsas([inc(1, avisado=AHORA - timedelta(hours=1))])
    await avisos.despues_de_guardar(DEV, "problema", ROJO, AHORA, d, AHORA)
    assert eventos == [] and enviados == [] and d.repo.marcados == []


async def test_si_el_correo_falla_no_se_marca_y_se_reintenta_despues():
    d, enviados, _ = deps_falsas([inc(1)], envio_ok=False)
    await avisos.despues_de_guardar(DEV, "operativo", ROJO, AHORA, d, AHORA)
    assert enviados and d.repo.marcados == []


async def test_developer_sin_correo_marca_con_la_copia_a_cadabra():
    d, enviados, _ = deps_falsas([inc(1)], correo=None)
    await avisos.despues_de_guardar(DEV, "operativo", ROJO, AHORA, d, AHORA)
    assert enviados == ["contacto@cadabra.cl"] and d.repo.marcados == [("nuevo", [1])]


async def test_lineas_con_agente_avisan_solo_a_cadabra_sin_evento():
    d, enviados, eventos = deps_falsas([inc(1)])
    await avisos.despues_de_guardar(Linea("999", 1, "codigo"), "operativo", ROJO, AHORA, d, AHORA)
    assert eventos == [] and enviados == ["contacto@cadabra.cl"]     # nunca al cliente del agente
    assert d.repo.marcados == [("nuevo", [1])]


async def test_linea_con_agente_si_falla_el_correo_no_marca():
    d, enviados, _ = deps_falsas([inc(1)], envio_ok=False)
    await avisos.despues_de_guardar(Linea("999", 1, "codigo"), "operativo", ROJO, AHORA, d, AHORA)
    assert enviados == ["contacto@cadabra.cl"] and d.repo.marcados == []


async def test_linea_n8n_no_avisa_nada():
    d, enviados, eventos = deps_falsas([inc(1)])
    await avisos.despues_de_guardar(Linea("999", 1, "n8n"), "operativo", ROJO, AHORA, d, AHORA)
    assert eventos == [] and enviados == []


async def test_si_falla_el_evento_igual_sale_el_correo():
    d, enviados, _ = deps_falsas([inc(1)])

    async def encolar_roto(*_):
        raise RuntimeError("redis caído")
    d.encolar = encolar_roto
    await avisos.despues_de_guardar(DEV, "operativo", ROJO, AHORA, d, AHORA)
    assert enviados and d.repo.marcados == [("nuevo", [1])]


async def test_revision_llama_a_los_avisos_con_el_estado_anterior():
    llamados = []

    async def al_guardar(linea, anterior, r, cambio):
        llamados.append((linea.phone_number_id, anterior, r.estado))

    async def consultar(pnid):
        return VERDE, None

    await revisar.revisar_todas(RepoFalso([Linea("a", 1, "webhook")]), consultar, AHORA, al_guardar)
    assert llamados == [("a", None, "operativo")]


# --- Tablero (etapa 3) -------------------------------------------------------

def test_armar_tablero_cuenta_estados_y_agrupa_historial():
    from cadabra.salud.repo import armar_tablero
    lineas = [
        {"phone_number_id": "A", "estado": "operativo", "motivos": "[]", "calidad": "GREEN",
         "revisado_en": AHORA, "fallas_24h": None},
        {"phone_number_id": "B", "estado": "problema",
         "motivos": [{"codigo": "calidad_roja", "severidad": "problema", "texto": "t", "accion": "a"}],
         "calidad": "RED", "revisado_en": AHORA, "fallas_24h": 4},
    ]
    historial = [
        {"id": 1, "phone_number_id": "B", "codigo": "calidad_roja", "severidad": "problema",
         "texto": "t", "accion": "a", "abierto_en": AHORA, "cerrado_en": None},
        {"id": 2, "phone_number_id": "Z", "codigo": "x", "severidad": "atencion",
         "texto": "t", "accion": "a", "abierto_en": AHORA, "cerrado_en": AHORA},
    ]
    t = armar_tablero(lineas, historial)
    assert t["resumen"] == {"operativo": 1, "atencion": 0, "problema": 1, "desconectado": 0}
    a, b = t["lineas"]
    assert a["motivos"] == [] and a["fallas_24h"] == 0 and a["historial"] == []
    assert b["fallas_24h"] == 4 and b["motivos"][0]["codigo"] == "calidad_roja"
    assert b["historial"][0]["id"] == 1 and "phone_number_id" not in b["historial"][0]
    assert b["revisado_en"] == AHORA.isoformat()


def test_endpoint_salud_exige_clave_admin_y_responde_tablero():
    from fastapi.testclient import TestClient

    from cadabra.api import main
    from cadabra.core.config import Settings, get_settings
    from cadabra.developers.api import get_repo_salud

    class RepoTablero:
        async def tablero(self, tenant_id, limite_historial=100):
            return {"resumen": {"operativo": tenant_id}, "lineas": []}

    app = main.create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(admin_clave="adm")
    app.dependency_overrides[get_repo_salud] = lambda: RepoTablero()
    c = TestClient(app)
    assert c.get("/v1/admin/empresas/5/salud").status_code == 401
    assert c.get("/v1/admin/empresas/5/salud", headers={"X-Cadabra-Admin": "otra"}).status_code == 401
    r = c.get("/v1/admin/empresas/5/salud", headers={"X-Cadabra-Admin": "adm"})
    assert r.status_code == 200 and r.json()["resumen"]["operativo"] == 5



def test_vista_cadabra_alertas_y_huella():
    from cadabra.salud.repo import armar_vista_cadabra
    base = {"tenant_id": 1, "motor": "codigo", "motivos": "[]", "calidad": None,
            "ultimo_mensaje_en": None, "revisado_en": AHORA, "cambio_estado_en": AHORA}
    sanos = armar_vista_cadabra([{**base, "phone_number_id": "A", "estado": "operativo"}])
    assert sanos["alertas"] == [] and sanos["huella"] == ""
    v1 = armar_vista_cadabra([{**base, "phone_number_id": "A", "estado": "problema"},
                              {**base, "phone_number_id": "B", "estado": "atencion"}])
    assert [x["phone_number_id"] for x in v1["alertas"]] == ["A"] and v1["huella"]
    assert v1["resumen"] == {"operativo": 0, "atencion": 1, "problema": 1, "desconectado": 0}
    # Misma situación en otro orden → misma huella; cambia el estado de A → huella distinta
    v2 = armar_vista_cadabra([{**base, "phone_number_id": "B", "estado": "atencion"},
                              {**base, "phone_number_id": "A", "estado": "problema"}])
    v3 = armar_vista_cadabra([{**base, "phone_number_id": "A", "estado": "desconectado"}])
    assert v2["huella"] == v1["huella"] and v3["huella"] != v1["huella"]


def test_endpoint_vista_cadabra_solo_con_clave_admin():
    from fastapi.testclient import TestClient

    from cadabra.api import main
    from cadabra.core.config import Settings, get_settings
    from cadabra.developers.api import get_repo_salud

    class Repo:
        async def vista_cadabra(self):
            return {"resumen": {}, "alertas": [], "huella": "", "lineas": []}

    app = main.create_app()
    app.dependency_overrides[get_settings] = lambda: Settings(admin_clave="adm")
    app.dependency_overrides[get_repo_salud] = lambda: Repo()
    c = TestClient(app)
    assert c.get("/v1/admin/salud").status_code == 401
    assert c.get("/v1/admin/salud", headers={"X-Cadabra-Admin": "adm"}).json()["huella"] == ""
