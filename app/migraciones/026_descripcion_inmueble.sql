-- Descripción libre del inmueble (texto del aviso, detalles). NULL = sin descripción.
SET LOCAL lock_timeout = '10s';
ALTER TABLE inmuebles_visitante ADD COLUMN IF NOT EXISTS descripcion TEXT;
