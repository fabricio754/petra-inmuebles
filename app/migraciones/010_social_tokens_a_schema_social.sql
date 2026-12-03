-- Fase 1: la tabla de petra-social-api-prod (repo petra-videos,
-- social-api/src/store.js) pasa a su propio schema `social`.
-- Queda una vista public.soy_petra_social_tokens con el mismo nombre, así
-- social-api sigue funcionando sin cambios: su INSERT ... ON CONFLICT y su
-- SELECT van por la vista (Postgres la actualiza sola), y su
-- CREATE TABLE IF NOT EXISTS solo avisa que ya existe.
-- Siguiente paso: social-api usa social.soy_petra_social_tokens, se borra la
-- vista y social-api pasa a tener su propio usuario de DB. Idempotente.
SET LOCAL lock_timeout = '10s';
CREATE SCHEMA IF NOT EXISTS social;
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
              WHERE n.nspname = 'public' AND c.relname = 'soy_petra_social_tokens'
                AND c.relkind = 'r') THEN
    ALTER TABLE public.soy_petra_social_tokens SET SCHEMA social;
  END IF;
  IF to_regclass('social.soy_petra_social_tokens') IS NOT NULL THEN
    CREATE OR REPLACE VIEW public.soy_petra_social_tokens AS
      SELECT * FROM social.soy_petra_social_tokens;
  END IF;
END $$;
RESET lock_timeout;
