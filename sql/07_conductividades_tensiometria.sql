-- ============================================================================
-- 07_conductividades_tensiometria.sql
-- Módulo: Suelo & Riego — Conductividades (CE, pH, NHO2, NHO3) y Tensiometría
-- 100% Idempotente (CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT EXISTS)
-- ============================================================================

CREATE TABLE IF NOT EXISTS suelo_ideal_conductividad (
    id SERIAL PRIMARY KEY,
    producto_maestro VARCHAR(100) NOT NULL,
    variedad VARCHAR(120) NULL,
    tipo_muestra VARCHAR(30) NOT NULL DEFAULT 'TODOS',
    edad_min INTEGER NULL,
    edad_max INTEGER NULL,
    ce_min DOUBLE PRECISION NULL,
    ce_max DOUBLE PRECISION NULL,
    ph_min DOUBLE PRECISION NULL,
    ph_max DOUBLE PRECISION NULL,
    nho2_min DOUBLE PRECISION NULL,
    nho2_max DOUBLE PRECISION NULL,
    nho3_min DOUBLE PRECISION NULL,
    nho3_max DOUBLE PRECISION NULL,
    observaciones TEXT NULL,
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

ALTER TABLE suelo_ideal_conductividad
    ADD COLUMN IF NOT EXISTS variedad VARCHAR(120) NULL;

CREATE INDEX IF NOT EXISTS idx_suelo_ideal_pm_muestra
    ON suelo_ideal_conductividad (producto_maestro, tipo_muestra);

CREATE TABLE IF NOT EXISTS suelo_ideal_tensiometro (
    id SERIAL PRIMARY KEY,
    profundidad_cm INTEGER NOT NULL UNIQUE,
    etiqueta VARCHAR(40) NOT NULL,
    tension_min DOUBLE PRECISION NOT NULL,
    tension_max DOUBLE PRECISION NOT NULL,
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS suelo_lectura_conductividad (
    id SERIAL PRIMARY KEY,
    id_finca INTEGER NOT NULL DEFAULT 1,
    fecha DATE NOT NULL,
    semana VARCHAR(10) NOT NULL,
    anio INTEGER NOT NULL,
    semana_num INTEGER NOT NULL,
    codigo_bloque VARCHAR(40) NOT NULL,
    zona VARCHAR(80) NOT NULL DEFAULT '',
    producto_maestro VARCHAR(100) NOT NULL,
    variedad VARCHAR(120) NOT NULL DEFAULT '',
    edad_semanas INTEGER NULL,
    tipo_muestra VARCHAR(30) NOT NULL DEFAULT 'SONDA',
    punto_muestreo VARCHAR(60) NULL,
    ce DOUBLE PRECISION NULL,
    ce_inicio DOUBLE PRECISION NULL,
    ce_medio DOUBLE PRECISION NULL,
    ce_final DOUBLE PRECISION NULL,
    ph DOUBLE PRECISION NULL,
    ph_inicio DOUBLE PRECISION NULL,
    ph_medio DOUBLE PRECISION NULL,
    ph_final DOUBLE PRECISION NULL,
    nho2 DOUBLE PRECISION NULL,
    nho3 DOUBLE PRECISION NULL,
    aforo DOUBLE PRECISION NULL,
    tipo_gotero VARCHAR(40) NULL,
    foto_path VARCHAR(300) NULL,
    observaciones TEXT NULL,
    responsable VARCHAR(120) NOT NULL DEFAULT '',
    user_id INTEGER NULL,
    origen VARCHAR(30) NOT NULL DEFAULT 'CAMPO',
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS ce_inicio DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS ce_medio DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS ce_final DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS ph_inicio DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS ph_medio DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS ph_final DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS aforo DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_conductividad
    ADD COLUMN IF NOT EXISTS tipo_gotero VARCHAR(40) NULL;

CREATE INDEX IF NOT EXISTS idx_suelo_cond_semana_finca
    ON suelo_lectura_conductividad (semana, id_finca);
CREATE INDEX IF NOT EXISTS idx_suelo_cond_pm_semana
    ON suelo_lectura_conductividad (producto_maestro, semana);
CREATE INDEX IF NOT EXISTS idx_suelo_cond_bloque_fecha
    ON suelo_lectura_conductividad (codigo_bloque, fecha);
CREATE INDEX IF NOT EXISTS idx_suelo_cond_edad
    ON suelo_lectura_conductividad (edad_semanas);
CREATE INDEX IF NOT EXISTS idx_suelo_cond_muestra
    ON suelo_lectura_conductividad (tipo_muestra);

CREATE TABLE IF NOT EXISTS suelo_lectura_tensiometro (
    id SERIAL PRIMARY KEY,
    id_finca INTEGER NOT NULL DEFAULT 1,
    fecha DATE NOT NULL,
    semana VARCHAR(10) NOT NULL,
    anio INTEGER NOT NULL,
    semana_num INTEGER NOT NULL,
    codigo_bloque VARCHAR(40) NOT NULL,
    zona VARCHAR(80) NOT NULL DEFAULT '',
    producto_maestro VARCHAR(100) NOT NULL,
    variedad VARCHAR(120) NOT NULL DEFAULT '',
    edad_semanas INTEGER NULL,
    profundidad_cm INTEGER NOT NULL DEFAULT 15,
    ubicacion_punto VARCHAR(60) NULL,
    tension_kpa DOUBLE PRECISION NOT NULL,
    estado_humedad VARCHAR(30) NULL,
    dpv_kpa DOUBLE PRECISION NULL,
    precipitacion_mm DOUBLE PRECISION NULL,
    foto_path VARCHAR(300) NULL,
    observaciones TEXT NULL,
    responsable VARCHAR(120) NOT NULL DEFAULT '',
    user_id INTEGER NULL,
    origen VARCHAR(30) NOT NULL DEFAULT 'CAMPO',
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

ALTER TABLE suelo_lectura_tensiometro
    ADD COLUMN IF NOT EXISTS dpv_kpa DOUBLE PRECISION NULL;
ALTER TABLE suelo_lectura_tensiometro
    ADD COLUMN IF NOT EXISTS precipitacion_mm DOUBLE PRECISION NULL;

CREATE INDEX IF NOT EXISTS idx_suelo_tens_semana_finca
    ON suelo_lectura_tensiometro (semana, id_finca);
CREATE INDEX IF NOT EXISTS idx_suelo_tens_pm_semana
    ON suelo_lectura_tensiometro (producto_maestro, semana);
CREATE INDEX IF NOT EXISTS idx_suelo_tens_bloque_fecha
    ON suelo_lectura_tensiometro (codigo_bloque, fecha);
CREATE INDEX IF NOT EXISTS idx_suelo_tens_prof
    ON suelo_lectura_tensiometro (profundidad_cm);

CREATE TABLE IF NOT EXISTS suelo_hoja_evidencia (
    id SERIAL PRIMARY KEY,
    id_finca INTEGER NOT NULL DEFAULT 1,
    fecha DATE NOT NULL,
    semana VARCHAR(10) NOT NULL,
    tipo_muestra VARCHAR(30) NOT NULL DEFAULT 'SONDA',
    zona VARCHAR(80) NOT NULL DEFAULT '',
    bloques_ref VARCHAR(200) NOT NULL DEFAULT '',
    observaciones TEXT NULL,
    foto_path VARCHAR(300) NOT NULL,
    responsable VARCHAR(120) NOT NULL DEFAULT '',
    user_id INTEGER NULL,
    created_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_suelo_hoja_sem_tipo
    ON suelo_hoja_evidencia (semana, tipo_muestra);
CREATE INDEX IF NOT EXISTS idx_suelo_hoja_fecha
    ON suelo_hoja_evidencia (fecha DESC);
