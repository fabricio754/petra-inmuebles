"""
Feature flags DB-driven con caché en memoria.

Tabla: petra_flags (nombre, activo, categoria, descripcion, updated_at).
Caché TTL: 30s para no hammer DB en hot paths.

Uso típico desde cualquier módulo:
    from app.panel.flags import flag
    if flag("nuevo_flujo_anunciantes"):
        ...

El alias legacy `_flag` sigue funcionando desde `app.petra_panel._flag`
para no romper imports viejos.

Rutas HTTP (/panel/petra/flags, toggle) viven todavía en petra_panel.py.
Se extraerán en un PR aparte.
"""
import time

from app import db as _db


_FLAGS_CACHE = {"data": {}, "ts": 0.0, "ttl": 30.0}


def flag(nombre, default=False):
    """Lee un feature flag. Cachea 30s para no hammer DB en hot paths.
    Si el flag no existe en DB, devuelve `default`.
    """
    now = time.time()
    cache = _FLAGS_CACHE
    if now - cache["ts"] > cache["ttl"] or not cache["data"]:
        try:
            with _db._conexion_directa(timeout=3) as conn:
                rows = conn.execute(
                    "SELECT nombre, activo FROM panel.petra_flags").fetchall()
            cache["data"] = {r[0]: bool(r[1]) for r in rows}
            cache["ts"] = now
        except Exception:
            pass
    return cache["data"].get(nombre, default)


def cache_bust():
    """Fuerza la próxima lectura a ir a DB. Llamar después de un toggle."""
    _FLAGS_CACHE["ts"] = 0.0
