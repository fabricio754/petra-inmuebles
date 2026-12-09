"""Videos grandes en agregar_media: descarga a disco, partición
sin recomprimir (misma calidad) y trabajo en segundo plano (estado_media)."""
import json
import os
import re
import subprocess
import threading
import time

import psycopg
import pytest

from app import media_video as mv

ffmpeg = mv.ffmpeg()
requiere_ffmpeg = pytest.mark.skipif(not ffmpeg, reason="sin ffmpeg")


def _video(path, w, h, seg=12):
    """Video de prueba con ruido (no se comprime casi nada)."""
    subprocess.run([ffmpeg, "-hide_banner", "-y", "-f", "lavfi", "-i",
                    f"testsrc2=size={w}x{h}:rate=25:duration={seg}",
                    "-f", "lavfi", "-i", f"sine=duration={seg}",
                    "-vf", "noise=alls=30:allf=t", "-c:v", "libx264", "-preset",
                    "ultrafast", "-crf", "23", "-g", "25", "-c:a", "aac", "-shortest", path],
                   check=True, capture_output=True)
    return path


@requiere_ffmpeg
def test_chico_no_se_toca(tmp_path):
    v = _video(str(tmp_path / "v.mp4"), 320, 240, 2)
    assert mv.preparar(v, "video/mp4", "mp4", str(tmp_path)) == [v]


def _info(path):
    err = subprocess.run([ffmpeg, "-hide_banner", "-i", path], capture_output=True,
                         text=True).stderr
    return re.search(r"Video: (\w+).*?, (\d{2,5}x\d{2,5})", err).groups()


@requiere_ffmpeg
@pytest.mark.parametrize("w,h", [(1280, 720), (720, 1280)])
def test_parte_sin_perder_calidad(tmp_path, w, h):
    v = _video(str(tmp_path / "v.mp4"), w, h)
    original = _info(v)
    max_parte = os.path.getsize(v) // 4
    archivos = mv.preparar(v, "video/mp4", "mp4", str(tmp_path), max_parte)
    assert len(archivos) >= 4
    assert all(os.path.getsize(a) <= max_parte for a in archivos)
    # Mismo códec y resolución: no se recomprime.
    assert all(_info(a) == original == ("h264", f"{w}x{h}") for a in archivos)
    # Los bytes de video son los mismos (copia): el total casi no cambia.
    assert sum(os.path.getsize(a) for a in archivos) == pytest.approx(os.path.getsize(v), rel=0.05)
    assert sum(mv.duracion(a) for a in archivos) == pytest.approx(12, abs=1)


def test_archivo_grande_que_no_es_video(tmp_path):
    p = tmp_path / "doc.pdf"
    p.write_bytes(b"x" * 2000)
    with pytest.raises(mv.ErrorMedia, match="archivo_muy_grande"):
        mv.preparar(str(p), "application/pdf", "pdf", str(tmp_path), 1000)


class _Resp:
    def __init__(self, datos=b"", status=200, headers=None):
        self.datos, self.status_code = datos, status
        self.ok = status < 400
        self.headers = headers or {"Content-Type": "video/mp4"}

    def iter_content(self, n):
        for i in range(0, len(self.datos), n):
            yield self.datos[i:i + n]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_descarga_rechaza_lo_que_pasa_del_tope(tmp_path, monkeypatch):
    monkeypatch.setattr(mv.requests, "get", lambda *a, **k: _Resp(
        b"", headers={"Content-Length": str(300 * mv.MB)}))
    with pytest.raises(mv.ErrorMedia, match="archivo_muy_grande:300MB"):
        mv.descargar("https://x/v.mp4", str(tmp_path / "o"))
    monkeypatch.setattr(mv.requests, "get", lambda *a, **k: _Resp(b"y" * 5000))
    with pytest.raises(mv.ErrorMedia, match="archivo_muy_grande"):
        mv.descargar("https://x/v.mp4", str(tmp_path / "o"), maximo=1000)
    monkeypatch.setattr(mv.requests, "get", lambda *a, **k: _Resp(status=403))
    with pytest.raises(mv.ErrorMedia, match="descarga_http_403"):
        mv.descargar("https://x/v.mp4", str(tmp_path / "o"))


