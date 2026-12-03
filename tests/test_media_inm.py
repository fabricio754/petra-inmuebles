"""Material de Petra Inmobiliaria en su repo privado (petra-inm)."""
import os
from pathlib import Path

import pytest

os.environ.setdefault("DATABASE_URL", "postgresql://petra:petra@localhost:5432/petra_test")
os.environ.setdefault("PANEL_TOKEN", "test-panel-token")
os.environ.setdefault("SCHEDULER_ENABLED", "0")

from app import media_inm  # noqa: E402


@pytest.fixture(autouse=True)
def entorno(monkeypatch):
    monkeypatch.setenv("INM_MEDIA_REPO", "dueno/petra-inm")
    monkeypatch.setenv("INM_MEDIA_BRANCH", "videos")
    monkeypatch.setenv("INM_MEDIA_TOKEN", "tok")
    monkeypatch.setenv("INM_MEDIA_PUBLIC_BASE", "https://app.test")
    monkeypatch.delenv("INM_MEDIA_REPO_VIEJO", raising=False)


class Resp:
    def __init__(self, code, cuerpo=b"", headers=None, data=None):
        self.status_code, self.ok = code, code < 300
        self._c, self.headers, self._d = cuerpo, headers or {}, data or {}
        self.text = ""

    def iter_content(self, n):
        yield self._c

    def json(self):
        return self._d

    def close(self):
        pass


def test_rutas_validas():
    assert media_inm.ruta_valida("conjuntos/1033/a.mp4")
    for mala in ("kit/a.mp4", "conjuntos/../kit/a.mp4", "", "conjuntos/http://x"):
        assert not media_inm.ruta_valida(mala)
    assert media_inm.ruta_de_url("https://app.test/inm-media/conjuntos/1/a.jpg?x=1") == "conjuntos/1/a.jpg"
    assert media_inm.ruta_de_url(
        "https://raw.githubusercontent.com/dueno/petra-inm/videos/conjuntos/1/a.jpg") == "conjuntos/1/a.jpg"
    assert media_inm.ruta_de_url(
        "https://raw.githubusercontent.com/fabricio754/petra-videos/videos/conjuntos/1/a.jpg") is None


def test_subir_va_a_petra_inm(monkeypatch):
    import requests
    pedidos = []
    monkeypatch.setattr(requests, "put", lambda u, **k: pedidos.append((u, k)) or Resp(201))
    url = media_inm.subir(b"abc", "conjuntos/1033/x.jpg")
    assert url == "https://app.test/inm-media/conjuntos/1033/x.jpg"
    (u, k), = pedidos
    assert u == "https://api.github.com/repos/dueno/petra-inm/contents/conjuntos/1033/x.jpg"
    assert k["json"]["branch"] == "videos" and k["json"]["content"] == "YWJj"
    assert k["headers"]["Authorization"] == "Bearer tok"
    monkeypatch.setattr(requests, "put", lambda u, **k: Resp(403))
    assert media_inm.subir(b"abc", "conjuntos/1033/x.jpg") is None
    assert media_inm.subir(b"abc", "kit/x.jpg") is None


@pytest.fixture
def cliente():
    from app.server import app
    return app.test_client()


def test_proxy_sirve_desde_petra_inm(cliente, monkeypatch):
    import requests
    pedidos = []

    def get(u, headers=None, **k):
        pedidos.append((u, dict(headers or {})))
        return Resp(206, b"vid", {"Content-Length": "3", "Content-Range": "bytes 0-2/10"})
    monkeypatch.setattr(requests, "get", get)
    r = cliente.get("/inm-media/conjuntos/1033/a.mp4", headers={"Range": "bytes=0-2"})
    assert r.status_code == 206 and r.data == b"vid"
    assert r.headers["Content-Type"] == "video/mp4"
    assert r.headers["Content-Range"] == "bytes 0-2/10"
    (u, h), = pedidos
    assert u == "https://raw.githubusercontent.com/dueno/petra-inm/videos/conjuntos/1033/a.mp4"
    assert h["Authorization"] == "token tok" and h["Range"] == "bytes=0-2"


def test_proxy_respaldo_en_repo_viejo(cliente, monkeypatch):
    """Si petra-inm no responde (token sin acceso), sirve la copia vieja."""
    import requests
    pedidos = []

    def get(u, headers=None, **k):
        pedidos.append((u, dict(headers or {})))
        return Resp(404) if "petra-inm" in u else Resp(200, b"img", {"Content-Length": "3"})
    monkeypatch.setattr(requests, "get", get)
    r = cliente.get("/inm-media/conjuntos/1033/a.jpg")
    assert r.status_code == 200 and r.data == b"img" and r.headers["Content-Type"] == "image/jpeg"
    assert pedidos[1][0] == "https://raw.githubusercontent.com/fabricio754/petra-videos/videos/conjuntos/1033/a.jpg"
    assert "Authorization" not in pedidos[1][1]  # el token de INM no sale hacia otro repo


def test_proxy_no_sirve_fuera_de_conjuntos(cliente, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: pytest.fail("no debe pedir nada"))
    assert cliente.get("/inm-media/kit/logo.png").status_code == 404
    assert cliente.get("/inm-media/conjuntos/../kit/a.png").status_code == 404


def test_proxy_404_si_no_esta_en_ningun_lado(cliente, monkeypatch):
    import requests
    monkeypatch.setattr(requests, "get", lambda *a, **k: Resp(404))
    assert cliente.get("/inm-media/conjuntos/1/no.jpg").status_code == 404


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="requiere Postgres")
def test_migracion_019_cambia_prefijo():
    import psycopg
    sql = (Path(__file__).resolve().parent.parent / "app" / "migraciones"
           / "019_media_inm_a_petra_inm.sql").read_text()
    viejo = "https://raw.githubusercontent.com/fabricio754/petra-videos/videos/conjuntos/9999/t.jpg"
    otro = "https://x.test/conjuntos/9999/t.jpg"
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        if not c.execute("SELECT to_regclass('qr.petra_conjunto_media')").fetchone()[0]:
            pytest.skip("sin qr.petra_conjunto_media")
        conj = c.execute("SELECT id FROM conjuntos_visitante LIMIT 1").fetchone()
        if not conj:
            pytest.skip("sin conjuntos")
        ids = [c.execute("INSERT INTO qr.petra_conjunto_media (conjunto_id, tipo, url) "
                         "VALUES (%s, 'otro', %s) RETURNING id", (conj[0], u)).fetchone()[0]
               for u in (viejo, otro)]
        try:
            c.execute(sql)
            c.execute(sql)  # idempotente
            urls = [c.execute("SELECT url FROM qr.petra_conjunto_media WHERE id = %s",
                              (i,)).fetchone()[0] for i in ids]
            assert urls == ["https://petra-inmuebles.onrender.com/inm-media/conjuntos/9999/t.jpg", otro]
        finally:
            c.rollback()
