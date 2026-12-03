"""Fase 2.7: las acciones del panel (agentes, visitas...) van por la API del bot.

De punta a punta: rutas reales del panel → _interno.llamar (enrutado en
memoria al blueprint real del bot) → Postgres.
"""
import json
import os

import psycopg
import pytest
from flask import Flask

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")
TEL = "570000027001"  # ficticio
TOK = {"token": os.environ["PANEL_TOKEN"]}


@pytest.fixture
def panel(monkeypatch):
    from app import interno
    from app import petra_panel as pp
    from app.bot_petra.interno import petra_interno_bp
    from app.panel_server import app

    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    a = Flask("qr")
    a.register_blueprint(petra_interno_bp)
    bot = a.test_client()
    llamadas = []

    def llamar(servicio, ruta, datos=None, metodo="POST", **kw):
        assert servicio == "qr"
        llamadas.append(ruta)
        r = bot.open(f"/interno/v1{ruta}", method=metodo, json=datos,
                     headers={"Authorization": "Bearer tok"})
        cuerpo = r.get_json(silent=True) or {}
        if r.status_code >= 400:
            raise interno.ErrorInterno("x", status=r.status_code, cuerpo=cuerpo)
        return cuerpo

    monkeypatch.setattr(pp._interno, "llamar", llamar)
    meta = {"nombre": "Bea", "estado_agente": "en_capacitacion",
            "cap_dia_enviado": 1, "videos_vistos": [1]}
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("DELETE FROM petra_contactos WHERE telefono = %s", (TEL,))
        cid = c.execute("INSERT INTO petra_contactos (telefono) VALUES (%s) "
                        "RETURNING id", (TEL,)).fetchone()[0]
        c.execute("INSERT INTO petra_contacto_roles (contacto_id, rol, metadata) "
                  "VALUES (%s, 'agente_petra', %s::jsonb)", (cid, json.dumps(meta)))
        yield app.test_client(), c, cid, llamadas
        c.execute("DELETE FROM petra_contactos WHERE id = %s", (cid,))


def _meta(c, cid):
    row = c.execute("SELECT metadata FROM petra_contacto_roles "
                    "WHERE contacto_id=%s AND rol='agente_petra'", (cid,)).fetchone()
    return row[0] if row else None


def _flash(r):
    return r.headers.get("Location", "").split("flash=")[-1].split("&")[0]


def test_pausar_y_revertir(panel):
    cliente, c, cid, llamadas = panel
    r = cliente.post(f"/panel/petra/agente/{cid}/pausar_bot", data=TOK)
    assert _flash(r) == "bot_pausado" and _meta(c, cid)["bot_pausado"] is True
    cliente.post(f"/panel/petra/agente/{cid}/reactivar_bot", data=TOK)
    assert _meta(c, cid)["bot_pausado"] is False

    r = cliente.post(f"/panel/petra/agente/{cid}/revertir_cap", data=TOK)
    assert _flash(r) == "cap_reseteada"
    m = _meta(c, cid)
    assert "videos_vistos" not in m and m["estado_agente"] == "esperando_capacitacion_dia1"
    assert cliente.post("/panel/petra/agente/999999999/revertir_cap",
                        data=TOK).status_code == 404
    assert llamadas[0] == f"/agentes/{cid}/bot-pausado"


def test_pedir_corregir(panel, monkeypatch):
    cliente, c, cid, _ = panel
    from app import petra_wa
    enviados = []
    monkeypatch.setattr(petra_wa, "send_text",
                        lambda tel, txt: enviados.append(tel) or {"ok": True})
    r = cliente.post(f"/panel/petra/agente/{cid}/pedir_corregir/nombre", data=TOK)
    assert _flash(r) == "correccion_nombre_ok" and enviados == [TEL]
    r = cliente.post(f"/panel/petra/agente/{cid}/pedir_corregir/otro", data=TOK)
    assert _flash(r).startswith("error")


def test_eliminar_y_bot_caido(panel, monkeypatch):
    cliente, c, cid, _ = panel
    cliente.post(f"/panel/petra/agente/{cid}/eliminar", data=TOK)
    assert _meta(c, cid) is None

    from app import interno
    from app import petra_panel as pp

    def caido(*a, **kw):
        raise interno.ErrorInterno("no conecta")
    monkeypatch.setattr(pp._interno, "llamar", caido)
    r = cliente.post("/panel/petra/visita/1/estado", data={**TOK, "estado": "realizada"})
    assert _flash(r) == "error_bot"


def test_responder(panel, monkeypatch):
    cliente, c, cid, llamadas = panel
    from app import petra_wa
    enviados = []
    monkeypatch.setattr(petra_wa, "send_text",
                        lambda tel, txt: enviados.append((tel, txt)) or {"ok": True})
    r = cliente.post(f"/panel/petra/agente/{cid}/responder", data={**TOK, "texto": "hola"})
    assert _flash(r) == "enviado" and enviados == [(TEL, "hola")]
    assert llamadas[-1] == f"/contactos/{cid}/responder"
    assert cliente.post("/panel/petra/agente/999999999/responder",
                        data={**TOK, "texto": "x"}).status_code == 404
    monkeypatch.setattr(petra_wa, "send_text", lambda tel, txt: {"ok": False})
    r = cliente.post(f"/panel/petra/agente/{cid}/responder", data={**TOK, "texto": "x"})
    assert _flash(r).startswith("error")
