"""Migraciones versionadas (fase 0, paso 0.2)."""
import os
import re
import uuid

import psycopg
import pytest

from app import migraciones

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


def test_nombres_validos_y_sin_duplicados():
    lista = migraciones.listar()
    assert lista, "debe haber al menos una migración"
    versiones = [v for v, _, _ in lista]
    assert versiones == sorted(versiones)
    assert len(versiones) == len(set(versiones))
    archivos = [f for f in os.listdir(migraciones.CARPETA) if f.endswith(".sql")]
    for f in archivos:
        assert re.match(r"^\d{3}_[a-z0-9_]+\.sql$", f), f"nombre inválido: {f}"


@pytest.fixture
def conn_aislada():
    """Conexión en un schema temporal para no tocar la tabla real."""
    esquema = "t_mig_" + uuid.uuid4().hex[:8]
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        conn.execute(f"CREATE SCHEMA {esquema}")
        conn.commit()
        conn.execute(f"SET search_path TO {esquema}, public")
        try:
            yield conn
        finally:
            conn.rollback()
            conn.execute(f"DROP SCHEMA {esquema} CASCADE")
            conn.commit()


def test_aplica_una_sola_vez(conn_aislada):
    primera = migraciones.aplicar(conn_aislada)
    assert primera == [v for v, _, _ in migraciones.listar()]
    segunda = migraciones.aplicar(conn_aislada)
    assert segunda == []
    n = conn_aislada.execute("SELECT count(*) FROM schema_migraciones").fetchone()[0]
    assert n == len(primera)


def test_migracion_nueva_se_aplica(conn_aislada, monkeypatch, tmp_path):
    (tmp_path / "001_a.sql").write_text("CREATE TABLE IF NOT EXISTS t_a (x int);")
    monkeypatch.setattr(migraciones, "CARPETA", str(tmp_path))
    assert migraciones.aplicar(conn_aislada) == ["001"]
    (tmp_path / "002_b.sql").write_text("ALTER TABLE t_a ADD COLUMN y int;")
    assert migraciones.aplicar(conn_aislada) == ["002"]
    cols = [r[0] for r in conn_aislada.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_name='t_a' AND table_schema=current_schema() ORDER BY 1")]
    assert cols == ["x", "y"]


def test_version_duplicada_falla(monkeypatch, tmp_path):
    (tmp_path / "001_a.sql").write_text("SELECT 1;")
    (tmp_path / "001_b.sql").write_text("SELECT 1;")
    monkeypatch.setattr(migraciones, "CARPETA", str(tmp_path))
    with pytest.raises(RuntimeError):
        migraciones.listar()


def test_migraciones_aplicadas_en_la_db_de_ci():
    """CI corre `python -m app.migraciones` después de schema.sql."""
    with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
        try:
            hechas = {r[0] for r in conn.execute(
                "SELECT version FROM schema_migraciones")}
        except psycopg.errors.UndefinedTable:
            pytest.skip("migraciones no aplicadas en esta DB")
    assert hechas >= {v for v, _, _ in migraciones.listar()}


def test_migracion_rota_no_tumba_el_arranque(monkeypatch, tmp_path):
    """Si una migración falla, db._preparar la revierte (savepoint) y sigue."""
    from app import db
    (tmp_path / "001_ok.sql").write_text(
        "CREATE TABLE IF NOT EXISTS t_mig_ok_" + uuid.uuid4().hex[:6] + " (x int);")
    (tmp_path / "002_rota.sql").write_text("ESTO NO ES SQL;")
    monkeypatch.setattr(migraciones, "CARPETA", str(tmp_path))
    monkeypatch.setenv("APLICAR_SCHEMA", "1")
    monkeypatch.setattr(db, "_HOOKS_AL_PREPARAR", [])
    esquema = "t_boot_" + uuid.uuid4().hex[:8]
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        c.execute(f"CREATE SCHEMA {esquema}")
        c.commit()

    class _Pool:
        def connection(self_inner):
            conn = psycopg.connect(os.environ["DATABASE_URL"])
            conn.execute(f"SET search_path TO {esquema}, public")
            return conn
    monkeypatch.setattr(db, "SCHEMA_PATH", str(tmp_path / "vacio.sql"))
    (tmp_path / "vacio.sql").write_text("SELECT 1;")
    for fn in ("_sembrar_propietarios_dummy_al_boot", "_corregir_precios_inmuebles_al_boot",
               "_desactivar_inmuebles_al_boot", "_agentes_viejos_a_pendiente_al_boot",
               "_cargar_datos_iniciales"):
        monkeypatch.setattr(db, fn, lambda conn: None)
    try:
        db._preparar(_Pool())  # no lanza
        with psycopg.connect(os.environ["DATABASE_URL"]) as c:
            n = c.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema=%s AND table_name='schema_migraciones'",
                (esquema,)).fetchone()[0]
        assert n == 0, "la corrida rota se revierte entera"
    finally:
        with psycopg.connect(os.environ["DATABASE_URL"]) as c:
            c.execute(f"DROP SCHEMA {esquema} CASCADE")
            c.commit()
