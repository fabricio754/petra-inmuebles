-- Material de Petra Inmobiliaria sale del repo de Soy Petra (petra-videos)
-- a su repo privado petra-inm. Los archivos se copiaron idénticos (mismas
-- rutas conjuntos/<codigo>/...); acá solo cambia el prefijo de la URL a la
-- ruta pública de la app que los sirve (/inm-media/, ver app/media_inm.py).
-- Idempotente: solo toca URLs que todavía apuntan a petra-videos/conjuntos.
DO $$
BEGIN
  IF to_regclass('qr.petra_conjunto_media') IS NOT NULL THEN
    UPDATE qr.petra_conjunto_media
       SET url = 'https://petra-inmuebles.onrender.com/inm-media/'
                 || substr(url, length('https://raw.githubusercontent.com/fabricio754/petra-videos/videos/') + 1)
     WHERE url LIKE 'https://raw.githubusercontent.com/fabricio754/petra-videos/videos/conjuntos/%';
  END IF;
END $$;
