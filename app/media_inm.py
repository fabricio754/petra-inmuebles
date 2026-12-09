"""Material de Petra Inmobiliaria (fotos, videos y documentos de conjuntos).

Vive en un repo PRIVADO propio (env `INM_MEDIA_REPO`, default
fabricio754/petra-inm, rama `INM_MEDIA_BRANCH`, default `videos`), separado
de Soy Petra (petra-videos). Como el repo es privado, las URLs raw de GitHub
no abren sin token: la app sirve los archivos en `/inm-media/<ruta>` y esa es
la URL pública que se guarda en `qr.petra_conjunto_media.url`.

Token: `INM_MEDIA_TOKEN` (o, si no está, `GITHUB_MEDIA_TOKEN`). Necesita
permiso de lectura y escritura de contenidos en el repo.

Respaldo: si un archivo no se puede leer de petra-inm (token sin acceso,
archivo todavía no copiado), se sirve desde el repo viejo (env
`INM_MEDIA_REPO_VIEJO`, default fabricio754/petra-videos@videos, público)
mientras exista allá. Así un problema de credenciales no deja la app sin
media. Las subidas nuevas van SOLO a petra-inm.
"""
import base64
import logging
import os

import requests

log = logging.getLogger("petra")

RUTA_PUBLICA = "/inm-media/"
CARPETA = "conjuntos/"
_PREFIJO_RAW = "https://raw.githubusercontent.com/"
_CTYPES = {
    "mp4": "video/mp4", "mov": "video/quicktime", "3gp": "video/3gpp",
    "webm": "video/webm", "jpg": "image/jpeg", "jpeg": "image/jpeg",
    "png": "image/png", "webp": "image/webp", "gif": "image/gif",
    "heic": "image/heic", "pdf": "application/pdf",
}


def repo():
    return (os.environ.get("INM_MEDIA_REPO") or "fabricio754/petra-inm").strip()


def rama():
    return (os.environ.get("INM_MEDIA_BRANCH") or "videos").strip()


def _token():
    return (os.environ.get("INM_MEDIA_TOKEN")
            or os.environ.get("GITHUB_MEDIA_TOKEN") or "").strip()


def _repo_viejo():
    return (os.environ.get("INM_MEDIA_REPO_VIEJO") or "fabricio754/petra-videos").strip()


def _rama_vieja():
    return (os.environ.get("INM_MEDIA_BRANCH_VIEJA") or "videos").strip()


def base_publica():
    """Host público de la app que sirve /inm-media/."""
    return (os.environ.get("INM_MEDIA_PUBLIC_BASE")
            or "https://petra-inmuebles.onrender.com").strip().rstrip("/")


def url_publica(ruta):
    return f"{base_publica()}{RUTA_PUBLICA}{ruta.lstrip('/')}"


def ruta_valida(ruta):
    """Solo archivos bajo conjuntos/, sin .. ni esquemas."""
    return bool(ruta) and ruta.startswith(CARPETA) and ".." not in ruta \
        and "://" not in ruta and "\\" not in ruta


def ruta_de_url(url):
    """Ruta dentro del repo (conjuntos/...) si `url` es nuestra; si no, None.

    Acepta la URL pública /inm-media/... (con cualquier host) y la raw vieja
    de petra-inm."""
    url = (url or "").split("?")[0]
    if RUTA_PUBLICA in url:
        ruta = url.split(RUTA_PUBLICA, 1)[1]
    elif url.startswith(f"{_PREFIJO_RAW}{repo()}/{rama()}/"):
        ruta = url[len(f"{_PREFIJO_RAW}{repo()}/{rama()}/"):]
    else:
        return None
    return ruta if ruta_valida(ruta) else None


def content_type(ruta):
    return _CTYPES.get(ruta.rsplit(".", 1)[-1].lower(), "application/octet-stream")


def _headers_api():
    return {"Authorization": f"Bearer {_token()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28"}


def subir(contenido, ruta):
    """Sube `contenido` a petra-inm en `ruta`. Devuelve la URL pública o None."""
    url, _ = subir_detalle(contenido, ruta)
    return url


def subir_detalle(contenido, ruta):
    """Como subir(), pero devuelve (url, None) o (None, motivo legible)."""
    if not ruta_valida(ruta):
        log.error("[inm-media] ruta inválida: %s", ruta)
        return None, "ruta_invalida"
    if not _token():
        log.error("[inm-media] falta INM_MEDIA_TOKEN / GITHUB_MEDIA_TOKEN")
        return None, "falta_token_github"
    try:
        r = requests.put(
            f"https://api.github.com/repos/{repo()}/contents/{ruta}",
            headers=_headers_api(), timeout=120,
            json={"message": f"upload media: {ruta.rsplit('/', 1)[-1]}",
                  "content": base64.b64encode(contenido).decode("ascii"),
                  "branch": rama()})
    except Exception as e:
        log.exception("[inm-media] PUT falló: %s", e)
        return None, f"github_sin_respuesta:{type(e).__name__}"
    if r.status_code not in (200, 201):
        log.error("[inm-media] PUT status=%s body=%s", r.status_code, r.text[:300])
        try:
            msg = (r.json().get("message") or "")[:150]
        except Exception:
            msg = r.text[:150]
        return None, f"github_{r.status_code}:{msg}"
    return url_publica(ruta), None


