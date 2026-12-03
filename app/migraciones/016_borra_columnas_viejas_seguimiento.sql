-- Contraer (de la 007): el seguimiento al propietario vive solo en
-- propietarios.seguimiento. Panel (2.14), propietarios y bot ya no usan las
-- columnas de inmuebles_visitante. Se borran los dos triggers de sincronía
-- y las columnas viejas. Quien marque una etapa crea la fila si falta
-- (INSERT ... ON CONFLICT), y el panel lee con LEFT JOIN. Idempotente.
SET LOCAL lock_timeout = '10s';

-- Por si algún inmueble quedó sin fila: se copia lo que tenga.
DO $$
BEGIN
  IF EXISTS (SELECT 1 FROM information_schema.columns
              WHERE table_schema = 'public' AND table_name = 'inmuebles_visitante'
                AND column_name = 'bienvenida_at') THEN
    INSERT INTO propietarios.seguimiento
      (inmueble_id, datos_confirmado_at, datos_pedidos_a_propietario_at, bienvenida_at,
       ofrecer_petra_at, ofrecer_credito_at, mandato_at, mandato_nota)
    SELECT id, datos_confirmado_at, datos_pedidos_a_propietario_at, bienvenida_at,
           ofrecer_petra_at, ofrecer_credito_at, mandato_at, mandato_nota
      FROM public.inmuebles_visitante
    ON CONFLICT (inmueble_id) DO NOTHING;
  END IF;
END $$;

DROP TRIGGER IF EXISTS trg_seguimiento_desde_inmueble ON public.inmuebles_visitante;
DROP TRIGGER IF EXISTS trg_seguimiento_a_inmueble ON propietarios.seguimiento;
DROP FUNCTION IF EXISTS propietarios.seguimiento_desde_inmueble();
DROP FUNCTION IF EXISTS propietarios.seguimiento_a_inmueble();

ALTER TABLE public.inmuebles_visitante
  DROP COLUMN IF EXISTS datos_confirmado_at,
  DROP COLUMN IF EXISTS datos_pedidos_a_propietario_at,
  DROP COLUMN IF EXISTS bienvenida_at,
  DROP COLUMN IF EXISTS ofrecer_petra_at,
  DROP COLUMN IF EXISTS ofrecer_credito_at,
  DROP COLUMN IF EXISTS mandato_at,
  DROP COLUMN IF EXISTS mandato_nota;
RESET lock_timeout;
