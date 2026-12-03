-- qr.agente_incentivos guarda una copia del teléfono de la agente. Cuando se
-- le cambiaba el número (de un provisional 5700000000xx al real) la copia
-- quedaba vieja. Se alinea con el teléfono actual de la ficha.
DO $$ BEGIN
  IF to_regclass('qr.agente_incentivos') IS NOT NULL THEN
    UPDATE qr.agente_incentivos ai
       SET telefono = c.telefono
      FROM petra_contactos c
     WHERE c.id = ai.contacto_id
       AND ai.telefono IS DISTINCT FROM c.telefono;
  END IF;
END $$;
