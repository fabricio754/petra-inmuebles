"""Fase 1 paso 3 (migración 015): `meta` partida por servicio."""
import os

import psycopg
import pytest

from app import db

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


@pytest.fixture
def conn():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regclass('panel.meta')").fetchone()[0]:
            pytest.skip("migración 015 no aplicada")
        yield c
        for s in ("qr", "panel", "propietarios"):
            c.execute(f"DELETE FROM {s}.meta WHERE clave LIKE 'test015_%'")


def test_tabla_meta(conn):
    for s in ("qr", "panel", "propietarios"):
        assert db.tabla_meta(conn, s) == f"{s}.meta"


def test_vista_une_y_permisos(conn):
    from tests.test_usuarios_servicio import _permite
    for s in ("qr", "panel", "propietarios"):
        conn.execute(f"INSERT INTO {s}.meta (clave, valor) VALUES ('test015_{s}', 'x')")
    n = conn.execute("SELECT count(*) FROM meta WHERE clave LIKE 'test015_%'").fetchone()[0]
    assert n == 3
    conn.execute("SELECT public.petra_permisos()")
    ins = "INSERT INTO {}.meta (clave, valor) VALUES ('test015_z', 'x')"
    assert _permite(conn, "petra_prop", ins.format("propietarios"))
    assert not _permite(conn, "petra_prop", ins.format("panel"))
    assert _permite(conn, "petra_prop", "SELECT 1 FROM panel.meta")  # pipeline_tpl_* legado
    assert _permite(conn, "petra_panel", ins.format("panel"))
    assert not _permite(conn, "petra_panel", ins.format("qr"))
