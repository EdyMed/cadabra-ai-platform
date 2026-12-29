"""Configuración por variables de entorno (prefijo CADABRA_). Ningún secreto vive en el código."""
from functools import lru_cache
from typing import Literal

from pydantic import SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_prefix="CADABRA_", extra="ignore")

    entorno: str = "local"
    database_url: SecretStr | None = None
    redis_url: SecretStr = SecretStr("redis://localhost:6379/0")
    log_level: str = "INFO"

    # Meta. Vacíos por defecto (p. ej. al correr Alembic): el gateway rechaza todo hasta que se configuren.
    meta_app_secret: SecretStr = SecretStr("")
    meta_verify_token: SecretStr = SecretStr("")
    meta_token: SecretStr = SecretStr("")          # token del usuario del sistema de Cadabra (envío)
    meta_graph_version: str = "v21.0"
    # Puerta de entrada: true SOLO cuando el webhook de Meta apunta a la plataforma. Entonces las líneas con
    # motor='n8n' (o sin línea) se reenvían a n8n tal cual, y las con motor='codigo' las atiende la plataforma.
    puerta_entrada: bool = False
    # Alta de líneas (POST /v1/lineas, lo llama el panel tras el Embedded Signup). Sin clave, el endpoint no opera.
    admin_clave: SecretStr = SecretStr("")         # encabezado X-Cadabra-Admin
    url_publica: str = "https://plataforma.appcadabra.cl"   # a dónde apunta el webhook propio de cada línea
    url_panel: str = "https://agente.appcadabra.cl/crm"     # enlaces /conectar/<token> para clientes de developers
    motor_lineas_nuevas: Literal["codigo", "n8n", "webhook"] = "codigo"

    # Developers (motor 'webhook', API keys, webhooks salientes)
    firma_maestra: SecretStr = SecretStr("")       # deriva el secreto de firma de cada destino (developers/firma.py)
    limite_api_minuto: int = 60                    # llamadas por minuto por API key
    webhook_timeout_segundos: float = 10.0         # espera máxima a la respuesta del sistema del developer
    webhook_max_fallas: int = 20                   # fallas seguidas antes de pausar el destino
    # Ventana para descartar reintentos de Meta del mismo message_id.
    dedupe_ttl_segundos: int = 172_800

    # Correos (avisos de consumo del plan Developer, developers/consumo.py). Mismo Resend y remitente que el panel.
    resend_api_key: SecretStr = SecretStr("")
    resend_from_email: str = ""
    aviso_cadabra_email: str = "contacto@cadabra.cl"   # copia de cada aviso a Cadabra

    # Tablero de salud de los números (salud/). Apagado por defecto: se enciende tras aplicar la migración 0009.
    salud_activa: bool = False
    salud_cada_segundos: int = 900                 # cada cuánto se revisa cada número (consulta de solo lectura a Meta)

    # Motor del agente
    modo_ensayo: bool = True                       # True: procesa y registra, pero NO envía ni escribe en el CRM
    debounce_segundos: float = 8.0                 # espera para agrupar mensajes seguidos (igual que n8n)
    openai_api_key: SecretStr = SecretStr("")
    modelo: str = "gpt-4o-mini"
    temperatura: float = 0.3
    max_iteraciones: int = 6                       # pasos del agente por turno (n8n: maxIterations = 6)
    zona_horaria: str = "America/Santiago"
    modelo_puntaje: str = "gpt-4o-mini"            # clasificador del puntaje del lead (igual que n8n)
    modelo_audio: str = "whisper-1"                # notas de voz (igual que n8n)
    modelo_vision: str = "gpt-4o"                  # lectura de fotos (igual que n8n)
    # Filtro de alcance (conversations/alcance.py): ¿el documento o la foto del cliente tiene relación con el negocio?
    # "apagado" | "registrar" (clasifica y anota en el registro de la ejecución, sin bloquear) | "activo" (bloquea lo ajeno).
    filtro_alcance: Literal["apagado", "registrar", "activo"] = "registrar"
    modelo_alcance: str = "gpt-4o-mini"
    alcance_timeout_segundos: float = 12.0

    # n8n: integraciones que siguen allá (Calendar, alerta al vendedor, contador, coexistencia)
    n8n_url: str = "https://appcadabra-cadabra-project.jmyxxj.easypanel.host"
    n8n_clave: SecretStr = SecretStr("")           # encabezado X-Cadabra-Clave de los webhooks internos


@lru_cache
def get_settings() -> Settings:
    return Settings()
