"""Entry point del servicio PANEL.

Flask app independiente que corre SOLO el panel admin
(`/panel/petra/*`), sin webhooks de WhatsApp ni scheduler.

Se arranca en Render con:
    gunicorn -w 1 --threads 16 --timeout 120 -b 0.0.0.0:$PORT app.panel_server:app

El servicio que corre `app.server:app` (bot) sigue siendo el que recibe
los webhooks de WhatsApp/Kapso y dispara el scheduler. Ambos comparten
la misma DB `petra-db-prod`.

Ver CLAUDE.md sección "Arquitectura" para el mapa completo.
"""
import logging
import os
import socket

from dotenv import load_dotenv

# Mismo socket timeout defensivo que app/server.py.
socket.setdefaulttimeout(20)

load_dotenv()

# Sentry opt-in, idéntico a app/server.py.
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
        logging.getLogger("petra").exception("[sentry] init falló en panel_server")

from flask import Flask, render_template

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("petra.panel_server")

app = Flask(__name__)
from app import observabilidad  # noqa: E402
observabilidad.instalar(app, "panel")

# El panel admin (único blueprint real de este servicio).
from app.petra_panel import petra_panel_bp  # noqa: E402
app.register_blueprint(petra_panel_bp)


@app.get("/")
def health():
    """Health check del servicio panel."""
    return {"status": "ok", "service": "petra-panel"}


@app.get("/privacidad")
def privacidad():
    """Política de privacidad pública (compartida con el bot)."""
    return render_template("privacidad.html")


@app.get("/petra/privacidad")
def petra_privacidad():
    """Política de privacidad bajo /petra/ (alias)."""
    return render_template("privacidad.html")
