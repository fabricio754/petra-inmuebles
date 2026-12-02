-- 003: las tablas del asistente pasan al schema `propietarios` (dueño:
-- servicio PROPIETARIOS). En `public` queda una vista con el mismo nombre
-- para que el código viejo siga funcionando (INSERT/UPDATE/DELETE,
-- RETURNING y ON CONFLICT pasan a través de una vista simple).
--
-- OJO: una vista `SELECT *` fija las columnas al crearse. Si una migración
-- futura agrega columnas a estas tablas, debe recrear la vista en la misma
-- migración (o el código ya debe usar `propietarios.<tabla>`).
-- Ver docs/plan-separacion-repos.md, fase 1.

CREATE SCHEMA IF NOT EXISTS propietarios;

DO $$
DECLARE
  t TEXT;
BEGIN
  FOREACH t IN ARRAY ARRAY['asistente_borradores', 'asistente_guia',
                           'asistente_ignorados'] LOOP
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = t AND c.relkind = 'r') THEN
      EXECUTE format('ALTER TABLE public.%I SET SCHEMA propietarios', t);
    END IF;
    EXECUTE format('CREATE OR REPLACE VIEW public.%I AS SELECT * FROM propietarios.%I', t, t);
  END LOOP;
END $$;
