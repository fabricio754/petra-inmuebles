"""API interna entre servicios (Fase 2 del plan de separación).

Cada servicio expone `/interno/v1/*` para que los otros (sobre todo el panel)
le pidan cambios en SUS datos en vez de escribir directo en sus tablas.

Servidor:  `requiere_token` protege la ruta con `PETRA_INTERNO_TOKEN`
           (header `Authorization: Bearer <token>`).
Cliente:   `llamar("propietarios", "/seguimiento/12/marcar", {...})`.

URLs: primero la red privada de Render (más rápida, no sale a internet);
si no conecta, la URL pública. Se pueden pisar con PETRA_<SERVICIO>_URL.
Capa base: no importa ningún servicio.
"""
import functools
import hmac
import logging
import os

import requests
from flask import g, jsonify, request

from app import observabilidad

log = logging.getLogger("petra")

VERSION = "v1"

_SERVICIOS = {
    # servicio: (env que pisa la URL, red privada, pública)
    "qr": ("PETRA_QR_URL", "http://petra-inmuebles-prod:10000",
           "https://petra-inmuebles.onrender.com"),
    "propietarios": ("PETRA_PROPIETARIOS_URL", "http://petra-propietarios-prod:10000",
                     "https://petra-propietarios-prod.onrender.com"),
    "panel": ("PETRA_PANEL_URL", "http://petra-panel-prod:10000",
              "https://panel.soypetra.com"),
}


class ErrorInterno(Exception):
    """La llamada a otro servicio falló (red, auth o respuesta de error)."""

    def __init__(self, mensaje, status=None, cuerpo=None):
        super().__init__(mensaje)
        self.status = status
        self.cuerpo = cuerpo


def _token():
    return (os.environ.get("PETRA_INTERNO_TOKEN") or "").strip()


def requiere_token(vista):
    """Decorador para rutas /interno/*: exige el token compartido."""
    @functools.wraps(vista)
    def envuelta(*a, **kw):
        esperado = _token()
        if not esperado:
            log.error("[interno] PETRA_INTERNO_TOKEN no configurado — rechazo %s",
                      request.path)
            return jsonify({"error": "interno_sin_configurar"}), 503
        auth = request.headers.get("Authorization") or ""
        recibido = auth[7:].strip() if auth[:7].lower() == "bearer " else ""
        if not hmac.compare_digest(recibido.encode(), esperado.encode()):
            log.warning("[interno] token inválido en %s (desde %s)", request.path,
                        request.headers.get("X-Petra-Servicio") or "?")
            return jsonify({"error": "no_autorizado"}), 401
        log.info("[interno] %s %s desde=%s rid=%s", request.method, request.path,
                 request.headers.get("X-Petra-Servicio") or "?",
                 getattr(g, "request_id", None) or request.headers.get(observabilidad.HEADER))
        return vista(*a, **kw)
    return envuelta


def _urls(servicio):
    env, privada, publica = _SERVICIOS[servicio]
    propia = (os.environ.get(env) or "").strip().rstrip("/")
    return [propia] if propia else [privada, publica]


def llamar(servicio, ruta, datos=None, metodo="POST", timeout=10, origen=None):
    """Llama `/interno/v1<ruta>` del servicio y devuelve el JSON.

    Lanza ErrorInterno si no hay token, si no conecta o si responde >= 400.
    """
    token = _token()
    if not token:
        raise ErrorInterno("PETRA_INTERNO_TOKEN no configurado")
    headers = {"Authorization": f"Bearer {token}",
               "X-Petra-Servicio": origen or os.environ.get("PETRA_SERVICIO", "?"),
               observabilidad.HEADER: observabilidad.request_id()}
    ultimo = None
    for base in _urls(servicio):
        url = f"{base}/interno/{VERSION}{ruta}"
        try:
            r = requests.request(metodo, url, json=datos, headers=headers,
                                 timeout=(3, timeout))
        except requests.ConnectionError as e:
            ultimo = e
            log.info("[interno] %s no conecta (%s); pruebo la siguiente URL", base, e)
            continue
        except requests.RequestException as e:
            raise ErrorInterno(f"{servicio}{ruta}: {e}") from e
        try:
            cuerpo = r.json()
        except ValueError:
            cuerpo = {"texto": r.text[:500]}
        if r.status_code >= 400:
            raise ErrorInterno(f"{servicio}{ruta} respondió {r.status_code}",
                               status=r.status_code, cuerpo=cuerpo)
        return cuerpo
    raise ErrorInterno(f"{servicio}{ruta}: no conecta ({ultimo})")
