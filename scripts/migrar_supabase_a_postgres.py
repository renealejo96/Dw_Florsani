#!/usr/bin/env python3
"""
Migrador idempotente: Supabase -> PostgreSQL local / VPS (BD florsani)
- Descarga mediante paginación por cursor (id > last_id) todas las filas de:
    1) weather_readings (lecturas cada ~5 min)
    2) rain_events (eventos de lluvia)
- Inserta con ON CONFLICT (100% seguro de re-ejecutar cuantas veces se desee).
- Recalcula automáticamente `clima_resumen_semanal` en hora local Ecuador (UTC-5)
  para alimentar las barras de precipitación del Dashboard de Conductividades y Tensiometría.

Uso:
    .venv/bin/python scripts/migrar_supabase_a_postgres.py
"""
import os
import sys
import time
from datetime import datetime

import psycopg2
from psycopg2.extras import execute_values
import requests
from dotenv import load_dotenv

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
load_dotenv(os.path.join(BASE_DIR, '.env'))

STATION_TO_FINCA = {
    'finca1': 1,  # Pyganflor
    'finca2': 3,  # Urcuquí
    'finca3': 2,  # Malchinguí
}


def get_env_required(name):
    val = (os.getenv(name) or '').strip()
    if not val:
        print(f'❌ Falta la variable de entorno {name} en .env')
        sys.exit(1)
    return val


def ensure_schema(conn):
    sql_path = os.path.join(BASE_DIR, 'sql', '08_estacion_meteorologica.sql')
    with open(sql_path, 'r', encoding='utf-8') as f:
        sql = f.read()
    with conn.cursor() as cur:
        cur.execute(sql)
    conn.commit()


def fetch_paginated(session, sb_url, table, page_size=1000):
    """Descarga todas las filas de una tabla de Supabase usando cursor sobre `id`."""
    last_id = 0
    total = 0
    while True:
        params = {
            'select': '*',
            'id': f'gt.{last_id}',
            'order': 'id.asc',
            'limit': str(page_size),
        }
        url = f'{sb_url}/rest/v1/{table}'
        for attempt in range(1, 4):
            try:
                resp = session.get(url, params=params, timeout=30)
                resp.raise_for_status()
                rows = resp.json()
                break
            except Exception as e:
                if attempt == 3:
                    raise
                print(f'⚠️ Reintento {attempt}/3 en {table} (id>{last_id}): {e}')
                time.sleep(1.5 * attempt)

        if not rows:
            break

        total += len(rows)
        last_id = rows[-1]['id']
        yield rows, total
        if len(rows) < page_size:
            break


def migrar_weather_readings(session, sb_url, conn):
    print('\n📡 Migrando `weather_readings` desde Supabase -> PostgreSQL...')
    t0 = time.time()
    insert_sql = """
        INSERT INTO weather_readings (
            created_at, station_key, station_name, station_id, event_time,
            temp_celsius, temp_fahrenheit, humidity, vpd_kpa, dew_point,
            rain_mm, rain_field, solar_radiation, uv_index, wind_speed, wind_dir,
            rain_rate_mm_h, rain_daily_mm, rain_last_15_min_mm, is_raining
        ) VALUES %s
        ON CONFLICT (station_key, event_time) DO NOTHING
    """
    descargadas = 0
    with conn.cursor() as cur:
        for batch, total in fetch_paginated(session, sb_url, 'weather_readings', page_size=1000):
            values = [
                (
                    r.get('created_at') or r.get('event_time'),
                    r.get('station_key'),
                    r.get('station_name') or r.get('station_key'),
                    str(r.get('station_id')) if r.get('station_id') is not None else None,
                    r.get('event_time'),
                    r.get('temp_celsius'),
                    r.get('temp_fahrenheit'),
                    r.get('humidity'),
                    r.get('vpd_kpa'),
                    r.get('dew_point'),
                    r.get('rain_mm'),
                    r.get('rain_field'),
                    r.get('solar_radiation'),
                    r.get('uv_index'),
                    r.get('wind_speed'),
                    r.get('wind_dir'),
                    r.get('rain_rate_mm_h'),
                    r.get('rain_daily_mm'),
                    r.get('rain_last_15_min_mm'),
                    bool(r.get('is_raining')) if r.get('is_raining') is not None else False,
                )
                for r in batch
                if r.get('station_key') and r.get('event_time')
            ]
            if values:
                execute_values(cur, insert_sql, values, page_size=1000)
            conn.commit()
            descargadas = total
            if total % 10000 == 0 or len(batch) < 1000:
                print(f'   ... {total:,} filas procesadas ({time.time() - t0:.1f}s)')

    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*), MIN(event_time), MAX(event_time) FROM weather_readings')
        cnt, mn, mx = cur.fetchone()
    print(f'✅ weather_readings en PostgreSQL: {cnt:,} filas (descargadas: {descargadas:,}) | {mn} -> {mx}')
    return cnt


