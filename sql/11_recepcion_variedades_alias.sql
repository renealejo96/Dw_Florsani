-- ============================================================================
-- Migración 11 (Idempotente): Variedades Provisionales (Ensayo) y Alias
-- para el módulo de Recepción de Planta / Calidad de Planta.
-- ============================================================================

ALTER TABLE recepcion_variedad_catalogo
    ADD COLUMN IF NOT EXISTS es_provisional BOOLEAN NOT NULL DEFAULT FALSE;

ALTER TABLE recepcion_variedad_catalogo
    ADD COLUMN IF NOT EXISTS creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP;

CREATE INDEX IF NOT EXISTS idx_recepcion_variedad_provisional
    ON recepcion_variedad_catalogo (es_provisional)
    WHERE es_provisional = TRUE;

CREATE TABLE IF NOT EXISTS recepcion_variedad_alias (
    id SERIAL PRIMARY KEY,
    alias_nombre VARCHAR(140) NOT NULL,
    variedad_oficial_id INTEGER NOT NULL
        REFERENCES recepcion_variedad_catalogo(id) ON DELETE CASCADE,
    producto_maestro_nombre VARCHAR(120) NOT NULL DEFAULT '',
    variedad_oficial_nombre VARCHAR(120) NOT NULL DEFAULT '',
    creado_por VARCHAR(120) NOT NULL DEFAULT '',
    creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_recepcion_variedad_alias_nombre UNIQUE (alias_nombre)
);

CREATE INDEX IF NOT EXISTS idx_recepcion_alias_oficial
    ON recepcion_variedad_alias (variedad_oficial_id);
