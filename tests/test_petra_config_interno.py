"""Fase 2.8: API interna del bot para la configuración de agentes."""
import os

import psycopg
import pytest
from flask import Flask

from app.bot_petra.interno_config import petra_config_bp

H = {"Authorization": "Bearer tok"}
CLAVE = "t28_prueba"

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


def _db():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


def _limpiar(c):
    c.execute("DELETE FROM petra_textos WHERE clave LIKE 't28_%%'")
    c.execute("DELETE FROM petra_nudges WHERE clave LIKE 't28_%%'")


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    app = Flask(__name__)
    app.register_blueprint(petra_config_bp)
    with _db() as c:
        _limpiar(c)
        yield app.test_client(), c
        _limpiar(c)


def test_token(cliente):
    cli, _ = cliente
    assert cli.post("/interno/v1/textos", json={}).status_code == 401


def test_textos(cliente):
    cli, c = cliente
    assert cli.post("/interno/v1/textos", headers=H, json={"clave": CLAVE}).status_code == 400
    r = cli.post("/interno/v1/textos", headers=H,
                 json={"clave": CLAVE, "contenido": "Hola {nombre}", "variables": ["nombre"]})
    assert r.status_code == 200
    from app.petra_agents.textos import t
    assert t(CLAVE, nombre="Ana") == "Hola Ana"  # caché del proceso ya invalidado

    cli.post("/interno/v1/textos/activo", headers=H, json={"clave": CLAVE, "activo": False})
    assert c.execute("SELECT activo FROM petra_textos WHERE clave=%s",
                     (CLAVE,)).fetchone()[0] is False
    cli.post("/interno/v1/textos/eliminar", headers=H, json={"clave": CLAVE})
    assert c.execute("SELECT 1 FROM petra_textos WHERE clave=%s", (CLAVE,)).fetchone() is None


def test_nudges(cliente):
    cli, c = cliente
    assert cli.post("/interno/v1/nudges", headers=H,
                    json={"clave": CLAVE, "horas": 0}).status_code == 400
    assert cli.post("/interno/v1/nudges", headers=H,
                    json={"clave": CLAVE, "estado_origen": "lead", "horas": 5,
                          "texto_clave": CLAVE}).status_code == 200
    r = cli.post(f"/interno/v1/nudges/{CLAVE}/alternar", headers=H)
    assert r.get_json()["activo"] is False
    assert cli.post("/interno/v1/nudges/t28_no/alternar", headers=H).status_code == 404
    cli.post(f"/interno/v1/nudges/{CLAVE}/eliminar", headers=H)
    assert c.execute("SELECT 1 FROM petra_nudges WHERE clave=%s", (CLAVE,)).fetchone() is None


def test_enviar_manual_validaciones(cliente):
    cli, _ = cliente
    assert cli.post("/interno/v1/nudges/enviar-manual", headers=H,
                    json={"telefono": "abc"}).status_code == 400
    assert cli.post("/interno/v1/nudges/enviar-manual", headers=H,
                    json={"telefono": "570000028999"}).status_code == 404


def test_botones_override_invalido(cliente):
    cli, _ = cliente
    r = cli.post("/interno/v1/botones/override", headers=H, json={})
    assert r.status_code == 400


def test_config_vista(cliente):
    cli, _ = cliente
    cli.post("/interno/v1/textos", headers=H, json={"clave": CLAVE, "contenido": "x"})
    d = cli.get("/interno/v1/config/vista", headers=H).get_json()
    t = next(t for t in d["textos"] if t["clave"] == CLAVE)
    assert isinstance(t["updated_at"], str)
    assert d["presets"] and {"key", "label", "estado_real"} <= set(d["presets"][0])
    assert isinstance(d["nudges"], list)