def borrar(url):
    """Borra de petra-inm el archivo de `url`. Nunca toca el repo viejo.
    Devuelve 'borrado', 'no_existia', 'no_es_del_repo' o 'error:<detalle>'."""
    ruta = ruta_de_url(url)
    if not ruta:
        return "no_es_del_repo"
    if not _token():
        return "error:falta_token"
    api = f"https://api.github.com/repos/{repo()}/contents/{ruta}"
    try:
        r = requests.get(api, params={"ref": rama()}, headers=_headers_api(), timeout=20)
        if r.status_code == 404:
            return "no_existia"
        if not r.ok:
            return f"error:github_get_{r.status_code}"
        r = requests.delete(api, headers=_headers_api(), timeout=30, json={
            "message": f"borrar media: {ruta}", "sha": r.json().get("sha"),
            "branch": rama()})
    except Exception as e:
        return f"error:{type(e).__name__}"
    if r.status_code == 404:
        return "no_existia"
    return "borrado" if r.ok else f"error:github_delete_{r.status_code}"


def abrir(ruta, rango=None):
    """GET en streaming del archivo. Prueba petra-inm (con token) y, si no
    está o no hay acceso, el repo viejo. Devuelve (respuesta, origen) o
    (None, motivo)."""
    extra = {"Range": rango} if rango else {}
    intentos = [(repo(), rama(), {"Authorization": f"token {_token()}"} if _token() else {}, "inm"),
                (_repo_viejo(), _rama_vieja(), {}, "viejo")]
    ultimo = "sin_intentos"
    for rep, br, auth, origen in intentos:
        try:
            r = requests.get(f"{_PREFIJO_RAW}{rep}/{br}/{ruta}", headers={**auth, **extra},
                             stream=True, timeout=30)
        except Exception as e:
            ultimo = f"error:{type(e).__name__}"
            continue
        if r.status_code in (200, 206):
            if origen == "viejo":
                log.warning("[inm-media] servido desde el repo viejo: %s", ruta)
            return r, origen
        ultimo = f"http_{r.status_code}"
        r.close()
        if r.status_code == 416:
            return None, ultimo
    return None, ultimo


# ── Archivos que un agente subió con git push a su rama claude/* ────────────
_SEGURO = set("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._-/")


def rama_agente_valida(br):
    """Solo ramas claude/* (las de los agentes), sin '..' ni caracteres raros."""
    return bool(br) and br.startswith("claude/") and len(br) > len("claude/") \
        and ".." not in br and "//" not in br and set(br) <= _SEGURO


def ruta_repo_valida(ruta):
    """Ruta relativa dentro del repo: sin '..', sin '/' inicial, sin esquemas."""
    if not ruta or ruta.startswith("/") or ruta.endswith("/") or "//" in ruta:
        return False
    if any(p in ("", ".", "..") for p in ruta.split("/")):
        return False
    return "://" not in ruta and "\\" not in ruta and all(
        c.isprintable() and c not in '?#%"<>' for c in ruta)


def leer_de_rama(br, ruta, destino, maximo):
    """Copia a `destino` el archivo `ruta` de la rama `br` de petra-inm.
    Devuelve (bytes, None) o (None, motivo). No carga el archivo en memoria."""
    from urllib.parse import quote
    if not rama_agente_valida(br):
        return None, "rama_invalida (solo ramas claude/*)"
    if not ruta_repo_valida(ruta):
        return None, "ruta_repo_invalida"
    if not _token():
        return None, "falta_token_github"
    try:
        r = requests.get(
            f"https://api.github.com/repos/{repo()}/contents/{quote(ruta, safe='/')}",
            params={"ref": br}, stream=True, timeout=60,
            headers={**_headers_api(), "Accept": "application/vnd.github.raw"})
    except Exception as e:
        return None, f"github_sin_respuesta:{type(e).__name__}"
    with r:
        if r.status_code == 404:
            return None, f"no_encontrado_en_rama:{br}:{ruta}"
        if not r.ok:
            return None, f"github_{r.status_code}"
        largo = int(r.headers.get("Content-Length") or 0)
        if largo > maximo:
            return None, f"archivo_muy_grande:{largo // 1048576}MB (máximo {maximo // 1048576}MB)"
        total = 0
        with open(destino, "wb") as f:
            for trozo in r.iter_content(1048576):
                total += len(trozo)
                if total > maximo:
                    return None, f"archivo_muy_grande:>{maximo // 1048576}MB"
                f.write(trozo)
    if not total:
        return None, "archivo_vacio"
    return total, None
