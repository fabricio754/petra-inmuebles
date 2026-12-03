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


def test_puente_para_codigo_viejo(conn):
    """Código viejo que escribe en `mensajes` (la vista) sigue funcionando."""
    conn.execute("INSERT INTO mensajes (telefono, direccion, tipo, resumen, wa_msg_id) "
                 "VALUES (%s, 'IN', 'kapso_text', 'x', 'wamid.T014.p1'), "
                 "       (%s, 'in', 'text', 'y', 'wamid.T014.p2')", (TEL, TEL))
    assert _donde(conn, "wamid.T014.p1") == (0, 1)
    assert _donde(conn, "wamid.T014.p2") == (1, 0)
    conn.execute("UPDATE mensajes SET estado_entrega='sent' WHERE telefono=%s", (TEL,))
    assert conn.execute("SELECT count(*) FROM mensajes WHERE telefono=%s "
                        "AND estado_entrega='sent'", (TEL,)).fetchone()[0] == 2
    conn.execute("DELETE FROM mensajes WHERE telefono=%s", (TEL,))
    assert conn.execute("SELECT count(*) FROM mensajes WHERE telefono=%s",
                        (TEL,)).fetchone()[0] == 0


def test_permisos_mensajes(conn):
    from tests.test_usuarios_servicio import _permite
    conn.execute("SELECT public.petra_permisos()")
    ins_k = (f"INSERT INTO propietarios.mensajes (telefono, direccion, tipo) "
             f"VALUES ('{TEL}', 'IN', 'kapso_text')")
    ins_q = f"INSERT INTO qr.mensajes (telefono, direccion, tipo) VALUES ('{TEL}', 'in', 'text')"
    assert _permite(conn, "petra_prop", ins_k)
    assert not _permite(conn, "petra_prop", ins_q)
    assert _permite(conn, "petra_panel", ins_q)          # excepción hasta Fase 2
    assert not _permite(conn, "petra_panel", ins_k)
    assert _permite(conn, "petra_panel", "SELECT 1 FROM mensajes LIMIT 1")
    assert _permite(conn, "petra_prop", "SELECT 1 FROM mensajes LIMIT 1")
