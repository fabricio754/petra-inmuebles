-- Fase 1, paso 3: `meta` (clave-valor) se parte por servicio.
--   qr.meta            → claves del bot QR (datos_iniciales, cooldowns, ...).
--   panel.meta         → templates_blacklist, tplslots_*, pipeline_tpl_*.
--   propietarios.meta  → asistente_*.
--   public.meta        → vista de solo lectura que une las tres (código viejo
--                        que lea durante el deploy). Se borra más adelante.
-- El código elige su tabla con db.tabla_meta().

DO $$
BEGIN
  IF (SELECT c.relkind FROM pg_class c
       WHERE c.oid = to_regclass('public.meta')) IS DISTINCT FROM 'r' THEN
    RETURN;  -- ya partida
  END IF;

  ALTER TABLE public.meta SET SCHEMA qr;
  CREATE TABLE panel.meta (LIKE qr.meta INCLUDING ALL);
  CREATE TABLE propietarios.meta (LIKE qr.meta INCLUDING ALL);

  INSERT INTO panel.meta
    SELECT * FROM qr.meta
     WHERE clave IN ('templates_blacklist', 'tplslots_phone_backfilled')
        OR clave LIKE 'pipeline\_tpl\_%';
  INSERT INTO propietarios.meta
    SELECT * FROM qr.meta WHERE clave LIKE 'asistente\_%';
  DELETE FROM qr.meta
   WHERE clave IN (SELECT clave FROM panel.meta
                   UNION ALL SELECT clave FROM propietarios.meta);

  CREATE VIEW public.meta AS
    SELECT * FROM qr.meta
    UNION ALL SELECT * FROM panel.meta
    UNION ALL SELECT * FROM propietarios.meta;
END $$;
