"""MCP: mandato_petra (solo lectura) = botón «✓ Petra» del panel
(inmuebles_visitante.gestionado_por_petra), como P37127 en prod."""
import json
import os

import psycopg
import pytest

COD = "TESTMANDATO"


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def mcp(monkeypatch):
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("requiere Postgres")
    cols = {r[0] for r in _q("SELECT column_name FROM information_schema.columns "
                             "WHERE table_name = 'inmuebles_visitante'")}
    if not {"gestionado_por_petra", "listo_inm_at"} <= cols:
        pytest.skip("DB sin gestionado_por_petra / listo_inm_at")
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
    _q("INSERT INTO conjuntos_visitante (codigo, nombre, listo_inm_at) "
       "VALUES (%s, 'Test', NOW())", (COD,))
    yield llamar
    limpiar()


def _crear(mcp, nro, mandato):
    r = mcp("crear_inmueble", {"codigo": COD, "operacion": "venta", "nro": nro})
    # El panel lo marca con /interno/v1/inmuebles/<id>/gestion-petra; aquí directo.
    _q("UPDATE inmuebles_visitante SET gestionado_por_petra = %s, "
       "listo_inm_at = NOW() WHERE id = %s", (mandato, r["inmueble_id"]))
    return r["codigo_inmueble"]


def _tablas(*nombres):
    return all(_q("SELECT to_regclass(%s)", (n,))[0][0] for n in nombres)


def test_con_y_sin_mandato(mcp):
    con = _crear(mcp, "101", True)    # como P37127
    sin = _crear(mcp, "102", False)

    lista = {i["codigo_inmueble"]: i for i in
             mcp("listar_inmuebles", {"codigo": COD})["inmuebles"]}
    assert lista[con]["mandato_petra"] is True
    assert lista[sin]["mandato_petra"] is False
    # anunciante no cambia: el mandato es otro dato.
    assert lista[con]["anunciante"] == "propietario"

    listos = mcp("listar_listos_inm", {})
    conj = next(c for c in listos["conjuntos"] if c["codigo"] == COD)
    assert conj["mandato_petra"] is True and conj["inmuebles_mandato_petra"] == 1
    inm = {i["codigo_inmueble"]: i for i in listos["inmuebles"]}
    assert inm[con]["mandato_petra"] is True and inm[sin]["mandato_petra"] is False

    # ficha_* leen tablas qr.* que no existen en la DB fresca de CI.
    if _tablas("qr.petra_conjunto_media"):
        assert mcp("ficha_inmueble", {"codigo_inmueble": con})["mandato_petra"] is True
        assert mcp("ficha_inmueble", {"codigo_inmueble": sin})["mandato_petra"] is False
    if _tablas("qr.petra_agente_conjuntos"):
        fc = {i["codigo_inmueble"]: i for i in
              mcp("ficha_conjunto", {"codigo": COD})["inmuebles"]}
        assert fc[con]["mandato_petra"] is True and fc[sin]["mandato_petra"] is False


def test_conjunto_sin_mandato(mcp):
    _crear(mcp, "201", False)
    conj = next(c for c in mcp("listar_listos_inm", {})["conjuntos"]
                if c["codigo"] == COD)
    assert conj["mandato_petra"] is False and conj["inmuebles_mandato_petra"] == 0


def test_es_solo_lectura(mcp):
    cod = _crear(mcp, "301", False)
    for campo in ("mandato_petra", "gestionado_por_petra"):
        r = mcp("actualizar_inmueble", {"codigo_inmueble": cod,
                                        "campos": {campo: True}})
        assert r["error"] == f"campo_invalido:{campo}"
    assert _q("SELECT gestionado_por_petra FROM inmuebles_visitante WHERE id = %s",
              (int(cod[1:]),))[0][0] is False