# --- De punta a punta por el MCP -------------------------------------------

COD = "TESTVIDEO"


def _q(sql, args=()):
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        cur = c.execute(sql, args)
        return cur.fetchall() if cur.description else None


@pytest.fixture
def mcp(monkeypatch):
    if not os.environ.get("DATABASE_URL"):
        pytest.skip("requiere Postgres")
    if not _q("SELECT to_regclass('qr.petra_conjunto_media') IS NOT NULL "
              "   AND to_regclass('qr.media_trabajos') IS NOT NULL")[0][0]:
        pytest.skip("DB sin qr.petra_conjunto_media / qr.media_trabajos")
    from flask import Flask
    from app.petra_mcp import petra_mcp_bp
    monkeypatch.setenv("PETRA_MCP_KEY", "llave-test")
    app = Flask(__name__)
    app.register_blueprint(petra_mcp_bp)
    cid = _q("INSERT INTO conjuntos_visitante (codigo, nombre) VALUES (%s, 'Test') "
             "ON CONFLICT (codigo) DO UPDATE SET nombre = 'Test' RETURNING id", (COD,))[0][0]
    yield app.test_client()
    _q("DELETE FROM qr.petra_conjunto_media WHERE conjunto_id = %s", (cid,))
    _q("DELETE FROM qr.media_trabajos WHERE codigo_conjunto = %s", (COD,))
    _q("DELETE FROM conjuntos_visitante WHERE id = %s", (cid,))


def _llamar(c, tool, args):
    r = c.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                             "params": {"name": tool, "arguments": args}},
               headers={"Authorization": "Bearer llave-test"})
    return json.loads(r.get_json()["result"]["content"][0]["text"])


def _servir(monkeypatch, datos, mime="video/mp4"):
    monkeypatch.setattr(mv.requests, "get", lambda *a, **k: _Resp(
        datos, headers={"Content-Type": mime, "Content-Length": str(len(datos))}))
    subidos = []
    from app import media_inm

    def subir(contenido, ruta):
        subidos.append((ruta, len(contenido)))
        return f"https://petra-inmuebles.onrender.com/inm-media/{ruta}", None
    monkeypatch.setattr(media_inm, "subir_detalle", subir)
    return subidos


@requiere_ffmpeg
def test_video_grande_en_segundo_plano(mcp, tmp_path, monkeypatch):
    v = _video(str(tmp_path / "v.mp4"), 1280, 720)
    datos = open(v, "rb").read()
    monkeypatch.setattr(mv, "PARTE_MAX", len(datos) // 4)
    subidos = _servir(monkeypatch, datos)

    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "url": "https://kapso/v.mp4",
                                       "tipo": "video_conjunto", "nota": "Cartelera"})
    assert r["ok"] and r["en_proceso"]
    for _ in range(120):
        e = _llamar(mcp, "estado_media", {"trabajo_id": r["trabajo_id"]})
        if e["estado"] != "procesando":
            break
        time.sleep(0.5)
    assert e["estado"] == "ok", e
    res = e["resultado"]
    assert res["partes"] == len(subidos) == len(res["urls"]) > 1
    notas = [n for (n,) in _q("SELECT nota FROM qr.petra_conjunto_media m "
                             "JOIN conjuntos_visitante c ON c.id = m.conjunto_id "
                             "WHERE c.codigo = %s ORDER BY m.id", (COD,))]
    assert notas[0] == f"Cartelera (parte 1/{res['partes']})"
    assert all(t <= len(datos) // 4 for _, t in subidos)
    assert not [t for t in threading.enumerate() if t.name.startswith("media-")]


def test_archivo_chico_igual_que_antes(mcp, monkeypatch):
    _servir(monkeypatch, b"\xff\xd8foto", "image/jpeg")
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "url": "https://kapso/f.jpg"})
    assert r["ok"] and r["url_guardada"].endswith(".jpg") and r["tamano_bytes"] == 6


