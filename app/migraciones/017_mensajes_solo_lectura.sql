-- Fase 2 (cierre de mensajes): el panel ya no escribe chats del bot QR (responde
-- por /interno/v1, 2.17) y nadie escribe a través de la vista public.mensajes
-- (todo usa db.tabla_mensajes → qr.mensajes / propietarios.mensajes).
--   * Se borra el puente INSTEAD OF de 014.
--   * petra_permisos(): sin excepciones. qr.mensajes es solo del bot QR;
--     public.mensajes queda de solo lectura para propietarios y panel.
SET LOCAL lock_timeout = '10s';

DROP TRIGGER IF EXISTS mensajes_puente ON public.mensajes;
DROP FUNCTION IF EXISTS public.mensajes_puente();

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

  -- public.mensajes une las tablas de QR y propietarios: solo lectura.
  IF to_regclass('public.mensajes') IS NOT NULL THEN
    REVOKE ALL ON public.mensajes FROM petra_prop, petra_panel, petra_social;
    GRANT SELECT ON public.mensajes TO petra_prop, petra_panel;
  END IF;
END
$fn$;

DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'petra_panel') THEN
    PERFORM public.petra_permisos();
  END IF;
END
$$;

RESET lock_timeout;
