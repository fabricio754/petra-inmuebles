-- 002: tablas del asistente (servicio PROPIETARIOS) salen de schema.sql.
--
-- Mismo DDL que estaba en schema.sql (idempotente: en prod las tablas ya
-- existen y esto no cambia nada). Desde acá, cualquier cambio a estas
-- tablas va en una migración nueva. Paso previo a moverlas al schema
-- `propietarios` (ver docs/plan-separacion-repos.md, fase 1).

CREATE TABLE IF NOT EXISTS asistente_borradores (
  id                     BIGSERIAL PRIMARY KEY,
  telefono               TEXT NOT NULL,          -- propietario
  ultimo_in_id           BIGINT NOT NULL,        -- mensajes.id del último IN cubierto
  version                INT NOT NULL DEFAULT 1, -- 2, 3… = "Otra versión"/correcciones
  entrada                TEXT,                   -- lo que escribió el propietario
  instruccion            TEXT,                   -- corrección/dictado del operador
  accion                 TEXT,                   -- borrador | pregunta | ignorar
  borrador               TEXT,
  estado                 TEXT NOT NULL DEFAULT 'nuevo',
    -- nuevo | enviado_operador | pendiente_ventana | respondido |
    -- reemplazado | no_responder | ignorado | fallo
  operador_ctx_wamid     TEXT,                   -- mensaje con botones
  operador_wamid         TEXT,                   -- mensaje con el borrador
  final_texto            TEXT,                   -- lo que el operador envió de verdad
  final_at               TIMESTAMPTZ,
  similitud              NUMERIC(4,3),
  guia_version           INT,
  modelo                 TEXT,
  input_tokens           INT,
  output_tokens          INT,
  cache_read_tokens      INT,
  cache_write_tokens     INT,
  costo_usd              NUMERIC(10,5) DEFAULT 0,
  costo_aprendizaje_usd  NUMERIC(10,5) DEFAULT 0,
  error                  TEXT,
  creado_en              TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  actualizado_en         TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS asistente_borradores_tel_idx
  ON asistente_borradores (telefono, creado_en DESC);
CREATE INDEX IF NOT EXISTS asistente_borradores_estado_idx
  ON asistente_borradores (estado, creado_en DESC);
-- Rango de mensajes que el operador envió a mano y que ya se usaron para
-- aprender (en un borrador respondido o en una fila accion='manual').
ALTER TABLE asistente_borradores
    ADD COLUMN IF NOT EXISTS primer_out_id BIGINT,
    ADD COLUMN IF NOT EXISTS ultimo_out_id BIGINT;
-- Una vez: completar el rango de los borradores ya respondidos (idempotente).
UPDATE asistente_borradores b
   SET primer_out_id = s.mn, ultimo_out_id = s.mx
  FROM (SELECT b2.id, MIN(m.id) AS mn, MAX(m.id) AS mx
          FROM asistente_borradores b2
          JOIN mensajes m
            ON m.telefono = b2.telefono AND left(m.tipo, 6) = 'kapso_'
           AND m.direccion = 'OUT'
           AND m.payload->'message'->'kapso'->>'origin' = 'business_app'
           AND m.id > b2.ultimo_in_id
           AND m.id < COALESCE((SELECT MIN(i.id) FROM mensajes i
                                 WHERE i.telefono = b2.telefono
                                   AND left(i.tipo, 6) = 'kapso_'
                                   AND i.direccion = 'IN' AND i.id > b2.ultimo_in_id),
                               9223372036854775807)
         WHERE b2.estado = 'respondido' AND b2.primer_out_id IS NULL
         GROUP BY b2.id) s
 WHERE b.id = s.id;

-- Guía de estilo del asistente, versionada.
-- La vigente es la última con deshecha = FALSE. Se edita sola (viñeta por viñeta) cuando el
-- operador corrige algo que es regla general; "deshaz" marca la vigente como
-- deshecha y vuelve a la anterior.
CREATE TABLE IF NOT EXISTS asistente_guia (
  version    SERIAL PRIMARY KEY,
  texto      TEXT NOT NULL,
  origen     TEXT NOT NULL DEFAULT 'inicial',  -- inicial | aprendizaje
  cambio     TEXT,                             -- resumen del cambio (1 línea)
  deshecha   BOOLEAN NOT NULL DEFAULT FALSE,   -- TRUE = el operador dijo "deshaz"
  creado_en  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- Teléfonos que el asistente ignora por completo (comando "ignora <número>"
-- del operador): sin borradores, sin usarlos como ejemplo, sin aprender.
CREATE TABLE IF NOT EXISTS asistente_ignorados (
  telefono   TEXT PRIMARY KEY,                 -- E.164 sin + (ej. 573001112233)
  creado_en  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
