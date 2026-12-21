"""Bandeja de videos del panel: servicio "panel" en interno.py, herramientas
bandeja_* del MCP, agregar_media(bandeja_id) y la ruta /inm-r2/<id>."""
import json
import os

import psycopg
import pytest
from flask import Flask

from app import interno

COD = "TESTBANDEJA"
CLAVE = "videos/2026/12/abc123.mp4"


def test_panel_esta_en_servicios(monkeypatch):
    monkeypatch.delenv("PETRA_PANEL_URL", raising=False)
    assert interno._urls("panel") == ["http://petra-panel-prod:10000",
                                      "https://panel.soypetra.com"]
    monkeypatch.setenv("PETRA_PANEL_URL", "http://otro:1/")
    assert interno._urls("panel") == ["http://otro:1"]


@pytest.fixture
def llamadas(monkeypatch):
    """Reemplaza interno.llamar: registra la llamada y responde lo de `resp`."""
    reg = {"llamadas": [], "resp": {"ok": True}}

    def falso(servicio, ruta, datos=None, metodo="POST", timeout=10, origen=None):
        reg["llamadas"].append((servicio, metodo, ruta, datos))
        r = reg["resp"]
        if isinstance(r, Exception):
            raise r
        return r(ruta) if callable(r) else r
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


def test_herramientas_llaman_las_rutas_del_contrato(c, llamadas):
    _llamar(c, "bandeja_pendientes", {})
    _llamar(c, "bandeja_archivo", {"id": "20261220214346-68894c"})
    _llamar(c, "bandeja_feedback", {"id": "20261220214346-68894c", "texto": "Falta la piscina", "tipo": "falta"})
    _llamar(c, "bandeja_feedback_cambiar", {"id": "20261220214346-68894c", "indice": 0, "visible": True})
    _llamar(c, "bandeja_feedback_cambiar", {"id": "20261220214346-68894c", "indice": 1, "texto": "otro"})
    _llamar(c, "bandeja_estado", {"id": "20261220214346-68894c", "estado": "revisado"})
    assert llamadas["llamadas"] == [
        ("panel", "GET", "/videos/pendientes", None),
        ("panel", "GET", "/videos/20261220214346-68894c/archivo", None),
        ("panel", "POST", "/videos/20261220214346-68894c/feedback",
         {"texto": "Falta la piscina", "visible": False, "tipo": "falta"}),
        ("panel", "POST", "/videos/20261220214346-68894c/feedback/0", {"visible": True}),
        ("panel", "POST", "/videos/20261220214346-68894c/feedback/1", {"texto": "otro"}),
        ("panel", "POST", "/videos/20261220214346-68894c/estado", {"estado": "revisado"}),
    ]
    # Cada ruta usada está en el contrato con servicio "panel".
    from pathlib import Path
    contrato = json.loads((Path(__file__).resolve().parent.parent / "contrato"
                           / "interno_v1.json").read_text(encoding="utf-8"))
    rutas = {(r["metodo"], r["ruta"]) for r in contrato["rutas"] if r["servicio"] == "panel"}
    import re
    for _, metodo, ruta, _ in llamadas["llamadas"]:
        assert (metodo, re.sub(r"/(?!pendientes\b)[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*", "/1", ruta)) in rutas


def test_validaciones_no_llaman_al_panel(c, llamadas):
    assert "error" in _llamar(c, "bandeja_archivo", {})
    assert "error" in _llamar(c, "bandeja_archivo", {"id": "../config"})
    assert "error" in _llamar(c, "bandeja_feedback", {"id": "20261220214346-68894c"})
    assert "error" in _llamar(c, "bandeja_feedback_cambiar", {"id": "20261220214346-68894c", "indice": 0})
    assert "error" in _llamar(c, "bandeja_estado", {"id": "20261220214346-68894c", "estado": "borrado"})
    assert llamadas["llamadas"] == []


def test_error_del_panel_vuelve_como_error(c, llamadas):
    llamadas["resp"] = interno.ErrorInterno("panel/videos/20261220214346-68894c/archivo respondió 409",
                                            status=409, cuerpo={"error": "subiendo"})
    r = _llamar(c, "bandeja_archivo", {"id": "20261220214346-68894c"})
    assert r["status"] == 409 and r["detalle"] == {"error": "subiendo"}


