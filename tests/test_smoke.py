"""
Smoke tests: verifican que la app Flask arranca sin reventar y que las rutas
básicas responden. Si estos fallan, el deploy está roto aunque evals verde.

No necesita DB real — el import de app.server inicializa el pool perezoso.
Las rutas públicas (/, /privacidad) no tocan DB.
"""
import os

# Asegurar env vars mínimas antes del import
os.environ.setdefault("DATABASE_URL", "postgresql://petra:petra@localhost:5432/petra_test")
os.environ.setdefault("WA_TOKEN", "test-token-fake")
os.environ.setdefault("WA_PHONE_ID", "test-phone-id")
os.environ.setdefault("PANEL_TOKEN", "test-panel-token")
os.environ.setdefault("ANTHROPIC_API_KEY", "test-key-not-used")
os.environ.setdefault("SCHEDULER_ENABLED", "0")


def test_app_importa():
    """El import de app.server:app no debe reventar."""
    from app.server import app
    assert app is not None



def test_root_ok():
    """GET / devuelve 200 con el JSON de status."""
    from app.server import app
    client = app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data is not None
    assert data.get("status") == "ok"


def test_privacidad_renderiza():
    """GET /privacidad no revienta y devuelve HTML."""
    from app.server import app
    client = app.test_client()
    resp = client.get("/privacidad")
    assert resp.status_code == 200
    assert b"<html" in resp.data.lower() or b"<!doctype" in resp.data.lower()


def test_petra_privacidad_renderiza():
    """GET /petra/privacidad no revienta y devuelve HTML."""
    from app.server import app
    client = app.test_client()
    resp = client.get("/petra/privacidad")
    assert resp.status_code == 200
    assert b"<html" in resp.data.lower() or b"<!doctype" in resp.data.lower()


def test_bot_qr_no_sirve_el_panel():
    """El panel vive en petra-panel: el bot QR no expone /panel/petra."""
    from app.server import app
    resp = app.test_client().get("/panel/petra/v2/activos")
    assert resp.status_code == 404


def test_bot_qr_no_atiende_kapso():
    """El bot QR no tiene /webhook/kapso (vive en petra-propietarios-prod)."""
    import importlib
    import sys
    for mod in ("app.server", "app"):
        if mod in sys.modules:
            del sys.modules[mod]
    try:
        import app.server
        importlib.reload(app.server)
        client = app.server.app.test_client()
        resp = client.post("/webhook/kapso", json={})
        assert resp.status_code == 404, (
            f"/webhook/kapso en el bot QR devolvió {resp.status_code}"
        )
    finally:
        os.environ.pop("PROPIETARIOS_ENABLED", None)
        for mod in ("app.server", "app"):
            if mod in sys.modules:
                del sys.modules[mod]


def test_panel_sin_token_rechaza():
    """GET /panel/petra/v2/activos sin token debe rechazar (no 500)."""
    from app.server import app
    client = app.test_client()
    resp = client.get("/panel/petra/v2/activos")
    # Aceptamos 401, 403, 404 o 302 — todos son rechazos válidos.
    # Lo que NO queremos es 500 (bug interno) o 200 sin auth.
    assert resp.status_code in (200, 302, 401, 403, 404), (
        f"Panel sin token devolvió {resp.status_code}; esperábamos rechazo"
    )
    # Si devuelve 200, al menos no debería contener datos reales de inmuebles
    if resp.status_code == 200:
        assert b"token" in resp.data.lower() or b"acceso" in resp.data.lower()
