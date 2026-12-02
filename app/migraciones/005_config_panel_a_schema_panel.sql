-- Fase 1, grupo 2: la configuración que edita el panel pasa al schema
-- `panel`. En public queda una vista con el mismo nombre: los bots y el
-- código viejo siguen leyendo/escribiendo igual. schema.sql ya hace su DDL
-- con petra_ddl() (no falla contra la vista). Idempotente.
CREATE SCHEMA IF NOT EXISTS panel;
DO $$
DECLARE t TEXT;
BEGIN
  FOREACH t IN ARRAY ARRAY['petra_flags', 'campana_templates', 'waba_conectadas',
                           'petra_kapso_numeros', 'petra_contenidos',
                           'petra_media_estacion', 'template_slots',
                           'petra_disparadores'] LOOP
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = t AND c.relkind = 'r') THEN
      EXECUTE format('ALTER TABLE public.%I SET SCHEMA panel', t);
    END IF;
    EXECUTE format('CREATE OR REPLACE VIEW public.%I AS SELECT * FROM panel.%I', t, t);
  END LOOP;
END $$;
