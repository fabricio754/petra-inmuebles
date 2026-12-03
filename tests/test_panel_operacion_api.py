"""Fase 2.11: kits, citas e inmuebles Petra del panel van por la API del bot
(de punta a punta, con el blueprint real del bot en memoria)."""
import json
import os

import psycopg
import pytest
from flask import Flask

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")
TOK = {"token": os.environ["PANEL_TOKEN"]}
TEL = "570000211001"  # ficticio


@pytest.fixture
def panel(monkeypatch):
    from app import interno, petra_wa
    from app import petra_panel as pp
    from app.bot_petra.interno_operacion import petra_operacion_bp
    from app.panel_server import app

    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    enviados = []
    monkeypatch.setattr(petra_wa, "send_buttons",
                        lambda tel, txt, b: enviados.append(tel) or {"ok": True})
    a = Flask("qr")
    a.register_blueprint(petra_operacion_bp)
    bot = a.test_client()

    def llamar(servicio, ruta, datos=None, metodo="POST", **kw):
        r = bot.open(f"/interno/v1{ruta}", method=metodo, json=datos,
                     headers={"Authorization": "Bearer tok"})
        cuerpo = r.get_json(silent=True) or {}
        if r.status_code >= 400:
            raise interno.ErrorInterno("x", status=r.status_code, cuerpo=cuerpo)
        return cuerpo

    monkeypatch.setattr(pp._interno, "llamar", llamar)
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("DELETE FROM petra_contactos WHERE telefono = %s", (TEL,))
        cid = c.execute("INSERT INTO petra_contactos (telefono) VALUES (%s) RETURNING id",
                        (TEL,)).fetchone()[0]
        c.execute("INSERT INTO petra_contacto_roles (contacto_id, rol, metadata) "
                  "VALUES (%s, 'agente_petra', %s::jsonb)",
                  (cid, json.dumps({"estado_agente": "activa"})))
        yield app.test_client(), c, cid, enviados
        c.execute("DELETE FROM petra_visitas WHERE agente_id = %s", (cid,))
        c.execute("DELETE FROM petra_contactos WHERE id = %s", (cid,))


def _flash(r):
    return r.headers.get("Location", "").split("flash=")[-1].split("&")[0]


def test_cita(panel):
    cli, c, cid, enviados = panel
    r = cli.post("/panel/petra/cita/crear", data={
        **TOK, "agente_cid": cid, "interesado_nombre": "Luis",
        "fecha_hora": "2026-12-10T15:30"})
    assert _flash(r).startswith("cita_creada_") and enviados == [TEL]


def test_kit_estado_invalido(panel):
    cli, c, cid, _ = panel
    r = cli.post(f"/panel/petra/kit/{cid}/marcar_enviado", data=TOK)
    assert _flash(r) == "kit_estado_invalido"
    r = cli.get(f"/panel/petra/_admin/kit-guia?token={TOK['token']}&tel={TEL}&guia=1")
    assert r.status_code == 400
    r = cli.get(f"/panel/petra/_admin/kit-qr-cargado?token={TOK['token']}&tel=570000211999")
    assert r.status_code == 404


def test_inmueble_no_existe(panel):
    cli, *_ = panel
    r = cli.post("/panel/petra/inmueble/999999999/foto_url",
                 data={**TOK, "url_foto": "https://x/y.jpg"})
    assert r.status_code == 404
    r = cli.post("/panel/petra/inmueble/999999999/estado", data={**TOK, "estado": "activo"})
    assert _flash(r) == "error_bot"
