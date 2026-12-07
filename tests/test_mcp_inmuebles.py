"""MCP: crear_inmueble y listar_inmuebles por el endpoint JSON-RPC."""
import json
import os

import psycopg
import pytest
from flask import Flask

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


@pytest.fixture
def cliente(monkeypatch):
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as c:
        cid = c.execute("INSERT INTO conjuntos_visitante (codigo, nombre) "
                        "VALUES ('TESTMCP', 'Conjunto test MCP') RETURNING id").fetchone()[0]
    try:
        yield app.test_client()
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("DELETE FROM conjuntos_visitante WHERE id = %s", (cid,))


def _llamar(cli, tool, args, key="llave-test"):
    r = cli.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                               "params": {"name": tool, "arguments": args}},
                 headers={"Authorization": f"Bearer {key}"})
    if r.status_code != 200:
        return r.status_code
    return json.loads(r.get_json()["result"]["content"][0]["text"])


def test_crear_y_listar_inmueble(cliente):
    r = _llamar(cliente, "crear_inmueble", {
        "codigo": "TESTMCP", "operacion": "arriendo", "tipo": "apartamento",
        "nro": "T1-302", "habitaciones": 3, "banos": 2, "m2": 70,
        "precio": 2500000, "propietario_telefono": "3009990003"})
    assert r["ok"] and r["inmueble_id"]
    assert r["propietario_telefono"] == "573009990003"  # lo normaliza la DB

    # no duplica
    dup = _llamar(cliente, "crear_inmueble", {
        "codigo": "TESTMCP", "operacion": "arriendo", "nro": "T1-302"})
    assert dup == {"error": "ya_existe", "inmueble_id": r["inmueble_id"]}

    lista = _llamar(cliente, "listar_inmuebles", {"codigo": "TESTMCP"})
    assert lista["total"] == 1
    assert lista["inmuebles"][0]["m2"] == 70

    # Sin fila en propietarios.seguimiento hasta que alguien marque una etapa
    # (desde la 016 el bot no escribe en el schema de propietarios).


def test_crear_inmueble_valida(cliente):
    assert _llamar(cliente, "crear_inmueble", {"codigo": "NOEXISTE", "operacion": "venta"}) \
        == {"error": "conjunto_no_encontrado:NOEXISTE"}
    assert _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "x"})["error"] \
        == "operacion_invalida"
    assert _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "venta",
                                               "tipo": "castillo"})["error"] == "tipo_invalido:castillo"
    assert _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "venta",
                                               "m2": -5}) == {"error": "m2_negativo"}
    assert _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "venta"},
                   key="mala") == 401


def test_editar_desactivar_y_ficha(cliente):
    r = _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "venta",
                                            "tipo": "casa", "nro": "C-7", "precio": 1})
    cod = r["codigo_inmueble"]
    assert cod == f"P{r['inmueble_id']:04d}"

    up = _llamar(cliente, "actualizar_inmueble",
                 {"codigo_inmueble": cod, "campos": {"precio": 450000000, "m2": 120}})
    assert up["ok"]
    assert _llamar(cliente, "actualizar_inmueble",
                   {"codigo_inmueble": cod, "campos": {"color": "azul"}})["error"] \
        == "campo_invalido:color"
    assert _llamar(cliente, "actualizar_inmueble",
                   {"codigo_inmueble": cod, "campos": {"precio": None}})["error"] \
        == "precio_no_puede_ser_vacio"
    assert _llamar(cliente, "actualizar_inmueble",
                   {"codigo_inmueble": "P99999999", "campos": {"m2": 1}})["error"] \
        == "inmueble_no_encontrado:P99999999"

    assert _llamar(cliente, "desactivar_inmueble", {"codigo_inmueble": cod})["ok"]
    assert _llamar(cliente, "listar_inmuebles", {"codigo": "TESTMCP"})["total"] == 0
    todos = _llamar(cliente, "listar_inmuebles",
                    {"codigo": "TESTMCP", "incluir_inactivos": True})["inmuebles"]
    assert todos[0]["precio"] == 450000000 and todos[0]["activo"] is False

    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        hay_media = c.execute("SELECT to_regclass('qr.petra_conjunto_media')").fetchone()[0]
    if hay_media:  # en la DB vacía de CI schema.sql no llega a crearla
        f = _llamar(cliente, "ficha_inmueble", {"codigo_inmueble": cod})
        assert f["conjunto_codigo"] == "TESTMCP" and f["m2"] == 120 and f["media"] == []


