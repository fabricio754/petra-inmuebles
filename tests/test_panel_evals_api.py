"""Fase 2.21: el panel pide los evals al bot (/interno/v1), no los importa."""
import json
import os
from pathlib import Path

import pytest
from flask import Flask

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")
TOK = os.environ["PANEL_TOKEN"]


@pytest.fixture
def panel(monkeypatch):
    from app import interno
    from app import petra_panel as pp
    from app.bot_petra.interno_evals import petra_evals_bp
    from app.panel_server import app

    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    a = Flask("qr")
    a.register_blueprint(petra_evals_bp)
    bot = a.test_client()

    def llamar(servicio, ruta, datos=None, metodo="POST", **kw):
        r = bot.open(f"/interno/v1{ruta}", method=metodo, json=datos,
                     headers={"Authorization": "Bearer tok"})
        cuerpo = r.get_json(silent=True) or {}
        if r.status_code >= 400:
            raise interno.ErrorInterno("x", status=r.status_code, cuerpo=cuerpo)
        return cuerpo

    monkeypatch.setattr(pp._interno, "llamar", llamar)
    return app.test_client()


def test_vista_y_correr(panel, monkeypatch):
    from app.evals import runner
    monkeypatch.setattr(runner, "_correr_caso", lambda p: (True, p.stem, []))
    r = panel.get(f"/panel/petra/evals?token={TOK}")
    assert r.status_code == 200
    n = len(list(runner.GOLDEN_DIR.glob("*.json")))
    r = panel.post("/panel/petra/evals/run", data={"token": TOK})
    assert r.status_code == 200 and f"{n}" in r.get_data(as_text=True)


def test_e2e(panel, monkeypatch):
    from app.evals_e2e import runner
    monkeypatch.setattr(runner, "_listar", lambda: [Path("a.json")])
    monkeypatch.setattr(runner, "run_golden", lambda p, verbose=True: (True, {"name": "a"}))
    r = panel.get(f"/panel/petra/_admin/run-evals?token={TOK}")
    assert r.status_code == 200 and json.loads(r.data)["ok"] == 1
    assert panel.get(f"/panel/petra/_admin/run-evals?token={TOK}&name=zz").status_code == 404


def test_bot_caido(panel, monkeypatch):
    from app import interno
    from app import petra_panel as pp

    def caido(*a, **kw):
        raise interno.ErrorInterno("no conecta")
    monkeypatch.setattr(pp._interno, "llamar", caido)
    assert panel.get(f"/panel/petra/evals?token={TOK}").status_code == 200
    assert panel.get(f"/panel/petra/_admin/run-evals?token={TOK}").status_code == 502
