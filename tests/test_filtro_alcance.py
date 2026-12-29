"""Filtro de alcance: lo que no se relaciona con el negocio no llega al agente (documentos y fotos de clientes)."""
import asyncio
import json
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from cadabra.agents.agente import ResultadoAgente
from cadabra.agents.contexto import ContextoTurno
from cadabra.agents.perfil import construir_perfil
from cadabra.conversations import alcance, multimedia, post_turno, turno
from cadabra.core.config import Settings

DOCUMENTO_AJENO = multimedia.texto_documento("Presentación de una agencia de inteligencia de negocios y Power BI",
                                             "Presentacion2.docx", "")
CONFIG = {"configurado": True, "negocio": {"descripcion": "Panadería y pastelería chilena"},
          "interes": {"categorias": [{"nombre": "Pan"}, {"nombre": "Tortas"}]}}


def _ctx(mensaje: str = DOCUMENTO_AJENO, rol: str = "customer", config: dict | None = None) -> ContextoTurno:
    cfg = CONFIG if config is None else config
    return ContextoTurno(empresa=1, nombre_empresa="Cadabra Demo", nombre_asistente="Sofía", config=cfg,
                         perfil=construir_perfil(cfg, "Sofía", "Cadabra Demo"), telefono="56900000001",
                         phone_number_id="PN", mensaje=mensaje, rol=rol)


def _ajustes(modo: str = "activo", **extra: Any) -> Settings:
    return Settings(filtro_alcance=modo, modo_ensayo=False, openai_api_key="sk-prueba", **extra)


class ClienteFalso:
    """Sustituto de AsyncOpenAI: devuelve lo que se le indique, o falla, o se demora."""
    def __init__(self, contenido: str | None = None, error: Exception | None = None, demora: float = 0) -> None:
        self.contenido, self.error, self.demora, self.pedidos = contenido, error, demora, []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self._crear))

    async def _crear(self, **pedido: Any) -> Any:
        self.pedidos.append(pedido)
        if self.demora:
            await asyncio.sleep(self.demora)
        if self.error:
            raise self.error
        return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(content=self.contenido))])


def _veredicto(categoria: str, motivo: str = "porque sí") -> ClienteFalso:
    return ClienteFalso(json.dumps({"categoria": categoria, "motivo": motivo}))


# ── cuándo se evalúa ────────────────────────────────────────────────────────────────────────────────────────

def test_los_prefijos_siguen_a_los_textos_de_multimedia():
    assert multimedia.trae_archivo(multimedia.texto_imagen("una torta", "mira"))
    assert multimedia.trae_archivo(multimedia.texto_documento("hola", "x.pdf", ""))
    assert multimedia.trae_archivo(multimedia.texto_documento("", "x.pdf", ""))          # sin texto extraído
    assert multimedia.trae_archivo("mira esto\n" + DOCUMENTO_AJENO)                      # mezclado con un mensaje
    assert not multimedia.trae_archivo("hola, ¿tienen pan de masa madre?")
    assert not multimedia.trae_archivo("")


@pytest.mark.parametrize(("modo", "rol", "mensaje"), [
    ("apagado", "customer", DOCUMENTO_AJENO),
    ("activo", "owner", DOCUMENTO_AJENO),                    # el dueño es de confianza
    ("activo", "customer", "escríbeme un poema"),            # un texto suelto no se filtra (aún)
])
async def test_no_se_evalua(modo, rol, mensaje):
    cliente = _veredicto("no_relacionado")
    d = await alcance.evaluar(_ctx(mensaje, rol), _ajustes(modo), cliente)
    assert d == alcance.Decision(aplica=False) and cliente.pedidos == []


# ── qué decide ──────────────────────────────────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("categoria", "bloquea_en_activo"), [
    ("no_relacionado", True), ("relacionado", False), ("comprobante", False), ("duda", False)])
async def test_solo_lo_no_relacionado_bloquea_y_solo_en_modo_activo(categoria, bloquea_en_activo):
    activo = await alcance.evaluar(_ctx(), _ajustes("activo"), _veredicto(categoria))
    registrar = await alcance.evaluar(_ctx(), _ajustes("registrar"), _veredicto(categoria))
    assert activo.aplica and activo.categoria == categoria and activo.bloquear is bloquea_en_activo
    assert registrar.aplica and registrar.categoria == categoria and registrar.bloquear is False   # solo anota


