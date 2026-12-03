-- Fase 1: social-api (repo petra-videos) ya usa social.soy_petra_social_tokens
-- con su propio usuario (petra_social). La vista temporal de public que dejó
-- la migración 010 ya no la usa nadie: se borra. La tabla no se toca.
-- Idempotente.
SET LOCAL lock_timeout = '10s';
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
              WHERE n.nspname = 'public' AND c.relname = 'soy_petra_social_tokens'
                AND c.relkind = 'v') THEN
    DROP VIEW public.soy_petra_social_tokens;
  END IF;
END $$;
RESET lock_timeout;
