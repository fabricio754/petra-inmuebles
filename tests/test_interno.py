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


# ── /plantillas/enviar ──────────────────────────────────────────────────────

class _KapsoFalso:
    def __init__(self, ok=True):
        self.enviados, self._ok = [], ok

    def _is_ready(self):
        return True

    def send_template(self, to, name, language=None, components=None,
                      phone_number_id_override=None):
        self.enviados.append((to, name, language, components, phone_number_id_override))
        if not self._ok:
            return {"ok": False, "status": 400, "body": "x"}
        return {"ok": True, "message_id": f"wamid.TEST.interno.{len(self.enviados)}"}


def test_enviar_valida(cliente):
    url = "/interno/v1/plantillas/enviar"
    assert cliente.post(url, headers=_auth(), json={}).status_code == 400
    assert cliente.post(url, headers=_auth(), json={
        "template": "t", "marcar_campo": "telefono",
        "envios": [{"inmueble_id": 1}]}).status_code == 400
    assert cliente.post(url, headers=_auth(), json={
        "template": "t", "envios": [{"x": 1}]}).status_code == 400


@pytest.fixture
def dos_inmuebles():
    """Dos inmuebles del mismo propietario y conjunto (datos de prueba)."""
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("requiere Postgres")
    tel = "570000022022"
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        conj = c.execute("SELECT id FROM conjuntos_visitante ORDER BY id LIMIT 1").fetchone()
        if not conj:
            pytest.skip("sin conjuntos")
        ids = [c.execute(
            "INSERT INTO inmuebles_visitante (conjunto_id, tipo, nro, operacion, precio, "
            " propietario_telefono) VALUES (%s, 'apartamento', %s, 'arriendo', 1, %s) "
            "RETURNING id", (conj[0], f"T22-{n}", tel)).fetchone()[0] for n in range(2)]
        yield ids, tel
        c.execute("DELETE FROM petra_bienvenidas_enviadas WHERE wamid LIKE 'wamid.TEST.interno.%'")
        c.execute("DELETE FROM inmuebles_visitante WHERE id = ANY(%s)", (ids,))


def test_enviar_marca_registra_y_deduplica(cliente, dos_inmuebles, monkeypatch):
    from app.propietarios import interno as pi
    from app.propietarios import petra_kapso
    k = _KapsoFalso()
    for nombre in ("_is_ready", "send_template"):
        monkeypatch.setattr(petra_kapso, nombre, getattr(k, nombre))
    monkeypatch.setattr(pi, "ESPACIADO_S", 0)
    ids, tel = dos_inmuebles
    comps = [{"type": "body", "parameters": [{"type": "text", "text": "hola"}]}]
    r = cliente.post("/interno/v1/plantillas/enviar", headers=_auth(), json={
        "template": "bienvenida_x", "language": "es", "phone_number_id": "PN1",
        "marcar_campo": "bienvenida_at",
        "envios": [{"inmueble_id": ids[0], "components": comps},
                   {"inmueble_id": ids[1], "components": comps},
                   {"inmueble_id": 999999999, "components": []}]})
    assert r.status_code == 200
    j = r.get_json()
    # Uno se envía; el otro (mismo teléfono y conjunto) solo avanza la etapa.
    assert len(k.enviados) == 1 and k.enviados[0][0] == tel
    assert k.enviados[0][1:] == ("bienvenida_x", "es", comps, "PN1")
    assert j["sin_telefono"] == [999999999] and not j["fallos"]
    assert sum(1 for o in j["ok"] if o.get("dedupe")) == 1
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        marcados = c.execute("SELECT count(*) FROM propietarios.seguimiento "
                             "WHERE inmueble_id = ANY(%s) AND bienvenida_at IS NOT NULL",
                             (ids,)).fetchone()[0]
        viejas = c.execute("SELECT count(*) FROM inmuebles_visitante "
                           "WHERE id = ANY(%s) AND bienvenida_at IS NOT NULL",
                           (ids,)).fetchone()[0]
        reg = c.execute("SELECT inmueble_id, template_name FROM petra_bienvenidas_enviadas "
                        "WHERE telefono = %s", (tel,)).fetchall()
    assert marcados == 2 and viejas == 2          # trigger 007 refleja en las viejas
    assert len(reg) == 1 and reg[0][1] == "bienvenida_x"


