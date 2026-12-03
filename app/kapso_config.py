"""Configuración de Kapso (BSP de WhatsApp) compartida por servicios.

Capa base: la usan propietarios (envíos) y el panel (plantillas y números)
sin importarse entre sí. El número activo sale de `petra_kapso_numeros`
(si hay uno marcado), si no de las env vars.

Env: KAPSO_API_KEY, KAPSO_BASE_URL, KAPSO_PHONE_NUMBER_ID, KAPSO_WABA_ID,
KAPSO_GRAPH_VERSION.
"""
import logging
import os

_LOG = logging.getLogger(__name__)

DEFAULT_GRAPH_VERSION = "v24.0"
# URL base real del proxy de Kapso para la Graph API de Meta.
DEFAULT_BASE_URL = "https://api.kapso.ai/meta/whatsapp"


def _activo(columna):
    """Valor de `columna` del número marcado activo en DB, o ''."""
    try:
        from app import db as _db
        with _db._conexion_directa() as conn, conn.cursor() as cur:
            cur.execute(f"SELECT {columna} FROM petra_kapso_numeros WHERE activo LIMIT 1")
            row = cur.fetchone()
            if row and row[0]:
                return str(row[0]).strip()
    except Exception as e:
        _LOG.debug("[kapso] no pude leer %s activo: %s", columna, e)
    return ""


def phone_id_activo():
    return _activo("phone_id")


def waba_id_activo():
    return _activo("waba_id")


def config():
    """(base_url, api_key, phone_id, graph_version)."""
    base = (os.environ.get("KAPSO_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    # Valor viejo que apuntaba al host equivocado (app.kapso.ai): se corrige.
    if "app.kapso.ai" in base or "/api/meta" in base:
        base = DEFAULT_BASE_URL
    api_key = (os.environ.get("KAPSO_API_KEY") or "").strip()
    # Prioridad: DB (petra_kapso_numeros activo) > env KAPSO_PHONE_NUMBER_ID.
    phone_id = phone_id_activo() or (os.environ.get("KAPSO_PHONE_NUMBER_ID") or "").strip()
    version = (os.environ.get("KAPSO_GRAPH_VERSION") or DEFAULT_GRAPH_VERSION).strip()
    return base, api_key, phone_id, version


def is_ready():
    base, api_key, phone_id, _ = config()
    return bool(base and api_key and phone_id)
