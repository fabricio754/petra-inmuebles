"""Fase 2.5: el panel cambia conjuntos e inmuebles por la API del bot QR.

De punta a punta: rutas reales del panel → _interno.llamar (enrutado en
memoria a los blueprints reales de QR y propietarios) → Postgres.
"""
import os

import psycopg
import pytest
from flask import Flask

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")
CODIGO = "T25X"


@pytest.fixture
def panel(monkeypatch):
    from app import interno
    from app import petra_panel as pp
    from app.panel_server import app
    from app.petra_visitante.interno import qr_interno_bp
    from app.propietarios.interno import interno_bp

    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    clientes = {}
    for nombre, bp in (("qr", qr_interno_bp), ("propietarios", interno_bp)):
        a = Flask(nombre)
        a.register_blueprint(bp)
        clientes[nombre] = a.test_client()

    def llamar(servicio, ruta, datos=None, metodo="POST", **kw):
        r = clientes[servicio].open(f"/interno/v1{ruta}", method=metodo, json=datos,
                                    headers={"Authorization": "Bearer tok"})
        cuerpo = r.get_json(silent=True) or {}
        if r.status_code >= 400:
            raise interno.ErrorInterno("x", status=r.status_code, cuerpo=cuerpo)
        return cuerpo

    monkeypatch.setattr(pp._interno, "llamar", llamar)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        _limpiar(c)
        yield app.test_client(), c
        _limpiar(c)


def _limpiar(c):
    c.execute("DELETE FROM inmuebles_visitante WHERE conjunto_id IN "
              "(SELECT id FROM conjuntos_visitante WHERE codigo LIKE 'T25%%')")
    c.execute("DELETE FROM conjuntos_visitante WHERE codigo LIKE 'T25%%'")


TOK = {"token": os.environ["PANEL_TOKEN"]}


def _flash(r):
    return r.headers.get("Location", "").split("flash=")[-1].split("&")[0]


def test_conjuntos(panel):
    cliente, c = panel
    r = cliente.post("/panel/petra/visitante/conjuntos/nuevo",
                     data={**TOK, "codigo": CODIGO, "nombre": "Prueba"})
    assert _flash(r) == "creado"
    r = cliente.post("/panel/petra/visitante/conjuntos/nuevo",
                     data={**TOK, "codigo": CODIGO, "nombre": "Otra"})
    assert _flash(r) == "codigo_dup"
    cid = c.execute("SELECT id FROM conjuntos_visitante WHERE codigo=%s", (CODIGO,)).fetchone()[0]

    r = cliente.post(f"/panel/petra/visitante/conjuntos/{cid}/editar",
                     data={**TOK, "nombre": "Nuevo", "ciudad": "Cali"})
    assert _flash(r) == "editado"
    assert c.execute("SELECT nombre, ciudad FROM conjuntos_visitante WHERE id=%s",
                     (cid,)).fetchone() == ("Nuevo", "Cali")

    r = cliente.post(f"/panel/petra/v2/conjuntos/{cid}/toggle-qr-paso?token={TOK['token']}",
                     data={"paso": "bodega"})
    assert r.get_json() == {"ok": True, "paso": "bodega", "marcado": True}
    r = cliente.post(f"/panel/petra/v2/conjuntos/{cid}/toggle-conectado?token={TOK['token']}")
    assert r.get_json()["qr_instalado"] is True and r.get_json()["qr_instalado_en"]
    r = cliente.post(f"/panel/petra/v2/conjuntos/{cid}/toggle-qr-paso?token={TOK['token']}",
                     data={"paso": "nada"})
    assert r.status_code == 400

    r = cliente.post(f"/panel/petra/visitante/conjuntos/{cid}/eliminar", data=TOK)
    assert _flash(r) == "eliminado"


def test_inmuebles(panel):
    cliente, c = panel
    cid = c.execute("INSERT INTO conjuntos_visitante (codigo, nombre) VALUES (%s, 'P') "
                    "RETURNING id", (CODIGO,)).fetchone()[0]
    base = "/panel/petra/visitante"
    r = cliente.post(f"{base}/conjuntos/{cid}/inmuebles/nuevo",
                     data={**TOK, "operacion": "venta", "nro": "101", "precio": "5",
                           "habitaciones": "2"})
    assert _flash(r) == "creado"
    iid = c.execute("SELECT id FROM inmuebles_visitante WHERE conjunto_id=%s",
                    (cid,)).fetchone()[0]
    r = cliente.post(f"{base}/conjuntos/{cid}/inmuebles/nuevo",
                     data={**TOK, "operacion": "venta", "banos": "-2"})
    assert _flash(r) == "valores_invalidos"

    r = cliente.post(f"{base}/inmuebles/{iid}/editar",
                     data={**TOK, "operacion": "arriendo", "nro": "102", "precio": "7"})
    assert _flash(r) == "editado"
    assert c.execute("SELECT operacion, nro, precio, habitaciones FROM inmuebles_visitante "
                     "WHERE id=%s", (iid,)).fetchone() == ("arriendo", "102", 7, None)

    assert _flash(cliente.post(f"{base}/inmuebles/{iid}/toggle", data=TOK)) == "toggled"
    assert _flash(cliente.post(f"{base}/inmuebles/{iid}/toggle-inmobiliaria",
                               data=TOK)) == "inmob_toggled"
    assert c.execute("SELECT activo, es_inmobiliaria FROM inmuebles_visitante WHERE id=%s",
                     (iid,)).fetchone() == (False, True)

    r = cliente.post(f"{base}/inmuebles/{iid}/confirmar-datos", data=TOK)
    assert _flash(r) == "datos_ok"
    assert c.execute("SELECT datos_confirmado_at IS NOT NULL FROM propietarios.seguimiento "
                     "WHERE inmueble_id=%s", (iid,)).fetchone() == (True,)

    r = cliente.post(f"/panel/petra/v2/inmuebles/eliminar-bulk?token={TOK['token']}",
                     data={"ids": str(iid)})
    assert r.get_json() == {"ok": True, "eliminados": 1}


def test_bot_caido_no_rompe(panel, monkeypatch):
    from app import interno
    from app import petra_panel as pp
    cliente, _ = panel

    def caido(*a, **kw):
        raise interno.ErrorInterno("no conecta")

    monkeypatch.setattr(pp._interno, "llamar", caido)
    r = cliente.post("/panel/petra/visitante/conjuntos/nuevo",
                     data={**TOK, "codigo": CODIGO, "nombre": "X"})
    assert _flash(r) == "error"
    r = cliente.post(f"/panel/petra/v2/conjuntos/qr-paso-bulk?token={TOK['token']}",
                     data={"paso": "bodega"})
    assert r.status_code == 500
