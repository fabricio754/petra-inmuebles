-- Incentivos y pagos a las Agentes Petra (tabla de incentivos):
--   libro_anuncios       $20.000 por conjunto, cada mes
--   video_zonas_comunes  $50.000
--   instalacion_qr       $50.000
--   visita_inmueble      $50.000
--   referir_agente       $20.000 (guarda a quién refirió)
-- Dueño: bot QR (el MCP vive con el bot QR). Se usa desde app/petra_mcp.py.
-- Guarda el teléfono además del contacto_id para no perder el historial si
-- se elimina la agente. Idempotente.
SET LOCAL lock_timeout = '10s';
CREATE SCHEMA IF NOT EXISTS qr;

CREATE TABLE IF NOT EXISTS qr.agente_incentivos (
  id                 SERIAL PRIMARY KEY,
  contacto_id        INTEGER REFERENCES public.petra_contactos(id) ON DELETE SET NULL,
  telefono           TEXT NOT NULL,
  tipo               TEXT NOT NULL CHECK (tipo IN ('libro_anuncios', 'video_zonas_comunes',
                       'instalacion_qr', 'visita_inmueble', 'referir_agente')),
  conjunto_id        INTEGER REFERENCES public.conjuntos_visitante(id) ON DELETE SET NULL,
  inmueble_id        INTEGER REFERENCES public.inmuebles_visitante(id) ON DELETE SET NULL,
  referida_telefono  TEXT,
  fecha              DATE NOT NULL,
  -- Primer día del mes de `fecha`; solo para libro_anuncios (uno por conjunto y mes).
  periodo            DATE,
  valor              INTEGER NOT NULL CHECK (valor >= 0),
  nota               TEXT,
  pagado_en          DATE,
  creado_en          TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE UNIQUE INDEX IF NOT EXISTS agente_incentivos_libro_mes
  ON qr.agente_incentivos (conjunto_id, periodo) WHERE tipo = 'libro_anuncios';
CREATE UNIQUE INDEX IF NOT EXISTS agente_incentivos_referida
  ON qr.agente_incentivos (referida_telefono) WHERE tipo = 'referir_agente';
CREATE INDEX IF NOT EXISTS agente_incentivos_telefono
  ON qr.agente_incentivos (telefono, pagado_en);

RESET lock_timeout;