def migrar_rain_events(session, sb_url, conn):
    print('\n🌧️ Migrando `rain_events` desde Supabase -> PostgreSQL...')
    insert_sql = """
        INSERT INTO rain_events (
            station_key, station_name, event_start, event_end, is_active,
            rain_at_start, rain_at_end, rain_accumulated, max_intensity,
            duration_minutes, created_at, updated_at
        ) VALUES %s
        ON CONFLICT (station_key, event_start) DO UPDATE SET
            event_end = EXCLUDED.event_end,
            is_active = EXCLUDED.is_active,
            rain_at_end = EXCLUDED.rain_at_end,
            rain_accumulated = EXCLUDED.rain_accumulated,
            max_intensity = EXCLUDED.max_intensity,
            duration_minutes = EXCLUDED.duration_minutes,
            updated_at = EXCLUDED.updated_at
    """
    descargadas = 0
    with conn.cursor() as cur:
        for batch, total in fetch_paginated(session, sb_url, 'rain_events', page_size=1000):
            values = [
                (
                    r.get('station_key'),
                    r.get('station_name') or r.get('station_key'),
                    r.get('event_start'),
                    r.get('event_end'),
                    bool(r.get('is_active')) if r.get('is_active') is not None else False,
                    r.get('rain_at_start'),
                    r.get('rain_at_end'),
                    r.get('rain_accumulated'),
                    r.get('max_intensity'),
                    r.get('duration_minutes'),
                    r.get('created_at') or r.get('event_start'),
                    r.get('updated_at') or r.get('event_start'),
                )
                for r in batch
                if r.get('station_key') and r.get('event_start')
            ]
            if values:
                execute_values(cur, insert_sql, values, page_size=1000)
            conn.commit()
            descargadas = total

    with conn.cursor() as cur:
        cur.execute('SELECT COUNT(*), MIN(event_start), MAX(event_start) FROM rain_events')
        cnt, mn, mx = cur.fetchone()
    print(f'✅ rain_events en PostgreSQL: {cnt:,} eventos (descargados: {descargadas:,}) | {mn} -> {mx}')
    return cnt


