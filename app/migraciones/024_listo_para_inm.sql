-- Botón «Listo para INM» del panel: Fabricio marca un conjunto o un inmueble
-- cuando su material y datos están completos. Los agentes de Petra
-- Inmobiliaria (Activador) solo trabajan lo que está marcado. Lo escribe el
-- panel (schema panel); el MCP lo lee (listar_listos_inm). Idempotente.
CREATE SCHEMA IF NOT EXISTS panel;
CREATE TABLE IF NOT EXISTS panel.inm_listos (
  tipo        TEXT NOT NULL CHECK (tipo IN ('conjunto', 'inmueble')),
  ref_id      INTEGER NOT NULL,
  listo       BOOLEAN NOT NULL DEFAULT TRUE,
  marcado_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  PRIMARY KEY (tipo, ref_id)
);
