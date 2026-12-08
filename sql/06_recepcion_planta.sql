-- ==============================================================================
-- MIGRACIÓN IDEMPOTENTE: MÓDULO DE RECEPCIÓN Y CALIDAD DE PLANTA
-- Archivo: sql/06_recepcion_planta.sql
-- Destino: PostgreSQL 16 (Local localhost:5438 y VPS Producción)
-- Regla: 100% idempotente (CREATE TABLE IF NOT EXISTS / CREATE INDEX IF NOT EXISTS)
-- ==============================================================================

CREATE TABLE IF NOT EXISTS recepcion_producto_maestro (
    id SERIAL PRIMARY KEY,
    nombre VARCHAR(120) NOT NULL UNIQUE,
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    creado_en TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS recepcion_variedad_catalogo (
    id SERIAL PRIMARY KEY,
    producto_maestro_id INTEGER NOT NULL REFERENCES recepcion_producto_maestro(id) ON DELETE CASCADE,
    nombre VARCHAR(120) NOT NULL,
    activo BOOLEAN NOT NULL DEFAULT TRUE,
    CONSTRAINT uq_recepcion_variedad_pm_nombre UNIQUE (producto_maestro_id, nombre)
);

CREATE INDEX IF NOT EXISTS idx_recepcion_variedad_pm
    ON recepcion_variedad_catalogo (producto_maestro_id);

CREATE TABLE IF NOT EXISTS recepcion_parametro_catalogo (
    id SERIAL PRIMARY KEY,
    codigo VARCHAR(60) NOT NULL UNIQUE,
    nombre VARCHAR(140) NOT NULL,
    nombre_corto VARCHAR(60) NOT NULL,
    descripcion VARCHAR(280) NOT NULL DEFAULT '',
    placeholder_obs VARCHAR(180) NOT NULL DEFAULT 'Ej: Detalle de observación o % de incidencia...',
    sugerencias_csv TEXT NOT NULL DEFAULT '',
    es_critico BOOLEAN NOT NULL DEFAULT FALSE,
    orden INTEGER NOT NULL DEFAULT 10,
    activo BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS recepcion_guia (
    id SERIAL PRIMARY KEY,
    codigo_guia VARCHAR(60) NOT NULL UNIQUE,
    numero_factura VARCHAR(140) NOT NULL DEFAULT '',
    fecha_factura VARCHAR(120) NOT NULL DEFAULT '',
    fecha_recepcion DATE NOT NULL DEFAULT CURRENT_DATE,
    semana VARCHAR(10) NOT NULL DEFAULT '',
    usuario_id INTEGER NULL REFERENCES users(id) ON DELETE SET NULL,
    responsable VARCHAR(120) NOT NULL,
    responsable_descargue VARCHAR(120) NOT NULL DEFAULT '',
    producto_maestro VARCHAR(120) NOT NULL,
    modulo_destino VARCHAR(60) NOT NULL DEFAULT '',
    tiene_novedades_descargue BOOLEAN NOT NULL DEFAULT FALSE,
    observaciones_descargue TEXT NOT NULL DEFAULT '',
    observaciones_generales TEXT NOT NULL DEFAULT '',
    estado_flujo VARCHAR(25) NOT NULL DEFAULT 'COMPLETADA',
    total_variedades_evaluadas INTEGER NOT NULL DEFAULT 0,
    total_plantas_recibidas INTEGER NOT NULL DEFAULT 0,
    total_contenedores_recibidos INTEGER NOT NULL DEFAULT 0,
    total_contenedores_muestreados INTEGER NOT NULL DEFAULT 0,
    total_plantas_muestreadas INTEGER NOT NULL DEFAULT 0,
    calificacion_producto_maestro DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    calificacion_ponderada_maestro DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    porcentaje_calidad_maestro DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    estado_calidad_maestro VARCHAR(30) NOT NULL DEFAULT 'MUY_BUENO',
    alerta_empaque_critica BOOLEAN NOT NULL DEFAULT FALSE,
    creado_en TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_recepcion_guia_fecha
    ON recepcion_guia (fecha_recepcion);
CREATE INDEX IF NOT EXISTS idx_recepcion_guia_semana
    ON recepcion_guia (semana);
CREATE INDEX IF NOT EXISTS idx_recepcion_guia_pm
    ON recepcion_guia (producto_maestro);
CREATE INDEX IF NOT EXISTS idx_recepcion_guia_estado
    ON recepcion_guia (estado_flujo);

CREATE TABLE IF NOT EXISTS recepcion_evaluacion_variedad (
    id SERIAL PRIMARY KEY,
    recepcion_id INTEGER NOT NULL REFERENCES recepcion_guia(id) ON DELETE CASCADE,
    variedad VARCHAR(120) NOT NULL,
    tipo_contenedor VARCHAR(20) NOT NULL DEFAULT 'BANDEJA',
    plantas_factura INTEGER NOT NULL DEFAULT 0,
    contenedores_factura INTEGER NOT NULL DEFAULT 0,
    plantas_recibidas INTEGER NOT NULL DEFAULT 0,
    contenedores_recibidos INTEGER NOT NULL DEFAULT 0,
    detalle_lotes_json TEXT NOT NULL DEFAULT '[]',
    plantas_por_contenedor DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    muestreo_diez_porciento_exacto DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    contenedores_a_revisar INTEGER NOT NULL DEFAULT 1,
    plantas_por_contenedor_muestreo INTEGER NOT NULL DEFAULT 15,
    plantas_inicio INTEGER NOT NULL DEFAULT 5,
    plantas_medio INTEGER NOT NULL DEFAULT 5,
    plantas_final INTEGER NOT NULL DEFAULT 5,
    total_plantas_a_revisar INTEGER NOT NULL DEFAULT 15,
    suma_puntos INTEGER NOT NULL DEFAULT 33,
    maximo_puntos INTEGER NOT NULL DEFAULT 33,
    calificacion_variedad DOUBLE PRECISION NOT NULL DEFAULT 3.0,
    porcentaje_calidad DOUBLE PRECISION NOT NULL DEFAULT 100.0,
    estado_calidad VARCHAR(30) NOT NULL DEFAULT 'MUY_BUENO',
    alerta_empaque BOOLEAN NOT NULL DEFAULT FALSE,
    observacion_general_variedad TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_recepcion_eval_recepcion
    ON recepcion_evaluacion_variedad (recepcion_id);
CREATE INDEX IF NOT EXISTS idx_recepcion_eval_variedad
    ON recepcion_evaluacion_variedad (variedad);

CREATE TABLE IF NOT EXISTS recepcion_calificacion_parametro (
    id SERIAL PRIMARY KEY,
    evaluacion_variedad_id INTEGER NOT NULL REFERENCES recepcion_evaluacion_variedad(id) ON DELETE CASCADE,
    codigo_parametro VARCHAR(60) NOT NULL,
    nombre_parametro VARCHAR(140) NOT NULL,
    puntaje SMALLINT NOT NULL DEFAULT 3,
    plantas_afectadas INTEGER NOT NULL DEFAULT 0,
    porcentaje_afectacion DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    foto_path VARCHAR(255) NULL DEFAULT '',
    observacion TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_recepcion_calparam_eval
    ON recepcion_calificacion_parametro (evaluacion_variedad_id);

CREATE TABLE IF NOT EXISTS recepcion_foto_evidencia (
    id SERIAL PRIMARY KEY,
    recepcion_id INTEGER NOT NULL REFERENCES recepcion_guia(id) ON DELETE CASCADE,
    variedad VARCHAR(120) NOT NULL DEFAULT '',
    tipo_foto VARCHAR(20) NOT NULL DEFAULT 'CALIDAD',
    imagen_path VARCHAR(255) NOT NULL DEFAULT '',
    comentario VARCHAR(240) NOT NULL DEFAULT '',
    creado_en TIMESTAMP WITHOUT TIME ZONE DEFAULT CURRENT_TIMESTAMP
);

CREATE INDEX IF NOT EXISTS idx_recepcion_foto_recepcion
    ON recepcion_foto_evidencia (recepcion_id);

CREATE TABLE IF NOT EXISTS recepcion_perfil_usuario (
    id SERIAL PRIMARY KEY,
    user_id INTEGER NOT NULL UNIQUE REFERENCES users(id) ON DELETE CASCADE,
    rol VARCHAR(20) NOT NULL DEFAULT 'CALIDAD'
);
