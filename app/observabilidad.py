"""Observabilidad común a los servicios (Fase 3.2).

- `request_id`: cada request recibe uno (o hereda el `X-Request-ID` que mandó
  otro servicio) y vuelve en la respuesta. `interno.llamar` lo propaga, así
  una acción del panel se sigue en los logs del bot con el mismo id.
- Sentry: se activa solo si existe `SENTRY_DSN` (y está instalado
  `sentry-sdk`). Cada evento lleva `service` y `request_id`. Sin PII.

Capa base: no importa ningún servicio.
"""
import logging
import os
import re
import uuid

from flask import g, has_request_context, request

log = logging.getLogger("petra")

HEADER = "X-Request-ID"
_VALIDO = re.compile(r"^[A-Za-z0-9._-]{6,64}$")
SERVICIO = None


def nuevo_id():
    return uuid.uuid4().hex[:16]


def request_id():
    """El id del request actual; fuera de un request, uno nuevo."""
    if has_request_context():
        rid = getattr(g, "request_id", None)
        if rid:
            return rid
    return nuevo_id()


def _iniciar_sentry(servicio):
    dsn = (os.environ.get("SENTRY_DSN") or "").strip()
    if not dsn:
        return False
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
    except ImportError:
        log.warning("[sentry] SENTRY_DSN definido pero sentry-sdk no está instalado")
        return False
    sentry_sdk.init(
        dsn=dsn,
        integrations=[FlaskIntegration()],
        environment=os.environ.get("SENTRY_ENVIRONMENT", "produccion"),
        release=(os.environ.get("RENDER_GIT_COMMIT") or "")[:12] or None,
        server_name=servicio,
        send_default_pii=False,
        traces_sample_rate=float(os.environ.get("SENTRY_TRACES_SAMPLE_RATE") or 0),
    )
    sentry_sdk.set_tag("service", servicio)
    log.info("[sentry] activo para %s", servicio)
    return True


def instalar(app, servicio):
    """Engancha request_id (y Sentry si hay DSN) en la app Flask del servicio."""
    global SERVICIO
    SERVICIO = servicio
    con_sentry = _iniciar_sentry(servicio)

    @app.before_request
    def _poner_request_id():
        recibido = (request.headers.get(HEADER) or "").strip()
        g.request_id = recibido if _VALIDO.match(recibido) else nuevo_id()
        if con_sentry:
            import sentry_sdk
            sentry_sdk.set_tag("request_id", g.request_id)

    @app.after_request
    def _devolver_request_id(resp):
        rid = getattr(g, "request_id", None)
        if rid:
            resp.headers[HEADER] = rid
        return resp

    return app
