"""Fase 2.9: textos, nudges, botones, simulador y admin del panel van por la
API del bot (de punta a punta, con el blueprint real del bot en memoria)."""
import json
import os

import psycopg
import pytest
from flask import Flask

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")
TOK = {"token": os.environ["PANEL_TOKEN"]}
CLAVE = "t29_prueba"
TEL = "570000029001"  # ficticio


@pytest.fixture
def panel(monkeypatch):
    from app import interno
    from app import petra_panel as pp
    from app.bot_petra.interno import petra_interno_bp
    from app.bot_petra.interno_config import petra_config_bp
    from app.panel_server import app

    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    a = Flask("qr")
    a.register_blueprint(petra_interno_bp)
    a.register_blueprint(petra_config_bp)
    bot = a.test_client()

    def llamar(servicio, ruta, datos=None, metodo="POST", **kw):
        r = bot.open(f"/interno/v1{ruta}", method=metodo, json=datos,
                     headers={"Authorization": "Bearer tok"})
        cuerpo = r.get_json(silent=True) or {}
        if r.status_code >= 400:
            raise interno.ErrorInterno("x", status=r.status_code, cuerpo=cuerpo)
        return cuerpo

    monkeypatch.setattr(pp._interno, "llamar", llamar)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        _limpiar(c)
        yield app.test_client(), c
        _limpiar(c)


def _limpiar(c):
    c.execute("DELETE FROM petra_textos WHERE clave LIKE 't29_%%'")
    c.execute("DELETE FROM petra_nudges WHERE clave LIKE 't29_%%'")
    c.execute("DELETE FROM petra_contactos WHERE telefono = %s", (TEL,))


def _flash(r):
    return r.headers.get("Location", "").split("flash=")[-1].split("&")[0]


def test_textos(panel):
    cli, c = panel
    r = cli.post("/panel/petra/textos/upsert",
                 data={**TOK, "clave": CLAVE, "contenido": "Hola", "variables": "a, b"})
    assert _flash(r) == "texto_guardado"
    assert c.execute("SELECT contenido FROM petra_textos WHERE clave=%s",
                     (CLAVE,)).fetchone()[0] == "Hola"
    r = cli.post("/panel/petra/textos/eliminar", data={**TOK, "clave": CLAVE})
    assert _flash(r) == "texto_eliminado"


def test_nudges(panel):
    cli, c = panel
    r = cli.post("/panel/petra/nudges/upsert",
                 data={**TOK, "clave": CLAVE, "estado_origen": "lead", "horas": "3",
                       "texto_clave": CLAVE})
    assert _flash(r) == "nudge_guardado"
    r = cli.post(f"/panel/petra/nudges/{CLAVE}/toggle", data=TOK)
    assert _flash(r) == "nudge_toggled"
    assert c.execute("SELECT activo FROM petra_nudges WHERE clave=%s",
                     (CLAVE,)).fetchone()[0] is False
    r = cli.post(f"/panel/petra/nudges/{CLAVE}/eliminar", data=TOK)
    assert _flash(r) == "nudge_eliminado"


def test_reset_agente(panel):
    cli, c = panel
    cid = c.execute("INSERT INTO petra_contactos (telefono) VALUES (%s) RETURNING id",
                    (TEL,)).fetchone()[0]
    c.execute("INSERT INTO petra_contacto_roles (contacto_id, rol, metadata) "
              "VALUES (%s, 'agente_petra', %s::jsonb)", (cid, json.dumps({})))
    r = cli.get(f"/panel/petra/_admin/reset-agente?token={TOK['token']}&tel={TEL}")
    assert r.status_code == 200 and "rol_eliminado=1" in r.get_data(as_text=True)
    assert cli.get(f"/panel/petra/_admin/reset-agente?token={TOK['token']}"
                   f"&tel=570000029999").status_code == 404


def test_bot_caido(panel, monkeypatch):
    cli, _ = panel
    from app import interno
    from app import petra_panel as pp

    def caido(*a, **kw):
        raise interno.ErrorInterno("no conecta")
    monkeypatch.setattr(pp._interno, "llamar", caido)
    r = cli.post(f"/panel/petra/nudges/{CLAVE}/eliminar", data=TOK)
    assert _flash(r) == "error_bot"
    assert cli.get(f"/panel/petra/_admin/briefing-valentina?token={TOK['token']}"
                   ).status_code == 502
