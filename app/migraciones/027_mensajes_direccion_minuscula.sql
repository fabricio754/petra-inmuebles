-- mensajes.direccion siempre 'in' / 'out' en minúscula.
-- Hasta el 2026-12-10 el webhook de Kapso (petra-propietarios) guardaba
-- 'IN'/'OUT' en propietarios.mensajes; desde petra-propietarios#11 escribe en
-- minúscula. Esto pasa las filas viejas y pone un CHECK para que no vuelva.
-- db.log_mensaje también baja a minúscula antes de insertar.
SET LOCAL lock_timeout = '10s';

UPDATE propietarios.mensajes SET direccion = lower(direccion)
 WHERE direccion IN ('IN', 'OUT');
UPDATE qr.mensajes SET direccion = lower(direccion)
 WHERE direccion IN ('IN', 'OUT');

DO $$
DECLARE t text;
BEGIN
    FOREACH t IN ARRAY ARRAY['propietarios.mensajes', 'qr.mensajes'] LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_constraint
                        WHERE conrelid = t::regclass
                          AND conname = 'mensajes_direccion_check') THEN
            EXECUTE format('ALTER TABLE %s ADD CONSTRAINT mensajes_direccion_check '
                           'CHECK (direccion IN (''in'', ''out''))', t);
        END IF;
    END LOOP;
END $$;
