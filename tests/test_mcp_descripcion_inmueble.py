"""MCP: descripcion del inmueble (migración 026) en crear/actualizar/ficha/listar."""
import json
import os

import psycopg
import pytest

COD = "TESTDESC"


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def mcp(monkeypatch):
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("requiere Postgres")
    if not _q("SELECT 1 FROM information_schema.columns WHERE table_name = "
              "'inmuebles_visitante' AND column_name = 'descripcion'"):
        pytest.skip("migración 026 no aplicada")
    from flask import Flask
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    c = app.test_client()

    def llamar(tool, args):
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": tool, "arguments": args}},
                   headers={"Authorization": "Bearer llave-test"})
        return json.loads(r.get_json()["result"]["content"][0]["text"])

    def limpiar():
        _q("DELETE FROM inmuebles_visitante WHERE conjunto_id IN "
           "(SELECT id FROM conjuntos_visitante WHERE codigo = %s)", (COD,))
        _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))
    limpiar()
    _q("INSERT INTO conjuntos_visitante (codigo, nombre) VALUES (%s, 'Test')", (COD,))
    yield llamar
    limpiar()


def _desc(iid):
    return _q("SELECT descripcion FROM inmuebles_visitante WHERE id = %s", (iid,))[0][0]


def _hay_media():
    # ficha_inmueble lee qr.petra_conjunto_media (no existe en la DB fresca de CI).
    return _q("SELECT to_regclass('qr.petra_conjunto_media')")[0][0]


def test_crear_con_descripcion(mcp):
    r = mcp("crear_inmueble", {"codigo": COD, "operacion": "arriendo", "nro": "101",
                               "descripcion": "  Piso 5, vista al parque  "})
    assert r["ok"] and r["descripcion"] == "Piso 5, vista al parque"
    assert _desc(r["inmueble_id"]) == "Piso 5, vista al parque"
    lista = mcp("listar_inmuebles", {"codigo": COD})["inmuebles"]
    assert [i["descripcion"] for i in lista] == ["Piso 5, vista al parque"]
    if _hay_media():
        f = mcp("ficha_inmueble", {"codigo_inmueble": r["codigo_inmueble"]})
        assert f["descripcion"] == "Piso 5, vista al parque"


def test_crear_sin_descripcion_queda_null(mcp):
    r = mcp("crear_inmueble", {"codigo": COD, "operacion": "venta", "nro": "202"})
    assert r["ok"] and r["descripcion"] is None
    assert _desc(r["inmueble_id"]) is None


def test_actualizar_y_borrar_con_vacio(mcp):
    iid = mcp("crear_inmueble", {"codigo": COD, "operacion": "arriendo",
                                 "nro": "303"})["inmueble_id"]
    cod = f"P{iid:04d}"
    assert mcp("actualizar_inmueble", {"codigo_inmueble": cod,
                                       "campos": {"descripcion": "Remodelado"}})["ok"]
    assert _desc(iid) == "Remodelado"
    if _hay_media():
        assert mcp("ficha_inmueble", {"codigo_inmueble": cod})["descripcion"] == "Remodelado"
    # Editar otro campo no la toca.
    mcp("actualizar_inmueble", {"codigo_inmueble": cod, "campos": {"m2": 60}})
    assert _desc(iid) == "Remodelado"
    assert mcp("actualizar_inmueble", {"codigo_inmueble": cod,
                                       "campos": {"descripcion": ""}})["ok"]
    assert _desc(iid) is None


def test_maximo_1000(mcp):
    r = mcp("crear_inmueble", {"codigo": COD, "operacion": "arriendo", "nro": "404",
                               "descripcion": "x" * 1001})
    assert r["error"].startswith("descripcion_muy_larga")
    iid = mcp("crear_inmueble", {"codigo": COD, "operacion": "arriendo", "nro": "404",
                                 "descripcion": "x" * 1000})["inmueble_id"]
    r = mcp("actualizar_inmueble", {"codigo_inmueble": f"P{iid:04d}",
                                    "campos": {"descripcion": "y" * 1001}})
    assert r["error"].startswith("descripcion_muy_larga")
    assert _desc(iid) == "x" * 1000


def test_esquemas():
    from app.petra_mcp import _TOOLS
    t = {x["name"]: x for x in _TOOLS}
    assert "descripcion" in t["crear_inmueble"]["inputSchema"]["properties"]
    assert "descripcion" in \
        t["actualizar_inmueble"]["inputSchema"]["properties"]["campos"]["properties"]
