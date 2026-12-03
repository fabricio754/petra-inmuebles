"""Entry point del servicio PROPIETARIOS (número Petra vía Kapso).

Flask app independiente que corre SOLO lo relacionado al número de Petra
que recibe mensajes de Kapso:
  - Webhook `/webhook/kapso` (mensajes entrantes de propietarios).
  - Proxy `/petra-media/<fname>` (sirve videos a plantillas de Kapso).
  - Scheduler con los 3 jobs de Kapso (bienvenidas, pipeline, asistente).

Se arranca en Render con:
    gunicorn -w 1 --threads 16 --timeout 120 -b 0.0.0.0:$PORT app.propietarios_server:app

(`app.propietarios_server` es un alias de este módulo; también sirve
`app.propietarios.server:app`.)

El servicio que corre `app.server:app` (bot QR) sigue siendo el que recibe
los webhooks de Meta direct API y corre los ~20 crons del bot de agentes/
visitantes QR. Ambos comparten la misma DB `petra-db-prod` y las env vars
del env group `petra-shared-secrets`.

Ver CLAUDE.md sección "Arquitectura" para el mapa completo.
"""
import logging
import os
import socket

from dotenv import load_dotenv

socket.setdefaulttimeout(20)
load_dotenv()

# Sentry opt-in, idéntico a app/server.py y app/panel_server.py.
_SENTRY_DSN = (os.environ.get("SENTRY_DSN") or "").strip()
if _SENTRY_DSN:
    try:
        import sentry_sdk
        from sentry_sdk.integrations.flask import FlaskIntegration
        sentry_sdk.init(
            dsn=_SENTRY_DSN,
            integrations=[FlaskIntegration()],
            environment=os.environ.get("SENTRY_ENV", "prod"),
            release=os.environ.get("RENDER_GIT_COMMIT", "")[:12] or None,
            traces_sample_rate=0.0,
            profiles_sample_rate=0.0,
            send_default_pii=False,
        )
    except Exception:
        logging.getLogger("petra").exception(
            "[sentry] init falló en propietarios_server")

from flask import Flask, Response, abort, render_template, request

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("petra.propietarios_server")

# Templates y estáticos compartidos viven en app/templates y app/static.
_APP_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
app = Flask(__name__,
            template_folder=os.path.join(_APP_DIR, "templates"),
            static_folder=os.path.join(_APP_DIR, "static"))
from app import observabilidad  # noqa: E402
observabilidad.instalar(app, "propietarios")


# API interna (Fase 2): el panel pide cambios de propietarios por acá.
from app.propietarios.interno import interno_bp  # noqa: E402
app.register_blueprint(interno_bp)


@app.get("/")
def health():
    """Health check del servicio propietarios."""
    return {"status": "ok", "service": "petra-propietarios"}


@app.get("/privacidad")
def privacidad():
    return render_template("privacidad.html")


@app.get("/petra/privacidad")
def petra_privacidad():
    return render_template("privacidad.html")


@app.get("/petra-media/<path:fname>")
def petra_media_proxy(fname):
    """Proxy público que sirve media (video/image/doc) desde GitHub raw
    con el Content-Type correcto. Las plantillas de Kapso referencian
    URLs de este endpoint. Duplica a app.server.petra_media_proxy porque
    ambos servicios lo sirven hasta que migremos las URLs de templates.
    """
    import requests
    repo = (os.environ.get("PETRA_MEDIA_GITHUB_REPO")
            or "fabricio754/petra-videos").strip()
    branch = (os.environ.get("PETRA_MEDIA_GITHUB_BRANCH")
              or "videos").strip()
    if ".." in fname or "://" in fname:
        abort(400)
    raw_url = f"https://raw.githubusercontent.com/{repo}/{branch}/{fname}"
    try:
        r = requests.get(raw_url, timeout=30)
    except Exception:
        abort(502)
    if not r.ok:
        abort(r.status_code)
    ext = fname.rsplit("?", 1)[0].rsplit(".", 1)[-1].lower()
    ctype = {
        "mp4": "video/mp4", "mov": "video/quicktime", "3gp": "video/3gpp",
        "jpg": "image/jpeg", "jpeg": "image/jpeg",
        "png": "image/png", "webp": "image/webp",
        "pdf": "application/pdf",
    }.get(ext, "application/octet-stream")
    headers = {
        "Content-Type": ctype,
        "Content-Length": str(len(r.content)),
        "Cache-Control": "public, max-age=3600",
        "Access-Control-Allow-Origin": "*",
    }
    return Response(r.content, status=200, headers=headers)


@app.route("/webhook/kapso", methods=["GET", "POST"])
def webhook_kapso():
    """Recibe eventos de Kapso (mensajes entrantes, estados, echoes).
    Devuelve 200 siempre para que Kapso no reintente.
    """
    if request.method == "GET":
        return {"ok": True, "endpoint": "/webhook/kapso"}, 200

    try:
        payload = request.get_json(force=True, silent=True) or {}
    except Exception:
        payload = {}

    try:
        import json as _json
        log.info("[kapso webhook] body=%s", _json.dumps(payload)[:2000])
    except Exception:
        log.info("[kapso webhook] body=<unparseable>")

    try:
        from app.propietarios import petra_kapso as _k
        resultado = _k.procesar_webhook(payload)
        log.info("[kapso webhook] resultado=%s", resultado)
    except Exception as e:
        log.exception("[kapso webhook] procesar_webhook excepcion: %s", e)

    return {"ok": True}, 200


# Scheduler: solo los 3 jobs del lado Kapso (app/propietarios/scheduler.py).
# No importa app.scheduler, que tiene los ~20 crons del bot QR.
from app.propietarios import scheduler as scheduler_propietarios  # noqa: E402
scheduler_propietarios.iniciar()
