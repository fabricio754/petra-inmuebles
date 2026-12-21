SET LOCAL lock_timeout = '10s';

-- Interruptor: arranca APAGADO. Se prende en el panel (/panel/petra/flags).
INSERT INTO panel.petra_flags (nombre, activo, categoria, descripcion) VALUES
  ('respuesta_si_automatica', FALSE, 'embudo',
   'Responde solo al «Sí, cuéntame» de una oferta (venta, arriendo o crédito) '
   'con los 4 mensajes de siempre y la imagen, y al «Sí, te confirmo» le pide '
   'precio y m2 si faltan. Solo si es el único mensaje y Fabricio no ha '
   'contestado. Le avisa a Fabricio.')
ON CONFLICT (nombre) DO NOTHING;
