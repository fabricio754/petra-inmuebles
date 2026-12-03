"""Fase 2.13: la home del panel y v2/automatizaciones leen la config de
agentes desde el bot (/config/vista) en vez de importar app.petra_agents."""
import os

import psycopg
import pytest
from flask import Flask

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")
TOK = {"token": os.environ["PANEL_TOKEN"]}
CLAVE = "t213_prueba"


def _bot_fake(monkeypatch, caido=False):
    from app import interno
    from app import petra_panel as pp
    from app.bot_petra.interno_config import petra_config_bp

    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    a = Flask("qr")
    a.register_blueprint(petra_config_bp)
    bot = a.test_client()
    llamadas = []

    def llamar(servicio, ruta, datos=None, metodo="POST", **kw):
        llamadas.append((metodo, ruta))
        if caido:
            raise interno.ErrorInterno("caido", status=None, cuerpo={})
        r = bot.open(f"/interno/v1{ruta}", method=metodo, json=datos,
                     headers={"Authorization": "Bearer tok"})
        return r.get_json(silent=True) or {}

    monkeypatch.setattr(pp._interno, "llamar", llamar)
    return llamadas


@pytest.fixture
def db():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("DELETE FROM petra_textos WHERE clave LIKE 't213_%%'")
        yield c
        c.execute("DELETE FROM petra_textos WHERE clave LIKE 't213_%%'")


def test_config_agentes_convierte_fechas(monkeypatch, db):
    from app import petra_panel as pp
    from app.petra_agents import textos
    textos.upsert_texto(clave=CLAVE, contenido="x", updated_by="test")
    llamadas = _bot_fake(monkeypatch)
    v = pp._config_agentes()
    assert ("GET", "/config/vista") in llamadas
    t = next(t for t in v["textos"] if t["clave"] == CLAVE)
    assert hasattr(t["updated_at"], "strftime")
    assert v["presets"] and "estado_real" in v["presets"][0]


def test_config_agentes_bot_caido(monkeypatch):
    from app import petra_panel as pp
    _bot_fake(monkeypatch, caido=True)
    assert pp._config_agentes() == {"textos": [], "nudges": [], "presets": []}


def test_pantallas_cargan(monkeypatch, db):
    from app.panel_server import app
    llamadas = _bot_fake(monkeypatch)
    cli = app.test_client()
    assert cli.get("/panel/petra/v2/automatizaciones", query_string=TOK).status_code == 200
    assert ("GET", "/config/vista") in llamadas


def test_pantallas_cargan_con_bot_caido(monkeypatch, db):
    from app.panel_server import app
    _bot_fake(monkeypatch, caido=True)
    cli = app.test_client()
    assert cli.get("/panel/petra/v2/automatizaciones", query_string=TOK).status_code == 200


def test_home_carga(monkeypatch, db):
    from app.panel_server import app
    llamadas = _bot_fake(monkeypatch)
    r = app.test_client().get("/panel/petra", query_string=TOK)
    assert r.status_code == 200
    assert ("GET", "/config/vista") in llamadas
