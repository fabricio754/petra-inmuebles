"""Herramientas de la cadena de producción (Productora · etapa 2) del MCP:
llaman la API interna del panel y ninguna puede aprobar, devolver ni soltar."""
import json

import pytest
from flask import Flask

from app import interno


@pytest.fixture
def llamadas(monkeypatch):
    reg = {"llamadas": [], "resp": {"ok": True}}

    def falso(servicio, ruta, datos=None, metodo="POST", timeout=10, origen=None):
        reg["llamadas"].append((servicio, metodo, ruta, datos))
        return reg["resp"]
    monkeypatch.setattr(interno, "llamar", falso)
    return reg


@pytest.fixture
def c(monkeypatch):
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    return app.test_client()


def _llamar(c, tool, args):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": tool, "arguments": args}},
               headers={"Authorization": "Bearer llave-test"})
    assert r.status_code == 200, r.get_json()
    return json.loads(r.get_json()["result"]["content"][0]["text"])


NOMBRES = ("piezas_listar", "pieza_crear", "pieza_avanzar", "pieza_bloquear", "pieza_desbloquear",
           "pieza_historia", "revisiones_leer", "reglas_estilo_leer", "agentes_confianza_leer")


def test_estan_y_ninguna_decide():
    from app.petra_mcp import _TOOLS, _TOOL_FNS
    nombres = {t["name"] for t in _TOOLS}
    for n in NOMBRES:
        assert n in nombres and n in _TOOL_FNS
    for n in _TOOL_FNS:
        assert not any(p in n for p in ("aprobar", "devolver", "soltar")), n


def test_rutas(c, llamadas):
    _llamar(c, "piezas_listar", {"marca": "inm", "etapa": "editar", "estado": "bloqueadas"})
    _llamar(c, "pieza_crear", {"marca": "SP", "tipo": "trabajo_desde_casa", "publico": "agentes_petra",
                               "titulo": "x", "origen": "semanal"})
    _llamar(c, "pieza_avanzar", {"pieza_id": 7, "etapa_nueva": "publicar", "agente": "Editor",
                                 "nota": "listo", "enlace": "https://x/v.mp4"})
    _llamar(c, "pieza_bloquear", {"pieza_id": 7, "motivo": "falta voz"})
    _llamar(c, "pieza_desbloquear", {"pieza_id": 7})
    _llamar(c, "pieza_historia", {"pieza_id": 7})
    _llamar(c, "revisiones_leer", {"agente": "Editor"})
    _llamar(c, "reglas_estilo_leer", {"marca": "INM"})
    _llamar(c, "agentes_confianza_leer", {})
    got = [(m, r) for _, m, r, _ in llamadas["llamadas"]]
    assert got == [
        ("GET", "/productora/piezas?marca=INM&etapa=editar&estado=bloqueadas"),
        ("POST", "/productora/piezas"),
        ("POST", "/productora/piezas/7/avanzar"),
        ("POST", "/productora/piezas/7/bloqueo"),
        ("POST", "/productora/piezas/7/bloqueo"),
        ("GET", "/productora/piezas/7"),
        ("GET", "/productora/revisiones?agente=Editor"),
        ("GET", "/productora/reglas?marca=INM"),
        ("GET", "/productora/confianza"),
    ]
    assert all(s == "panel" for s, *_ in llamadas["llamadas"])
    assert llamadas["llamadas"][3][3]["bloqueado"] is True
    assert llamadas["llamadas"][4][3]["bloqueado"] is False


def test_errores_sin_llamar(c, llamadas):
    assert "error" in _llamar(c, "pieza_avanzar", {"pieza_id": 1, "etapa_nueva": "revision",
                                                   "agente": "x", "nota": "y"})
    assert "error" in _llamar(c, "pieza_avanzar", {"etapa_nueva": "publicar"})
    assert "error" in _llamar(c, "pieza_bloquear", {"pieza_id": 1})
    assert "error" in _llamar(c, "reglas_estilo_leer", {})
    assert "error" in _llamar(c, "piezas_listar", {"marca": "XX"})
    assert llamadas["llamadas"] == []
