-- MCP Petra Agentes: anular incentivos sin borrarlos (anulado_en + anulado_motivo).
--   Un incentivo anulado no cuenta en los totales ni bloquea registrar
--   otro igual (los índices únicos pasan a ignorar los anulados).
-- Idempotente.
SET LOCAL lock_timeout = '10s';

ALTER TABLE qr.agente_incentivos
  ADD COLUMN IF NOT EXISTS anulado_en TIMESTAMPTZ,
  ADD COLUMN IF NOT EXISTS anulado_motivo TEXT;

DROP INDEX IF EXISTS qr.agente_incentivos_libro_mes;
CREATE UNIQUE INDEX IF NOT EXISTS agente_incentivos_libro_mes_vigente
  ON qr.agente_incentivos (conjunto_id, periodo)
  WHERE tipo = 'libro_anuncios' AND anulado_en IS NULL;

DROP INDEX IF EXISTS qr.agente_incentivos_referida;
CREATE UNIQUE INDEX IF NOT EXISTS agente_incentivos_referida_vigente
  ON qr.agente_incentivos (referida_telefono)
  WHERE tipo = 'referir_agente' AND anulado_en IS NULL;

RESET lock_timeout;
