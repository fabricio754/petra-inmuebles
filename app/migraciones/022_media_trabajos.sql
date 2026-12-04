-- Trabajos de agregar_media que corren en segundo plano (videos grandes que
-- hay que comprimir o partir). El MCP devuelve el id y estado_media lo lee.
CREATE TABLE IF NOT EXISTS qr.media_trabajos (
  id            SERIAL PRIMARY KEY,
  estado        TEXT NOT NULL DEFAULT 'procesando'
                CHECK (estado IN ('procesando', 'ok', 'error')),
  codigo_conjunto TEXT NOT NULL,
  source_url    TEXT,
  resultado     JSONB,
  error         TEXT,
  created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
  updated_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
