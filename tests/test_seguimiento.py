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


def test_pipeline_de_propietarios_usa_seguimiento(monkeypatch):
    """El cron del pipeline lee y escribe propietarios.seguimiento; el panel
    (columnas viejas) ve el mismo avance."""
    from app.propietarios import petra_kapso as _k
    from app.propietarios import scheduler as sch

    tel = "573009990001"  # número de prueba (no es ningún bot real)
    enviados = []
    monkeypatch.setattr(_k, "_is_ready", lambda: True)
    monkeypatch.setattr(_k, "send_template",
                        lambda t, tpl, **kw: enviados.append((t, tpl)) or {"ok": True})
    monkeypatch.setenv("PETRA_TPL_BIENVENIDA", "tpl_bv")
    monkeypatch.setenv("PETRA_TPL_OFRECER_SERVICIO", "tpl_os")
    monkeypatch.delenv("PETRA_PIPELINE_INMUEBLES_PAUSADO", raising=False)

    url = os.environ["DATABASE_URL"]
    with psycopg.connect(url, autocommit=True) as c:
        c.execute("SELECT petra_ddl('template_slots', "
                  "'ALTER TABLE %s ADD COLUMN IF NOT EXISTS phone_number_id TEXT')")
        for slot in ("bienvenida", "servicio"):
            c.execute("INSERT INTO panel.template_slots (slot, template_name, phone_number_id) "
                      "VALUES (%s, 'x', 'pid-test') ON CONFLICT (slot) DO UPDATE "
                      "SET phone_number_id = 'pid-test'", (slot,))
        cid = c.execute("INSERT INTO conjuntos_visitante (codigo, nombre) "
                        "VALUES ('test-pipeline-007', 'Test pipeline') RETURNING id").fetchone()[0]
        nuevo = c.execute(
            "INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, precio, "
            "propietario_telefono) VALUES (%s, '1', 'venta', 1, %s) RETURNING id",
            (cid, tel)).fetchone()[0]
        listo = c.execute(
            "INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, precio, "
            "propietario_telefono) VALUES (%s, '2', 'venta', 1, '573009990002') RETURNING id",
            (cid,)).fetchone()[0]
        c.execute("UPDATE propietarios.seguimiento SET bienvenida_at = NOW() - interval '9 days', "
                  "datos_confirmado_at = NOW() - interval '5 days' WHERE inmueble_id = %s",
                  (listo,))
    try:
        sch._petra_pipeline_inmuebles_avanzar()
        assert (tel, "tpl_bv") in enviados
        assert ("573009990002", "tpl_os") in enviados
        with psycopg.connect(url) as c:
            for iid, col in ((nuevo, "bienvenida_at"), (listo, "ofrecer_petra_at")):
                nuevo_ok = c.execute(f"SELECT {col} IS NOT NULL FROM propietarios.seguimiento "
                                     "WHERE inmueble_id = %s", (iid,)).fetchone()[0]
                viejo_ok = c.execute(f"SELECT {col} IS NOT NULL FROM inmuebles_visitante "
                                     "WHERE id = %s", (iid,)).fetchone()[0]
                assert nuevo_ok and viejo_ok, (iid, col)
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("DELETE FROM conjuntos_visitante WHERE id = %s", (cid,))
            c.execute("DELETE FROM panel.template_slots WHERE template_name = 'x'")
