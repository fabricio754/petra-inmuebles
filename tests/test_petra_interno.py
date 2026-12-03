"""Fase 2.6: API interna del bot QR para acciones del panel (agentes, etc.)."""
import json
import os

import psycopg
import pytest
from flask import Flask

from app.bot_petra.interno import petra_interno_bp

TOKEN = "token-de-prueba"
H = {"Authorization": f"Bearer {TOKEN}"}
TEL = "570000026001"  # ficticio

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


def _db():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", TOKEN)
    app = Flask(__name__)
    app.register_blueprint(petra_interno_bp)
    yield app.test_client()


@pytest.fixture
def agente():
    meta = {"nombre": "Ana Prueba", "cedula": "123", "estado_agente": "en_capacitacion",
            "cap_dia_enviado": 2, "cap_ultimo_envio_fecha": "2026-01-01",
            "videos_vistos": [1]}
    with _db() as c:
        c.execute("DELETE FROM petra_contactos WHERE telefono = %s", (TEL,))
        cid = c.execute("INSERT INTO petra_contactos (telefono, nombre) VALUES (%s, 'Ana') "
                        "RETURNING id", (TEL,)).fetchone()[0]
        c.execute("INSERT INTO petra_contacto_roles (contacto_id, rol, metadata) "
                  "VALUES (%s, 'agente_petra', %s::jsonb)", (cid, json.dumps(meta)))
        yield cid
        c.execute("DELETE FROM petra_contactos WHERE id = %s", (cid,))


def _meta(cid):
    with _db() as c:
        row = c.execute("SELECT metadata FROM petra_contacto_roles "
                        "WHERE contacto_id=%s AND rol='agente_petra'", (cid,)).fetchone()
    return row[0] if row else None


def test_token(cliente):
    assert cliente.post("/interno/v1/visitas/1/estado", json={}).status_code == 401


def test_validaciones(cliente):
    assert cliente.post("/interno/v1/visitas/1/estado", headers=H,
                        json={"estado": "x"}).status_code == 400
    assert cliente.post("/interno/v1/casos/1/accion", headers=H,
                        json={"accion": "x"}).status_code == 400
    assert cliente.post("/interno/v1/anuncios/1/estado", headers=H,
                        json={"estado": "x"}).status_code == 400
    r = cliente.post("/interno/v1/ofertas/1/responder", headers=H, json={"estado": "x"})
    assert r.status_code == 400 and r.get_json()["ok"] is False


def test_bot_pausado(cliente, agente):
    url = f"/interno/v1/agentes/{agente}/bot-pausado"
    assert cliente.post(url, headers=H, json={"pausado": True}).get_json()["pausado"]
    assert _meta(agente)["bot_pausado"] is True
    cliente.post(url, headers=H, json={"pausado": False})
    assert _meta(agente)["bot_pausado"] is False


def test_revertir_cap(cliente, agente):
    assert cliente.post(f"/interno/v1/agentes/{agente}/revertir-cap",
                        headers=H).status_code == 200
    m = _meta(agente)
    assert "cap_dia_enviado" not in m and "videos_vistos" not in m
    assert m["estado_agente"] == "esperando_capacitacion_dia1"
    assert cliente.post("/interno/v1/agentes/999999999/revertir-cap",
                        headers=H).status_code == 404


def test_avanzar_invalido(cliente, agente):
    r = cliente.post(f"/interno/v1/agentes/{agente}/avanzar", headers=H,
                     json={"estado": "no_existe"})
    assert r.status_code == 400


def test_pedir_corregir(cliente, agente, monkeypatch):
    enviados = []
    from app import petra_wa
    monkeypatch.setattr(petra_wa, "send_text",
                        lambda tel, txt: enviados.append((tel, txt)) or {"ok": True})
    url = f"/interno/v1/agentes/{agente}/pedir-corregir"
    assert cliente.post(url, headers=H, json={"campo": "x"}).status_code == 400
    assert cliente.post(url, headers=H, json={"campo": "cedula"}).status_code == 200
    m = _meta(agente)
    assert "cedula" not in m and m["estado_agente"] == "recolectando"
    assert enviados == [(TEL, "Hola Ana! Me faltó tu cédula. ¿Me la mandás? (solo números)")]

    monkeypatch.setattr(petra_wa, "send_text", lambda tel, txt: {"ok": False})
    assert cliente.post(url, headers=H, json={"campo": "nombre"}).status_code == 502


def test_eliminar(cliente, agente):
    url = f"/interno/v1/agentes/{agente}/eliminar"
    assert cliente.post(url, headers=H).status_code == 200
    assert _meta(agente) is None
    assert cliente.post(url, headers=H).status_code == 200  # idempotente


def test_eliminar_cerrando_sesion(cliente, agente):
    with _db() as c:
        c.execute("INSERT INTO petra_sesion_chat (telefono) VALUES (%s)", (TEL,))
    r = cliente.post(f"/interno/v1/agentes/{agente}/eliminar", headers=H,
                     json={"cerrar_sesion": True})
    assert r.get_json()["rol_eliminado"] == 1
    with _db() as c:
        abiertas = c.execute("SELECT count(*) FROM petra_sesion_chat WHERE telefono=%s "
                             "AND cerrada_at IS NULL", (TEL,)).fetchone()[0]
        c.execute("DELETE FROM petra_sesion_chat WHERE telefono=%s", (TEL,))
    assert abiertas == 0


def test_responder(cliente, agente, monkeypatch):
    enviados = []
    from app import petra_wa
    monkeypatch.setattr(petra_wa, "send_text",
                        lambda tel, txt: enviados.append((tel, txt)) or {"ok": True})
    url = f"/interno/v1/contactos/{agente}/responder"
    assert cliente.post(url, headers=H, json={"texto": " "}).status_code == 400
    assert cliente.post("/interno/v1/contactos/999999999/responder", headers=H,
                        json={"texto": "hola"}).status_code == 404
    assert cliente.post(url, headers=H, json={"texto": "hola"}).status_code == 200
    assert enviados == [(TEL, "hola")]
    monkeypatch.setattr(petra_wa, "send_text", lambda tel, txt: {"ok": False})
    assert cliente.post(url, headers=H, json={"texto": "x"}).status_code == 502
