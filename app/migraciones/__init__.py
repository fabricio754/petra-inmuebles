"""Migraciones versionadas de la DB (plan de separación, fase 0, paso 0.2).

Cada cambio nuevo de schema va en un archivo `NNN_descripcion.sql` en esta
carpeta (NNN = número de 3 dígitos, creciente). NO editar `schema.sql` para
cambios nuevos: ese archivo queda como legado.

Reglas:
- Un archivo aplicado no se edita nunca. Para corregir, otro archivo.
- Usar sentencias idempotentes cuando se pueda (IF NOT EXISTS, etc.).
- Se aplican en orden, una sola vez, dentro de la misma transacción y del
  mismo advisory lock que `schema.sql` (ver `app/db.py:_preparar`). Solo
  las aplica el servicio con `APLICAR_SCHEMA=1` (bot QR).
- Registro en la tabla `schema_migraciones` (version, nombre, checksum).

CLI:
    python -m app.migraciones              # solo migraciones (CI, tras schema.sql)
    python -m app.migraciones --predeploy  # Pre-Deploy Command del bot en Render

--predeploy hace lo mismo que el arranque del bot (lock + schema.sql +
migraciones + permisos), pero si una migración falla sale con código != 0 y
Render NO publica el deploy nuevo (sigue la versión anterior). El arranque
las vuelve a intentar igual (idempotente): es el respaldo.
"""
import hashlib
import logging
import os
import re

log = logging.getLogger("petra")

CARPETA = os.path.dirname(os.path.abspath(__file__))
_PATRON = re.compile(r"^(\d{3})_[a-z0-9_]+\.sql$")


def listar():
    """[(version, nombre_archivo, sql)] ordenado por versión."""
    out = []
    vistos = set()
    for f in sorted(os.listdir(CARPETA)):
        m = _PATRON.match(f)
        if not m:
            continue
        v = m.group(1)
        if v in vistos:
            raise RuntimeError(f"[migraciones] versión duplicada: {v}")
        vistos.add(v)
        with open(os.path.join(CARPETA, f), encoding="utf-8") as fh:
            out.append((v, f, fh.read()))
    return out


def _checksum(sql):
    return hashlib.sha256(sql.encode("utf-8")).hexdigest()[:16]


def aplicar(conn):
    """Aplica las migraciones pendientes usando `conn` (no hace commit:
    el caller controla la transacción). Devuelve la lista de versiones
    aplicadas en esta corrida."""
    conn.execute(
        "CREATE TABLE IF NOT EXISTS schema_migraciones ("
        " version TEXT PRIMARY KEY,"
        " nombre TEXT NOT NULL,"
        " checksum TEXT NOT NULL,"
        " aplicada_en TIMESTAMPTZ NOT NULL DEFAULT NOW())"
    )
    hechas = {r[0]: r[1] for r in conn.execute(
        "SELECT version, checksum FROM schema_migraciones").fetchall()}
    aplicadas = []
    for v, nombre, sql in listar():
        cs = _checksum(sql)
        if v in hechas:
            if hechas[v] != cs:
                log.warning("[migraciones] %s cambió después de aplicada "
                            "(no se re-aplica). No edites migraciones viejas.",
                            nombre)
            continue
        log.info("[migraciones] aplicando %s", nombre)
        conn.execute(sql)
        conn.execute(
            "INSERT INTO schema_migraciones (version, nombre, checksum) "
            "VALUES (%s, %s, %s)", (v, nombre, cs))
        aplicadas.append(v)
    return aplicadas


def predeploy(conn):
    """Lock + schema.sql (tolerante, como al arrancar) + migraciones (estricto)
    + permisos. Lanza excepción si una migración falla (rollback completo)."""
    from app import db
    conn.execute("SELECT pg_advisory_xact_lock(%s)", (db._SCHEMA_LOCK_ID,))
    try:
        with conn.transaction():
            with open(db.SCHEMA_PATH, encoding="utf-8") as f:
                conn.execute(f.read())
    except Exception:
        log.exception("[schema.sql] FALLÓ en pre-deploy — se revirtió; sigo "
                      "con las migraciones.")
    hechas = aplicar(conn)
    if conn.execute("SELECT to_regprocedure('public.petra_permisos()')").fetchone()[0]:
        conn.execute("SELECT public.petra_permisos()")
    conn.commit()
    return hechas


def main(argv=None):
    import sys
    import psycopg
    argv = sys.argv[1:] if argv is None else argv
    url = os.environ.get("DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("DATABASE_URL no configurada")
    if "--predeploy" in argv:
        from app import db
        with psycopg.connect(db._normalizar_url(url)) as conn:
            hechas = predeploy(conn)
    else:
        with psycopg.connect(url) as conn:
            hechas = aplicar(conn)
            conn.commit()
    print(f"[migraciones] aplicadas: {hechas or 'ninguna'}")
    return 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO)
    main()