def test_enviar_fallo_no_marca(cliente, dos_inmuebles, monkeypatch):
    from app.propietarios import interno as pi
    from app.propietarios import petra_kapso
    k = _KapsoFalso(ok=False)
    for nombre in ("_is_ready", "send_template"):
        monkeypatch.setattr(petra_kapso, nombre, getattr(k, nombre))
    monkeypatch.setattr(pi, "ESPACIADO_S", 0)
    ids, _ = dos_inmuebles
    r = cliente.post("/interno/v1/plantillas/enviar", headers=_auth(), json={
        "template": "t", "marcar_campo": "ofrecer_petra_at",
        "envios": [{"inmueble_id": ids[0], "components": []}]})
    assert len(r.get_json()["fallos"]) == 1
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        assert c.execute("SELECT ofrecer_petra_at FROM propietarios.seguimiento "
                         "WHERE inmueble_id = %s", (ids[0],)).fetchone() in (None, (None,))


def test_enviar_con_resumen_guarda_mensaje(cliente, dos_inmuebles, monkeypatch):
    """Difusión: sin dedupe, y el texto queda en propietarios.mensajes."""
    from app.propietarios import petra_kapso
    k = _KapsoFalso()
    for nombre in ("_is_ready", "send_template"):
        monkeypatch.setattr(petra_kapso, nombre, getattr(k, nombre))
    ids, tel = dos_inmuebles
    r = cliente.post("/interno/v1/plantillas/enviar", headers=_auth(), json={
        "template": "promo_x", "dedupe_conjunto": False, "espaciar": False,
        "envios": [{"inmueble_id": i, "components": [], "resumen": f"hola {i}"}
                   for i in ids]})
    assert r.status_code == 200 and len(r.get_json()["ok"]) == 2
    assert len(k.enviados) == 2
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        filas = c.execute("SELECT tipo, resumen FROM propietarios.mensajes "
                          "WHERE telefono = %s ORDER BY id", (tel,)).fetchall()
        c.execute("DELETE FROM propietarios.mensajes WHERE telefono = %s", (tel,))
        seg = c.execute("SELECT count(*) FROM propietarios.seguimiento "
                        "WHERE inmueble_id = ANY(%s) AND bienvenida_at IS NOT NULL",
                        (ids,)).fetchone()[0]
    assert filas == [("kapso_template_promo_x", f"hola {ids[0]}"),
                     ("kapso_template_promo_x", f"hola {ids[1]}")]
    assert seg == 0                       # sin marcar_campo no toca etapas


def test_enviar_telefono_corto_no_envia(cliente, dos_inmuebles, monkeypatch):
    from app.propietarios import petra_kapso
    k = _KapsoFalso()
    for nombre in ("_is_ready", "send_template"):
        monkeypatch.setattr(petra_kapso, nombre, getattr(k, nombre))
    ids, _ = dos_inmuebles
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        c.execute("ALTER TABLE inmuebles_visitante DISABLE TRIGGER USER")
        try:
            c.execute("UPDATE inmuebles_visitante SET propietario_telefono = '123' "
                      "WHERE id = %s", (ids[0],))
        finally:
            c.execute("ALTER TABLE inmuebles_visitante ENABLE TRIGGER USER")
    r = cliente.post("/interno/v1/plantillas/enviar", headers=_auth(), json={
        "template": "t", "dedupe_conjunto": False, "espaciar": False,
        "envios": [{"inmueble_id": ids[0], "components": []}]})
    assert r.get_json()["sin_telefono"] == [ids[0]] and not k.enviados


def test_plantilla_prueba(cliente, monkeypatch):
    from app.propietarios import petra_kapso
    k = _KapsoFalso()
    monkeypatch.setattr(petra_kapso, "_is_ready", k._is_ready)
    monkeypatch.setattr(petra_kapso, "send_template",
                        lambda to, template_name, language: k.send_template(to, template_name, language))
    url = "/interno/v1/plantillas/prueba"
    assert cliente.post(url, headers=_auth(), json={"to": "x"}).status_code == 400
    r = cliente.post(url, headers=_auth(), json={"to": "570000000123", "template": "t"})
    assert r.status_code == 200 and k.enviados[0][:3] == ("570000000123", "t", "es_ES")


def test_kapso_config_compartida(monkeypatch):
    """propietarios y panel leen la misma config de Kapso (capa base)."""
    from app import kapso_config
    from app.propietarios import petra_kapso
    monkeypatch.setenv("KAPSO_BASE_URL", "https://app.kapso.ai/api/meta/")
    monkeypatch.setenv("KAPSO_API_KEY", "k")
    monkeypatch.setattr(kapso_config, "phone_id_activo", lambda: "PN9")
    assert kapso_config.config()[0] == kapso_config.DEFAULT_BASE_URL
    assert petra_kapso._config() == kapso_config.config()
    assert petra_kapso._is_ready() and kapso_config.is_ready()
