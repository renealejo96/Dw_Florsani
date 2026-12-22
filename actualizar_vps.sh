#!/usr/bin/env bash
# ==============================================================================
# PROYECTO: ERP Y DATA WAREHOUSE AGRÍCOLA - GRUPO FLORICULTOR FLORSANI
# ARCHIVO: actualizar_vps.sh
# DESCRIPCIÓN: Despliegue seguro en VPS con Paso A (Backup BD + Tag Rollback),
#              Build sin caída, Migraciones SQL idempotentes e Importación de
#              históricos (Riegos Parquet + Clima Supabase) SIN borrar datos.
# ==============================================================================
set -euo pipefail

TS="$(date +%Y%m%d_%H%M%S)"
BACKUP_TAG="backup-prod-${TS}"
BACKUP_DUMP="backups/pre_deploy_${TS}.dump"

# Detectar archivo de entorno activo (.env.production en VPS o .env como fallback)
if [ -f .env.production ]; then
    ENV_FILE=".env.production"
elif [ -f .env ]; then
    ENV_FILE=".env"
else
    echo "❌ No se encontró .env.production ni .env. Abortando para proteger producción."
    exit 1
fi

# Leer parámetros básicos de BD y puerto del ENV_FILE sin ejecutar código arbitrario
_get_env() {
    local key="$1"
    local def="$2"
    local val
    val="$(grep -E "^${key}=" "$ENV_FILE" | tail -n1 | cut -d= -f2- | tr -d '\r' | sed -e 's/^"//' -e 's/"$//' -e "s/^'//" -e "s/'$//")"
    echo "${val:-$def}"
}

PG_USER="$(_get_env POSTGRES_USER postgres)"
PG_DB="$(_get_env POSTGRES_DB florsani)"
APP_PORT="$(_get_env APP_PORT 8095)"

mkdir -p backups uploads

echo "=========================================================================="
echo "🚀 DESPLIEGUE SEGURO FLORSANI ERP EN VPS (Entorno: ${ENV_FILE})"
echo "=========================================================================="

# ------------------------------------------------------------------------------
# PASO A: RESPALDO EN CALIENTE DE POSTGRESQL + TAG DE ROLLBACK ANTES DE TOCAR NADA
# ------------------------------------------------------------------------------
if [ "${SKIP_PASO_A:-0}" != "1" ]; then
    echo ""
    echo "🛡️  [PASO A] Creando punto de restauración antes de actualizar..."
    if [ -d .git ]; then
        git tag -f "$BACKUP_TAG"
        echo "   ✅ Tag de rollback creado: ${BACKUP_TAG} ($(git rev-parse --short HEAD))"
    fi

    if docker ps --format '{{.Names}}' | grep -qx 'dw_florsani_db'; then
        echo "   💾 Generando respaldo completo de PostgreSQL (${PG_DB}) -> ${BACKUP_DUMP}..."
        docker exec dw_florsani_db pg_dump -U "$PG_USER" -Fc "$PG_DB" > "$BACKUP_DUMP"
        if [ ! -s "$BACKUP_DUMP" ]; then
            echo "❌ El respaldo ${BACKUP_DUMP} quedó vacío. Abortando despliegue."
            exit 1
        fi
        echo "   ✅ Respaldo verificado: $(du -h "$BACKUP_DUMP" | cut -f1)"
    else
        echo "   ⚠️  Contenedor dw_florsani_db no estaba iniciado; omitiendo pg_dump previo."
    fi
else
    echo "ℹ️  [PASO A] Omitido por SKIP_PASO_A=1 (respaldo y tag ya realizados)."
fi

# ------------------------------------------------------------------------------
# PASO B: DESCARGA DE GITHUB (main) Y BUILD SIN CAÍDA DE SERVICIO
# ------------------------------------------------------------------------------
echo ""
echo "📥 [PASO B] Descargando últimos cambios desde GitHub (main)..."
if [ -d .git ]; then
    OLD_SCRIPT_HASH="$(sha256sum "$0" 2>/dev/null | awk '{print $1}' || true)"
    git fetch origin main
    git checkout main 2>/dev/null || true
    git reset --hard origin/main
    echo "   ✅ Código en commit: $(git rev-parse --short HEAD) — $(git log -1 --pretty=%s)"
    NEW_SCRIPT_HASH="$(sha256sum "$0" 2>/dev/null | awk '{print $1}' || true)"
    if [ "${REEXEC_DONE:-0}" != "1" ] && [ -n "$OLD_SCRIPT_HASH" ] && [ "$OLD_SCRIPT_HASH" != "$NEW_SCRIPT_HASH" ]; then
        echo "   🔄 actualizar_vps.sh se actualizó en GitHub; continuando con la versión nueva (omitiendo respaldo repetido)..."
        exec env SKIP_PASO_A=1 REEXEC_DONE=1 bash "$0" "$@"
    fi
fi

echo ""
echo "🏗️  [PASO B] Construyendo imágenes Docker (el ERP actual sigue online mientras compila)..."
docker compose --env-file "$ENV_FILE" build

