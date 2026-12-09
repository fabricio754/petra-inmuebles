"""MCP: propietario_username (migración 025) en crear/actualizar/ficha/listar."""
import json
import os

import psycopg
import pytest

COD = "TESTUSER"


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def mcp(monkeypatch):
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("requiere Postgres")
    if not _q("SELECT 1 FROM information_schema.columns WHERE table_name = "
              "'inmuebles_visitante' AND column_name = 'propietario_username'"):
        pytest.skip("migración 025 no aplicada")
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


def _en_db(iid):
    return _q("SELECT propietario_telefono, propietario_username FROM inmuebles_visitante "
              "WHERE id = %s", (iid,))[0]


def test_crear_sin_telefono_con_username(mcp):
    r = mcp("crear_inmueble", {"codigo": COD, "operacion": "arriendo", "nro": "101",
                               "propietario_username": "  @dueno.casa "})
    assert r["ok"] and r["propietario_username"] == "dueno.casa"
    assert r["propietario_telefono"] is None
    assert _en_db(r["inmueble_id"]) == (None, "dueno.casa")

    # ficha_inmueble lee qr.petra_conjunto_media (no existe en la DB fresca de CI).
    if _q("SELECT to_regclass('qr.petra_conjunto_media')")[0][0]:
        f = mcp("ficha_inmueble", {"codigo_inmueble": r["codigo_inmueble"]})
        assert f["propietario_username"] == "dueno.casa"
    lista = mcp("listar_inmuebles", {"codigo": COD})["inmuebles"]
    assert [i["propietario_username"] for i in lista] == ["dueno.casa"]
    if _q("SELECT to_regclass('qr.petra_agente_conjuntos')")[0][0]:
        fc = mcp("ficha_conjunto", {"codigo": COD})
        assert fc["inmuebles"][0]["codigo_inmueble"] == r["codigo_inmueble"]
        assert fc["inmuebles"][0]["propietario_username"] == "dueno.casa"


def test_crear_sin_nada_sigue_igual(mcp):
    r = mcp("crear_inmueble", {"codigo": COD, "operacion": "venta", "nro": "202"})
    assert r["ok"] and r["propietario_username"] is None
    assert _en_db(r["inmueble_id"]) == (None, None)


def test_actualizar_username(mcp):
    iid = mcp("crear_inmueble", {"codigo": COD, "operacion": "arriendo",
                                 "nro": "303"})["inmueble_id"]
    cod = f"P{iid:04d}"
    assert mcp("actualizar_inmueble", {"codigo_inmueble": cod,
                                       "campos": {"propietario_username": "@@otro"}})["ok"]
    assert _en_db(iid)[1] == "otro"
    mcp("actualizar_inmueble", {"codigo_inmueble": cod, "campos": {"propietario_username": ""}})
    assert _en_db(iid)[1] is None


def test_esquemas():
    from app.petra_mcp import _TOOLS
    t = {x["name"]: x for x in _TOOLS}
    assert "propietario_username" in t["crear_inmueble"]["inputSchema"]["properties"]
    assert "propietario_username" in \
        t["actualizar_inmueble"]["inputSchema"]["properties"]["campos"]["properties"]
