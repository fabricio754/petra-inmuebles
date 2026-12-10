"""Fase 1 paso 3 (migración 014): `mensajes` partida en qr / propietarios."""
import os

import psycopg
import pytest

from app import db

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

TEL = "570000014014"


@pytest.fixture
def conn():
    with psycopg.connect(os.environ["DATABASE_URL"], autocommit=True) as c:
        if not c.execute("SELECT to_regclass('qr.mensajes')").fetchone()[0]:
            pytest.skip("migración 014 no aplicada")
        c.execute("DELETE FROM qr.mensajes WHERE telefono = %s", (TEL,))
        c.execute("DELETE FROM propietarios.mensajes WHERE telefono = %s", (TEL,))
        yield c
        c.execute("DELETE FROM qr.mensajes WHERE telefono = %s", (TEL,))
        c.execute("DELETE FROM propietarios.mensajes WHERE telefono = %s", (TEL,))


def _donde(c, wamid):
    q = c.execute("SELECT count(*) FROM qr.mensajes WHERE wa_msg_id=%s", (wamid,)).fetchone()[0]
    p = c.execute("SELECT count(*) FROM propietarios.mensajes WHERE wa_msg_id=%s",
                  (wamid,)).fetchone()[0]
    return q, p


def test_log_mensaje_va_a_la_tabla_del_servicio(conn):
    db.log_mensaje(TEL, "out", "text", "hola qr", wa_msg_id="wamid.T014.qr")
    db.log_mensaje(TEL, "OUT", "kapso_text", "hola kapso", wa_msg_id="wamid.T014.k")
    assert _donde(conn, "wamid.T014.qr") == (1, 0)
    assert _donde(conn, "wamid.T014.k") == (0, 1)
    # La vista las une con id distintos
    ids = conn.execute("SELECT id FROM mensajes WHERE telefono=%s", (TEL,)).fetchall()
    assert len(ids) == 2 and len({i[0] for i in ids}) == 2

    db.actualizar_estado_entrega("wamid.T014.k", "read", 1760000000, kapso=True)
    db.actualizar_estado_entrega("wamid.T014.qr", "delivered", 1760000000)
    estados = dict(conn.execute(
        "SELECT wa_msg_id, estado_entrega FROM mensajes WHERE telefono=%s", (TEL,)).fetchall())
    assert estados == {"wamid.T014.k": "read", "wamid.T014.qr": "delivered"}


def test_vista_solo_lectura(conn):
    """017: sin puente, nadie escribe a través de la vista `mensajes`."""
    assert not conn.execute(
        "SELECT 1 FROM pg_trigger WHERE tgname = 'mensajes_puente'").fetchone()
    with pytest.raises(psycopg.Error):
        conn.execute("INSERT INTO mensajes (telefono, direccion, tipo) "
                     "VALUES (%s, 'in', 'text')", (TEL,))


def test_permisos_mensajes(conn):
    from tests.test_usuarios_servicio import _permite
    conn.execute("SELECT public.petra_permisos()")
    ins_k = (f"INSERT INTO propietarios.mensajes (telefono, direccion, tipo) "
             f"VALUES ('{TEL}', 'in', 'kapso_text')")
    ins_q = f"INSERT INTO qr.mensajes (telefono, direccion, tipo) VALUES ('{TEL}', 'in', 'text')"
    assert _permite(conn, "petra_prop", ins_k)
    assert not _permite(conn, "petra_prop", ins_q)
    assert not _permite(conn, "petra_panel", ins_q)      # 017: el panel usa la API
    assert not _permite(conn, "petra_panel", ins_k)
    assert not _permite(conn, "petra_panel", f"DELETE FROM qr.mensajes WHERE telefono='{TEL}'")
    for rol in ("petra_prop", "petra_panel"):
        assert _permite(conn, rol, "SELECT 1 FROM mensajes LIMIT 1")
        assert not conn.execute(
            "SELECT has_table_privilege(%s, 'public.mensajes', 'INSERT, UPDATE, DELETE')",
            (rol,)).fetchone()[0]
