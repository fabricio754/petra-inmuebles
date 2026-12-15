"""Migración 029: propietarios.envios_contenido + flag reintento_automatico."""
import os
from pathlib import Path

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

MIGRACION = Path(__file__).resolve().parent.parent / "app" / "migraciones" / \
    "029_reintento_automatico.sql"


@pytest.fixture
def conn():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        for esq in ("propietarios", "panel"):
            if not c.execute("SELECT to_regnamespace(%s)", (esq,)).fetchone()[0]:
                pytest.skip(f"schema {esq} no existe")
        yield c


def _aplicar(c):
    with c.transaction():
        c.execute(MIGRACION.read_text(encoding="utf-8"))


def test_crea_tabla_y_es_idempotente(conn):
    _aplicar(conn)
    _aplicar(conn)
    assert conn.execute(
        "SELECT to_regclass('propietarios.envios_contenido')").fetchone()[0]
    with conn.transaction():
        fila = conn.execute(
            "INSERT INTO propietarios.envios_contenido (wamid, template_name, language) "
            "VALUES ('wamid.TEST.029', 't', 'es') "
            "RETURNING components, reintento_de, reintentado_en, creado_en IS NOT NULL"
        ).fetchone()
        assert fila == ([], None, None, True)
        conn.execute("DELETE FROM propietarios.envios_contenido WHERE wamid = 'wamid.TEST.029'")


def test_flag_arranca_apagado_y_no_se_pisa(conn):
    _aplicar(conn)
    assert conn.execute("SELECT activo FROM panel.petra_flags "
                        "WHERE nombre = 'reintento_automatico'").fetchone() == (False,)
    conn.execute("UPDATE panel.petra_flags SET activo = TRUE "
                 "WHERE nombre = 'reintento_automatico'")
    try:
        _aplicar(conn)  # re-correr no lo apaga ni lo duplica
        assert conn.execute("SELECT activo FROM panel.petra_flags "
                            "WHERE nombre = 'reintento_automatico'").fetchone() == (True,)
    finally:
        conn.execute("UPDATE panel.petra_flags SET activo = FALSE "
                     "WHERE nombre = 'reintento_automatico'")


def test_permisos_por_servicio(conn):
    """petra_prop escribe (job de reintento); petra_panel solo lee (lo muestra)."""
    _aplicar(conn)
    for rol in ("petra_prop", "petra_panel"):
        if not conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (rol,)).fetchone():
            pytest.skip(f"rol {rol} no existe")
    conn.execute("SELECT public.petra_permisos()")

    def puede(rol, priv):
        return conn.execute(
            "SELECT has_table_privilege(%s, 'propietarios.envios_contenido', %s)",
            (rol, priv)).fetchone()[0]

    for priv in ("SELECT", "INSERT", "UPDATE"):
        assert puede("petra_prop", priv), f"petra_prop sin {priv}"
    assert puede("petra_panel", "SELECT")
    assert not puede("petra_panel", "INSERT")
