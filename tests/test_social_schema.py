"""Migración 010: soy_petra_social_tokens en el schema social y social-api
sigue funcionando por la vista de public (mismo SQL que social-api/src/store.js)."""
import os

import psycopg
import pytest

pytestmark = pytest.mark.skipif(not os.environ.get("DATABASE_URL"),
                                reason="requiere Postgres")

# Copiado de petra-videos/social-api/src/store.js
CREATE = """CREATE TABLE IF NOT EXISTS soy_petra_social_tokens (
    provider TEXT PRIMARY KEY,
    data JSONB NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
  )"""
UPSERT = """INSERT INTO soy_petra_social_tokens(provider, data, updated_at) VALUES (%s, %s, now())
     ON CONFLICT (provider) DO UPDATE SET data = EXCLUDED.data, updated_at = now()"""


def _migracion():
    ruta = os.path.join(os.path.dirname(__file__), "..", "app", "migraciones",
                        "010_social_tokens_a_schema_social.sql")
    return open(ruta).read()


def test_social_api_sigue_funcionando_por_la_vista():
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        # estado de prod antes: la tabla en public, creada por social-api
        c.execute("DROP VIEW IF EXISTS public.soy_petra_social_tokens")
        c.execute("DROP TABLE IF EXISTS social.soy_petra_social_tokens")
        c.execute("DROP TABLE IF EXISTS public.soy_petra_social_tokens")
        c.execute(CREATE)
        c.execute(UPSERT, ("meta", '{"v": 1}'))

        c.execute(_migracion())
        c.execute(_migracion())  # idempotente

        assert c.execute("SELECT relkind::text FROM pg_class "
                         "WHERE oid = 'public.soy_petra_social_tokens'::regclass").fetchone()[0] == "v"
        c.execute(CREATE)  # social-api al arrancar: no falla
        c.execute(UPSERT, ("meta", '{"v": 2}'))
        c.execute(UPSERT, ("google", '{"v": 1}'))
        filas = dict(c.execute("SELECT provider, data->>'v' FROM social.soy_petra_social_tokens").fetchall())
        assert filas == {"meta": "2", "google": "1"}
        c.rollback()


def test_013_borra_la_vista_y_deja_la_tabla():
    ruta = os.path.join(os.path.dirname(__file__), "..", "app", "migraciones",
                        "013_borra_vista_social_tokens.sql")
    m013 = open(ruta).read()
    with psycopg.connect(os.environ["DATABASE_URL"]) as c:
        c.execute("DROP VIEW IF EXISTS public.soy_petra_social_tokens")
        c.execute("DROP TABLE IF EXISTS social.soy_petra_social_tokens")
        c.execute("DROP TABLE IF EXISTS public.soy_petra_social_tokens")
        c.execute(CREATE)
        c.execute(UPSERT, ("meta", '{"v": 1}'))
        c.execute(_migracion())
        c.execute(m013)
        c.execute(m013)  # idempotente
        assert c.execute("SELECT to_regclass('public.soy_petra_social_tokens')").fetchone()[0] is None
        assert c.execute("SELECT data->>'v' FROM social.soy_petra_social_tokens "
                         "WHERE provider = 'meta'").fetchone()[0] == "1"
        c.rollback()
