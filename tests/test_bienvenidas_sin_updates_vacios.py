"""_marcar_estado_bienvenida no debe reescribir filas que no cambian.

El reconciliador de Kapso lo llama cada minuto para todas las bienvenidas
recientes; antes cada llamada hacía un UPDATE aunque el estado fuera el
mismo (~380 mil updates sobre 84 filas en prod).
"""
import os
import uuid

import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


def _xmin(conn, wamid):
    return conn.execute(
        "SELECT xmin::text, estado, sent_at IS NOT NULL, delivered_at IS NOT NULL,"
        " read_at IS NOT NULL, error_detalle FROM petra_bienvenidas_enviadas"
        " WHERE wamid=%s", (wamid,)).fetchone()


@pytest.fixture
def wamid():
    from app import db
    w = "wamid.test." + uuid.uuid4().hex
    try:
        with db._conexion_directa(timeout=5) as conn:
            conn.execute(
                "INSERT INTO petra_bienvenidas_enviadas (wamid, telefono, template_name)"
                " VALUES (%s, '573000000000', 'tpl_test')", (w,))
            conn.commit()
    except Exception as e:  # tabla no disponible en el schema de CI
        pytest.skip(f"petra_bienvenidas_enviadas no disponible: {e}")
    yield w
    with db._conexion_directa(timeout=5) as conn:
        conn.execute("DELETE FROM petra_bienvenidas_enviadas WHERE wamid=%s", (w,))
        conn.commit()


def test_mismo_estado_no_reescribe(wamid):
    from app import db
    from app.petra_kapso import _marcar_estado_bienvenida as marcar
    marcar(wamid, "delivered")
    with db._conexion_directa(timeout=5) as conn:
        antes = _xmin(conn, wamid)
    assert antes[1] == "delivered" and antes[3]
    marcar(wamid, "delivered")
    marcar(wamid, "sent")  # menor prioridad: solo completa sent_at (vacío)
    marcar(wamid, "sent")
    with db._conexion_directa(timeout=5) as conn:
        r1 = _xmin(conn, wamid)
    assert r1[1] == "delivered"
    assert r1[2]  # sent_at se completó una vez
    marcar(wamid, "delivered")
    marcar(wamid, "sent")
    with db._conexion_directa(timeout=5) as conn:
        r2 = _xmin(conn, wamid)
    assert r2[0] == r1[0], "llamadas repetidas no deben reescribir la fila"


def test_sube_de_estado_y_no_baja(wamid):
    from app import db
    from app.petra_kapso import _marcar_estado_bienvenida as marcar
    marcar(wamid, "sent")
    marcar(wamid, "read")
    marcar(wamid, "delivered")
    with db._conexion_directa(timeout=5) as conn:
        r = _xmin(conn, wamid)
    assert r[1] == "read" and r[2] and r[3] and r[4]


def test_fallido_repetido_no_reescribe(wamid):
    from app import db
    from app.petra_kapso import _marcar_estado_bienvenida as marcar
    marcar(wamid, "failed", "131049: limite")
    with db._conexion_directa(timeout=5) as conn:
        r1 = _xmin(conn, wamid)
    assert r1[1] == "fallido" and r1[5] == "131049: limite"
    marcar(wamid, "failed", "131049: limite")
    with db._conexion_directa(timeout=5) as conn:
        r2 = _xmin(conn, wamid)
    assert r2[0] == r1[0]
