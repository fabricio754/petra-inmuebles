-- Cola de trabajos del asistente de borradores (petra-propietarios).
-- El servidor deja tareas aquí, dispara una rutina de Claude, la rutina las
-- toma por HTTP y devuelve el resultado. Permisos: petra_permisos() da a
-- petra_prop SELECT/INSERT/UPDATE/DELETE en la tabla y USAGE en la secuencia
-- (es del schema propietarios); el pre-deploy la corre después de migrar.
SET LOCAL lock_timeout = '10s';

CREATE TABLE IF NOT EXISTS propietarios.asistente_trabajos (
  id             BIGSERIAL PRIMARY KEY,
  tipo           TEXT NOT NULL CHECK (tipo IN ('borrador', 'aprender')),
  prioridad      SMALLINT NOT NULL DEFAULT 1,   -- 0 = aprender (va primero), 1 = borrador
  borrador_id    BIGINT,                        -- propietarios.asistente_borradores.id (sin FK)
  pedido         JSONB NOT NULL,                -- instrucciones + contenido + esquema de respuesta
  estado         TEXT NOT NULL DEFAULT 'pendiente'
                 CHECK (estado IN ('pendiente', 'tomado', 'listo', 'fallo')),
  intentos       INT NOT NULL DEFAULT 0,
  tomado_en      TIMESTAMPTZ,
  resultado      JSONB,
  error          TEXT,
  creado_en      TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  actualizado_en TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS asistente_trabajos_cola_idx
  ON propietarios.asistente_trabajos (prioridad, id)
  WHERE estado IN ('pendiente', 'tomado');
CREATE INDEX IF NOT EXISTS asistente_trabajos_borrador_idx
  ON propietarios.asistente_trabajos (borrador_id);
