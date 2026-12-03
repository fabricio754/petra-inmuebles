-- Fase 1: un usuario de DB por servicio.
--
--   petra_prop   → petra-propietarios-prod
--   petra_panel  → petra-panel-prod
--   petra_social → petra-social-api-prod (repo petra-videos)
--
-- El bot QR sigue con el usuario dueño de todo (aplica schema.sql y las
-- migraciones). Los roles nacen sin LOGIN: el bot les pone clave al arrancar
-- si existen PETRA_DB_PASS_PROP / _PANEL / _SOCIAL (db._activar_usuarios), y
-- cada servicio se pasa a su usuario con la env PETRA_DB_ROL. Mientras no se
-- haga eso, nada cambia.
--
-- Permisos (petra_permisos(), se recalcula en cada arranque del bot para que
-- las tablas nuevas también queden cubiertas):
--   * su schema: leer y escribir.
--   * schemas de los otros servicios: solo leer. Las vistas de public que
--     apuntan a tablas de otro servicio: solo leer (una vista corre con los
--     permisos de su dueño, así que darle escritura sería saltarse el candado).
--   * tablas compartidas de public (las 15 con varios escritores + meta,
--     mensajes, etc.): leer y escribir, como hoy, hasta la Fase 2.
--   * social: solo petra_social.
-- Idempotente.
SET LOCAL lock_timeout = '10s';

DO $$
DECLARE r TEXT;
BEGIN
  FOREACH r IN ARRAY ARRAY['petra_prop', 'petra_panel', 'petra_social'] LOOP
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = r) THEN
      EXECUTE format('CREATE ROLE %I NOLOGIN', r);
    END IF;
  END LOOP;
END $$;

CREATE SCHEMA IF NOT EXISTS qr;
CREATE SCHEMA IF NOT EXISTS panel;
CREATE SCHEMA IF NOT EXISTS propietarios;
CREATE SCHEMA IF NOT EXISTS social;

CREATE OR REPLACE FUNCTION public.petra_permisos() RETURNS void
LANGUAGE plpgsql AS $fn$
DECLARE
  obj RECORD;
  dueno TEXT;
  rol TEXT;
  -- servicio de cada rol (schema propio)
  propio CONSTANT JSONB := '{"petra_prop": "propietarios", "petra_panel": "panel"}';
BEGIN
  -- Schemas
  FOREACH rol IN ARRAY ARRAY['petra_prop', 'petra_panel'] LOOP
    EXECUTE format('GRANT USAGE ON SCHEMA public, qr, panel, propietarios TO %I', rol);
    EXECUTE format('REVOKE ALL ON SCHEMA social FROM %I', rol);
  END LOOP;
  GRANT USAGE, CREATE ON SCHEMA social TO petra_social;
  GRANT USAGE ON SCHEMA public TO petra_social;

  -- Tablas y vistas
  FOR obj IN
    SELECT n.nspname AS esquema, c.relname AS nombre, c.relkind::text AS tipo,
           format('%I.%I', n.nspname, c.relname) AS q
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname IN ('public', 'qr', 'panel', 'propietarios', 'social')
       AND c.relkind IN ('r', 'v', 'p')
  LOOP
    -- ¿De qué servicio es? Tabla: su schema. Vista de public: el schema de
    -- la tabla a la que apunta (si apunta a una tabla de servicio).
    dueno := obj.esquema;
    IF obj.esquema = 'public' AND obj.tipo = 'v' THEN
      SELECT n2.nspname INTO dueno
        FROM pg_class v
        JOIN pg_rewrite rw ON rw.ev_class = v.oid
        JOIN pg_depend d ON d.objid = rw.oid AND d.classid = 'pg_rewrite'::regclass
        JOIN pg_class t ON t.oid = d.refobjid AND t.oid <> v.oid
        JOIN pg_namespace n2 ON n2.oid = t.relnamespace
       WHERE v.oid = obj.q::regclass
         AND n2.nspname IN ('qr', 'panel', 'propietarios', 'social')
       LIMIT 1;
      dueno := COALESCE(dueno, 'public');
    END IF;

    FOREACH rol IN ARRAY ARRAY['petra_prop', 'petra_panel', 'petra_social'] LOOP
      EXECUTE format('REVOKE ALL ON %s FROM %I', obj.q, rol);
      IF rol = 'petra_social' THEN
        IF dueno = 'social' THEN
          EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO %I', obj.q, rol);
        END IF;
      ELSIF dueno = 'social' THEN
        NULL;  -- nadie más toca los tokens de redes
      ELSIF dueno = 'public' OR dueno = propio->>rol THEN
        EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON %s TO %I', obj.q, rol);
      ELSE
        EXECUTE format('GRANT SELECT ON %s TO %I', obj.q, rol);
      END IF;
    END LOOP;
  END LOOP;

  -- Secuencias (SERIAL): las de public y las del schema propio.
  FOR obj IN
    SELECT n.nspname AS esquema, format('%I.%I', n.nspname, c.relname) AS q
      FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
     WHERE n.nspname IN ('public', 'qr', 'panel', 'propietarios', 'social')
       AND c.relkind = 'S'
  LOOP
    FOREACH rol IN ARRAY ARRAY['petra_prop', 'petra_panel', 'petra_social'] LOOP
      EXECUTE format('REVOKE ALL ON SEQUENCE %s FROM %I', obj.q, rol);
      IF (rol = 'petra_social' AND obj.esquema = 'social')
         OR (rol <> 'petra_social' AND (obj.esquema = 'public' OR obj.esquema = propio->>rol)) THEN
        EXECUTE format('GRANT USAGE, SELECT, UPDATE ON SEQUENCE %s TO %I', obj.q, rol);
      END IF;
    END LOOP;
  END LOOP;
END
$fn$;

-- Los triggers de la 007 sincronizan inmuebles_visitante ↔
-- propietarios.seguimiento. Corren con los permisos del dueño para que el
-- panel (que edita inmuebles_visitante) no necesite escribir en el schema de
-- propietarios.
DO $$
BEGIN
  IF to_regprocedure('propietarios.seguimiento_desde_inmueble()') IS NOT NULL THEN
    ALTER FUNCTION propietarios.seguimiento_desde_inmueble() SECURITY DEFINER
      SET search_path = public, propietarios;
  END IF;
  IF to_regprocedure('propietarios.seguimiento_a_inmueble()') IS NOT NULL THEN
    ALTER FUNCTION propietarios.seguimiento_a_inmueble() SECURITY DEFINER
      SET search_path = public, propietarios;
  END IF;
END $$;

-- Columnas que el panel agregaba en runtime con ALTER TABLE (un usuario que
-- no es dueño de la tabla no puede hacerlo): quedan acá, una vez.
ALTER TABLE conjuntos_visitante
  ADD COLUMN IF NOT EXISTS qr_impreso_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS qr_bodega_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS qr_asignado_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS qr_enviado_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS inventario_recibido_at TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS material_recibido_at TIMESTAMPTZ;
DO $$
BEGIN
  IF to_regclass('template_slots') IS NOT NULL THEN
    PERFORM petra_ddl('template_slots', 'ALTER TABLE %s ADD COLUMN IF NOT EXISTS phone_number_id TEXT');
  END IF;
END $$;

SELECT public.petra_permisos();
RESET lock_timeout;
