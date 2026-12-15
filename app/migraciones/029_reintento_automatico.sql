-- Reintento automático (petra-propietarios). Solo repite, igual, un envío
-- de etapa hecho con clic en el panel que falló por «frenado por WhatsApp»
-- (131049). Para eso guarda el contenido de cada plantilla enviada.
-- Permisos: petra_permisos() da a petra_prop escritura (schema propietarios).
SET LOCAL lock_timeout = '10s';

CREATE TABLE IF NOT EXISTS propietarios.envios_contenido (
  wamid           TEXT PRIMARY KEY,          -- petra_bienvenidas_enviadas.wamid
  inmueble_id     INT,
  template_name   TEXT NOT NULL,
  language        TEXT NOT NULL,
  phone_number_id TEXT,
  components      JSONB NOT NULL DEFAULT '[]'::jsonb,
  campo           TEXT,                      -- etapa (bienvenida_at, ...); NULL = difusión
  reintento_de    TEXT,                      -- wamid fallido que este repite (automático)
  reintentado_en  TIMESTAMPTZ,               -- este fallido ya se reintentó solo
  creado_en       TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS envios_contenido_auto_idx
  ON propietarios.envios_contenido (creado_en)
  WHERE reintento_de IS NOT NULL;

-- Interruptor: arranca APAGADO. Se prende en el panel (/panel/petra/flags).
INSERT INTO panel.petra_flags (nombre, activo, categoria, descripcion) VALUES
  ('reintento_automatico', FALSE, 'embudo',
   'Reintenta solo (1 vez, 8am-7pm, máx. 20/día) un envío de etapa hecho con clic '
   'que falló por «frenado por WhatsApp», pasadas 24 h. Nada más se envía solo.')
ON CONFLICT (nombre) DO NOTHING;