# ------------------------------------------------------------------------------
# PASO C: MIGRACIONES SQL IDEMPOTENTES + LEVANTAR CONTENEDORES + IMPORTACIONES
# ------------------------------------------------------------------------------
echo ""
echo "🗄️  [PASO C] Asegurando PostgreSQL activo y aplicando migraciones SQL idempotentes..."
docker compose --env-file "$ENV_FILE" up -d db
for i in $(seq 1 30); do
    if docker exec dw_florsani_db pg_isready -U "$PG_USER" -d "$PG_DB" >/dev/null 2>&1; then
        break
    fi
    sleep 1
done

for sql_file in \
    sql/06_recepcion_planta.sql \
    sql/07_conductividades_tensiometria.sql \
    sql/08_estacion_meteorologica.sql \
    sql/09_riegos.sql \
    sql/10_logistica_transporte.sql \
    sql/11_recepcion_variedades_alias.sql
do
    if [ -f "$sql_file" ]; then
        echo "   📐 Aplicando ${sql_file}..."
        docker exec -i dw_florsani_db psql -v ON_ERROR_STOP=1 -U "$PG_USER" -d "$PG_DB" < "$sql_file" >/dev/null
    fi
done
echo "   ✅ Migraciones SQL 06..11 aplicadas sin errores."

echo ""
echo "🚀 [PASO C] Levantando aplicación web (puerto ${APP_PORT}) y recolector meteorológico..."
docker compose --env-file "$ENV_FILE" up -d

echo "⏳ Esperando a que dw_florsani_app responda en http://127.0.0.1:${APP_PORT}..."
APP_OK=0
for i in $(seq 1 40); do
    if curl -fsS -o /dev/null "http://127.0.0.1:${APP_PORT}/login" 2>/dev/null || \
       curl -fsS -o /dev/null "http://127.0.0.1:${APP_PORT}/" 2>/dev/null; then
        APP_OK=1
        break
    fi
    sleep 2
done
if [ "$APP_OK" = "1" ]; then
    echo "   ✅ Aplicación web respondiendo correctamente."
else
    echo "   ⚠️  La app tardó más de 80s en responder; revisa: docker logs --tail 80 dw_florsani_app"
fi

echo ""
echo "🔗 Sincronizando esquema (Luces, Tractor, Fumigación real_age), catálogos, fincas, costos y eventos base..."
docker exec -w /app -e PYTHONPATH=/app dw_florsani_app python -c "
from app import create_app
from app.extensions import db
from sqlalchemy import text
app = create_app()
with app.app_context():
    db.create_all()
    try:
        db.session.execute(text('ALTER TABLE fumigation_order_details ALTER COLUMN real_age TYPE VARCHAR(255) USING real_age::varchar'))
        db.session.commit()
        print('   ✅ fumigation_order_details.real_age verificado como VARCHAR(255)')
    except Exception as e:
        db.session.rollback()
        print('   ⚠️  Aviso real_age:', e)
" || true
docker exec -w /app -e PYTHONPATH=/app dw_florsani_app python scripts/migrar_catalogos_a_bd.py || true
docker exec -w /app -e PYTHONPATH=/app dw_florsani_app python scripts/migrar_fincas_y_roles.py || true
docker exec -w /app -e PYTHONPATH=/app dw_florsani_app python scripts/migrar_costos_productos.py || true
docker exec -w /app -e PYTHONPATH=/app dw_florsani_app python scripts/limpiar_eventos_fantasma.py || true

echo ""
echo "💦 Sincronizando histórico oficial de Riegos (mm) desde Parquet (idempotente, preserva FORMULARIO_WEB)..."
docker exec -w /app -e PYTHONPATH=/app dw_florsani_app python scripts/importar_riegos_postgres.py

echo ""
echo "🌦️  Verificando migración histórica climática desde Supabase..."
if docker exec dw_florsani_app sh -c 'test -n "$SUPABASE_URL" && test -n "$SUPABASE_KEY"'; then
    echo "   📡 Credenciales Supabase detectadas -> ejecutando migrar_supabase_a_postgres.py (idempotente)..."
    docker exec -w /app -e PYTHONPATH=/app dw_florsani_app python scripts/migrar_supabase_a_postgres.py || \
        echo "   ⚠️  Aviso: la migración desde Supabase tuvo un error no fatal (el ERP sigue operando normal)."
else
    echo "   ℹ️  SUPABASE_URL / SUPABASE_KEY no configuradas en ${ENV_FILE}; omitiendo carga histórica Supabase."
fi

echo ""
echo "📊 Estado actual de contenedores:"
docker compose --env-file "$ENV_FILE" ps

echo ""
echo "=========================================================================="
echo "🎉 ACTUALIZACIÓN COMPLETADA CON ÉXITO EN TU VPS"
echo "=========================================================================="
echo "   🔹 Web App:             http://127.0.0.1:${APP_PORT}"
echo "   🔹 PostgreSQL:          127.0.0.1:$(_get_env DB_PORT 5438)"
echo "   🔹 Tag de rollback:     ${BACKUP_TAG}"
echo "   🔹 Backup BD previo:    ${BACKUP_DUMP}"
echo ""
echo "   ↩️  Si necesitas volver atrás en cualquier momento:"
echo "      git checkout ${BACKUP_TAG} && docker compose --env-file ${ENV_FILE} up -d --build"
echo "=========================================================================="
