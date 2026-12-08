-- ============================================================================
-- 08_estacion_meteorologica.sql
-- Módulo: Estación Meteorológica (PostgreSQL Nativo) + Acumulado Semanal
-- Reemplaza Supabase con tablas nativas en la BD del ERP (florsani).
-- 100% Idempotente (CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT EXISTS)
-- ============================================================================

-- 1. Lecturas crudas cada ~5 min de las estaciones WeatherLink
CREATE TABLE IF NOT EXISTS weather_readings (
    id BIGSERIAL PRIMARY KEY,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    station_key VARCHAR(30) NOT NULL,
    station_name VARCHAR(80) NOT NULL,
    station_id VARCHAR(40) NULL,
    event_time TIMESTAMPTZ NOT NULL,
    temp_celsius DOUBLE PRECISION NULL,
    temp_fahrenheit DOUBLE PRECISION NULL,
    humidity DOUBLE PRECISION NULL,
    vpd_kpa DOUBLE PRECISION NULL,
    dew_point DOUBLE PRECISION NULL,
    rain_mm DOUBLE PRECISION NULL,
    rain_field VARCHAR(60) NULL,
    solar_radiation DOUBLE PRECISION NULL,
    uv_index DOUBLE PRECISION NULL,
    wind_speed DOUBLE PRECISION NULL,
    wind_dir DOUBLE PRECISION NULL,
    rain_rate_mm_h DOUBLE PRECISION NULL,
    rain_daily_mm DOUBLE PRECISION NULL,
    rain_last_15_min_mm DOUBLE PRECISION NULL,
    is_raining BOOLEAN NOT NULL DEFAULT FALSE,
    et_day_mm DOUBLE PRECISION NULL,
    CONSTRAINT uq_weather_readings_station_time UNIQUE (station_key, event_time)
);

ALTER TABLE weather_readings
    ADD COLUMN IF NOT EXISTS et_day_mm DOUBLE PRECISION NULL;

CREATE INDEX IF NOT EXISTS idx_weather_readings_station_time
    ON weather_readings (station_key, event_time DESC);
CREATE INDEX IF NOT EXISTS idx_weather_readings_event_time
    ON weather_readings (event_time DESC);

-- 2. Eventos de lluvia detectados por estación
CREATE TABLE IF NOT EXISTS rain_events (
    id BIGSERIAL PRIMARY KEY,
    station_key VARCHAR(30) NOT NULL,
    station_name VARCHAR(80) NOT NULL,
    event_start TIMESTAMPTZ NOT NULL,
    event_end TIMESTAMPTZ NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    rain_at_start DOUBLE PRECISION NULL,
    rain_at_end DOUBLE PRECISION NULL,
    rain_accumulated DOUBLE PRECISION NULL,
    max_intensity DOUBLE PRECISION NULL,
    duration_minutes INTEGER NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_rain_events_station_start UNIQUE (station_key, event_start)
);

CREATE INDEX IF NOT EXISTS idx_rain_events_station_start
    ON rain_events (station_key, event_start DESC);
CREATE INDEX IF NOT EXISTS idx_rain_events_active
    ON rain_events (is_active) WHERE is_active = TRUE;

-- 3. Vista de última lectura por estación (equivalente a latest_readings de Supabase)
CREATE OR REPLACE VIEW latest_readings AS
SELECT DISTINCT ON (station_key)
    station_key,
    station_name,
    station_id,
    event_time,
    temp_celsius,
    temp_fahrenheit,
    humidity,
    vpd_kpa,
    dew_point,
    rain_mm,
    rain_rate_mm_h,
    rain_daily_mm,
    rain_last_15_min_mm,
    is_raining,
    solar_radiation,
    uv_index,
    wind_speed,
    wind_dir,
    created_at,
    et_day_mm
FROM weather_readings
ORDER BY station_key, event_time DESC;

-- 4. Resumen semanal consolidado (para Dashboard de Conductividades y Tensiometría)
CREATE TABLE IF NOT EXISTS clima_resumen_semanal (
    id SERIAL PRIMARY KEY,
    station_key VARCHAR(30) NOT NULL DEFAULT 'finca1',
    id_finca INTEGER NOT NULL DEFAULT 1,
    semana VARCHAR(10) NOT NULL,
    anio INTEGER NOT NULL,
    semana_num INTEGER NOT NULL,
    lluvia_mm DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    temp_prom_c DOUBLE PRECISION NULL,
    humedad_prom DOUBLE PRECISION NULL,
    dpv_prom_kpa DOUBLE PRECISION NULL,
    viento_prom_kmh DOUBLE PRECISION NULL,
    radiacion_prom DOUBLE PRECISION NULL,
    et_prom_mm DOUBLE PRECISION NULL,
    fuente VARCHAR(30) NOT NULL DEFAULT 'WEATHERLINK',
    updated_at TIMESTAMP WITHOUT TIME ZONE NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_clima_resumen_station_semana UNIQUE (station_key, semana)
);

ALTER TABLE clima_resumen_semanal
    ADD COLUMN IF NOT EXISTS et_prom_mm DOUBLE PRECISION NULL;

CREATE INDEX IF NOT EXISTS idx_clima_resumen_finca_semana
    ON clima_resumen_semanal (id_finca, semana);
CREATE INDEX IF NOT EXISTS idx_clima_resumen_semana
    ON clima_resumen_semanal (semana);
