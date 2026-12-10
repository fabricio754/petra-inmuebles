"""Migración 027: mensajes.direccion siempre 'in' / 'out' en minúscula."""
import os
from pathlib import Path

import psycopg
import pytest

from app import db

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

TEL = "570000027027"
MIGRACION = Path(__file__).resolve().parent.parent / "app" / "migraciones" / \
    "027_mensajes_direccion_minuscula.sql"


@pytest.fixture
def conn():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regclass('qr.mensajes')").fetchone()[0]:
            pytest.skip("migración 014 no aplicada")
        borrar = ("DELETE FROM qr.mensajes WHERE telefono = %s; "
                  "DELETE FROM propietarios.mensajes WHERE telefono = %s")
        for q in borrar.split("; "):
            c.execute(q, (TEL,))
        yield c
        for q in borrar.split("; "):
            c.execute(q, (TEL,))


def _direcciones(c, tabla):
    return sorted(r[0] for r in c.execute(
        f"SELECT direccion FROM {tabla} WHERE telefono = %s", (TEL,)).fetchall())


def _aplicar(c):
    with c.transaction():
        c.execute(MIGRACION.read_text(encoding="utf-8"))


def test_migracion_pasa_viejas_a_minuscula_y_pone_check(conn):
    # Simula filas viejas en mayúscula (antes del CHECK).
    for t in ("propietarios.mensajes", "qr.mensajes"):
        conn.execute(f"ALTER TABLE {t} DROP CONSTRAINT IF EXISTS mensajes_direccion_check")
    conn.execute("INSERT INTO propietarios.mensajes (telefono, direccion, tipo) "
                 "VALUES (%s, 'IN', 'kapso_text'), (%s, 'OUT', 'kapso_text')", (TEL, TEL))
    conn.execute("INSERT INTO qr.mensajes (telefono, direccion, tipo) "
                 "VALUES (%s, 'OUT', 'text')", (TEL,))
    _aplicar(conn)
    _aplicar(conn)  # idempotente
    assert _direcciones(conn, "propietarios.mensajes") == ["in", "out"]
    assert _direcciones(conn, "qr.mensajes") == ["out"]
    for t in ("propietarios.mensajes", "qr.mensajes"):
        with pytest.raises(psycopg.errors.CheckViolation):
            conn.execute(f"INSERT INTO {t} (telefono, direccion, tipo) "
                         "VALUES (%s, 'IN', 'kapso_text')", (TEL,))


def test_log_mensaje_guarda_en_minuscula(conn):
    _aplicar(conn)
    db.log_mensaje(TEL, "IN", "kapso_text", "hola")
    db.log_mensaje(TEL, "OUT", "text", "hola qr")
    assert _direcciones(conn, "propietarios.mensajes") == ["in"]
    assert _direcciones(conn, "qr.mensajes") == ["out"]
