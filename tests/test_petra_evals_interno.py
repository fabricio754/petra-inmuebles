"""Fase 2.20: los evals corren en el bot; el panel los pide por /interno/v1."""
import pytest
from flask import Flask

from app.bot_petra.interno_evals import petra_evals_bp

H = {"Authorization": "Bearer tok"}


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    app = Flask(__name__)
    app.register_blueprint(petra_evals_bp)
    return app.test_client()


def test_requiere_token(cli):
    assert cli.get("/interno/v1/evals/casos").status_code == 401


def test_casos(cli):
    r = cli.get("/interno/v1/evals/casos", headers=H).get_json()
    assert r["ok"] and r["casos"] and all("file" in c for c in r["casos"])


def test_correr(cli, monkeypatch):
    from app.evals import runner

    def caso(p):
        print("log", p.name)
        return (p.name != r_falla, p.stem, [] if p.name != r_falla else ["x"])
    r_falla = sorted(runner.GOLDEN_DIR.glob("*.json"))[0].name
    monkeypatch.setattr(runner, "_correr_caso", caso)
    r = cli.post("/interno/v1/evals/correr", headers=H).get_json()
    assert r["total"] == len(r["casos"]) and r["pasaron"] == r["total"] - 1
    assert "log" in r["log"]


def test_e2e(cli, monkeypatch, tmp_path):
    from app.evals_e2e import runner
    from pathlib import Path
    monkeypatch.setattr(runner, "_listar", lambda: [Path("a.json"), Path("b.json")])
    monkeypatch.setattr(runner, "run_golden",
                        lambda p, verbose=True: (p.stem == "a", {"name": p.stem}))
    monkeypatch.setattr(runner, "BASELINE_FILE", tmp_path / "base.json")
    r = cli.post("/interno/v1/evals-e2e/correr", headers=H, json={"baseline": True}).get_json()
    assert (r["total"], r["ok"], r["failed"]) == (2, 1, 1)
    assert (tmp_path / "base.json").exists()
    r = cli.post("/interno/v1/evals-e2e/correr", headers=H, json={"name": "zz"})
    assert r.status_code == 404
