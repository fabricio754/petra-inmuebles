"""Migración 030: flag respuesta_si_automatica (solo la fila, apagada)."""
import os
from pathlib import Path

import psycopg
import pytest
from petra_comun import migraciones as _mig

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

MIGRACION = Path(_mig.CARPETA) / \
    "030_respuesta_si_automatica.sql"
FLAG = "respuesta_si_automatica"


@pytest.fixture
def conn():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regclass('panel.petra_flags')").fetchone()[0]:
            pytest.skip("panel.petra_flags no existe")
        yield c


def _aplicar(c):
    with c.transaction():
        c.execute(MIGRACION.read_text(encoding="utf-8"))


def test_solo_inserta_el_flag():
    sql = MIGRACION.read_text(encoding="utf-8").upper()
    for prohibido in ("CREATE ", "ALTER ", "DROP ", "UPDATE ", "DELETE "):
        assert prohibido not in sql


def test_flag_arranca_apagado_y_no_se_pisa(conn):
    _aplicar(conn)
    assert conn.execute("SELECT activo, categoria FROM panel.petra_flags WHERE nombre = %s",
                        (FLAG,)).fetchone() == (False, "embudo")
    conn.execute("UPDATE panel.petra_flags SET activo = TRUE WHERE nombre = %s", (FLAG,))
    try:
        _aplicar(conn)  # re-correr no lo apaga ni lo duplica
        assert conn.execute("SELECT activo, count(*) OVER () FROM panel.petra_flags "
                            "WHERE nombre = %s", (FLAG,)).fetchone() == (True, 1)
    finally:
        conn.execute("UPDATE panel.petra_flags SET activo = FALSE WHERE nombre = %s", (FLAG,))
