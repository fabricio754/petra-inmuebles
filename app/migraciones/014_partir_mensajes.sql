-- Fase 1, paso 3: `mensajes` se parte por servicio.
--   qr.mensajes            → chats del bot QR (Meta) y respuestas del panel.
--   propietarios.mensajes  → chats del número de Petra vía Kapso (tipo 'kapso_%').
--   public.mensajes        → VISTA que une las dos (la lee el panel y quien
--                            necesite la línea de tiempo completa).
-- Las dos tablas comparten la secuencia public.mensajes_id_seq: los id no se
-- repiten en la vista y el orden por id sigue valiendo.
--
-- Puente temporal: triggers INSTEAD OF en la vista para que código viejo que
-- todavía escriba en `mensajes` (un servicio sin redeploy) no pierda filas.
-- Se borran en una migración posterior, cuando todo use los nombres nuevos.

DO $$
BEGIN
  IF (SELECT c.relkind FROM pg_class c
       WHERE c.oid = to_regclass('public.mensajes')) IS DISTINCT FROM 'r' THEN
    RETURN;  -- ya partida
  END IF;

  -- La secuencia queda en public (no se va con la tabla al cambiar de schema).
  ALTER SEQUENCE public.mensajes_id_seq OWNED BY NONE;

  CREATE TABLE IF NOT EXISTS propietarios.mensajes
    (LIKE public.mensajes INCLUDING DEFAULTS INCLUDING CONSTRAINTS);
  ALTER TABLE propietarios.mensajes ADD PRIMARY KEY (id);

  INSERT INTO propietarios.mensajes
    SELECT * FROM public.mensajes WHERE left(tipo, 6) = 'kapso_';
  DELETE FROM public.mensajes WHERE left(tipo, 6) = 'kapso_';

  ALTER TABLE public.mensajes SET SCHEMA qr;
  DROP INDEX IF EXISTS qr.mensajes_kapso_fecha_idx;
END $$;

-- Columnas que schema.sql agregaba con ALTER (DB vacía: la tabla nace sin
-- ellas si schema.sql es viejo; en prod ya están).
ALTER TABLE qr.mensajes
  ADD COLUMN IF NOT EXISTS wa_msg_id text,
  ADD COLUMN IF NOT EXISTS estado_entrega text,
  ADD COLUMN IF NOT EXISTS estado_entrega_at timestamptz,
  ADD COLUMN IF NOT EXISTS estado_entrega_error text;

CREATE INDEX IF NOT EXISTS mensajes_telefono_fecha_idx
  ON qr.mensajes (telefono, fecha DESC);
CREATE INDEX IF NOT EXISTS idx_mensajes_wa_msg_id
  ON qr.mensajes (wa_msg_id) WHERE wa_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS mensajes_telefono_fecha_idx
  ON propietarios.mensajes (telefono, fecha DESC);
CREATE INDEX IF NOT EXISTS idx_mensajes_wa_msg_id
  ON propietarios.mensajes (wa_msg_id) WHERE wa_msg_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS mensajes_fecha_idx
  ON propietarios.mensajes (fecha DESC);

CREATE OR REPLACE VIEW public.mensajes AS
  SELECT * FROM qr.mensajes
  UNION ALL
  SELECT * FROM propietarios.mensajes;

-- Puente temporal (ver arriba).
CREATE OR REPLACE FUNCTION public.mensajes_puente() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path = public AS $fn$
DECLARE
  destino TEXT;
  fila public.mensajes;
BEGIN
  fila := CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
  destino := CASE WHEN left(COALESCE(fila.tipo, ''), 6) = 'kapso_'
                  THEN 'propietarios.mensajes' ELSE 'qr.mensajes' END;
  IF TG_OP = 'INSERT' THEN
    IF NEW.id IS NULL THEN NEW.id := nextval('public.mensajes_id_seq'); END IF;
    IF NEW.fecha IS NULL THEN NEW.fecha := now(); END IF;
    EXECUTE format('INSERT INTO %s SELECT ($1).*', destino) USING NEW;
    RETURN NEW;
  ELSIF TG_OP = 'UPDATE' THEN
    EXECUTE format('UPDATE %s SET telefono=$1.telefono, direccion=$1.direccion, '
                   'tipo=$1.tipo, resumen=$1.resumen, payload=$1.payload, '
                   'fecha=$1.fecha, wa_msg_id=$1.wa_msg_id, '
                   'estado_entrega=$1.estado_entrega, '
                   'estado_entrega_at=$1.estado_entrega_at, '
                   'estado_entrega_error=$1.estado_entrega_error WHERE id=$2',
                   destino) USING NEW, OLD.id;
    RETURN NEW;
  ELSE
    EXECUTE format('DELETE FROM %s WHERE id=$1', destino) USING OLD.id;
    RETURN OLD;
  END IF;
END
$fn$;

DROP TRIGGER IF EXISTS mensajes_puente ON public.mensajes;
CREATE TRIGGER mensajes_puente INSTEAD OF INSERT OR UPDATE OR DELETE
  ON public.mensajes FOR EACH ROW EXECUTE FUNCTION public.mensajes_puente();

-- Permisos: igual que 011 + excepciones de mensajes.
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

  -- Excepciones temporales hasta la Fase 2 (API interna):
  -- * El panel responde chats y corre el simulador del bot QR: escribe en
  --   qr.mensajes.
  -- * public.mensajes es una vista que une QR y propietarios; mientras exista
  --   el puente (014) los dos servicios pueden escribir a través de ella.
  IF to_regclass('qr.mensajes') IS NOT NULL THEN
    GRANT INSERT, UPDATE, DELETE ON qr.mensajes TO petra_panel;
  END IF;
  IF to_regclass('public.mensajes') IS NOT NULL THEN
    GRANT SELECT, INSERT, UPDATE, DELETE ON public.mensajes TO petra_prop, petra_panel;
  END IF;
END
$fn$;
