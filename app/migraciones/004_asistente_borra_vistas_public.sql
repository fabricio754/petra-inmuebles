-- Fase 1, grupo asistente, paso 4: el código ya usa propietarios.asistente_*
-- (PR anterior + candado en tests/test_fronteras.py). Las vistas de
-- compatibilidad en public ya no hacen falta.
DROP VIEW IF EXISTS public.asistente_borradores;
DROP VIEW IF EXISTS public.asistente_guia;
DROP VIEW IF EXISTS public.asistente_ignorados;