# ── agregar_media(bandeja_id) y /inm-r2 (necesitan Postgres) ────────────────
requiere_db = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                 reason="requiere Postgres")


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as conn:
        cur = conn.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def conjunto():
    # En la DB de CI schema.sql no llega a crear esta tabla (ver CLAUDE.md);
    # en prod existe. Copia mínima de sus columnas para probar.
    _q("CREATE SCHEMA IF NOT EXISTS qr")
    _q("CREATE TABLE IF NOT EXISTS qr.petra_conjunto_media ("
       " id BIGSERIAL PRIMARY KEY,"
       " conjunto_id INTEGER NOT NULL REFERENCES conjuntos_visitante(id) ON DELETE CASCADE,"
       " inmueble_id INTEGER, tipo TEXT NOT NULL DEFAULT 'foto_conjunto', url TEXT NOT NULL,"
       " mime TEXT, tamano_bytes BIGINT, nota TEXT, source_url TEXT, subido_por TEXT,"
       " created_at TIMESTAMPTZ DEFAULT NOW())")
    _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))
    cid = _q("INSERT INTO conjuntos_visitante (codigo, nombre) VALUES (%s, 'Test') "
             "RETURNING id", (COD,))[0][0]
    yield cid
    _q("DELETE FROM conjuntos_visitante WHERE codigo = %s", (COD,))


def _info(ruta):
    return {"id": 99, "r2_clave": CLAVE, "mime": "video/mp4", "tamano": 123456}


@requiere_db
def test_agregar_media_desde_r2_no_copia(c, llamadas, conjunto, monkeypatch):
    from app import media_inm
    monkeypatch.setattr(media_inm, "subir_detalle",
                        lambda *a: pytest.fail("no debe subir a petra-inm"))
    llamadas["resp"] = _info
    r = _llamar(c, "agregar_media", {"codigo_conjunto": COD, "bandeja_id": "20261220214346-68894c",
                                     "r2_clave": CLAVE, "tipo": "zonas_comunes"})
    assert r["ok"] and r["origen"] == "r2"
    assert r["url_guardada"].endswith("/inm-r2/20261220214346-68894c")
    fila = _q("SELECT tipo, url, mime, tamano_bytes, source_url FROM qr.petra_conjunto_media "
              "WHERE id = %s", (r["id"],))[0]
    assert fila == ("zonas_comunes", r["url_guardada"], "video/mp4", 123456, f"r2:{CLAVE}")
    assert llamadas["llamadas"] == [("panel", "GET", "/videos/20261220214346-68894c", None)]


@requiere_db
def test_agregar_media_r2_clave_distinta_no_guarda(c, llamadas, conjunto):
    llamadas["resp"] = _info
    r = _llamar(c, "agregar_media", {"codigo_conjunto": COD, "bandeja_id": "20261220214346-68894c",
                                     "r2_clave": "otra.mp4"})
    assert r["error"] == "r2_clave_no_coincide"
    assert _q("SELECT count(*) FROM qr.petra_conjunto_media WHERE conjunto_id = %s",
              (conjunto,))[0][0] == 0


@requiere_db
def test_agregar_media_r2_mezclado_con_url_falla(c, llamadas, conjunto):
    r = _llamar(c, "agregar_media", {"codigo_conjunto": COD, "bandeja_id": "20261220214346-68894c",
                                     "url": "https://x/y.mp4"})
    assert "uno solo" in r["error"]
    r = _llamar(c, "agregar_media", {"codigo_conjunto": COD, "r2_clave": CLAVE})
    assert "bandeja_id" in r["error"]
    assert llamadas["llamadas"] == []


class _R2Falso:
    status_code = 206
    headers = {"Content-Length": "4", "Content-Range": "bytes 0-3/10"}

    def iter_content(self, n):
        yield b"abcd"

    def close(self):
        pass


