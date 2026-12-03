"""MCP: herramientas para corregir cargas (media, inmuebles, incentivos)."""
import json
import os

import psycopg
import pytest
from flask import Flask

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

TEL_AGENTE = "573009990021"
CODS = ("TESTCORA", "TESTCORB")


@pytest.fixture
def cli(monkeypatch):
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as c:
        ids = [c.execute("INSERT INTO conjuntos_visitante (codigo, nombre) VALUES (%s, %s) "
                         "ON CONFLICT (codigo) DO UPDATE SET nombre = EXCLUDED.nombre "
                         "RETURNING id", (cod, f"Test {cod}")).fetchone()[0] for cod in CODS]
    yield app.test_client(), ids
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("DELETE FROM qr.agente_incentivos WHERE telefono = %s", (TEL_AGENTE,))
        if c.execute("SELECT to_regclass('qr.petra_conjunto_media')").fetchone()[0]:
            c.execute("DELETE FROM qr.petra_conjunto_media WHERE conjunto_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM inmuebles_visitante WHERE conjunto_id = ANY(%s)", (ids,))
        c.execute("DELETE FROM conjuntos_visitante WHERE id = ANY(%s)", (ids,))
        c.execute("DELETE FROM petra_contacto_roles WHERE contacto_id IN "
                  "(SELECT id FROM petra_contactos WHERE telefono = %s)", (TEL_AGENTE,))
        c.execute("DELETE FROM petra_contactos WHERE telefono = %s", (TEL_AGENTE,))


def _hay_media():
    """En la DB fresca de CI schema.sql no crea todas las tablas del bot QR."""
    if _q("SELECT to_regclass('qr.petra_conjunto_media') IS NULL "
          "    OR to_regclass('qr.visitante_contactos') IS NULL")[0]:
        pytest.skip("DB sin qr.petra_conjunto_media / qr.visitante_contactos")


def _llamar(c, tool, args):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": tool, "arguments": args}},
               headers={"Authorization": "Bearer llave-test"})
    assert r.status_code == 200, r.get_json()
    return json.loads(r.get_json()["result"]["content"][0]["text"])


def _media(conjunto_id, inmueble_id=None, url="https://ejemplo.test/a.jpg"):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        return c.execute(
            "INSERT INTO qr.petra_conjunto_media (conjunto_id, inmueble_id, tipo, url) "
            "VALUES (%s, %s, 'foto_conjunto', %s) RETURNING id",
            (conjunto_id, inmueble_id, url)).fetchone()[0]


def _q(sql, *p):
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        return c.execute(sql, p).fetchone()


def test_tools_listadas():
    from app import petra_mcp
    nombres = {t["name"] for t in petra_mcp._TOOLS}
    for t in ("borrar_media", "mover_media", "borrar_inmueble", "mover_inmueble",
              "actualizar_incentivo", "anular_incentivo"):
        assert t in nombres and t in petra_mcp._TOOL_FNS


def test_inmueble_mover_y_borrar(cli):
    _hay_media()
    c, (ca, cb) = cli
    inm = _llamar(c, "crear_inmueble", {"codigo": CODS[0], "operacion": "venta", "nro": "7"})
    cod = inm["codigo_inmueble"]
    assert _llamar(c, "actualizar_inmueble", {"codigo_inmueble": cod,
                                              "campos": {"precio": 350000000}})["ok"]

    iid = int(cod[1:])
    mid = _media(ca, iid)
    mov = _llamar(c, "mover_inmueble", {"codigo_inmueble": cod, "codigo_conjunto_nuevo": CODS[1]})
    assert mov["ok"] and mov["media_movida"] == 1
    assert _q("SELECT conjunto_id FROM inmuebles_visitante WHERE id = %s", iid) == (cb,)
    assert _q("SELECT conjunto_id, inmueble_id FROM qr.petra_conjunto_media WHERE id = %s", mid) == (cb, iid)
    assert _llamar(c, "ficha_inmueble", {"codigo_inmueble": cod})["precio"] == 350000000

    assert "confirm" in _llamar(c, "borrar_inmueble", {"codigo_inmueble": cod})["error"]
    b = _llamar(c, "borrar_inmueble", {"codigo_inmueble": cod, "confirm": True})
    assert b["ok"] and b["media_desligada"] == 1
    assert _q("SELECT 1 FROM inmuebles_visitante WHERE id = %s", iid) is None
    assert _q("SELECT conjunto_id, inmueble_id FROM qr.petra_conjunto_media WHERE id = %s", mid) == (cb, None)


