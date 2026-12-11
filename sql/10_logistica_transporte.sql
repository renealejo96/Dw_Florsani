-- =============================================================================
-- 10_logistica_transporte.sql
-- Módulo 12: Logística y Transporte (Registradora de Viajes de Carretas y m³)
-- Totalmente idempotente (ejecutable múltiples veces en local y VPS).
-- =============================================================================

CREATE TABLE IF NOT EXISTS logistica_carreta_capacidad (
    id          SERIAL PRIMARY KEY,
    carreta     VARCHAR(15) NOT NULL,
    capacidad   VARCHAR(10) NOT NULL,
    alto_m      NUMERIC(8, 3) NOT NULL,
    largo_m     NUMERIC(8, 3) NOT NULL,
    ancho_m     NUMERIC(8, 3) NOT NULL,
    volumen_m3  NUMERIC(10, 4) NOT NULL,
    activo      BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at  TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_logistica_carreta_cap UNIQUE (carreta, capacidad)
);

CREATE TABLE IF NOT EXISTS logistica_viaje (
    id                  BIGSERIAL PRIMARY KEY,
    id_finca            INTEGER NOT NULL DEFAULT 1,
    fecha               DATE NOT NULL,
    hora                TIME WITHOUT TIME ZONE,
    semana              VARCHAR(10) NOT NULL,
    anio                INTEGER NOT NULL,
    semana_num          INTEGER NOT NULL,
    carreta             VARCHAR(15) NOT NULL,
    capacidad           VARCHAR(10) NOT NULL,
    alto_m              NUMERIC(8, 3) NOT NULL,
    largo_m             NUMERIC(8, 3) NOT NULL,
    ancho_m             NUMERIC(8, 3) NOT NULL,
    volumen_m3          NUMERIC(10, 4) NOT NULL,
    tipo_material       VARCHAR(150) NOT NULL,
    tractorista_user_id INTEGER,
    tractorista_nombre  VARCHAR(150) NOT NULL,
    zona_origen         VARCHAR(80),
    bloques             VARCHAR(300) NOT NULL DEFAULT '',
    observaciones       TEXT,
    registrado_por      VARCHAR(80),
    created_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_logistica_viaje_fecha ON logistica_viaje(fecha DESC);
CREATE INDEX IF NOT EXISTS idx_logistica_viaje_semana ON logistica_viaje(semana);
CREATE INDEX IF NOT EXISTS idx_logistica_viaje_carreta ON logistica_viaje(carreta);
CREATE INDEX IF NOT EXISTS idx_logistica_viaje_material ON logistica_viaje(tipo_material);
CREATE INDEX IF NOT EXISTS idx_logistica_viaje_tractorista ON logistica_viaje(tractorista_user_id);

ALTER TABLE logistica_viaje ALTER COLUMN tipo_material TYPE VARCHAR(150);
ALTER TABLE logistica_viaje ADD COLUMN IF NOT EXISTS bloques VARCHAR(300) NOT NULL DEFAULT '';

-- Catálogo oficial de Carretas (0, 1, 2, 3, 4, 5) × Capacidades (3/3, 2/3, 1/3)
INSERT INTO logistica_carreta_capacidad (carreta, capacidad, alto_m, largo_m, ancho_m, volumen_m3, activo)
VALUES
    ('1', '3/3', 1.42, 3.38, 1.24, ROUND(1.42 * 3.38 * 1.24, 4), TRUE),
    ('1', '2/3', 0.98, 3.38, 1.24, ROUND(0.98 * 3.38 * 1.24, 4), TRUE),
    ('1', '1/3', 0.41, 3.38, 1.24, ROUND(0.41 * 3.38 * 1.24, 4), TRUE),
    ('2', '3/3', 1.42, 3.39, 1.24, ROUND(1.42 * 3.39 * 1.24, 4), TRUE),
    ('2', '2/3', 0.98, 3.39, 1.24, ROUND(0.98 * 3.39 * 1.24, 4), TRUE),
    ('2', '1/3', 0.41, 3.39, 1.24, ROUND(0.41 * 3.39 * 1.24, 4), TRUE),
    ('3', '3/3', 1.44, 3.38, 1.25, ROUND(1.44 * 3.38 * 1.25, 4), TRUE),
    ('3', '2/3', 0.95, 3.38, 1.25, ROUND(0.95 * 3.38 * 1.25, 4), TRUE),
    ('3', '1/3', 0.40, 3.38, 1.25, ROUND(0.40 * 3.38 * 1.25, 4), TRUE),
    ('4', '3/3', 1.44, 3.38, 1.25, ROUND(1.44 * 3.38 * 1.25, 4), TRUE),
    ('4', '2/3', 0.93, 3.38, 1.25, ROUND(0.93 * 3.38 * 1.25, 4), TRUE),
    ('4', '1/3', 0.40, 3.38, 1.25, ROUND(0.40 * 3.38 * 1.25, 4), TRUE),
    ('5', '3/3', 1.46, 3.40, 1.26, ROUND(1.46 * 3.40 * 1.26, 4), TRUE),
    ('5', '2/3', 0.95, 3.40, 1.26, ROUND(0.95 * 3.40 * 1.26, 4), TRUE),
    ('5', '1/3', 0.38, 3.40, 1.26, ROUND(0.38 * 3.40 * 1.26, 4), TRUE),
    ('0', '3/3', 1.00, 2.44, 1.90, ROUND(1.00 * 2.44 * 1.90, 4), TRUE),
    ('0', '2/3', 0.66, 2.44, 1.90, ROUND(0.66 * 2.44 * 1.90, 4), TRUE),
    ('0', '1/3', 0.33, 2.44, 1.90, ROUND(0.33 * 2.44 * 1.90, 4), TRUE),
    ('CAMION', '3/3', 1.50, 4.00, 2.10, ROUND(1.50 * 4.00 * 2.10, 4), TRUE),
    ('CAMION', '2/3', 1.00, 4.00, 2.10, ROUND(1.00 * 4.00 * 2.10, 4), TRUE),
    ('CAMION', '1/3', 0.50, 4.00, 2.10, ROUND(0.50 * 4.00 * 2.10, 4), TRUE)
ON CONFLICT (carreta, capacidad) DO UPDATE SET
    alto_m     = EXCLUDED.alto_m,
    largo_m    = EXCLUDED.largo_m,
    ancho_m    = EXCLUDED.ancho_m,
    volumen_m3 = EXCLUDED.volumen_m3,
    activo     = TRUE,
    updated_at = CURRENT_TIMESTAMP;
