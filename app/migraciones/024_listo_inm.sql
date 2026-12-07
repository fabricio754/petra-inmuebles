-- Marca «Listo para INM»: Fabricio la prende/apaga desde el panel y los
-- agentes de Petra Inmobiliaria solo trabajan lo marcado.
-- NULL = no listo; con fecha = listo y cuándo se marcó.
SET LOCAL lock_timeout = '10s';
ALTER TABLE conjuntos_visitante ADD COLUMN IF NOT EXISTS listo_inm_at TIMESTAMPTZ;
ALTER TABLE inmuebles_visitante ADD COLUMN IF NOT EXISTS listo_inm_at TIMESTAMPTZ;
