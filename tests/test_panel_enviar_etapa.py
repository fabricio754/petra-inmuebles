"""Fase 2.2: el panel delega el envío de etapas a propietarios (/interno)."""
import os

import pytest

from tests.test_interno import dos_inmuebles  # noqa: F401  (fixture)

os.environ.setdefault("PANEL_TOKEN", "test-panel-token")

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


@pytest.fixture
def panel(monkeypatch):
    from app import petra_panel as pp
    from app.panel_server import app
    monkeypatch.setattr(pp, "_leer_slots_full",
                        lambda: {pp._PIPELINE_TO_ACTIVADOS_SLOT.get("bienvenida", "bienvenida"):
                                 {"phone_number_id": "PN1"}})
    monkeypatch.setattr(pp, "_pipeline_tpl_get", lambda slot: "bienvenida_x")
    monkeypatch.setattr(pp, "_meta_fetch_templates",
                        lambda force=False: ([{"name": "bienvenida_x", "idioma": "es_CO"}], None))
    monkeypatch.setattr(pp, "_tmpl_by_name", lambda n: {"body": "Hola"})
    return pp, app.test_client()


def _post(cliente, ids):
    tok = os.environ["PANEL_TOKEN"]
    return cliente.post(f"/panel/petra/v2/inmuebles/enviar-etapa?token={tok}",
                        json={"slot": "bienvenida", "ids": ids})


def test_delega_en_propietarios(panel, monkeypatch):
    pp, cliente = panel
    llamadas = []

    def falso(servicio, ruta, datos=None, **kw):
        llamadas.append((servicio, ruta, datos))
        return {"ok": [{"id": 7, "message_id": "w1"}], "fallos": [],
                "sin_telefono": [8], "encolado": False}

    monkeypatch.setattr(pp._interno, "llamar", falso)
    r = _post(cliente, [7, 8])
    assert r.status_code == 200
    j = r.get_json()
    assert j["ok"][0]["id"] == 7 and j["sin_telefono"] == [8] and j["total"] == 2
    (servicio, ruta, datos), = llamadas
    assert (servicio, ruta) == ("propietarios", "/plantillas/enviar")
    assert datos["template"] == "bienvenida_x" and datos["language"] == "es_CO"
    assert datos["phone_number_id"] == "PN1" and datos["marcar_campo"] == "bienvenida_at"
    assert [e["inmueble_id"] for e in datos["envios"]] == [7, 8]


def test_propietarios_caido(panel, monkeypatch):
    pp, cliente = panel

    def falso(*a, **kw):
        raise pp._interno.ErrorInterno("no conecta")

    monkeypatch.setattr(pp._interno, "llamar", falso)
    r = _post(cliente, [7])
    assert r.status_code == 502
    assert r.get_json()["error"] == "propietarios_no_responde"


def test_difusion_delega_en_propietarios(panel, monkeypatch, dos_inmuebles):
    """La difusión real arma componentes y se la pasa a propietarios."""
    import psycopg
    pp, cliente = panel
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        fila = c.execute(
            "SELECT id, conjunto_id FROM inmuebles_visitante "
            " WHERE activo AND conjunto_id IS NOT NULL "
            "   AND length(regexp_replace(propietario_telefono, '\\D', '', 'g')) >= 10 "
            " LIMIT 1").fetchone()
    if not fila:
        pytest.skip("sin inmuebles activos")
    monkeypatch.setattr(pp, "_tmpl_by_name", lambda n: {
        "name": "promo_x", "display": "Promo", "category": "MARKETING",
        "body": "Hola {{1}}", "variables": [{"id": "1", "source": "conjunto_nombre"}],
        "header": {"type": "image", "url": "https://x/y.jpg"},
        "price_usd": 0.01, "language": "es"})
    llamadas = []

    def falso(servicio, ruta, datos=None, **kw):
        llamadas.append(datos)
        return {"ok": [{"id": e["inmueble_id"]} for e in datos["envios"]],
                "fallos": [], "sin_telefono": [], "encolado": False}

    monkeypatch.setattr(pp._interno, "llamar", falso)
    tok = os.environ["PANEL_TOKEN"]
    r = cliente.post(f"/panel/petra/v2/difusiones/confirmar?token={tok}",
                     data={"template": "promo_x", "enviar": "1",
                           "conjunto": str(fila[1])})
    assert r.status_code == 200, r.get_data(as_text=True)
    (datos,) = llamadas
    assert datos["template"] == "promo_x" and datos["dedupe_conjunto"] is False
    e = next(x for x in datos["envios"] if x["inmueble_id"] == fila[0])
    assert e["components"][0]["type"] == "header" and e["resumen"]
    assert r.get_json()["envio"]["ok"] == len(datos["envios"])