def test_get_devuelve_405_y_bearer_sin_importar_mayusculas(cliente):
    r = cliente.get("/mcp", headers={"Authorization": "Bearer llave-test"})
    assert r.status_code == 405
    r = cliente.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                   "params": {"clientInfo": {"name": "test"}}},
                     headers={"Authorization": "bearer llave-test"})
    assert r.status_code == 200 and r.get_json()["result"]["serverInfo"]["name"] == "petra-mcp"
    assert cliente.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code == 401


def test_anunciante_propietario_o_inmobiliaria(cliente):
    r = _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "venta",
                                            "nro": "A-1", "anunciante": "inmobiliaria"})
    assert r["anunciante"] == "inmobiliaria"
    p = _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "venta", "nro": "A-2"})
    assert p["anunciante"] == "propietario"
    assert _llamar(cliente, "crear_inmueble", {"codigo": "TESTMCP", "operacion": "venta",
                                               "nro": "A-3", "anunciante": "vecino"})["error"] \
        == "anunciante_invalido:vecino"

    def anunciantes():
        return {i["nro"]: i["anunciante"] for i in
                _llamar(cliente, "listar_inmuebles", {"codigo": "TESTMCP"})["inmuebles"]}
    assert anunciantes() == {"A-1": "inmobiliaria", "A-2": "propietario"}

    up = _llamar(cliente, "actualizar_inmueble", {"codigo_inmueble": p["codigo_inmueble"],
                                                   "campos": {"anunciante": "Inmobiliaria"}})
    assert up["ok"]
    assert anunciantes()["A-2"] == "inmobiliaria"
    assert _llamar(cliente, "actualizar_inmueble", {"codigo_inmueble": p["codigo_inmueble"],
                                                    "campos": {"anunciante": "x"}})["error"] \
        == "anunciante_invalido:x"
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        assert c.execute("SELECT es_inmobiliaria FROM inmuebles_visitante WHERE id = %s",
                         (p["inmueble_id"],)).fetchone()[0] is True


def test_listo_para_inm(cliente):
    """El panel marca «Listo para INM» en panel.inm_listos; el MCP lo lee."""
    r = _llamar(cliente, "crear_inmueble", {
        "codigo": "TESTMCP", "operacion": "venta", "nro": "T9-101"})
    iid = r["inmueble_id"]
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as c:
        cid = c.execute("SELECT id FROM conjuntos_visitante WHERE codigo='TESTMCP'").fetchone()[0]
        c.execute("INSERT INTO panel.inm_listos (tipo, ref_id) VALUES "
                  "('conjunto', %s), ('inmueble', %s)", (cid, iid))
    try:
        listos = _llamar(cliente, "listar_listos_inm", {})
        assert any(x["codigo"] == "TESTMCP" for x in listos["conjuntos"])
        assert any(x["codigo_inmueble"] == f"P{iid:04d}" for x in listos["inmuebles"])
        conj = _llamar(cliente, "listar_conjuntos", {})
        assert [x["listo_inm"] for x in conj["conjuntos"] if x["codigo"] == "TESTMCP"] == [True]
        inm = _llamar(cliente, "listar_inmuebles", {"codigo": "TESTMCP"})
        assert inm["inmuebles"][0]["listo_inm"] is True
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("DELETE FROM panel.inm_listos WHERE (tipo, ref_id) IN "
                      "(('conjunto', %s), ('inmueble', %s))", (cid, iid))
            c.execute("DELETE FROM inmuebles_visitante WHERE id = %s", (iid,))
