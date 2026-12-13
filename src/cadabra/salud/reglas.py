"""Reglas del tablero de salud: de lo que dice Meta y de las señales internas al estado de un número.

Funciones puras (sin base ni red): se prueban con datos de ejemplo en tests/test_salud.py.

Estados, de mejor a peor: operativo < atencion < problema < desconectado. El estado del número es el peor de sus
motivos. Cada motivo trae un código estable (sirve para abrir y cerrar incidentes), el texto y qué hacer.
"""
from dataclasses import dataclass, field
from typing import Any

ORDEN = {"operativo": 0, "atencion": 1, "problema": 2, "desconectado": 3}

# Errores de Meta que significan "ya no tenemos acceso a este número" (no se arreglan solos).
CODIGOS_SIN_ACCESO = {190, 200, 10}          # token inválido · permiso retirado · sin permiso
SUBCODIGO_NO_EXISTE = 33                      # error 100/33: el objeto no existe o no tenemos acceso

UMBRAL_FALLAS_HORA = 3                        # entregas fallidas al sistema del developer en la última hora
MENSAJES_POR_NUMERO = 5000                    # igual que developers/consumo.py


@dataclass(frozen=True)
class Motivo:
    codigo: str
    severidad: str          # atencion | problema | desconectado
    texto: str
    accion: str = ""

    def como_dict(self) -> dict[str, str]:
        return {"codigo": self.codigo, "severidad": self.severidad, "texto": self.texto, "accion": self.accion}


@dataclass(frozen=True)
class Senales:
    """Lo que la plataforma ya sabe del número (sin preguntarle a Meta)."""
    destino_pausado: bool = False
    cuenta_vencida: bool = False              # prueba gratis vencida: la cuenta queda en pausa
    fallas_ultima_hora: int = 0
    enviados_mes: int | None = None           # None = no aplica (prueba gratis o línea con agente de Cadabra)


@dataclass(frozen=True)
class Resultado:
    estado: str
    motivos: list[Motivo] = field(default_factory=list)
    calidad: str | None = None
    limite: str | None = None
    estado_meta: str | None = None
    puede_enviar: str | None = None


@dataclass(frozen=True)
class ErrorMeta:
    """Error de la consulta a Meta. transitorio=True: no se sabe nada nuevo y no se cambia el estado."""
    transitorio: bool
    codigo: int | None = None
    subcodigo: int | None = None
    mensaje: str = ""


def clasificar_error(status: int | None, cuerpo: dict[str, Any] | None) -> ErrorMeta:
    """status None = no hubo respuesta (timeout, red). 5xx, límites de Meta y lo desconocido son transitorios."""
    if status is None:
        return ErrorMeta(transitorio=True, mensaje="sin respuesta de Meta")
    e = (cuerpo or {}).get("error") if isinstance(cuerpo, dict) else None
    e = e if isinstance(e, dict) else {}
    codigo = _entero(e.get("code"))
    sub = _entero(e.get("error_subcode"))
    mensaje = str(e.get("message") or "")[:300]
    sin_acceso = codigo in CODIGOS_SIN_ACCESO or (codigo == 100 and sub == SUBCODIGO_NO_EXISTE)
    return ErrorMeta(transitorio=not sin_acceso, codigo=codigo, subcodigo=sub, mensaje=mensaje)


def _entero(v: Any) -> int | None:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def motivos_meta(datos: dict[str, Any]) -> list[Motivo]:
    """Lo que informa Meta del número: estado, si puede enviar y calidad."""
    m: list[Motivo] = []
    estado = str(datos.get("status") or "").upper()
    if estado in ("BANNED", "DELETED", "DISCONNECTED"):
        m.append(Motivo("meta_" + estado.lower(), "desconectado",
                        f"Meta informa que el número {_estado_meta(estado)}.",
                        "Revisa el número en el Administrador de WhatsApp del cliente o escríbenos."))
    elif estado in ("RESTRICTED", "FLAGGED", "RATE_LIMITED"):
        m.append(Motivo("meta_" + estado.lower(), "problema",
                        f"Meta informa que el número {_estado_meta(estado)}.",
                        "Revisa la calidad y las restricciones en el Administrador de WhatsApp del cliente."))
    elif estado in ("PENDING", "UNVERIFIED"):
        m.append(Motivo("meta_pendiente", "atencion", "El número todavía está pendiente de registro en Meta.",
                        "Termina la conexión del número o escríbenos si quedó a medias."))

    salud = datos.get("health_status") if isinstance(datos.get("health_status"), dict) else {}
    puede = str(salud.get("can_send_message") or "").upper()
    if puede == "BLOCKED":
        m.append(Motivo("meta_bloqueado", "problema", _con_detalle("Meta no permite enviar mensajes desde este número.", salud), "Sigue la indicación de Meta o escríbenos."))
    elif puede == "LIMITED":
        m.append(Motivo("meta_limitado", "atencion", _con_detalle("Meta limita los envíos de este número.", salud), "Sigue la indicación de Meta."))

    calidad = str(datos.get("quality_rating") or "").upper()
    if calidad == "RED":
        m.append(Motivo("calidad_roja", "problema", "La calidad del número está en rojo: Meta puede bloquearlo.",
                        "Revisa qué mensajes envías: muchos bloqueos o reportes de los contactos bajan la calidad."))
    elif calidad == "YELLOW":
        m.append(Motivo("calidad_amarilla", "atencion", "La calidad del número bajó a amarillo.",
                        "Revisa qué mensajes envías antes de que pase a rojo."))
    return m


