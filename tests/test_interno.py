"""Fase 2: API interna entre servicios (/interno/v1/*)."""
import os

import psycopg
import pytest
import requests
from flask import Flask

from app import interno
from app.propietarios.interno import interno_bp

TOKEN = "token-de-prueba"


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", TOKEN)
    app = Flask(__name__)
    app.register_blueprint(interno_bp)
    return app.test_client()


def _auth(t=TOKEN):
    return {"Authorization": f"Bearer {t}", "X-Petra-Servicio": "test"}


# ── auth ────────────────────────────────────────────────────────────────────

def test_sin_token_configurado_503(cliente, monkeypatch):
    monkeypatch.delenv("PETRA_INTERNO_TOKEN")
    assert cliente.get("/interno/v1/salud", headers=_auth()).status_code == 503


def test_token_malo_401(cliente):
    assert cliente.get("/interno/v1/salud").status_code == 401
    assert cliente.get("/interno/v1/salud", headers=_auth("otro")).status_code == 401


def test_salud_ok(cliente):
    r = cliente.get("/interno/v1/salud", headers=_auth())
    assert r.status_code == 200 and r.get_json()["servicio"] == "propietarios"


def test_campo_invalido_400(cliente):
    r = cliente.post("/interno/v1/seguimiento/1/marcar", headers=_auth(),
                     json={"campo": "telefono; DROP TABLE x"})
    assert r.status_code == 400


# ── cliente ─────────────────────────────────────────────────────────────────

class _Resp:
    def __init__(self, status, cuerpo):
        self.status_code, self._c, self.text = status, cuerpo, str(cuerpo)

    def json(self):
        return self._c


def test_llamar_prueba_red_privada_y_luego_publica(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", TOKEN)
    monkeypatch.delenv("PETRA_PROPIETARIOS_URL", raising=False)
    urls = []

    def falso(metodo, url, **kw):
        urls.append(url)
        assert kw["headers"]["Authorization"] == f"Bearer {TOKEN}"
        if "petra-propietarios-prod:10000" in url:
            raise requests.ConnectionError("sin red privada")
        return _Resp(200, {"ok": True})

    monkeypatch.setattr(interno.requests, "request", falso)
    assert interno.llamar("propietarios", "/salud", metodo="GET") == {"ok": True}
    assert urls == ["http://petra-propietarios-prod:10000/interno/v1/salud",
                    "https://petra-propietarios-prod.onrender.com/interno/v1/salud"]


def test_llamar_error_y_sin_token(monkeypatch):
    monkeypatch.setenv("PETRA_INTERNO_TOKEN", TOKEN)
    monkeypatch.setenv("PETRA_PROPIETARIOS_URL", "http://x")
    monkeypatch.setattr(interno.requests, "request",
                        lambda *a, **k: _Resp(404, {"error": "inmueble_no_encontrado"}))
    with pytest.raises(interno.ErrorInterno) as e:
        interno.llamar("propietarios", "/seguimiento/9/marcar", {"campo": "mandato_at"})
    assert e.value.status == 404
    monkeypatch.delenv("PETRA_INTERNO_TOKEN")
    with pytest.raises(interno.ErrorInterno):
        interno.llamar("propietarios", "/salud")


# ── contra Postgres ─────────────────────────────────────────────────────────

@pytest.fixture
def iid():
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("requiere Postgres")
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regclass('propietarios.seguimiento')").fetchone()[0]:
            pytest.skip("migración 007 no aplicada")
        fila = c.execute("SELECT id FROM inmuebles_visitante ORDER BY id LIMIT 1").fetchone()
        if not fila:
            pytest.skip("sin inmuebles")
        antes = c.execute("SELECT mandato_at FROM propietarios.seguimiento "
                          "WHERE inmueble_id = %s", (fila[0],)).fetchone()
        yield fila[0]
        if antes is None:
            c.execute("UPDATE propietarios.seguimiento SET mandato_at = NULL "
                      "WHERE inmueble_id = %s", (fila[0],))
        else:
            c.execute("UPDATE propietarios.seguimiento SET mandato_at = %s "
                      "WHERE inmueble_id = %s", (antes[0], fila[0]))


def _mandato(iid):
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        return c.execute("SELECT mandato_at FROM propietarios.seguimiento "
                         "WHERE inmueble_id = %s", (iid,)).fetchone()[0]


def test_marcar_y_limpiar(cliente, iid):
    url = f"/interno/v1/seguimiento/{iid}"
    assert cliente.post(f"{url}/limpiar", headers=_auth(),
                        json={"campo": "mandato_at"}).status_code == 200
    assert _mandato(iid) is None

    r = cliente.post(f"{url}/marcar", headers=_auth(), json={"campo": "mandato_at"})
    assert r.status_code == 200 and r.get_json()["cambio"] is True
    primera = _mandato(iid)
    assert primera is not None

    # solo_si_vacio (default): no pisa la fecha
    r = cliente.post(f"{url}/marcar", headers=_auth(), json={"campo": "mandato_at"})
    assert r.get_json()["cambio"] is False and _mandato(iid) == primera

    r = cliente.post(f"{url}/marcar", headers=_auth(),
                     json={"campo": "mandato_at", "solo_si_vacio": False})
    assert r.get_json()["cambio"] is True and _mandato(iid) >= primera

    assert cliente.post(f"{url}/limpiar", headers=_auth(),
                        json={"campo": "mandato_at"}).status_code == 200
    assert _mandato(iid) is None


def test_inmueble_inexistente_404(cliente, iid):
    r = cliente.post("/interno/v1/seguimiento/999999999/marcar", headers=_auth(),
                     json={"campo": "mandato_at"})
    assert r.status_code == 404
