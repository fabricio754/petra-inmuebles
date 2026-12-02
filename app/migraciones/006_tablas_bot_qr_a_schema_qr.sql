-- Fase 1, grupo 3: las 33 tablas del bot QR pasan al schema `qr`. En public
-- queda una vista con el mismo nombre: el código sigue leyendo/escribiendo
-- igual (INSERT/UPDATE/ON CONFLICT/RETURNING/FOR UPDATE andan por la vista).
-- schema.sql ya hace su DDL con petra_ddl() (#686). SET SCHEMA solo cambia
-- metadatos (no copia datos). lock_timeout: si una tabla está ocupada, la
-- migración falla, el savepoint la revierte y se reintenta en el próximo
-- arranque. Idempotente.
SET LOCAL lock_timeout = '10s';
CREATE SCHEMA IF NOT EXISTS qr;
DO $$
DECLARE t TEXT;
BEGIN
  FOREACH t IN ARRAY ARRAY[
    'webhook_queue', 'petra_llm_logs', 'petra_mensajes_vistos', 
    'petra_textos', 'petra_paso_eventos', 'petra_auditoria_eventos', 
    'petra_interesados_qr', 'petra_tool_calls', 'petra_outbound_queue', 
    'petra_oportunidades', 'petra_edificios', 'visitante_contactos', 
    'petra_botones_estacion', 'petra_integracion_errores', 
    'petra_autorizaciones_admin', 'petra_mensajes_pendientes_llm', 
    'petra_conjunto_media', 'petra_agente_link_hits', 'petra_comisiones', 
    'petra_contratos', 'petra_agente_conjuntos', 
    'petra_conversacion_estado', 'petra_mandatos', 
    'petra_consentimientos', 'petra_pagos_arriendo', 
    'petra_remarketing_eventos', 'petra_busquedas', 
    'petra_mensajes_extra', 'petra_postulaciones_arriendo', 
    'petra_ofertas', 'petra_slots_visita', 
    'petra_administraciones_arriendo', 'petra_dashboard_tokens'
  ] LOOP
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'public' AND c.relname = t AND c.relkind = 'r') THEN
      EXECUTE format('ALTER TABLE public.%I SET SCHEMA qr', t);
    END IF;
    IF EXISTS (SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                WHERE n.nspname = 'qr' AND c.relname = t) THEN
      EXECUTE format('CREATE OR REPLACE VIEW public.%I AS SELECT * FROM qr.%I', t, t);
    END IF;
  END LOOP;
END $$;
RESET lock_timeout;
