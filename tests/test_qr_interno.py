"""Fase 2.4: API interna del bot QR (conjuntos)."""
import os

import psycopg
import pytest
from flask import Flask

from app.petra_visitante.interno import qr_interno_bp

TOKEN = "token-de-prueba"
H = {"Authorization": f"Bearer {TOKEN}"}
CODIGO = "T24X"

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", TOKEN)
    app = Flask(__name__)
    app.register_blueprint(qr_interno_bp)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("DELETE FROM conjuntos_visitante WHERE codigo LIKE 'T24%%'")
        yield app.test_client()
        c.execute("DELETE FROM inmuebles_visitante WHERE conjunto_id IN "
                  "(SELECT id FROM conjuntos_visitante WHERE codigo LIKE 'T24%%')")
        c.execute("DELETE FROM conjuntos_visitante WHERE codigo LIKE 'T24%%'")


def _fila(cid, cols):
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        return c.execute(f"SELECT {cols} FROM conjuntos_visitante WHERE id = %s",
                         (cid,)).fetchone()


def test_salud_y_token(cliente):
    assert cliente.get("/interno/v1/salud").status_code == 401
    assert cliente.get("/interno/v1/salud", headers=H).get_json()["servicio"] == "qr"


def test_crud_conjunto(cliente):
    r = cliente.post("/interno/v1/conjuntos", headers=H,
                     json={"codigo": CODIGO, "nombre": "Prueba", "ciudad": "Bogotá"})
    assert r.status_code == 201
    cid = r.get_json()["id"]
    assert cliente.post("/interno/v1/conjuntos", headers=H,
                        json={"codigo": CODIGO, "nombre": "Otro"}).status_code == 409
    assert cliente.post("/interno/v1/conjuntos", headers=H,
                        json={"codigo": "T24Y"}).status_code == 400

    assert cliente.patch(f"/interno/v1/conjuntos/{cid}", headers=H,
                         json={"nombre": "Nuevo", "ciudad": ""}).status_code == 200
    assert _fila(cid, "nombre, ciudad") == ("Nuevo", None)
    assert cliente.patch("/interno/v1/conjuntos/999999999", headers=H,
                         json={"nombre": "x"}).status_code == 404

    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("INSERT INTO inmuebles_visitante (conjunto_id, tipo, nro, operacion, precio) "
                  "VALUES (%s, 'apartamento', 'T24-1', 'arriendo', 1)", (cid,))
    r = cliente.delete(f"/interno/v1/conjuntos/{cid}", headers=H)
    assert r.status_code == 409 and r.get_json()["error"] == "tiene_inmuebles"
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("DELETE FROM inmuebles_visitante WHERE conjunto_id = %s", (cid,))
    assert cliente.delete(f"/interno/v1/conjuntos/{cid}", headers=H).status_code == 200
    assert _fila(cid, "id") is None


def test_qr_paso(cliente):
    cid = cliente.post("/interno/v1/conjuntos", headers=H,
                       json={"codigo": CODIGO, "nombre": "Prueba"}).get_json()["id"]
    url = f"/interno/v1/conjuntos/{cid}/qr-paso"
    r = cliente.post(url, headers=H, json={"paso": "impreso", "accion": "toggle"})
    assert r.get_json()["marcado"] is True and _fila(cid, "qr_impreso_at")[0]
    r = cliente.post(url, headers=H, json={"paso": "impreso", "accion": "toggle"})
    assert r.get_json()["marcado"] is False and _fila(cid, "qr_impreso_at")[0] is None

    r = cliente.post(url, headers=H, json={"paso": "conectado", "accion": "toggle"})
    assert r.get_json()["marcado"] is True
    antes = _fila(cid, "qr_instalado_en")[0]
    assert antes is not None
    cliente.post(url, headers=H, json={"paso": "conectado", "accion": "marcar"})
    assert _fila(cid, "qr_instalado_en")[0] == antes        # no pisa la fecha
    r = cliente.post(url, headers=H, json={"paso": "conectado", "accion": "toggle"})
    assert r.get_json()["marcado"] is False and _fila(cid, "qr_instalado, qr_instalado_en") == (False, None)

    assert cliente.post(url, headers=H, json={"paso": "x", "accion": "toggle"}).status_code == 400
    assert cliente.post("/interno/v1/conjuntos/999999999/qr-paso", headers=H,
                        json={"paso": "bodega", "accion": "marcar"}).status_code == 404


def test_qr_paso_todos(cliente):
    cid = cliente.post("/interno/v1/conjuntos", headers=H,
                       json={"codigo": CODIGO, "nombre": "Prueba"}).get_json()["id"]
    url = "/interno/v1/conjuntos/qr-paso-todos"
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        vacios = [f[0] for f in c.execute(
            "SELECT id FROM conjuntos_visitante WHERE material_recibido_at IS NULL")]
        try:
            r = cliente.post(url, headers=H, json={"paso": "material", "accion": "marcar"})
            assert r.status_code == 200 and r.get_json()["cambiados"] == len(vacios)
            assert _fila(cid, "material_recibido_at")[0] is not None
        finally:   # deja los demás conjuntos como estaban
            c.execute("UPDATE conjuntos_visitante SET material_recibido_at = NULL "
                      " WHERE id = ANY(%s)", (vacios,))
    assert cliente.post("/interno/v1/conjuntos/qr-paso-todos", headers=H,
                        json={"paso": "material", "accion": "toggle"}).status_code == 400


# ── Inmuebles ───────────────────────────────────────────────────────────────

