-- Fase 1: partir inmuebles_visitante. Los datos del inmueble se quedan con el
-- bot QR; el seguimiento al propietario (pipeline de Kapso) pasa a
-- propietarios.seguimiento, 1 fila por inmueble.
--
-- Expandir/contraer: mientras el panel y el código viejo sigan usando las
-- columnas de inmuebles_visitante, dos triggers mantienen ambas copias
-- iguales (cualquier escritura en una se refleja en la otra). Cuando nadie
-- use las columnas viejas, otra migración borra triggers y columnas.
-- pg_trigger_depth() evita el ping-pong entre los dos triggers. Idempotente.
SET LOCAL lock_timeout = '10s';
CREATE SCHEMA IF NOT EXISTS propietarios;

CREATE TABLE IF NOT EXISTS propietarios.seguimiento (
  inmueble_id                    INTEGER PRIMARY KEY
                                 REFERENCES public.inmuebles_visitante(id) ON DELETE CASCADE,
  datos_confirmado_at            TIMESTAMPTZ,
  datos_pedidos_a_propietario_at TIMESTAMPTZ,
  bienvenida_at                  TIMESTAMPTZ,
  ofrecer_petra_at               TIMESTAMPTZ,
  ofrecer_credito_at             TIMESTAMPTZ,
  mandato_at                     TIMESTAMPTZ,
  mandato_nota                   TEXT,
  actualizado_en                 TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

INSERT INTO propietarios.seguimiento
  (inmueble_id, datos_confirmado_at, datos_pedidos_a_propietario_at, bienvenida_at,
   ofrecer_petra_at, ofrecer_credito_at, mandato_at, mandato_nota)
SELECT id, datos_confirmado_at, datos_pedidos_a_propietario_at, bienvenida_at,
       ofrecer_petra_at, ofrecer_credito_at, mandato_at, mandato_nota
  FROM public.inmuebles_visitante
ON CONFLICT (inmueble_id) DO NOTHING;

-- inmuebles_visitante → seguimiento
CREATE OR REPLACE FUNCTION propietarios.seguimiento_desde_inmueble()
RETURNS TRIGGER LANGUAGE plpgsql AS $f$
BEGIN
  IF pg_trigger_depth() > 1 THEN RETURN NULL; END IF;
  INSERT INTO propietarios.seguimiento
    (inmueble_id, datos_confirmado_at, datos_pedidos_a_propietario_at, bienvenida_at,
     ofrecer_petra_at, ofrecer_credito_at, mandato_at, mandato_nota)
  VALUES (NEW.id, NEW.datos_confirmado_at, NEW.datos_pedidos_a_propietario_at,
          NEW.bienvenida_at, NEW.ofrecer_petra_at, NEW.ofrecer_credito_at,
          NEW.mandato_at, NEW.mandato_nota)
  ON CONFLICT (inmueble_id) DO UPDATE SET
    datos_confirmado_at            = EXCLUDED.datos_confirmado_at,
    datos_pedidos_a_propietario_at = EXCLUDED.datos_pedidos_a_propietario_at,
    bienvenida_at                  = EXCLUDED.bienvenida_at,
    ofrecer_petra_at               = EXCLUDED.ofrecer_petra_at,
    ofrecer_credito_at             = EXCLUDED.ofrecer_credito_at,
    mandato_at                     = EXCLUDED.mandato_at,
    mandato_nota                   = EXCLUDED.mandato_nota,
    actualizado_en                 = NOW();
  RETURN NULL;
END $f$;

DROP TRIGGER IF EXISTS trg_seguimiento_desde_inmueble ON public.inmuebles_visitante;
CREATE TRIGGER trg_seguimiento_desde_inmueble
  AFTER INSERT OR UPDATE OF datos_confirmado_at, datos_pedidos_a_propietario_at,
    bienvenida_at, ofrecer_petra_at, ofrecer_credito_at, mandato_at, mandato_nota
  ON public.inmuebles_visitante
  FOR EACH ROW EXECUTE FUNCTION propietarios.seguimiento_desde_inmueble();

-- seguimiento → inmuebles_visitante (para el panel, hasta la Fase 2)
CREATE OR REPLACE FUNCTION propietarios.seguimiento_a_inmueble()
RETURNS TRIGGER LANGUAGE plpgsql AS $f$
BEGIN
  IF pg_trigger_depth() > 1 THEN RETURN NULL; END IF;
  UPDATE public.inmuebles_visitante SET
    datos_confirmado_at            = NEW.datos_confirmado_at,
    datos_pedidos_a_propietario_at = NEW.datos_pedidos_a_propietario_at,
    bienvenida_at                  = NEW.bienvenida_at,
    ofrecer_petra_at               = NEW.ofrecer_petra_at,
    ofrecer_credito_at             = NEW.ofrecer_credito_at,
    mandato_at                     = NEW.mandato_at,
    mandato_nota                   = NEW.mandato_nota
   WHERE id = NEW.inmueble_id;
  RETURN NULL;
END $f$;

DROP TRIGGER IF EXISTS trg_seguimiento_a_inmueble ON propietarios.seguimiento;
CREATE TRIGGER trg_seguimiento_a_inmueble
  AFTER INSERT OR UPDATE ON propietarios.seguimiento
  FOR EACH ROW EXECUTE FUNCTION propietarios.seguimiento_a_inmueble();
RESET lock_timeout;