def test_media_tipo_inmueble_mover(cli):
    _hay_media()
    c, (ca, cb) = cli
    ia = int(_llamar(c, "crear_inmueble", {"codigo": CODS[0], "operacion": "venta", "nro": "1"})
             ["codigo_inmueble"][1:])
    ib = int(_llamar(c, "crear_inmueble", {"codigo": CODS[1], "operacion": "venta", "nro": "2"})
             ["codigo_inmueble"][1:])
    mid = _media(ca)

    r = _llamar(c, "actualizar_media_tipo", {"media_id": mid, "codigo_inmueble": f"P{ia}"})
    assert r["ok"] and r["tipo"] == "foto_conjunto" and r["codigo_inmueble"] == f"P{ia:04d}"
    assert _llamar(c, "actualizar_media_tipo", {"media_id": mid, "codigo_inmueble": f"P{ib}"}) \
        ["error"] == "inmueble_de_otro_conjunto"
    assert _llamar(c, "actualizar_media_tipo", {"media_id": mid})["error"].startswith("nada_que_cambiar")

    # mover sin inmueble: el actual es de otro conjunto -> queda sin inmueble
    assert _llamar(c, "mover_media", {"media_id": mid, "codigo_conjunto_nuevo": CODS[1]}) \
        ["codigo_inmueble"] is None
    assert _q("SELECT conjunto_id, inmueble_id FROM qr.petra_conjunto_media WHERE id = %s", mid) == (cb, None)
    r = _llamar(c, "mover_media", {"media_id": mid, "codigo_conjunto_nuevo": CODS[1],
                                   "codigo_inmueble": f"P{ib}"})
    assert r["codigo_inmueble"] == f"P{ib:04d}"
    assert _llamar(c, "mover_media", {"media_id": mid, "codigo_conjunto_nuevo": "NOEXISTE"}) \
        ["error"] == "conjunto_no_encontrado:NOEXISTE"


def test_borrar_media(cli, monkeypatch):
    _hay_media()
    from app import petra_mcp
    c, (ca, _) = cli
    llamados = []
    monkeypatch.setattr(petra_mcp, "_borrar_archivo_media",
                        lambda url: llamados.append(url) or "borrado")
    m1 = _media(ca, url="https://x.test/1.jpg")
    m2 = _media(ca, url="https://x.test/2.jpg")
    m3 = _media(ca, url="https://x.test/2.jpg")

    assert "confirm" in _llamar(c, "borrar_media", {"media_id": m1})["error"]
    assert _llamar(c, "borrar_media", {"media_id": m1, "confirm": True})["archivo"] == "borrado"
    assert llamados == ["https://x.test/1.jpg"]
    assert _q("SELECT 1 FROM qr.petra_conjunto_media WHERE id = %s", m1) is None
    # archivo compartido: borra el registro, no el archivo
    assert _llamar(c, "borrar_media", {"media_id": m2, "confirm": True})["archivo"] == "compartido_no_se_borra"
    assert len(llamados) == 1
    # si GitHub falla, el registro queda
    monkeypatch.setattr(petra_mcp, "_borrar_archivo_media", lambda url: "error:github_delete_500")
    assert _llamar(c, "borrar_media", {"media_id": m3, "confirm": True})["error"].startswith("no_pude")
    assert _q("SELECT 1 FROM qr.petra_conjunto_media WHERE id = %s", m3) == (1,)


