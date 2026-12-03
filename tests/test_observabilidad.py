"""Fase 3.2: request_id entre servicios y Sentry opcional."""
import pytest
from flask import Flask, g

from app import interno, observabilidad


@pytest.fixture
def app(monkeypatch):
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    a = Flask("t")
    observabilidad.instalar(a, "panel")

    @a.get("/x")
    def x():
        return {"rid": g.request_id}
    return a


def test_genera_y_devuelve(app):
    r = app.test_client().get("/x")
    rid = r.headers[observabilidad.HEADER]
    assert len(rid) == 16 and r.get_json()["rid"] == rid


def test_hereda_el_del_otro_servicio(app):
    r = app.test_client().get("/x", headers={observabilidad.HEADER: "abc123def"})
    assert r.headers[observabilidad.HEADER] == "abc123def"
    # Un valor raro no se acepta (no se loguea basura ni se inyecta nada).
    r = app.test_client().get("/x", headers={observabilidad.HEADER: "a b <script>"})
    assert r.headers[observabilidad.HEADER] != "a b <script>"


def test_llamar_propaga(app, monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", "tok")
    monkeypatch.setenv("PETRA_QR_URL", "http://bot")
    vistos = []

    class R:
        status_code = 200

        def json(self):
            return {"ok": True}

    def fake(metodo, url, json=None, headers=None, timeout=None):
        vistos.append(headers[observabilidad.HEADER])
        return R()
    monkeypatch.setattr(interno.requests, "request", fake)
    with app.test_request_context("/x", headers={observabilidad.HEADER: "rid-del-panel"}):
        app.preprocess_request()
        interno.llamar("qr", "/algo")
    interno.llamar("qr", "/algo")  # fuera de un request: id nuevo
    assert vistos[0] == "rid-del-panel" and vistos[1] and vistos[1] != vistos[0]


def test_sentry_solo_con_dsn(monkeypatch):
    sentry_sdk = pytest.importorskip("sentry_sdk")
    llamadas = []
    monkeypatch.setattr(sentry_sdk, "init", lambda **kw: llamadas.append(kw))
    monkeypatch.setattr(sentry_sdk, "set_tag", lambda *a: None)
    monkeypatch.delenv("SENTRY_DSN", raising=False)
    observabilidad.instalar(Flask("a"), "qr")
    assert llamadas == []
    monkeypatch.setenv("SENTRY_DSN", "https://k@o0.ingest.sentry.io/0")
    observabilidad.instalar(Flask("b"), "qr")
    assert len(llamadas) == 1 and llamadas[0]["send_default_pii"] is False
    assert llamadas[0]["server_name"] == "qr"