def recalcular_clima_resumen_semanal(conn):
    """
    Recalcula `clima_resumen_semanal` en hora local de Ecuador (America/Guayaquil, UTC-5):
    - Promedios semanales de temp, humedad, DPV, viento y radiación desde `weather_readings`.
    - Lluvia semanal (mm) sumando el máximo diario de `COALESCE(rain_daily_mm, rain_mm)` por día local,
      respaldado con `rain_events.rain_accumulated` cuando sea mayor (coherente con el acumulado real de estación).
    """
    print('\n📊 Recalculando `clima_resumen_semanal` en PostgreSQL...')
    sql = """
    WITH wr_local AS (
        SELECT
            station_key,
            (event_time AT TIME ZONE 'America/Guayaquil') AS dt_ec,
            (event_time AT TIME ZONE 'America/Guayaquil')::date AS fecha_ec,
            EXTRACT(ISOYEAR FROM (event_time AT TIME ZONE 'America/Guayaquil'))::int AS anio,
            EXTRACT(WEEK FROM (event_time AT TIME ZONE 'America/Guayaquil'))::int AS sem_num,
            temp_celsius,
            humidity,
            vpd_kpa,
            wind_speed,
            solar_radiation,
            COALESCE(rain_daily_mm, rain_mm, 0.0) AS rain_day_counter
        FROM weather_readings
    ),
    lluvia_diaria AS (
        SELECT
            station_key,
            anio,
            sem_num,
            fecha_ec,
            MAX(rain_day_counter) AS lluvia_dia_mm
        FROM wr_local
        GROUP BY station_key, anio, sem_num, fecha_ec
    ),
    lluvia_sem_wr AS (
        SELECT
            station_key,
            anio,
            sem_num,
            ROUND(COALESCE(SUM(lluvia_dia_mm), 0)::numeric, 2)::float AS lluvia_wr_mm
        FROM lluvia_diaria
        GROUP BY station_key, anio, sem_num
    ),
    lluvia_sem_ev AS (
        SELECT
            station_key,
            EXTRACT(ISOYEAR FROM (event_start AT TIME ZONE 'America/Guayaquil'))::int AS anio,
            EXTRACT(WEEK FROM (event_start AT TIME ZONE 'America/Guayaquil'))::int AS sem_num,
            ROUND(COALESCE(SUM(COALESCE(rain_accumulated, 0)), 0)::numeric, 2)::float AS lluvia_ev_mm
        FROM rain_events
        WHERE COALESCE(rain_accumulated, 0) > 0
        GROUP BY station_key, 2, 3
    ),
    proms_sem AS (
        SELECT
            station_key,
            anio,
            sem_num,
            ROUND(AVG(temp_celsius)::numeric, 2)::float AS temp_prom_c,
            ROUND(AVG(humidity)::numeric, 2)::float AS humedad_prom,
            ROUND(AVG(vpd_kpa)::numeric, 3)::float AS dpv_prom_kpa,
            ROUND(AVG(wind_speed)::numeric, 2)::float AS viento_prom_kmh,
            ROUND(AVG(solar_radiation)::numeric, 1)::float AS radiacion_prom
        FROM wr_local
        GROUP BY station_key, anio, sem_num
    ),
    combinado AS (
        SELECT
            COALESCE(p.station_key, e.station_key) AS station_key,
            COALESCE(p.anio, e.anio) AS anio,
            COALESCE(p.sem_num, e.sem_num) AS sem_num,
            LPAD((COALESCE(p.anio, e.anio) % 100)::text, 2, '0') || LPAD(COALESCE(p.sem_num, e.sem_num)::text, 2, '0') AS semana,
            CASE COALESCE(p.station_key, e.station_key)
                WHEN 'finca1' THEN 1
                WHEN 'finca2' THEN 3
                WHEN 'finca3' THEN 2
                ELSE 1
            END AS id_finca,
            COALESCE(e.lluvia_ev_mm, w.lluvia_wr_mm, 0.0) AS lluvia_mm,
            p.temp_prom_c,
            p.humedad_prom,
            p.dpv_prom_kpa,
            p.viento_prom_kmh,
            p.radiacion_prom
        FROM proms_sem p
        FULL OUTER JOIN lluvia_sem_ev e
            ON p.station_key = e.station_key AND p.anio = e.anio AND p.sem_num = e.sem_num
        LEFT JOIN lluvia_sem_wr w
            ON COALESCE(p.station_key, e.station_key) = w.station_key
           AND COALESCE(p.anio, e.anio) = w.anio
           AND COALESCE(p.sem_num, e.sem_num) = w.sem_num
    )
    INSERT INTO clima_resumen_semanal (
        station_key, id_finca, semana, anio, semana_num,
        lluvia_mm, temp_prom_c, humedad_prom, dpv_prom_kpa,
        viento_prom_kmh, radiacion_prom, fuente, updated_at
    )
    SELECT
        station_key, id_finca, semana, anio, sem_num,
        lluvia_mm, temp_prom_c, humedad_prom, dpv_prom_kpa,
        viento_prom_kmh, radiacion_prom, 'POSTGRES_LOCAL', NOW()
    FROM combinado
    ON CONFLICT (station_key, semana) DO UPDATE SET
        id_finca = EXCLUDED.id_finca,
        lluvia_mm = EXCLUDED.lluvia_mm,
        temp_prom_c = COALESCE(EXCLUDED.temp_prom_c, clima_resumen_semanal.temp_prom_c),
        humedad_prom = COALESCE(EXCLUDED.humedad_prom, clima_resumen_semanal.humedad_prom),
        dpv_prom_kpa = COALESCE(EXCLUDED.dpv_prom_kpa, clima_resumen_semanal.dpv_prom_kpa),
        viento_prom_kmh = COALESCE(EXCLUDED.viento_prom_kmh, clima_resumen_semanal.viento_prom_kmh),
        radiacion_prom = COALESCE(EXCLUDED.radiacion_prom, clima_resumen_semanal.radiacion_prom),
        fuente = EXCLUDED.fuente,
        updated_at = NOW();
    """
    with conn.cursor() as cur:
        cur.execute(sql)
        cur.execute("""
            SELECT station_key, COUNT(*), MIN(semana), MAX(semana), ROUND(SUM(lluvia_mm)::numeric, 1)
            FROM clima_resumen_semanal
            GROUP BY station_key
            ORDER BY station_key
        """)
        rows = cur.fetchall()
    conn.commit()
    for st, cnt, smin, smax, tot in rows:
        print(f'   ✅ {st}: {cnt} semanas ({smin}..{smax}) | lluvia acumulada={tot} mm')


def main():
    sb_url = get_env_required('SUPABASE_URL').rstrip('/')
    sb_key = get_env_required('SUPABASE_KEY')
    db_url = get_env_required('DATABASE_URL').replace('postgresql+psycopg2://', 'postgresql://')

    http = requests.Session()
    http.headers.update({
        'apikey': sb_key,
        'Authorization': f'Bearer {sb_key}',
    })

    conn = psycopg2.connect(db_url)
    try:
        ensure_schema(conn)
        migrar_weather_readings(http, sb_url, conn)
        migrar_rain_events(http, sb_url, conn)
        recalcular_clima_resumen_semanal(conn)
        print('\n🎉 Migración Supabase -> PostgreSQL completada con éxito.')
    finally:
        conn.close()


if __name__ == '__main__':
    main()