ESTADOS_META = {"banned": "fue bloqueado", "deleted": "fue eliminado", "disconnected": "está desconectado",
                "restricted": "está restringido", "flagged": "fue marcado por baja calidad",
                "rate_limited": "tiene límite de envíos"}


def _estado_meta(estado: str) -> str:
    return ESTADOS_META.get(estado.lower(), "está en estado " + estado.lower())


def _con_detalle(texto: str, salud: dict[str, Any]) -> str:
    detalle = _detalle_salud(salud)
    return f"{texto} {detalle}" if detalle else texto


# Errores de Meta que no tienen que ver con enviar mensajes (llamadas por SIP): se ignoran.
ERRORES_AJENOS = {138024, 138025}
# Los más comunes, en español. Los demás se muestran como los da Meta (en inglés).
ERRORES_META = {
    141006: "hay un problema con el medio de pago de la cuenta de WhatsApp; se bloquean las conversaciones que "
            "inicia la empresa (plantillas)",
    141010: "la empresa no ha pasado la verificación de negocio de Meta",
}


def _detalle_salud(salud: dict[str, Any]) -> str:
    """Causa según Meta: los errores de las entidades BLOQUEADAS primero y después los de las LIMITADAS (máx. 2).
    Se ignoran las entidades que sí pueden enviar y los errores ajenos al envío (p. ej. llamadas SIP)."""
    entidades = [e for e in (salud.get("entities") or []) if isinstance(e, dict)]
    textos: list[str] = []
    for nivel in ("BLOCKED", "LIMITED"):
        for entidad in entidades:
            if str(entidad.get("can_send_message") or "").upper() != nivel:
                continue
            for e in entidad.get("errors") or []:
                e = e if isinstance(e, dict) else {}
                codigo = e.get("error_code")
                if codigo in ERRORES_AJENOS:
                    continue
                texto = ERRORES_META.get(codigo) or str(e.get("error_description") or e.get("possible_solution") or "")
                texto = texto.strip()[:200]
                if texto and texto not in textos:
                    textos.append(texto)
    return ("Meta indica: " + "; ".join(textos[:2]) + ".") if textos else ""


def motivos_internos(s: Senales) -> list[Motivo]:
    m: list[Motivo] = []
    if s.cuenta_vencida:
        m.append(Motivo("prueba_vencida", "problema",
                        "Tu prueba gratis terminó: no se envían mensajes ni se entregan avisos a tu sistema.",
                        "Escríbenos al +56 9 9564 9108 o a contacto@cadabra.cl para activar tu plan."))
    if s.destino_pausado:
        m.append(Motivo("destino_pausado", "problema",
                        "Tu sistema dejó de responder y pausamos el envío de mensajes hacia él.",
                        "Revisa que tu sistema (por ejemplo, el flujo de n8n) esté activo y vuelve a guardar la URL "
                        "en Desarrolladores → Tu sistema para reactivarlo."))
    elif s.fallas_ultima_hora >= UMBRAL_FALLAS_HORA:
        m.append(Motivo("entregas_fallidas", "atencion",
                        f"{s.fallas_ultima_hora} mensajes no se pudieron entregar a tu sistema en la última hora.",
                        "Revisa la Actividad reciente en Desarrolladores para ver qué respondió tu sistema."))
    if s.enviados_mes is not None:
        if s.enviados_mes >= MENSAJES_POR_NUMERO:
            m.append(Motivo("consumo_100", "problema",
                            "El número usó los 5.000 mensajes del mes: los envíos están bloqueados hasta el próximo "
                            "mes (se siguen recibiendo).", "Escríbenos para ampliar el plan."))
        elif s.enviados_mes >= MENSAJES_POR_NUMERO * 80 // 100:
            m.append(Motivo("consumo_80", "atencion", "El número ya usó el 80 % de los mensajes del mes.",
                            "Si vas a necesitar más, escríbenos antes de llegar al tope."))
    return m


def motivo_sin_acceso() -> Motivo:
    return Motivo("sin_acceso", "desconectado",
                  "Cadabra perdió el acceso a este número en Meta (permiso retirado, token inválido o número "
                  "eliminado).", "Vuelve a conectar el número desde Desarrolladores o escríbenos.")


def evaluar(datos_meta: dict[str, Any] | None, error_meta: ErrorMeta | None, senales: Senales) -> Resultado | None:
    """Estado del número. None = Meta no respondió de forma confiable: no se cambia nada en esta revisión."""
    if error_meta is not None and error_meta.transitorio:
        return None
    motivos: list[Motivo] = []
    datos = datos_meta or {}
    if error_meta is not None:
        motivos.append(motivo_sin_acceso())
    else:
        motivos.extend(motivos_meta(datos))
    motivos.extend(motivos_internos(senales))
    # Un código por número: si una regla se repitiera, queda la primera.
    unicos: dict[str, Motivo] = {}
    for mo in motivos:
        unicos.setdefault(mo.codigo, mo)
    lista = sorted(unicos.values(), key=lambda x: -ORDEN[x.severidad])
    estado = lista[0].severidad if lista else "operativo"
    salud = datos.get("health_status") if isinstance(datos.get("health_status"), dict) else {}
    return Resultado(
        estado=estado, motivos=lista,
        calidad=_texto(datos.get("quality_rating")), limite=_texto(datos.get("messaging_limit_tier")),
        estado_meta=_texto(datos.get("status")), puede_enviar=_texto(salud.get("can_send_message")),
    )


def _texto(v: Any) -> str | None:
    return str(v)[:40] if v not in (None, "") else None
