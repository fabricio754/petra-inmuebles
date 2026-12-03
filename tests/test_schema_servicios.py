"""Fase 1 (docs/plan-separacion-repos.md): schema.sql sigue andando cuando
una tabla se mueve al schema de su servicio y en public queda una vista."""
import os
import uuid

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


@pytest.fixture
def movida():
    """Tabla real en un schema de servicio + vista en public (como en prod)."""
    t = "t_srv_" + uuid.uuid4().hex[:8]
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        c.execute("CREATE SCHEMA IF NOT EXISTS panel")
        c.execute(f"CREATE TABLE panel.{t} (id serial PRIMARY KEY, a int)")
        c.execute(f"CREATE VIEW public.{t} AS SELECT * FROM panel.{t}")
        c.commit()
    try:
        yield t
    finally:
        with psycopg.connect(os.environ["DATABASE_URL"]) as c:
            c.execute(f"DROP VIEW IF EXISTS public.{t}")
            c.execute(f"DROP TABLE IF EXISTS panel.{t}")
            c.commit()


def test_petra_ddl_altera_la_tabla_real(movida):
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        c.execute("SELECT petra_ddl(%s, 'ALTER TABLE %%s ADD COLUMN IF NOT EXISTS b int')",
                  (movida,))
        c.execute("SELECT petra_ddl(%s, 'CREATE INDEX IF NOT EXISTS ' || %s || ' ON %%s (b)')",
                  (movida, movida + "_b"))
        c.execute("SELECT petra_ddl(%s, 'CREATE INDEX IF NOT EXISTS ' || %s || ' ON %%s (b)')",
                  (movida, movida + "_b"))  # idempotente
        cols = [r[0] for r in c.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='panel' AND table_name=%s", (movida,))]
        assert "b" in cols
        assert c.execute("SELECT to_regclass(%s)", (f"panel.{movida}_b",)).fetchone()[0]
        # la vista de public se recreó y ve la columna nueva
        c.execute(f"INSERT INTO public.{movida} (a, b) VALUES (1, 2)")
        assert c.execute(f"SELECT b FROM public.{movida}").fetchone()[0] == 2


def test_petra_ddl_tabla_inexistente_falla():
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        with pytest.raises(psycopg.errors.RaiseException):
            c.execute("SELECT petra_ddl('no_existe_xyz', 'ALTER TABLE %s ADD COLUMN x int')")


def test_tabla_real(movida):
    from app import db
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        assert db.tabla_real(c, movida) == f"panel.{movida}"
        assert db.tabla_real(c, "petra_contactos") == "public.petra_contactos"
        assert db.tabla_real(c, "no_existe_xyz") == "no_existe_xyz"


def test_schema_sql_roto_no_tumba_el_arranque(monkeypatch, tmp_path):
    """Si schema.sql falla, db._preparar lo revierte (savepoint) y sigue."""
    from app import db, migraciones
    monkeypatch.setenv("APLICAR_SCHEMA", "1")
    monkeypatch.setattr(db, "_HOOKS_AL_PREPARAR", [])
    (tmp_path / "schema.sql").write_text("ESTO NO ES SQL;")
    monkeypatch.setattr(db, "SCHEMA_PATH", str(tmp_path / "schema.sql"))
    monkeypatch.setattr(migraciones, "aplicar", lambda conn: None)
    for fn in ("_sembrar_propietarios_dummy_al_boot", "_corregir_precios_inmuebles_al_boot",
               "_desactivar_inmuebles_al_boot", "_agentes_viejos_a_pendiente_al_boot",
               "_cargar_datos_iniciales"):
        monkeypatch.setattr(db, fn, lambda conn: None)
    hechos = []
    monkeypatch.setattr(db, "_HOOKS_AL_PREPARAR", [lambda conn: hechos.append(1)])

    class _Pool:
        def connection(self_inner):
            return psycopg.connect(os.environ["DATABASE_URL"])
    db._preparar(_Pool())  # no lanza
    assert hechos == [1], "sigue con el resto del arranque"
