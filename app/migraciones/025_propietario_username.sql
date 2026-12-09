-- Usuario de WhatsApp del propietario (sin @) cuando el aviso no trae número.
SET LOCAL lock_timeout = '10s';
ALTER TABLE inmuebles_visitante ADD COLUMN IF NOT EXISTS propietario_username TEXT;
