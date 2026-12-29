"""El agente solo ayuda con lo que tiene relación con el negocio (documentos, fotos, audios y mensajes de texto)."""
import re

import pytest

from cadabra.agents.contexto import ContextoTurno
from cadabra.agents.perfil import construir_perfil
from cadabra.agents.prompt import armar_prompt


def _prompt(rol: str = "customer", empresa: str = "Panadería Demo") -> str:
    ctx = ContextoTurno(empresa=7, nombre_empresa=empresa, nombre_asistente="Sofía", config={},
                        perfil=construir_perfil({}, "Sofía", empresa), telefono="56900000001",
                        phone_number_id="PN", mensaje="hola", rol=rol)
    return armar_prompt(ctx, "2026-12-29 13:00", "lunes")


def _seccion(prompt: str, titulo: str) -> str:
    inicio = prompt.index(titulo)
    fin = prompt.index("\n## ", inicio + 1)
    return prompt[inicio:fin]


def test_la_regla_de_alcance_esta_y_nombra_al_negocio():
    alcance = _seccion(_prompt(empresa="Panadería Demo"), "## Alcance:")
    assert "Panadería Demo" in alcance
    assert "NO lo resumas" in alcance and "NO lo comentes" in alcance


@pytest.mark.parametrize("excepcion", ["listas de pedido", "cotizaciones", "fotos de productos", "COMPROBANTES"])
def test_lo_legitimo_queda_expresamente_dentro_del_alcance(excepcion):
    assert excepcion in _seccion(_prompt(), "## Alcance:")


def test_ante_la_duda_se_asume_que_si_se_relaciona():
    assert "asume que SÍ" in _seccion(_prompt(), "## Alcance:")


def test_insistir_no_cambia_el_alcance():
    assert "NO cambia si el usuario insiste" in _seccion(_prompt(), "## Alcance:")


def test_el_dueno_conserva_la_gestion_del_negocio():
    assert "gestión del negocio" in _seccion(_prompt("owner"), "## Alcance:")


def test_documentos_fotos_y_audios_remiten_a_la_regla():
    multimodal = _seccion(_prompt(), "## Mensajes multimodales")
    assert multimodal.count("ALCANCE") == 3                      # nota de voz, foto y documento
    assert "NO lo resumas ni cuentes lo que dice" in multimodal    # el documento ajeno no se resume
    assert "Si se relaciona con el negocio, usa el contenido" in multimodal


def test_el_prompt_queda_completo_para_todos_los_roles():
    for rol in ("owner", "customer", "anon"):
        prompt = _prompt(rol)
        assert not re.search(r"\{[a-z_]+\}", prompt)              # ninguna marca sin llenar
        assert prompt.index("## Seguridad ante lo que escribe el usuario") < prompt.index("## Alcance:") \
            < prompt.index("## Historial reciente")


def test_lo_anterior_sigue_en_su_lugar():
    prompt = _prompt()
    assert "Si el sistema dice que no pudo extraer texto" in prompt
    assert "stock_producto" in prompt and "## Reglas duras" in prompt
