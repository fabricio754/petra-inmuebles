"""propietarios.seguimiento es el único lugar de las etapas del embudo
(migración 016 borró las columnas viejas de inmuebles_visitante)."""
import os

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

VIEJAS = ("datos_confirmado_at", "datos_pedidos_a_propietario_at", "bienvenida_at",
          "ofrecer_petra_at", "ofrecer_credito_at", "mandato_at", "mandato_nota")


def test_columnas_viejas_y_triggers_borrados():
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        cols = {r[0] for r in c.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema='public' AND table_name='inmuebles_visitante'")}
        assert not cols & set(VIEJAS)
        trg = {r[0] for r in c.execute(
            "SELECT tgname FROM pg_trigger WHERE NOT tgisinternal AND tgrelid IN "
            "('public.inmuebles_visitante'::regclass, 'propietarios.seguimiento'::regclass)")}
        assert not trg & {"trg_seguimiento_desde_inmueble", "trg_seguimiento_a_inmueble"}


def test_seguimiento_se_borra_con_el_inmueble():
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        try:
            cid = c.execute("INSERT INTO conjuntos_visitante (codigo, nombre) "
                            "VALUES ('test-seguimiento-016', 'T') RETURNING id").fetchone()[0]
            iid = c.execute("INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, precio) "
                            "VALUES (%s, '101', 'arriendo', 1) RETURNING id", (cid,)).fetchone()[0]
            c.execute("INSERT INTO propietarios.seguimiento (inmueble_id, bienvenida_at) "
                      "VALUES (%s, NOW())", (iid,))
            c.execute("DELETE FROM inmuebles_visitante WHERE id = %s", (iid,))
            assert c.execute("SELECT 1 FROM propietarios.seguimiento WHERE inmueble_id=%s",
                             (iid,)).fetchone() is None
        finally:
            c.rollback()


def test_pipeline_de_propietarios_usa_seguimiento(monkeypatch):
    """El cron del pipeline lee y escribe propietarios.seguimiento, y crea la
    fila si el inmueble todavía no tiene una."""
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
                        "VALUES ('test-pipeline-016', 'Test pipeline') RETURNING id").fetchone()[0]
        nuevo = c.execute(
            "INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, precio, "
            "propietario_telefono) VALUES (%s, '1', 'venta', 1, %s) RETURNING id",
            (cid, tel)).fetchone()[0]
        listo = c.execute(
            "INSERT INTO inmuebles_visitante (conjunto_id, nro, operacion, precio, "
            "propietario_telefono) VALUES (%s, '2', 'venta', 1, '573009990002') RETURNING id",
            (cid,)).fetchone()[0]
        c.execute("INSERT INTO propietarios.seguimiento (inmueble_id, bienvenida_at, "
                  "datos_confirmado_at) VALUES (%s, NOW() - interval '9 days', "
                  "NOW() - interval '5 days')", (listo,))
    try:
        sch._petra_pipeline_inmuebles_avanzar()
        assert (tel, "tpl_bv") in enviados
        assert ("573009990002", "tpl_os") in enviados
        with psycopg.connect(url) as c:
            for iid, col in ((nuevo, "bienvenida_at"), (listo, "ofrecer_petra_at")):
                ok = c.execute(f"SELECT {col} IS NOT NULL FROM propietarios.seguimiento "
                               "WHERE inmueble_id = %s", (iid,)).fetchone()
                assert ok and ok[0], (iid, col)
    finally:
        with psycopg.connect(url, autocommit=True) as c:
            c.execute("DELETE FROM conjuntos_visitante WHERE id = %s", (cid,))
            c.execute("DELETE FROM panel.template_slots WHERE template_name = 'x'")