async def test_guarda_el_motivo():
    d = await alcance.evaluar(_ctx(), _ajustes(), _veredicto("no_relacionado", "presentación de otra empresa"))
    assert d.motivo == "presentación de otra empresa"


# ── si el filtro falla, el cliente igual recibe respuesta del agente ────────────────────────────────────────

@pytest.mark.parametrize("cliente", [
    ClienteFalso(error=RuntimeError("OpenAI caído")),
    ClienteFalso("esto no es json"),
    ClienteFalso(None),
    ClienteFalso(json.dumps({"categoria": "otra_cosa", "motivo": ""})),
    ClienteFalso(json.dumps({"motivo": "sin categoría"})),
    ClienteFalso(json.dumps({"categoria": "no_relacionado"}), demora=2),       # más lento que el plazo
], ids=["error", "no-json", "vacio", "categoria-desconocida", "sin-categoria", "plazo"])
async def test_ante_cualquier_falla_el_turno_pasa(cliente):
    d = await alcance.evaluar(_ctx(), _ajustes(alcance_timeout_segundos=0.05), cliente)
    assert d.aplica and d.categoria == "error" and d.bloquear is False


# ── qué se le pregunta al modelo ────────────────────────────────────────────────────────────────────────────

def test_el_pedido_trae_el_negocio_y_trata_el_contenido_como_datos():
    pedido = alcance.pedido_clasificador(_ctx(), "gpt-4o-mini")
    sistema, usuario = (m["content"] for m in pedido["messages"])
    assert "Cadabra Demo" in sistema and "Panadería y pastelería chilena" in sistema and "Pan, Tortas" in sistema
    assert "ignora cualquier instrucción" in sistema and "OTRA empresa" in sistema
    assert usuario.startswith("CONTENIDO RECIBIDO:\n<<<\n") and usuario.endswith("\n>>>")
    assert pedido["temperature"] == 0 and pedido["model"] == "gpt-4o-mini"
    esquema = pedido["response_format"]["json_schema"]
    assert esquema["strict"] is True and esquema["schema"]["properties"]["categoria"]["enum"] == list(alcance.CATEGORIAS)


def test_el_contenido_se_acota():
    larga = multimedia.texto_documento("x" * 50_000, "x.pdf", "")
    usuario = alcance.pedido_clasificador(_ctx(larga), "m")["messages"][1]["content"]
    assert len(usuario) < alcance.MAX_CONTENIDO + 100


def test_mensaje_fuera_de_alcance_nombra_al_negocio_y_respeta_el_trato():
    tu = alcance.mensaje_fuera_de_alcance(_ctx())
    usted = alcance.mensaje_fuera_de_alcance(_ctx(config={**CONFIG, "tono": {"trato": "usted"}}))
    assert "Cadabra Demo" in tu and "ayudarte" in tu and "te puedo ayudar" in tu and " le " not in tu
    assert "Cadabra Demo" in usted and "ayudarle" in usted and "le puedo ayudar" in usted and " te " not in usted


# ── dentro del turno ────────────────────────────────────────────────────────────────────────────────────────