def test_error_de_github_con_motivo(mcp, monkeypatch):
    _servir(monkeypatch, b"\xff\xd8foto", "image/jpeg")
    from app import media_inm
    monkeypatch.setattr(media_inm, "subir_detalle",
                        lambda c, r: (None, "github_422:file too large"))
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "url": "https://kapso/f.jpg"})
    assert r == {"error": "upload_github_fallo:github_422:file too large"}


def test_estado_de_trabajo_inexistente(mcp):
    assert _llamar(mcp, "estado_media", {"trabajo_id": 999999999})["error"] \
        == "trabajo_no_encontrado:999999999"


# --- Archivo directo (contenido_base64) --------------------------------------

def _subir_falso(monkeypatch):
    subidos = []
    from app import media_inm

    def subir(contenido, ruta):
        subidos.append((ruta, contenido))
        return f"https://petra-inmuebles.onrender.com/inm-media/{ruta}", None
    monkeypatch.setattr(media_inm, "subir_detalle", subir)
    monkeypatch.setattr(mv.requests, "get", lambda *a, **k: pytest.fail("no debe descargar"))
    return subidos


def test_base64_sube_y_registra(mcp, monkeypatch):
    import base64
    subidos = _subir_falso(monkeypatch)
    foto = b"\xff\xd8\xff\xe0recorte"
    r = _llamar(mcp, "agregar_media", {
        "codigo_conjunto": COD, "tipo": "otro", "nota": "Recorte",
        "contenido_base64": base64.b64encode(foto).decode(),
        "mime": "image/jpeg", "nombre_archivo": "recorte.jpg"})
    assert r["ok"] and r["tamano_bytes"] == len(foto)
    assert "/inm-media/conjuntos/TESTVIDEO/" in r["url_guardada"]
    assert r["url_guardada"].endswith(".jpg")
    assert subidos[0][1] == foto
    fila = _q("SELECT tipo, mime, source_url, nota FROM qr.petra_conjunto_media "
              "WHERE id = %s", (r["id"],))[0]
    assert fila == ("otro", "image/jpeg", "archivo:recorte.jpg", "Recorte")


def test_base64_data_uri_y_mime_por_nombre(mcp, monkeypatch):
    import base64
    _subir_falso(monkeypatch)
    png = base64.b64encode(b"\x89PNG\r\n\x1a\nxx").decode()
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "tipo": "otro",
                                       "contenido_base64": f"data:image/png;base64,{png}"})
    assert r["ok"] and r["url_guardada"].endswith(".png")
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "tipo": "otro",
                                       "contenido_base64": png, "nombre_archivo": "a.webp"})
    assert r["ok"] and r["url_guardada"].endswith(".webp") and r["mime"] == "image/webp"


def test_base64_errores(mcp, monkeypatch):
    import base64
    from app import petra_mcp
    _subir_falso(monkeypatch)
    ok = base64.b64encode(b"x" * 10).decode()
    assert "uno solo" in _llamar(mcp, "agregar_media", {"codigo_conjunto": COD})["error"]
    assert "uno solo" in _llamar(mcp, "agregar_media", {
        "codigo_conjunto": COD, "url": "https://x/a.jpg", "contenido_base64": ok})["error"]
    assert _llamar(mcp, "agregar_media", {"codigo_conjunto": COD,
                                          "contenido_base64": "no es base64!!"}) \
        == {"error": "contenido_base64_invalido"}
    monkeypatch.setattr(petra_mcp, "BASE64_MAX", 100)
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD,
                                       "contenido_base64": base64.b64encode(b"y" * 500).decode()})
    assert r["error"].startswith("archivo_muy_grande")
    assert not _q("SELECT 1 FROM qr.petra_conjunto_media m JOIN conjuntos_visitante c "
                  "ON c.id = m.conjunto_id WHERE c.codigo = %s", (COD,))


def test_esquema_agregar_media():
    from app.petra_mcp import _TOOLS
    t = next(t for t in _TOOLS if t["name"] == "agregar_media")
    props = t["inputSchema"]["properties"]
    assert {"url", "contenido_base64", "mime", "nombre_archivo", "rama", "ruta_repo"} <= set(props)
    assert t["inputSchema"]["required"] == ["codigo_conjunto"]


# --- Archivo que el agente subió a una rama claude/* de petra-inm ----------

