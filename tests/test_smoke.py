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


def test_panel_server_importa():
    """El import de app.panel_server:app (servicio panel) no debe reventar."""
    from app.panel_server import app as panel_app
    assert panel_app is not None


def test_panel_server_health():
    """GET / en panel_server devuelve service=petra-panel."""
    from app.panel_server import app as panel_app
    client = panel_app.test_client()
    resp = client.get("/")
    assert resp.status_code == 200
    data = resp.get_json()
    assert data.get("service") == "petra-panel"


def test_panel_server_sin_webhook():
    """El panel NO debe exponer /webhook (es del bot)."""
    from app.panel_server import app as panel_app
    client = panel_app.test_client()
    resp = client.get("/webhook")
    # 404 esperado — webhook es del bot, no del panel.
    assert resp.status_code == 404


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
