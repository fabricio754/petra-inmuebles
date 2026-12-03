-- Aida Ariza: la ficha de agente (188, teléfono provisional 570000000007)
-- y su contacto del bot QR (28, 573138620885) son la misma persona.
-- Se fusionan: 188 queda con el teléfono real y el estado de conversación
-- de 28; 28 se borra. Solo actúa si todo sigue como se revisó (28 sin
-- ninguna referencia, 188 con el provisional); si no, no hace nada.
DO $$
DECLARE refs int := 0; n int; t record;
BEGIN
  IF NOT EXISTS (SELECT 1 FROM petra_contactos WHERE id = 28 AND telefono = '573138620885')
     OR NOT EXISTS (SELECT 1 FROM petra_contactos WHERE id = 188 AND telefono = '570000000007') THEN
    RAISE NOTICE '[020] nada que fusionar';
    RETURN;
  END IF;
  FOR t IN
    SELECT k.conrelid::regclass AS tabla, a.attname AS col
      FROM pg_constraint k
      JOIN pg_attribute a ON a.attrelid = k.conrelid AND a.attnum = ANY (k.conkey)
     WHERE k.contype = 'f' AND k.confrelid = (
       SELECT c.oid FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relname = 'petra_contactos' AND c.relkind = 'r' LIMIT 1)
  LOOP
    EXECUTE format('SELECT count(*) FROM %s WHERE %I = 28', t.tabla, t.col) INTO n;
    refs := refs + n;
  END LOOP;
  IF refs > 0 THEN
    RAISE NOTICE '[020] contacto 28 tiene % referencias: no se fusiona', refs;
    RETURN;
  END IF;
  UPDATE petra_contactos d
     SET meta = COALESCE(o.meta, '{}'::jsonb) || COALESCE(d.meta, '{}'::jsonb),
         updated_at = NOW()
    FROM petra_contactos o
   WHERE d.id = 188 AND o.id = 28;
  DELETE FROM petra_contactos WHERE id = 28;
  UPDATE petra_contactos SET telefono = '573138620885', updated_at = NOW() WHERE id = 188;
  RAISE NOTICE '[020] Aida Ariza fusionada en 188';
END $$;