@requiere_db
def test_inm_r2_sirve_solo_lo_registrado(llamadas, conjunto, monkeypatch):
    import requests
    from app import server
    from app.petra_mcp import url_r2
    server._R2_LINKS.clear()
    llamadas["resp"] = {"url": "https://r2.example/firmado", "vence_seg": 3600}
    pedidos = []
    monkeypatch.setattr(requests, "get",
                        lambda url, headers=None, **kw: pedidos.append((url, headers)) or _R2Falso())
    cli = server.app.test_client()
    assert cli.get("/inm-r2/20261220214346-aaaaaa").status_code == 404      # no registrado
    assert llamadas["llamadas"] == []
    assert cli.get("/inm-r2/a.b").status_code == 404     # id con caracteres raros
    _q("INSERT INTO qr.petra_conjunto_media (conjunto_id, tipo, url, mime) "
       "VALUES (%s, 'zonas_comunes', %s, 'video/mp4')", (conjunto, url_r2("20261220214346-aaaaaa")))
    r = cli.get("/inm-r2/20261220214346-aaaaaa", headers={"Range": "bytes=0-3"})
    assert r.status_code == 206 and r.data == b"abcd"
    assert r.headers["Content-Type"] == "video/mp4"
    assert r.headers["Content-Range"] == "bytes 0-3/10"
    assert pedidos == [("https://r2.example/firmado", {"Range": "bytes=0-3"})]
    cli.get("/inm-r2/20261220214346-aaaaaa")  # segundo pedido: reusa el link guardado
    assert llamadas["llamadas"] == [("panel", "GET", "/videos/20261220214346-aaaaaa/archivo", None)]


def test_feedback_sale_con_indice(c, llamadas):
    fb = [{"texto": "a", "tipo": "falta", "visible": False, "creado": "2026-12-20T10:00"},
          {"texto": "b", "tipo": "ok", "visible": True, "creado": "2026-12-20T11:00"}]
    V = "20261220214346-68894c"
    llamadas["resp"] = lambda ruta: ({"pendientes": [{"id": V, "feedback": list(fb)}]}
                                     if ruta.endswith("pendientes")
                                     else {"id": V, "estado": "revisado", "feedback": list(fb)})
    esperado = [{"indice": 0, "texto": "a", "tipo": "falta", "visible": False,
                 "creado_en": "2026-12-20T10:00"},
                {"indice": 1, "texto": "b", "tipo": "ok", "visible": True,
                 "creado_en": "2026-12-20T11:00"}]
    assert _llamar(c, "bandeja_pendientes", {})["pendientes"][0]["feedback"] == esperado
    r = _llamar(c, "bandeja_feedback_leer", {"id": V})
    assert r["feedback"] == esperado and r["estado"] == "revisado"
    assert llamadas["llamadas"][-1] == ("panel", "GET", f"/videos/{V}", None)


def test_guia_agentes(c, llamadas):
    llamadas["resp"] = {"instrucciones": [
        {"tipo": "zonas_comunes", "tipo_lbl": "Zonas comunes", "texto": "- Piscina\n- Gym",
         "items": ["Piscina", "Gym"], "de_fabrica": False, "cambiado": "2026-12-21T01:00:00"},
        {"tipo": "inventario", "tipo_lbl": "Inventario", "texto": "- Cocina",
         "items": ["Cocina"], "de_fabrica": True, "cambiado": None}]}
    r = _llamar(c, "guia_agentes", {})
    assert [m["tipo"] for m in r["materiales"]] == ["zonas_comunes", "inventario"]
    assert r["materiales"][0]["cambiado"] == "2026-12-21T01:00:00"
    assert r["materiales"][1]["items"] == ["Cocina"] and r["materiales"][1]["de_fabrica"]
    assert llamadas["llamadas"] == [("panel", "GET", "/videos/instrucciones", None)]


def test_contrato_inmueble(llamadas):
    from app.petra_mcp import _contrato_inmueble
    llamadas["resp"] = {"inmueble_id": 5, "contrato": {
        "url": "https://r2/firmado", "vence_seg": 3600, "nombre": "c.pdf",
        "mime": "application/pdf", "tamano": 10, "subido": "2026-12-21T02:00:00"}}
    assert _contrato_inmueble(5) == {"contrato_url": "https://r2/firmado",
                                     "contrato_subido_en": "2026-12-21T02:00:00",
                                     "contrato_mime": "application/pdf"}
    assert llamadas["llamadas"] == [("panel", "GET", "/inmuebles/5/contrato", None)]
    llamadas["resp"] = {"inmueble_id": 5, "contrato": None}
    assert _contrato_inmueble(5)["contrato_url"] is None
    llamadas["resp"] = interno.ErrorInterno("panel caído")
    r = _contrato_inmueble(5)
    assert r["contrato_url"] is None and r["contrato_error"] == "panel caído"
