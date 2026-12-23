"""Herramientas de Productora del MCP: llaman la API interna del panel
(/interno/v1/productora/*), filtran por marca y nunca aprueban."""
import json
import re

import pytest
from flask import Flask

from app import interno
import petra_comun as _pc


@pytest.fixture
def llamadas(monkeypatch):
    reg = {"llamadas": [], "resp": {"ok": True}}

    def falso(servicio, ruta, datos=None, metodo="POST", timeout=10, origen=None):
        reg["llamadas"].append((servicio, metodo, ruta, datos))
        r = reg["resp"]
        if isinstance(r, Exception):
            raise r
        return r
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


def test_estan_en_la_lista():
    from app.petra_mcp import _TOOLS, _TOOL_FNS
    nombres = {t["name"] for t in _TOOLS}
    for n in ("metricas_guardar", "metricas_leer", "pauta_candidatos", "pauta_proponer",
              "pauta_pendientes", "pauta_actualizar"):
        assert n in nombres and n in _TOOL_FNS


def test_llaman_las_rutas_del_contrato(c, llamadas):
    fila = {"marca": "SP", "red": "tiktok", "id_publicacion": "1", "fecha_medicion": "2026-12-22"}
    _llamar(c, "metricas_guardar", {"filas": [fila]})
    _llamar(c, "metricas_leer", {"marca": "inm", "desde": "2026-12-01", "red": "tiktok"})
    _llamar(c, "pauta_candidatos", {"marca": "SP"})
    _llamar(c, "pauta_proponer", {"marca": "SP", "red": "tiktok", "id_publicacion": "1",
                                  "presupuesto_dia": 15000, "dias": 5})
    _llamar(c, "pauta_pendientes", {})
    _llamar(c, "pauta_pendientes", {"marca": "INM"})
    _llamar(c, "pauta_actualizar", {"id": 7, "estado": "activa", "id_campana": "SP · 1",
                                    "marca": "SP"})
    assert llamadas["llamadas"] == [
        ("panel", "POST", "/productora/metricas", {"filas": [fila]}),
        ("panel", "GET", "/productora/metricas?marca=INM&desde=2026-12-01&red=tiktok", None),
        ("panel", "GET", "/productora/candidatos?marca=SP", None),
        ("panel", "POST", "/productora/pauta",
         {"marca": "SP", "red": "tiktok", "id_publicacion": "1", "presupuesto_dia": 15000,
          "dias": 5, "notas": None}),
        ("panel", "GET", "/productora/pauta/pendientes", None),
        ("panel", "GET", "/productora/pauta/pendientes?marca=INM", None),
        ("panel", "POST", "/productora/pauta/7",
         {"estado": "activa", "id_campana": "SP · 1", "marca": "SP"}),
    ]
    contrato = json.loads(_pc.CONTRATO.read_text(encoding="utf-8"))
    rutas = {(r["metodo"], r["ruta"]) for r in contrato["rutas"] if r["servicio"] == "panel"}
    for _, metodo, ruta, _ in llamadas["llamadas"]:
        assert (metodo, re.sub(r"/\d+$", "/1", ruta.split("?")[0])) in rutas


def test_validaciones_no_llaman_al_panel(c, llamadas):
    assert "error" in _llamar(c, "metricas_guardar", {"filas": []})
    assert "error" in _llamar(c, "metricas_guardar", {"filas": [{}] * 201})
    assert "error" in _llamar(c, "metricas_leer", {})
    assert "error" in _llamar(c, "pauta_candidatos", {"marca": "SP,INM"})
    assert "error" in _llamar(c, "pauta_proponer", {"marca": "XX"})
    assert "error" in _llamar(c, "pauta_pendientes", {"marca": "otra"})
    assert "Fabricio" in _llamar(c, "pauta_actualizar", {"id": 7, "estado": "aprobada"})["error"]
    assert "error" in _llamar(c, "pauta_actualizar", {"id": 7, "estado": "borrada"})
    assert "error" in _llamar(c, "pauta_actualizar", {"estado": "activa"})
    assert llamadas["llamadas"] == []


def test_error_del_panel_vuelve_como_error(c, llamadas):
    llamadas["resp"] = interno.ErrorInterno("panel respondió 403", status=403,
                                            cuerpo={"error": "solo una persona aprueba"})
    r = _llamar(c, "pauta_actualizar", {"id": 7, "estado": "activa"})
    assert r["status"] == 403 and r["detalle"] == {"error": "solo una persona aprueba"}
