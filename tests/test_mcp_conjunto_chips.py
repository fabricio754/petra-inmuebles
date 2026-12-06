"""MCP: chips del panel (inventario / material / conectado) en
actualizar_conjunto y eliminar_conjunto solo para códigos vacíos."""
import json
import os

import psycopg
import pytest

COD = "TESTCHIPS"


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
    if not {"inventario_recibido_at", "material_recibido_at", "qr_instalado"} <= cols:
        pytest.skip("DB sin columnas de chips")
    from flask import Flask
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))
    _q("INSERT INTO conjuntos_visitante (codigo, nombre) VALUES (%s, 'Test')", (COD,))
    yield app.test_client()
    _q("DELETE FROM inmuebles_visitante WHERE conjunto_id IN "
       "(SELECT id FROM conjuntos_visitante WHERE codigo = %s)", (COD,))
    _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))


def _llamar(c, tool, args):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": tool, "arguments": args}},
               headers={"Authorization": "Bearer llave-test"})
    return json.loads(r.get_json()["result"]["content"][0]["text"])


def _fila():
    return _q("SELECT inventario_recibido_at, material_recibido_at, qr_instalado, "
              "qr_instalado_en FROM conjuntos_visitante WHERE codigo = %s", (COD,))[0]


def test_chips_marcan_y_borran_fechas(mcp):
    r = _llamar(mcp, "actualizar_conjunto", {"codigo": COD, "campos": {
        "inventario_recibido": True, "material_recibido": True, "qr_instalado": True}})
    assert r["ok"]
    inv, mat, qr, qr_en = _fila()
    assert inv and mat and qr is True and qr_en

    # Marcar de nuevo conserva la fecha original.
    _llamar(mcp, "actualizar_conjunto", {"codigo": COD, "campos": {
        "inventario_recibido": True, "qr_instalado": True}})
    assert _fila()[0] == inv and _fila()[3] == qr_en

    # ficha_conjunto lee qr.petra_agente_conjuntos (no existe en la DB fresca de CI).
    if _q("SELECT to_regclass('qr.petra_agente_conjuntos')")[0][0]:
        f = _llamar(mcp, "ficha_conjunto", {"codigo": COD})
        assert f["inventario_recibido"] and f["material_recibido"] and f["qr_instalado"]
        assert f["inventario_recibido_at"]

    _llamar(mcp, "actualizar_conjunto", {"codigo": COD, "campos": {
        "inventario_recibido": False, "material_recibido": False, "qr_instalado": False}})
    assert _fila() == (None, None, False, None)

    # envio_fotos_inventario sigue siendo otra cosa: no toca el chip.
    _llamar(mcp, "actualizar_conjunto", {"codigo": COD, "campos": {
        "envio_fotos_inventario": True}})
    assert _fila()[0] is None


def test_chip_rechaza_no_booleano(mcp):
    r = _llamar(mcp, "actualizar_conjunto", {"codigo": COD, "campos": {
        "inventario_recibido": "si"}})
    assert r == {"error": "inventario_recibido_debe_ser_true_o_false"}


def test_eliminar_conjunto(mcp):
    assert "confirm" in _llamar(mcp, "eliminar_conjunto", {"codigo": COD})["error"]
    assert _llamar(mcp, "eliminar_conjunto", {"codigo": "NOEXISTE", "confirm": True}) \
        == {"error": "conjunto_no_encontrado:NOEXISTE"}

    cid = _q("SELECT id FROM conjuntos_visitante WHERE codigo = %s", (COD,))[0][0]
    _q("INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, precio) "
       "VALUES (%s, 'T1', 'arriendo', 1)", (cid,))
    r = _llamar(mcp, "eliminar_conjunto", {"codigo": COD, "confirm": True})
    assert r["error"] == "no_esta_vacio" and r["inmuebles"] == 1
    assert _q("SELECT 1 FROM conjuntos_visitante WHERE codigo = %s", (COD,))

    _q("DELETE FROM inmuebles_visitante WHERE conjunto_id = %s", (cid,))
    r = _llamar(mcp, "eliminar_conjunto", {"codigo": COD, "confirm": True})
    assert r == {"ok": True, "codigo": COD, "nombre": "Test", "borrado": True}
    assert not _q("SELECT 1 FROM conjuntos_visitante WHERE codigo = %s", (COD,))
