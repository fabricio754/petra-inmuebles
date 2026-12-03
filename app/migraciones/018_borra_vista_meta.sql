-- Fase 2: la vista public.meta (015) era un puente de solo lectura para código
-- viejo durante el deploy. Todo usa db.tabla_meta() → qr/panel/propietarios.meta.
SET LOCAL lock_timeout = '10s';
DROP VIEW IF EXISTS public.meta;
RESET lock_timeout;
