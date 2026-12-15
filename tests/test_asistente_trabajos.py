"""Migración 028: cola propietarios.asistente_trabajos (asistente de borradores)."""
import os
from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

MIGRACION = Path(__file__).resolve().parent.parent / "app" / "migraciones" / \
    "028_asistente_trabajos.sql"


@pytest.fixture
def conn():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regnamespace('propietarios')").fetchone()[0]:
            pytest.skip("schema propietarios no existe")
        yield c


def _aplicar(c):
    with c.transaction():
        c.execute(MIGRACION.read_text(encoding="utf-8"))


def test_crea_tabla_e_indices_y_es_idempotente(conn):
    _aplicar(conn)
    _aplicar(conn)  # correrla dos veces no falla
    assert conn.execute(
        "SELECT to_regclass('propietarios.asistente_trabajos')").fetchone()[0]
    idx = {r[0] for r in conn.execute(
        "SELECT indexname FROM pg_indexes WHERE schemaname = 'propietarios' "
        "AND tablename = 'asistente_trabajos'").fetchall()}
    assert {"asistente_trabajos_cola_idx", "asistente_trabajos_borrador_idx"} <= idx


def test_defaults_y_checks(conn):
    _aplicar(conn)
    with conn.transaction():
        fila = conn.execute(
            "INSERT INTO propietarios.asistente_trabajos (tipo, pedido) "
            "VALUES ('borrador', '{}'::jsonb) "
            "RETURNING prioridad, estado, intentos, creado_en IS NOT NULL").fetchone()
        assert fila == (1, "pendiente", 0, True)
        for malo in ("INSERT INTO propietarios.asistente_trabajos (tipo, pedido) "
                     "VALUES ('otro', '{}'::jsonb)",
                     "INSERT INTO propietarios.asistente_trabajos (tipo, pedido, estado) "
                     "VALUES ('aprender', '{}'::jsonb, 'raro')"):
            with pytest.raises(psycopg.errors.CheckViolation):
                with conn.transaction():
                    conn.execute(malo)
        conn.execute("DELETE FROM propietarios.asistente_trabajos")


def test_petra_prop_tiene_permisos(conn):
    from tests.test_usuarios_servicio import _permite
    if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = 'petra_prop'").fetchone():
        pytest.skip("sin rol petra_prop")
    _aplicar(conn)
    conn.execute("SELECT public.petra_permisos()")
    t = "propietarios.asistente_trabajos"
    assert _permite(conn, "petra_prop",
                    f"INSERT INTO {t} (tipo, pedido) VALUES ('aprender', '{{}}'::jsonb)")
    for sql in (f"SELECT * FROM {t}", f"UPDATE {t} SET intentos = intentos + 1",
                f"DELETE FROM {t}",
                "SELECT nextval('propietarios.asistente_trabajos_id_seq')"):
        assert _permite(conn, "petra_prop", sql), sql
    # El panel solo lee.
    assert _permite(conn, "petra_panel", f"SELECT * FROM {t}")
    assert not _permite(conn, "petra_panel", f"DELETE FROM {t}")