def _rama_falsa(monkeypatch, datos, status=200):
    """GitHub falso: devuelve `datos` para la API de contenidos."""
    from app import media_inm
    pedidos = []
    monkeypatch.setenv("INM_MEDIA_TOKEN", "token-falso")

    def get(url, params=None, **k):
        pedidos.append((url, params, k.get("headers", {}).get("Accept")))
        return _Resp(datos, status=status, headers={"Content-Length": str(len(datos))})
    monkeypatch.setattr(media_inm.requests, "get", get)
    subidos = []

    def subir(contenido, ruta):
        subidos.append((ruta, contenido))
        return f"https://petra-inmuebles.onrender.com/inm-media/{ruta}", None
    monkeypatch.setattr(media_inm, "subir_detalle", subir)
    return pedidos, subidos


def test_rama_copia_y_registra(mcp, monkeypatch):
    foto = b"\xff\xd8\xff\xe0recorte-de-rama"
    pedidos, subidos = _rama_falsa(monkeypatch, foto)
    r = _llamar(mcp, "agregar_media", {
        "codigo_conjunto": COD, "tipo": "otro", "rama": "claude/registrador-x",
        "ruta_repo": "recortes/1024/foto 1.jpg"})
    assert r["ok"] and r["tamano_bytes"] == len(foto) and r["mime"] == "image/jpeg"
    assert "/inm-media/conjuntos/TESTVIDEO/" in r["url_guardada"]
    assert r["url_guardada"].endswith(".jpg")
    url, params, accept = pedidos[0]
    assert url.endswith("/contents/recortes/1024/foto%201.jpg")
    assert params == {"ref": "claude/registrador-x"} and accept == "application/vnd.github.raw"
    assert subidos == [(subidos[0][0], foto)]
    fila = _q("SELECT tipo, source_url FROM qr.petra_conjunto_media WHERE id = %s", (r["id"],))[0]
    assert fila == ("otro", "petra-inm:claude/registrador-x:recortes/1024/foto 1.jpg")


@pytest.mark.parametrize("rama,ruta,error", [
    ("videos", "a.jpg", "rama_invalida"),
    ("main", "a.jpg", "rama_invalida"),
    ("claude/", "a.jpg", "rama_invalida"),
    ("claude/../videos", "a.jpg", "rama_invalida"),
    ("claude/x", "../secreto.jpg", "ruta_repo_invalida"),
    ("claude/x", "a/../../b.jpg", "ruta_repo_invalida"),
    ("claude/x", "/etc/passwd", "ruta_repo_invalida"),
    ("claude/x", "https://x/a.jpg", "ruta_repo_invalida"),
    ("claude/x", "a.jpg?ref=videos", "ruta_repo_invalida"),
])
def test_rama_y_ruta_validadas(mcp, monkeypatch, rama, ruta, error):
    pedidos, _ = _rama_falsa(monkeypatch, b"x")
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "rama": rama, "ruta_repo": ruta})
    assert r["error"].startswith(error) and not pedidos


def test_rama_errores(mcp, monkeypatch):
    from app import petra_mcp
    assert _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "rama": "claude/x"})["error"] \
        == "rama y ruta_repo van juntos"
    assert "uno solo" in _llamar(mcp, "agregar_media", {
        "codigo_conjunto": COD, "url": "https://x/a.jpg", "rama": "claude/x",
        "ruta_repo": "a.jpg"})["error"]
    _rama_falsa(monkeypatch, b"", status=404)
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "rama": "claude/x",
                                       "ruta_repo": "no/esta.jpg"})
    assert r == {"error": "no_encontrado_en_rama:claude/x:no/esta.jpg"}
    _rama_falsa(monkeypatch, b"z" * 500)
    monkeypatch.setattr(petra_mcp, "RAMA_MAX", 100)
    r = _llamar(mcp, "agregar_media", {"codigo_conjunto": COD, "rama": "claude/x",
                                       "ruta_repo": "grande.jpg"})
    assert r["error"].startswith("archivo_muy_grande")
    assert not _q("SELECT 1 FROM qr.petra_conjunto_media m JOIN conjuntos_visitante c "
                  "ON c.id = m.conjunto_id WHERE c.codigo = %s", (COD,))
