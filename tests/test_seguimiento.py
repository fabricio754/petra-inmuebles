"""Migración 007: propietarios.seguimiento y las columnas viejas de
inmuebles_visitante se mantienen iguales en las dos direcciones."""
import os

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")


def _seg(c, iid):
    return c.execute(
        "SELECT bienvenida_at IS NOT NULL, ofrecer_petra_at IS NOT NULL, mandato_nota "
        "FROM propietarios.seguimiento WHERE inmueble_id = %s", (iid,)).fetchone()


def test_seguimiento_sincroniza_en_ambas_direcciones():
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        try:
            cid = c.execute(
                "INSERT INTO conjuntos_visitante (codigo, nombre) "
                "VALUES ('test-seguimiento-007', 'Test seguimiento') RETURNING id"
            ).fetchone()[0]
            iid = c.execute(
                "INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, precio) "
                "VALUES (%s, '101', 'arriendo', 1) RETURNING id", (cid,)).fetchone()[0]
            # alta → fila de seguimiento vacía
            assert _seg(c, iid) == (False, False, None)

            # el panel escribe la columna vieja → se refleja en seguimiento
            c.execute("UPDATE inmuebles_visitante SET bienvenida_at = NOW(), "
                      "mandato_nota = 'x' WHERE id = %s", (iid,))
            assert _seg(c, iid) == (True, False, "x")

            # propietarios escribe seguimiento → se refleja en la columna vieja
            c.execute("UPDATE propietarios.seguimiento SET ofrecer_petra_at = NOW() "
                      "WHERE inmueble_id = %s", (iid,))
            assert c.execute("SELECT ofrecer_petra_at IS NOT NULL, bienvenida_at IS NOT NULL "
                             "FROM inmuebles_visitante WHERE id = %s",
                             (iid,)).fetchone() == (True, True)

            # cambiar datos del inmueble no toca seguimiento
            c.execute("UPDATE inmuebles_visitante SET precio = 2 WHERE id = %s", (iid,))
            assert _seg(c, iid) == (True, True, "x")

            # borrar el inmueble borra su seguimiento
            c.execute("DELETE FROM inmuebles_visitante WHERE id = %s", (iid,))
            assert _seg(c, iid) is None
        finally:
            c.rollback()