def _inm(iid, cols):
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        return c.execute(f"SELECT {cols} FROM inmuebles_visitante WHERE id = %s",
                         (iid,)).fetchone()


def _conjunto(cliente):
    return cliente.post("/interno/v1/conjuntos", headers=H,
                        json={"codigo": CODIGO, "nombre": "Prueba"}).get_json()["id"]


def test_inmueble_crear_editar_borrar(cliente):
    cid = _conjunto(cliente)
    r = cliente.post("/interno/v1/inmuebles", headers=H, json={
        "conjunto_id": cid, "operacion": "venta", "tipo": "raro", "nro": "",
        "habitaciones": "3", "precio": -5, "propietario_telefono": "3001112233"})
    assert r.status_code == 201
    iid = r.get_json()["id"]
    assert _inm(iid, "tipo, nro, habitaciones, precio, propietario_telefono, fuente, activo") == \
        ("apartamento", "(sin especificar)", 3, 0, "573001112233", "petra", True)
    assert cliente.post("/interno/v1/inmuebles", headers=H, json={
        "conjunto_id": cid, "operacion": "x"}).status_code == 400
    assert cliente.post("/interno/v1/inmuebles", headers=H, json={
        "conjunto_id": cid, "operacion": "venta", "banos": -1}).status_code == 400
    assert cliente.post("/interno/v1/inmuebles", headers=H, json={
        "conjunto_id": 999999999, "operacion": "venta"}).status_code == 404

    r = cliente.patch(f"/interno/v1/inmuebles/{iid}", headers=H, json={
        "operacion": "arriendo", "tipo": "", "m2": 80, "precio": 2000000,
        "fuente": "hack"})
    assert r.status_code == 200 and r.get_json()["conjunto_id"] == cid
    assert _inm(iid, "operacion, tipo, m2, precio, fuente") == \
        ("arriendo", "apartamento", 80, 2000000, "petra")
    assert cliente.patch(f"/interno/v1/inmuebles/{iid}", headers=H,
                         json={"fuente": "x"}).status_code == 400
    assert cliente.patch("/interno/v1/inmuebles/999999999", headers=H,
                         json={"m2": 1}).status_code == 404

    r = cliente.post(f"/interno/v1/inmuebles/{iid}/alternar", headers=H, json={"campo": "activo"})
    assert r.get_json()["valor"] is False and _inm(iid, "activo") == (False,)
    r = cliente.post(f"/interno/v1/inmuebles/{iid}/alternar", headers=H,
                     json={"campo": "es_inmobiliaria"})
    assert r.get_json()["valor"] is True
    assert cliente.post(f"/interno/v1/inmuebles/{iid}/alternar", headers=H,
                        json={"campo": "precio"}).status_code == 400

    r = cliente.delete(f"/interno/v1/inmuebles/{iid}", headers=H)
    assert r.status_code == 200 and _inm(iid, "id") is None
    assert cliente.delete(f"/interno/v1/inmuebles/{iid}", headers=H).status_code == 404


def test_inmueble_gestion_petra_y_borrar_varios(cliente):
    cid = _conjunto(cliente)
    ids = [cliente.post("/interno/v1/inmuebles", headers=H, json={
        "conjunto_id": cid, "operacion": "venta", "nro": f"T24-{n}",
        "propietario_telefono": "3001112233"}).get_json()["id"] for n in range(2)]
    url = f"/interno/v1/inmuebles/{ids[0]}/gestion-petra"
    assert cliente.post(url, headers=H, json={}).status_code == 400
    r = cliente.post(url, headers=H, json={"operador_telefono": "3009998877"})
    assert r.get_json()["gestionado"] is True
    assert _inm(ids[0], "propietario_telefono, propietario_telefono_original") == \
        ("573009998877", "573001112233")
    r = cliente.post(url, headers=H, json={})
    assert r.get_json()["gestionado"] is False
    assert _inm(ids[0], "propietario_telefono, propietario_telefono_original") == \
        ("573001112233", None)

    r = cliente.post("/interno/v1/inmuebles/eliminar", headers=H, json={"ids": ids})
    assert r.get_json()["eliminados"] == 2
    assert cliente.post("/interno/v1/inmuebles/eliminar", headers=H,
                        json={"ids": []}).status_code == 400


def test_inmueble_propietario_username(cliente):
    cid = _conjunto(cliente)
    r = cliente.post("/interno/v1/inmuebles", headers=H, json={
        "conjunto_id": cid, "operacion": "arriendo", "propietario_username": " @dueno1 "})
    assert r.status_code == 201
    iid = r.get_json()["id"]
    assert _inm(iid, "propietario_username, propietario_telefono") == ("dueno1", None)
    # Crear sin el campo lo deja en NULL.
    otro = cliente.post("/interno/v1/inmuebles", headers=H, json={
        "conjunto_id": cid, "operacion": "venta"}).get_json()["id"]
    assert _inm(otro, "propietario_username") == (None,)

    assert cliente.patch(f"/interno/v1/inmuebles/{iid}", headers=H,
                         json={"propietario_username": "@ME4561"}).status_code == 200
    assert _inm(iid, "propietario_username") == ("ME4561",)
    # Editar otro campo no lo toca.
    cliente.patch(f"/interno/v1/inmuebles/{iid}", headers=H, json={"m2": 50})
    assert _inm(iid, "propietario_username") == ("ME4561",)
    assert cliente.patch(f"/interno/v1/inmuebles/{iid}", headers=H,
                         json={"propietario_username": ""}).status_code == 200
    assert _inm(iid, "propietario_username") == (None,)