def test_borrar_archivo_media_github(monkeypatch):
    """Borra solo de petra-inm; nunca del repo de Soy Petra (petra-videos)."""
    from app import petra_mcp
    import requests
    monkeypatch.setenv("INM_MEDIA_REPO", "dueno/petra-inm")
    monkeypatch.setenv("INM_MEDIA_BRANCH", "videos")
    monkeypatch.setenv("INM_MEDIA_TOKEN", "t")
    pedidos = []

    class R:
        def __init__(self, code, data=None):
            self.status_code, self.ok, self._d = code, code < 300, data or {}

        def json(self):
            return self._d

    monkeypatch.setattr(requests, "get", lambda u, **k: pedidos.append(("GET", u)) or R(200, {"sha": "abc"}))
    monkeypatch.setattr(requests, "delete",
                        lambda u, **k: pedidos.append(("DELETE", u, k["json"]["sha"])) or R(200))
    url = "https://petra-inmuebles.onrender.com/inm-media/conjuntos/1024/x.jpg"
    assert petra_mcp._borrar_archivo_media(url) == "borrado"
    api = "https://api.github.com/repos/dueno/petra-inm/contents/conjuntos/1024/x.jpg"
    assert pedidos == [("GET", api), ("DELETE", api, "abc")]
    assert petra_mcp._borrar_archivo_media("https://otro.test/x.jpg") == "no_es_del_repo"
    viejo = "https://raw.githubusercontent.com/fabricio754/petra-videos/videos/conjuntos/1024/x.jpg"
    assert petra_mcp._borrar_archivo_media(viejo) == "no_es_del_repo"
    assert len(pedidos) == 2
    monkeypatch.setattr(requests, "get", lambda u, **k: R(404))
    assert petra_mcp._borrar_archivo_media(url) == "no_existia"


def test_actualizar_y_anular_incentivo(cli):
    c, _ = cli
    _llamar(c, "crear_agente", {"nombre": "Agente Corr", "telefono": TEL_AGENTE})
    lib = _llamar(c, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "libro_anuncios",
                                             "codigo_conjunto": CODS[0], "fecha": "2026-12-05"})
    qr = _llamar(c, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "instalacion_qr",
                                            "codigo_conjunto": CODS[0]})

    r = _llamar(c, "actualizar_incentivo", {"incentivo_id": qr["incentivo_id"], "valor": 40000,
                                            "nota": "QR torre 2"})
    assert (r["valor"], r["nota"]) == (40000, "QR torre 2")
    assert _llamar(c, "actualizar_incentivo", {"incentivo_id": qr["incentivo_id"]})["error"] \
        .startswith("nada_que_cambiar")

    assert _llamar(c, "anular_incentivo", {"incentivo_id": lib["incentivo_id"]})["error"] == "falta motivo"
    assert _llamar(c, "anular_incentivo", {"incentivo_id": lib["incentivo_id"],
                                           "motivo": "conjunto equivocado"})["anulado"]
    lista = _llamar(c, "listar_incentivos", {"telefono": TEL_AGENTE})
    assert lista["count"] == 1 and lista["total_pendiente"] == 40000
    todo = _llamar(c, "listar_incentivos", {"telefono": TEL_AGENTE, "incluir_anulados": True})
    anulado = [i for i in todo["incentivos"] if i["id"] == lib["incentivo_id"]][0]
    assert anulado["anulado_motivo"] == "conjunto equivocado"
    assert todo["total_pendiente"] == 40000  # el anulado no suma

    # anulado: no se paga y deja registrar otro igual
    assert _llamar(c, "marcar_incentivo_pagado", {"incentivo_id": lib["incentivo_id"]})["ok"] is False
    nuevo = _llamar(c, "registrar_incentivo", {"telefono": TEL_AGENTE, "tipo": "libro_anuncios",
                                               "codigo_conjunto": CODS[0], "fecha": "2026-12-20"})
    assert nuevo["ok"]
    # deshacer la anulación choca con el vigente
    assert _llamar(c, "anular_incentivo", {"incentivo_id": lib["incentivo_id"], "deshacer": True}) \
        == {"error": "ya_hay_otro_vigente_igual"}
