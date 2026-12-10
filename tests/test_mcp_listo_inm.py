"""MCP: actualizar_conjunto con listo_inm (misma columna que el toggle
«Listo para INM» del panel y que lee listar_listos_inm)."""
import json
import os

import psycopg
import pytest

COD = "TESTLISTOINM"


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def mcp(monkeypatch):
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("requiere Postgres")
    cols = {r[0] for r in _q("SELECT column_name FROM information_schema.columns "
                             "WHERE table_name = 'conjuntos_visitante'")}
    if "listo_inm_at" not in cols:
        pytest.skip("DB sin listo_inm_at")
    from flask import Flask
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))
    _q("INSERT INTO conjuntos_visitante (codigo, nombre, barrio, ciudad, direccion, "
       "notas) VALUES (%s, 'Test', 'Cedritos', 'Bogotá', 'Cra 1 # 2-3', 'nota')",
       (COD,))
    yield app.test_client()
    _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))


def _llamar(c, tool, args):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": tool, "arguments": args}},
               headers={"Authorization": "Bearer llave-test"})
    return json.loads(r.get_json()["result"]["content"][0]["text"])


def _fila():
    return _q("SELECT listo_inm_at, barrio, ciudad, direccion, notas "
              "FROM conjuntos_visitante WHERE codigo = %s", (COD,))[0]


def _en_listos(c):
    r = _llamar(c, "listar_listos_inm", {})
    return COD in {x["codigo"] for x in r["conjuntos"]}


def test_marcar_con_todos_los_datos(mcp):
    r = _llamar(mcp, "actualizar_conjunto",
                {"codigo": COD, "campos": {"listo_inm": True}})
    assert r["ok"]
    fecha, barrio, ciudad, direccion, notas = _fila()
    assert fecha is not None
    # Los otros campos no se tocan.
    assert (barrio, ciudad, direccion, notas) == ("Cedritos", "Bogotá",
                                                  "Cra 1 # 2-3", "nota")
    assert _en_listos(mcp)
    # Marcar de nuevo conserva la fecha original.
    _llamar(mcp, "actualizar_conjunto", {"codigo": COD, "campos": {"listo_inm": True}})
    assert _fila()[0] == fecha


def test_rechaza_si_falta_barrio(mcp):
    _q("UPDATE conjuntos_visitante SET barrio = NULL WHERE codigo = %s", (COD,))
    r = _llamar(mcp, "actualizar_conjunto",
                {"codigo": COD, "campos": {"listo_inm": True, "notas": "otra"}})
    assert r["error"] == "listo_inm_faltan_datos"
    assert r["faltan"] == ["barrio"]
    assert "barrio" in r["mensaje"]
    fecha, _, _, _, notas = _fila()
    assert fecha is None and notas == "nota"  # no cambió nada
    # Barrio en blanco tampoco sirve; mandarlo en la misma llamada sí.
    r = _llamar(mcp, "actualizar_conjunto",
                {"codigo": COD, "campos": {"listo_inm": True, "barrio": "  "}})
    assert r["faltan"] == ["barrio"]
    r = _llamar(mcp, "actualizar_conjunto",
                {"codigo": COD, "campos": {"listo_inm": True, "barrio": "Usaquén"}})
    assert r["ok"] and _fila()[0] is not None


def test_desmarcar(mcp):
    _q("UPDATE conjuntos_visitante SET listo_inm_at = NOW(), barrio = NULL "
       "WHERE codigo = %s", (COD,))
    # Desmarcar no exige datos.
    r = _llamar(mcp, "actualizar_conjunto",
                {"codigo": COD, "campos": {"listo_inm": False}})
    assert r["ok"]
    assert _fila()[0] is None
    assert not _en_listos(mcp)
    r = _llamar(mcp, "actualizar_conjunto",
                {"codigo": COD, "campos": {"listo_inm": "si"}})
    assert r["error"] == "listo_inm_debe_ser_true_o_false"
