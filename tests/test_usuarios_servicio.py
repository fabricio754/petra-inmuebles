"""Fase 1: un usuario de DB por servicio (migración 011 + db._url_con_rol)."""
import os

import psycopg
import pytest

from app import db


def test_url_con_rol(monkeypatch):
    url = "postgresql://dueno:x@host:5432/petra"
    monkeypatch.delenv("PETRA_DB_ROL", raising=False)
    assert db._url_con_rol(url) == url

    monkeypatch.setenv("PETRA_DB_ROL", "petra_prop")
    monkeypatch.delenv("PETRA_DB_PASS_PROP", raising=False)
    assert db._url_con_rol(url) == url  # sin clave: sigue con el dueño

    monkeypatch.setenv("PETRA_DB_PASS_PROP", "clave1")
    nueva = psycopg.conninfo.conninfo_to_dict(db._url_con_rol(url))
    assert (nueva["user"], nueva["password"], nueva["host"], nueva["dbname"]) == \
        ("petra_prop", "clave1", "host", "petra")

    monkeypatch.setenv("PETRA_DB_ROL", "otro")
    assert db._url_con_rol(url) == url


def _permite(conn, rol, sql):
    """True si `rol` puede correr `sql` (dentro de un savepoint, sin efectos)."""
    try:
        with conn.transaction():
            conn.execute(f"SET LOCAL ROLE {rol}")
            conn.execute(sql)
            raise _Deshacer
    except _Deshacer:
        return True
    except psycopg.errors.InsufficientPrivilege:
        return False


class _Deshacer(Exception):
    pass


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="requiere Postgres")
def test_permisos_por_servicio():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('public.petra_permisos()')").fetchone()[0]:
            pytest.skip("migración 011 no aplicada")
        c.execute("SELECT public.petra_permisos()")

        upd_inm = "UPDATE inmuebles_visitante SET bienvenida_at = bienvenida_at WHERE false"
        for rol in ("petra_prop", "petra_panel"):
            assert _permite(c, rol, "SELECT 1 FROM inmuebles_visitante LIMIT 1")
            assert _permite(c, rol, upd_inm)
            assert _permite(c, rol, "SELECT 1 FROM qr.petra_textos LIMIT 1")
            assert not _permite(c, rol, "UPDATE qr.petra_textos SET clave = clave WHERE false")
            # la vista de public no sirve para saltarse el candado
            assert not _permite(c, rol, "UPDATE petra_textos SET clave = clave WHERE false")
            assert not _permite(c, rol, "ALTER TABLE meta ADD COLUMN IF NOT EXISTS zz INT")

        assert _permite(c, "petra_prop",
                        "UPDATE propietarios.seguimiento SET mandato_nota = mandato_nota WHERE false")
        assert not _permite(c, "petra_prop", "UPDATE panel.petra_flags SET activo = activo WHERE false")
        assert _permite(c, "petra_panel", "UPDATE panel.petra_flags SET activo = activo WHERE false")
        assert _permite(c, "petra_panel", "UPDATE petra_flags SET activo = activo WHERE false")
        assert not _permite(c, "petra_panel",
                            "UPDATE propietarios.seguimiento SET mandato_nota = mandato_nota WHERE false")

        assert not _permite(c, "petra_social", "SELECT 1 FROM inmuebles_visitante LIMIT 1")
        if c.execute("SELECT to_regclass('social.soy_petra_social_tokens')").fetchone()[0]:
            assert _permite(c, "petra_social", "SELECT 1 FROM social.soy_petra_social_tokens LIMIT 1")
            for rol in ("petra_prop", "petra_panel"):
                assert not _permite(c, rol, "SELECT 1 FROM social.soy_petra_social_tokens LIMIT 1")


@pytest.mark.skipif(not os.environ.get("DATABASE_URL"), reason="requiere Postgres")
def test_panel_edita_inmueble_y_el_trigger_sincroniza():
    """El panel no escribe en propietarios.*, pero al editar inmuebles_visitante
    el trigger (SECURITY DEFINER) sigue actualizando el seguimiento."""
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regprocedure('public.petra_permisos()')").fetchone()[0]:
            pytest.skip("migración 011 no aplicada")
        fila = c.execute("SELECT i.id FROM inmuebles_visitante i "
                         "JOIN propietarios.seguimiento s ON s.inmueble_id = i.id LIMIT 1").fetchone()
        if not fila:
            pytest.skip("no hay inmuebles con seguimiento")
        c.execute("SELECT public.petra_permisos()")
        with pytest.raises(_Deshacer):
            with c.transaction():
                c.execute("SET LOCAL ROLE petra_panel")
                c.execute("UPDATE inmuebles_visitante SET bienvenida_at = bienvenida_at "
                          "WHERE id = %s", fila)
                raise _Deshacer
