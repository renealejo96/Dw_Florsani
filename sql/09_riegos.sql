-- =============================================================================
-- 09_riegos.sql
-- Módulo de Registro y Cálculo de Riegos en mm (L/m²) — Suelo & Riego
-- Totalmente idempotente (ejecutable múltiples veces en local y VPS).
-- =============================================================================

CREATE TABLE IF NOT EXISTS riego_bloques_catalogo (
    bloque          VARCHAR(30) PRIMARY KEY,
    zona            VARCHAR(60) NOT NULL DEFAULT 'SIN ZONA',
    cultivo         VARCHAR(80) NOT NULL DEFAULT 'SIN CULTIVO',
    camas_activas   NUMERIC(10, 4) NOT NULL DEFAULT 0,
    es_modelo       BOOLEAN NOT NULL DEFAULT FALSE,
    semana_ref      INTEGER NOT NULL DEFAULT 2649,
    updated_at      TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS riego_clima_diario (
    semana              INTEGER NOT NULL,
    dia                 VARCHAR(15) NOT NULL,
    orden_dia           SMALLINT NOT NULL DEFAULT 0,
    fecha               DATE,
    precipitacion_mm    NUMERIC(10, 4) NOT NULL DEFAULT 0,
    evaporacion_mm      NUMERIC(10, 4) NOT NULL DEFAULT 0,
    PRIMARY KEY (semana, dia)
);

CREATE INDEX IF NOT EXISTS idx_riego_clima_fecha ON riego_clima_diario(fecha);

CREATE TABLE IF NOT EXISTS riego_diario (
    id                  BIGSERIAL PRIMARY KEY,
    finca               VARCHAR(40) NOT NULL DEFAULT 'PYGAN',
    semana              INTEGER NOT NULL,
    fecha               DATE,
    zona                VARCHAR(60) NOT NULL DEFAULT 'SIN ZONA',
    bloque              VARCHAR(30) NOT NULL,
    cultivo             VARCHAR(80) NOT NULL DEFAULT 'SIN CULTIVO',
    dia                 VARCHAR(15) NOT NULL,
    orden_dia           SMALLINT NOT NULL DEFAULT 0,
    veces_caminos       NUMERIC(10, 3) NOT NULL DEFAULT 0,
    min_goteo           NUMERIC(10, 3) NOT NULL DEFAULT 0,
    tipo_riego          VARCHAR(25) NOT NULL DEFAULT 'SOLO_AGUA',
    precipitacion_mm    NUMERIC(10, 4) NOT NULL DEFAULT 0,
    riego_caminos_mm    NUMERIC(10, 6) NOT NULL DEFAULT 0,
    riego_goteo_mm      NUMERIC(10, 6) NOT NULL DEFAULT 0,
    evaporacion_mm      NUMERIC(10, 4) NOT NULL DEFAULT 0,
    aporte_total_mm     NUMERIC(10, 6) NOT NULL DEFAULT 0,
    balance_mm          NUMERIC(10, 6) NOT NULL DEFAULT 0,
    observaciones       TEXT,
    origen              VARCHAR(30) NOT NULL DEFAULT 'HISTORICO_EXCEL',
    usuario             VARCHAR(80),
    updated_at          TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uq_riego_diario_sem_blq_dia UNIQUE (semana, bloque, dia)
);

ALTER TABLE riego_diario ADD COLUMN IF NOT EXISTS fecha DATE;
ALTER TABLE riego_diario ADD COLUMN IF NOT EXISTS tipo_riego VARCHAR(25) NOT NULL DEFAULT 'SOLO_AGUA';
ALTER TABLE riego_diario ADD COLUMN IF NOT EXISTS observaciones TEXT;
ALTER TABLE riego_diario ADD COLUMN IF NOT EXISTS usuario VARCHAR(80);

CREATE INDEX IF NOT EXISTS idx_riego_diario_sem_blq ON riego_diario(semana, bloque);
CREATE INDEX IF NOT EXISTS idx_riego_diario_fecha_blq ON riego_diario(fecha, bloque);
CREATE INDEX IF NOT EXISTS idx_riego_diario_blq ON riego_diario(bloque);
CREATE INDEX IF NOT EXISTS idx_riego_diario_zona ON riego_diario(zona);
CREATE INDEX IF NOT EXISTS idx_riego_diario_cultivo ON riego_diario(cultivo);
CREATE INDEX IF NOT EXISTS idx_riego_diario_origen ON riego_diario(origen);

CREATE TABLE IF NOT EXISTS riego_ciclos_finca (
    id_ciclo                VARCHAR(60) PRIMARY KEY,
    bloque                  VARCHAR(30) NOT NULL,
    zona                    VARCHAR(60) NOT NULL DEFAULT 'SIN ZONA',
    tipo_bloque             VARCHAR(30) NOT NULL DEFAULT 'bq_normal',
    anio_inicio             INTEGER NOT NULL,
    num_ciclo_anio          INTEGER NOT NULL DEFAULT 1,
    ciclo_corto             VARCHAR(60) NOT NULL,
    etiqueta_ciclo          VARCHAR(220) NOT NULL,
    rango_semanas           VARCHAR(80) NOT NULL,
    tipo_evento             VARCHAR(60) NOT NULL,
    cultivo_ciclo           VARCHAR(80) NOT NULL,
    sem_inicio              INTEGER NOT NULL,
    sem_fin_siembra_poda    INTEGER,
    sem_primera_cosecha     INTEGER,
    sem_ultima_cosecha      INTEGER,
    sem_fin_ciclo           INTEGER NOT NULL,
    total_semanas_ciclo     INTEGER NOT NULL DEFAULT 0,
    tallos_cosechados       INTEGER NOT NULL DEFAULT 0,
    plantas_tpsr            INTEGER NOT NULL DEFAULT 0,
    estado_ciclo            VARCHAR(40) NOT NULL DEFAULT 'Abierto',
    orden_ciclo             INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_riego_ciclos_blq ON riego_ciclos_finca(bloque);
CREATE INDEX IF NOT EXISTS idx_riego_ciclos_cultivo ON riego_ciclos_finca(cultivo_ciclo);
CREATE INDEX IF NOT EXISTS idx_riego_ciclos_tipo ON riego_ciclos_finca(tipo_bloque);

CREATE TABLE IF NOT EXISTS riego_ciclos_semanal (
    id_ciclo                VARCHAR(60) NOT NULL,
    bloque                  VARCHAR(30) NOT NULL,
    semana                  INTEGER NOT NULL,
    bloque_semana           VARCHAR(40) NOT NULL,
    num_semana_ciclo        INTEGER NOT NULL,
    semana_ciclo_txt        VARCHAR(20) NOT NULL,
    detalle_semana_ciclo    VARCHAR(50) NOT NULL,
    etapa_semana            VARCHAR(50) NOT NULL,
    tallos_semana           INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (id_ciclo, num_semana_ciclo)
);

CREATE INDEX IF NOT EXISTS idx_riego_csem_id ON riego_ciclos_semanal(id_ciclo);
CREATE INDEX IF NOT EXISTS idx_riego_csem_blq_sem ON riego_ciclos_semanal(bloque, semana);
