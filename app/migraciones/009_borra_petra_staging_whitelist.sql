-- Fase 1: borra petra_staging_whitelist. Era la lista de teléfonos que prod
-- reenviaba a staging; staging se apagó el 2026-12-01 y ningún código la usa
-- (el reenvío usa la env PETRA_PILOTO_WHITELIST). En prod tenía 2 filas de
-- prueba. schema.sql ya no la crea. Idempotente.
SET LOCAL lock_timeout = '10s';
DROP TABLE IF EXISTS public.petra_staging_whitelist;
RESET lock_timeout;
