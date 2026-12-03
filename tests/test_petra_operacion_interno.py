"""Fase 2.10: API interna del bot para kits, citas e inmuebles Petra."""
import json
import os

import psycopg
import pytest
from flask import Flask

from app.bot_petra.interno_operacion import fmt_fecha_es, petra_operacion_bp

H = {"Authorization": "Bearer tok"}
TEL = "570000210001"   # agente ficticia
TEL_INT = "570000210002"  # interesado ficticio

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


def _db():
    return psycopg.connect(os.environ["DATABASE_URL"], autocommit=True)


@pytest.fixture
def cli(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    from app import petra_wa
    enviados = []
    monkeypatch.setattr(petra_wa, "send_buttons",
                        lambda tel, txt, botones: enviados.append((tel, txt, botones)) or {"ok": True})
    monkeypatch.setattr(petra_wa, "send_text",
                        lambda tel, txt: enviados.append((tel, txt)) or {"ok": True})
    app = Flask(__name__)
    app.register_blueprint(petra_operacion_bp)
    yield app.test_client(), enviados


@pytest.fixture
def agente():
    with _db() as c:
        c.execute("DELETE FROM petra_contactos WHERE telefono IN (%s, %s)", (TEL, TEL_INT))
        cid = c.execute("INSERT INTO petra_contactos (telefono, nombre) VALUES (%s, 'Ana') "
                        "RETURNING id", (TEL,)).fetchone()[0]
        c.execute("INSERT INTO petra_contacto_roles (contacto_id, rol, metadata) "
                  "VALUES (%s, 'agente_petra', %s::jsonb)",
                  (cid, json.dumps({"estado_agente": "activa"})))
        yield cid, c
        c.execute("DELETE FROM petra_contactos WHERE telefono IN (%s, %s)", (TEL, TEL_INT))


def test_fmt_fecha():
    import datetime as dt
    assert fmt_fecha_es(dt.datetime(2026, 12, 3, 9, 5)) == "jueves 3 de diciembre a las 09:05"


def test_cita(cli, agente):
    cliente, enviados = cli
    cid, c = agente
    assert cliente.post("/interno/v1/citas", headers=H, json={}).status_code == 400
    r = cliente.post("/interno/v1/citas", headers=H, json={
        "agente_id": cid, "interesado_nombre": "Luis", "interesado_tel": TEL_INT,
        "inmueble_desc": "Apto 101", "fecha_hora": "2026-12-10T15:30"})
    assert r.status_code == 201
    vid = r.get_json()["visita_id"]
    assert c.execute("SELECT estado, tipo FROM petra_visitas WHERE id=%s",
                     (vid,)).fetchone() == ("programada", "comercial")
    tel, _, botones = enviados[-1]
    assert tel == TEL and botones[0]["id"] == f"ONBAG_CITA_PUEDO_{vid}"
    c.execute("DELETE FROM petra_visitas WHERE id=%s", (vid,))


def test_kit_validaciones(cli, agente):
    cliente, _ = cli
    cid, _ = agente
    r = cliente.post(f"/interno/v1/agentes/{cid}/kit-enviado", headers=H)
    assert r.status_code == 400 and r.get_json()["estado"] == "activa"
    assert cliente.post("/interno/v1/agentes/999999999/kit-enviado",
                        headers=H).status_code == 404
    assert cliente.post("/interno/v1/kit/guia", headers=H,
                        json={"telefono": "x"}).status_code == 400
    assert cliente.post("/interno/v1/kit/qr-cargado", headers=H,
                        json={"telefono": TEL}).status_code == 400  # estado activa


def test_petra_inmuebles_validaciones(cli):
    cliente, _ = cli
    assert cliente.post("/interno/v1/petra-inmuebles/1/estado", headers=H,
                        json={"estado": "x"}).status_code == 400
    assert cliente.post("/interno/v1/petra-inmuebles/999999999/estado", headers=H,
                        json={"estado": "activo"}).status_code == 404
    assert cliente.post("/interno/v1/petra-inmuebles/999999999/fotos", headers=H,
                        json={"url": "ftp://x"}).status_code == 400
    assert cliente.post("/interno/v1/petra-inmuebles/999999999/notas", headers=H,
                        json={"notas": "x"}).status_code == 404


def test_scheduler_y_disparadores(cli, monkeypatch):
    cliente, _ = cli
    r = cliente.get("/interno/v1/scheduler/estado", headers=H)
    assert r.status_code == 200 and "corriendo" in r.get_json()
    assert cliente.post("/interno/v1/disparadores/x/ejecutar", headers=H).status_code == 404
    from app import scheduler
    llamados = []
    monkeypatch.setattr(scheduler, "reprogramar_disparador", llamados.append)
    assert cliente.post("/interno/v1/disparadores/mejora_busqueda/reprogramar",
                        headers=H).status_code == 200
    assert llamados == ["mejora_busqueda"]
    monkeypatch.delenv("PETRA_OPERADOR_PHONE", raising=False)
    assert cliente.post("/interno/v1/smoke/whatsapp", headers=H).status_code == 400