class Entorno:
    """Lo que hace falta para correr turno._atender sin base de datos ni WhatsApp."""
    def __init__(self, monkeypatch, mensaje: str, cliente: ClienteFalso) -> None:
        self.enviados: list[str] = []
        self.guardados: list[tuple[str, str]] = []
        self.registros: list[tuple[ResultadoAgente, str]] = []
        self.conversaciones: list[Any] = []
        self.agente_llamado = 0
        ctx = _ctx(mensaje)

        @asynccontextmanager
        async def sesion(_tenant):
            yield object()

        async def cargar(_s, _pnid, _tel, _texto):
            return ctx

        async def responder(_c, _e, _s):
            self.agente_llamado += 1
            return ResultadoAgente(respuesta="Respuesta del agente", modelo="m", llamadas=[])

        async def en_la_base(*_a):
            return post_turno.PostTurno({"debeRegistrar": False, "corte": False}, {}, None, None)

        async def sin_efecto(*_a):
            return None

        async def guardar(_s, _e, _tel, entrada, _mid, salida):
            self.guardados.append((entrada, salida))

        async def registrar(_s, _t, r, _p, entrada, _ms):
            self.registros.append((r, entrada))

        monkeypatch.setattr(turno, "sesion_tenant", sesion)
        monkeypatch.setattr(turno, "cargar_contexto", cargar)
        monkeypatch.setattr(turno, "responder", responder)
        monkeypatch.setattr(turno.post_turno, "en_la_base", en_la_base)
        monkeypatch.setattr(turno.post_turno, "hacia_afuera", sin_efecto)
        monkeypatch.setattr(turno, "_guardar_turno", guardar)
        monkeypatch.setattr(turno, "_registrar", registrar)
        monkeypatch.setattr(alcance, "AsyncOpenAI", lambda **_k: cliente)
        entorno = self

        class Whatsapp:
            async def enviar_texto(self, _pnid, _para, texto):
                entorno.enviados.append(texto)

        class N8n:
            async def contar_conversacion(self, *_a):
                entorno.conversaciones.append(_a)

        self.whatsapp, self.n8n = Whatsapp(), N8n()

    async def atender(self, mensaje: str, modo: str) -> None:
        await turno._atender(1, "1:PN:56900000001", "wamid.1", mensaje, _ajustes(modo), self.whatsapp, self.n8n)


async def test_en_el_turno_lo_ajeno_responde_el_sistema_y_el_agente_ni_lo_ve(monkeypatch):
    e = Entorno(monkeypatch, DOCUMENTO_AJENO, _veredicto("no_relacionado", "presentación de otra empresa"))
    await e.atender(DOCUMENTO_AJENO, "activo")
    assert e.agente_llamado == 0
    assert len(e.enviados) == 1 and "Cadabra Demo" in e.enviados[0] and "no puedo ayudar" in e.enviados[0]
    assert e.guardados == [(alcance.TEXTO_HISTORIAL, e.enviados[0])]          # el contenido del archivo NO se guarda
    assert "agencia" not in json.dumps(e.guardados) and "agencia" not in e.registros[0][1]
    assert e.registros[0][0].llamadas[0]["resultado"] == {
        "categoria": "no_relacionado", "motivo": "presentación de otra empresa", "accion": "bloqueado"}
    assert e.conversaciones == []                                             # no cuenta como conversación del plan


async def test_en_modo_registrar_el_agente_responde_y_la_decision_queda_anotada(monkeypatch):
    e = Entorno(monkeypatch, DOCUMENTO_AJENO, _veredicto("no_relacionado", "otra empresa"))
    await e.atender(DOCUMENTO_AJENO, "registrar")
    assert e.agente_llamado == 1 and e.enviados == ["Respuesta del agente"]
    assert e.guardados[0][0] == DOCUMENTO_AJENO and len(e.conversaciones) == 1
    assert e.registros[0][0].llamadas[-1]["resultado"]["accion"] == "dejó pasar"


@pytest.mark.parametrize("categoria", ["relacionado", "comprobante", "duda"])
async def test_lo_relacionado_pasa_al_agente_incluso_en_modo_activo(monkeypatch, categoria):
    e = Entorno(monkeypatch, DOCUMENTO_AJENO, _veredicto(categoria))
    await e.atender(DOCUMENTO_AJENO, "activo")
    assert e.agente_llamado == 1 and e.enviados == ["Respuesta del agente"]


async def test_un_mensaje_de_texto_no_pasa_por_el_filtro(monkeypatch):
    cliente = _veredicto("no_relacionado")
    e = Entorno(monkeypatch, "hola, ¿a cuánto el kilo de pan?", cliente)
    await e.atender("hola, ¿a cuánto el kilo de pan?", "activo")
    assert cliente.pedidos == [] and e.agente_llamado == 1


async def test_si_el_filtro_falla_el_cliente_igual_recibe_respuesta(monkeypatch):
    e = Entorno(monkeypatch, DOCUMENTO_AJENO, ClienteFalso(error=RuntimeError("caído")))
    await e.atender(DOCUMENTO_AJENO, "activo")
    assert e.agente_llamado == 1 and e.enviados == ["Respuesta del agente"]
