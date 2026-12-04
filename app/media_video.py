"""Videos grandes para la media de conjuntos (agregar_media del MCP).

GitHub no acepta archivos grandes por la API de contenidos (rechazó 50 MB;
21 MB pasó) y el bot tiene 512 MB de memoria: un video de 50 MB cargado
entero lo tumbó. Por eso:

1. Se descarga en streaming a disco (tope DESCARGA_MAX).
2. Si es video y pesa más de PARTE_MAX, se parte en trozos con
   `ffmpeg -c copy`: NO se recomprime, cada parte tiene exactamente la misma
   calidad y resolución que el original (regla de Fabricio: los videos no
   pueden perder calidad; hay teléfonos escritos a mano en carteleras).
3. Cada parte se sube por separado.

Se procesa un video a la vez (semáforo) para no agotar la memoria.
ffmpeg viene del paquete imageio-ffmpeg (binario estático, sin apt).
"""
import logging
import os
import re
import shutil
import subprocess
import tempfile
import threading

import requests

log = logging.getLogger("petra")

MB = 1024 * 1024
DESCARGA_MAX = 200 * MB
PARTE_MAX = 20 * MB          # tamaño máximo que se sube a GitHub por archivo
_FFMPEG_TIMEOUT = 20 * 60
_UN_VIDEO_A_LA_VEZ = threading.Semaphore(1)

class ErrorMedia(Exception):
    """Error con motivo legible para devolver por el MCP."""


def ffmpeg():
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return shutil.which("ffmpeg")


def es_video(mime, ext):
    return (mime or "").startswith("video/") or ext in ("mp4", "mov", "3gp", "webm", "mkv")


def descargar(url, destino, maximo=DESCARGA_MAX, timeout=60):
    """Descarga `url` a `destino` sin cargarla en memoria.
    Devuelve (bytes, content_type). Lanza ErrorMedia con el motivo."""
    try:
        r = requests.get(url, stream=True, timeout=timeout)
    except Exception as e:
        raise ErrorMedia(f"descarga_fallo:{type(e).__name__}")
    with r:
        if not r.ok:
            raise ErrorMedia(f"descarga_http_{r.status_code}")
        largo = int(r.headers.get("Content-Length") or 0)
        if largo > maximo:
            raise ErrorMedia(f"archivo_muy_grande:{largo // MB}MB (máximo {maximo // MB}MB)")
        total = 0
        with open(destino, "wb") as f:
            for trozo in r.iter_content(1 * MB):
                total += len(trozo)
                if total > maximo:
                    raise ErrorMedia(f"archivo_muy_grande:>{maximo // MB}MB")
                f.write(trozo)
        mime = (r.headers.get("Content-Type") or "").split(";")[0].strip()
    return total, mime


def _correr(args):
    exe = ffmpeg()
    if not exe:
        raise ErrorMedia("ffmpeg_no_disponible")
    p = subprocess.run([exe, "-hide_banner", "-y", *args], capture_output=True,
                       text=True, timeout=_FFMPEG_TIMEOUT)
    if p.returncode != 0:
        lineas = (p.stderr or "").strip().splitlines()
        raise ErrorMedia("ffmpeg_fallo:" + (lineas[-1][:200] if lineas else "sin_detalle"))
    return p.stderr or ""


def duracion(path):
    """Segundos del video (lee la cabecera con ffmpeg -i)."""
    exe = ffmpeg()
    p = subprocess.run([exe, "-hide_banner", "-i", path], capture_output=True,
                       text=True, timeout=60)
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", p.stderr or "")
    if not m:
        return 0.0
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def partir(src, carpeta, parte_max=PARTE_MAX, ext="mp4"):
    """Parte `src` en trozos de hasta parte_max SIN recomprimir (-c copy).
    Los cortes caen en keyframes y no son exactos: si alguna parte se pasa,
    se reintenta con trozos más cortos. Devuelve las rutas en orden."""
    tam = os.path.getsize(src)
    dur = duracion(src)
    if dur <= 0:
        raise ErrorMedia("no_se_pudo_leer_la_duracion")
    ext = ext if ext in ("mp4", "mov", "3gp") else "mp4"
    patron = os.path.join(carpeta, f"parte_%03d.{ext}")
    for margen in (0.8, 0.55, 0.35, 0.2):
        seg = max(1, int(dur * parte_max * margen / tam))
        _correr(["-i", src, "-c", "copy", "-map", "0", "-f", "segment",
                 "-segment_time", str(seg), "-reset_timestamps", "1",
                 "-segment_format_options", "movflags=+faststart", patron])
        partes = sorted(os.path.join(carpeta, n) for n in os.listdir(carpeta)
                        if n.startswith("parte_"))
        mayor = max(os.path.getsize(p) for p in partes)
        if mayor <= parte_max:
            return partes
        for p in partes:
            os.remove(p)
    raise ErrorMedia(f"no_se_pudo_partir:una parte quedó de {mayor // MB}MB")


def preparar(path, mime, ext, carpeta, parte_max=PARTE_MAX):
    """Lista de archivos a subir (1 o varios). Solo los videos pueden pasar
    de parte_max: se parten sin recomprimir (misma calidad)."""
    tam = os.path.getsize(path)
    if tam <= parte_max:
        return [path]
    if not es_video(mime, ext):
        raise ErrorMedia(f"archivo_muy_grande:{tam // MB}MB (solo los videos pueden pasar de "
                         f"{parte_max // MB}MB)")
    with _UN_VIDEO_A_LA_VEZ:
        sub = os.path.join(carpeta, "partes")
        os.makedirs(sub)
        return partir(path, sub, parte_max, ext)


def carpeta_temporal():
    return tempfile.mkdtemp(prefix="petra_media_")
