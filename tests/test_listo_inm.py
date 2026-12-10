"""Marca «Listo para INM» (migración 024): rutas internas del panel y MCP."""
import json
import os

import psycopg
import pytest
from flask import Flask

TOKEN = "token-de-prueba"
H = {"Authorization": f"Bearer {TOKEN}"}
PREFIJO = "TLINM"

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


def _limpiar():
    _q("DELETE FROM inmuebles_visitante WHERE conjunto_id IN "
       "(SELECT id FROM conjuntos_visitante WHERE codigo LIKE %s)", (PREFIJO + "%",))
    _q("DELETE FROM conjuntos_visitante WHERE codigo LIKE %s", (PREFIJO + "%",))


@pytest.fixture
def datos(monkeypatch):
    """Dos conjuntos con un inmueble cada uno. Devuelve (cid1, cid2, iid1, iid2)."""
    if not _q("SELECT 1 FROM information_schema.columns WHERE table_name = "
              "'inmuebles_visitante' AND column_name = 'listo_inm_at'"):
        pytest.skip("migración 024 no aplicada")
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", TOKEN)
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    _limpiar()
    ids = []
    for n in ("1", "2"):
        cid = _q("INSERT INTO conjuntos_visitante (codigo, nombre, ciudad) "
                 "VALUES (%s, %s, 'Bogotá') RETURNING id",
                 (PREFIJO + n, "Conjunto " + n))[0][0]
        iid = _q("INSERT INTO inmuebles_visitante (conjunto_id, tipo, nro, operacion, precio) "
                 "VALUES (%s, 'apartamento', %s, 'arriendo', 1) RETURNING id",
                 (cid, "10" + n))[0][0]
        ids.append((cid, iid))
    yield ids[0][0], ids[1][0], ids[0][1], ids[1][1]
    _limpiar()


@pytest.fixture
def interno():
    from app.petra_visitante.interno import qr_interno_bp
    app = Flask(__name__)
    app.register_blueprint(qr_interno_bp)
    return app.test_client()


@pytest.fixture
def mcp():
    from app.petra_mcp import petra_mcp_bp
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    c = app.test_client()

    def llamar(tool, args=None):
        r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                 "params": {"name": tool, "arguments": args or {}}},
                   headers={"Authorization": "Bearer llave-test"})
        return json.loads(r.get_json()["result"]["content"][0]["text"])
    return llamar


def _fecha(tabla, fid):
    return _q(f"SELECT listo_inm_at FROM {tabla} WHERE id = %s", (fid,))[0][0]


@pytest.mark.parametrize("tipo,tabla", [("conjuntos", "conjuntos_visitante"),
                                        ("inmuebles", "inmuebles_visitante")])
def test_rutas_listo_inm(datos, interno, tipo, tabla):
    fid = datos[0] if tipo == "conjuntos" else datos[2]
    url = f"/interno/v1/{tipo}/{fid}/listo-inm"
    assert interno.post(url, json={"accion": "toggle"}).status_code == 401

    r = interno.post(url, headers=H, json={"accion": "toggle"})
    d = r.get_json()
    assert r.status_code == 200 and d["ok"] and d["listo"] is True
    fecha = _fecha(tabla, fid)
    assert fecha and d["listo_inm_at"] == fecha.isoformat()

    # marcar no cambia la fecha si ya estaba
    d = interno.post(url, headers=H, json={"accion": "marcar"}).get_json()
    assert d["listo"] is True and _fecha(tabla, fid) == fecha

    d = interno.post(url, headers=H, json={"accion": "toggle"}).get_json()
    assert d == {"ok": True, "listo": False, "listo_inm_at": None}
    assert _fecha(tabla, fid) is None

    assert interno.post(url, headers=H, json={"accion": "marcar"}).get_json()["listo"]
    d = interno.post(url, headers=H, json={"accion": "limpiar"}).get_json()
    assert d["listo"] is False and _fecha(tabla, fid) is None

    r = interno.post(url, headers=H, json={"accion": "borrar"})
    assert r.status_code == 400 and r.get_json() == {"error": "accion_invalida"}
    assert interno.post(url, headers=H, json={}).status_code == 400
    r = interno.post(f"/interno/v1/{tipo}/999999999/listo-inm", headers=H,
                     json={"accion": "toggle"})
    assert r.status_code == 404 and r.get_json() == {"error": "no_encontrado"}


def test_listar_listos_inm(datos, interno, mcp):
    cid1, cid2, iid1, iid2 = datos
    interno.post(f"/interno/v1/conjuntos/{cid2}/listo-inm", headers=H, json={"accion": "marcar"})
    interno.post(f"/interno/v1/inmuebles/{iid1}/listo-inm", headers=H, json={"accion": "marcar"})

    r = mcp("listar_listos_inm")
    conj = [c for c in r["conjuntos"] if c["codigo"].startswith(PREFIJO)]
    inm = [i for i in r["inmuebles"] if i["conjunto"]["codigo"].startswith(PREFIJO)]
    assert [c["codigo"] for c in conj] == [PREFIJO + "2"]
    assert set(conj[0]) == {"codigo", "nombre", "ciudad", "listo_inm_at",
                            "mandato_petra", "inmuebles_mandato_petra"}
    assert conj[0]["nombre"] == "Conjunto 2" and conj[0]["listo_inm_at"]
    assert len(inm) == 1
    assert inm[0] == {
        "codigo_inmueble": f"P{iid1:04d}",
        "conjunto": {"codigo": PREFIJO + "1", "nombre": "Conjunto 1"},
        "tipo": "apartamento", "nro": "101", "operacion": "arriendo", "activo": True,
        "listo_inm_at": inm[0]["listo_inm_at"], "mandato_petra": False}
    assert inm[0]["listo_inm_at"]
    assert r["total_conjuntos"] == len(r["conjuntos"])
    assert r["total_inmuebles"] == len(r["inmuebles"])
    fechas = [c["listo_inm_at"] for c in r["conjuntos"]]
    assert fechas == sorted(fechas, reverse=True)


def test_listar_conjuntos_e_inmuebles_traen_listo_inm(datos, interno, mcp):
    cid1, cid2, iid1, iid2 = datos
    interno.post(f"/interno/v1/conjuntos/{cid1}/listo-inm", headers=H, json={"accion": "marcar"})
    interno.post(f"/interno/v1/inmuebles/{iid1}/listo-inm", headers=H, json={"accion": "marcar"})

    conj = {c["codigo"]: c["listo_inm"] for c in mcp("listar_conjuntos")["conjuntos"]
            if c["codigo"].startswith(PREFIJO)}
    assert conj == {PREFIJO + "1": True, PREFIJO + "2": False}

    assert [i["listo_inm"] for i in mcp("listar_inmuebles", {"codigo": PREFIJO + "1"})["inmuebles"]] == [True]
    assert [i["listo_inm"] for i in mcp("listar_inmuebles", {"codigo": PREFIJO + "2"})["inmuebles"]] == [False]
