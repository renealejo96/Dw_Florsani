"""
Capa de datos PostgreSQL nativa para el módulo Estación Meteorológica.
Reemplaza las consultas a Supabase leyendo/escribiendo directamente en la BD
local / VPS del ERP (`weather_readings`, `rain_events`, `latest_readings`, `clima_resumen_semanal`).
"""
import math
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import text

from app.extensions import db

ECUADOR_TZ = timezone(timedelta(hours=-5))
STATION_ELEVATION_M = {
    'finca1': 2650.0,  # Pyganflor (Cayambe/Tabacundo)
    'finca2': 2300.0,  # Urcuquí
    'finca3': 2850.0,  # Malchinguí
}


def calcular_eto_fao56_desde_stats(t_max, t_min, t_mean, rh_mean, solar_w_m2, wind_mph, elev_m=2650.0):
    """
    Calcula Evapotranspiración de Referencia diaria ETo (mm/día) usando la ecuación
    estándar FAO-56 Penman-Monteith a partir de temperatura (°C), humedad (%),
    radiación solar promedio (W/m²) y viento (mph).
    """
    if t_mean is None or rh_mean is None:
        return None
    try:
        t = float(t_mean)
        tmax = float(t_max) if t_max is not None else t
        tmin = float(t_min) if t_min is not None else t
        rh = max(5.0, min(100.0, float(rh_mean)))
        # Presión atmosférica (kPa) y constante psicrométrica gamma (kPa/°C)
        p_atm = 101.3 * (((293.0 - 0.0065 * float(elev_m)) / 293.0) ** 5.26)
        gamma = 0.000665 * p_atm
        # Presión de vapor de saturación y real (kPa)
        e_tmax = 0.6108 * math.exp((17.27 * tmax) / (tmax + 237.3))
        e_tmin = 0.6108 * math.exp((17.27 * tmin) / (tmin + 237.3))
        es = (e_tmax + e_tmin) / 2.0
        ea = es * (rh / 100.0)
        # Pendiente de curva de presión de vapor (kPa/°C)
        delta = (4098.0 * (0.6108 * math.exp((17.27 * t) / (t + 237.3)))) / ((t + 237.3) ** 2)
        # Radiación solar promedio diaria W/m² -> MJ/m²/día (× 0.0864), Rn ~ 0.77 * Rs - Rnl_aprox
        rs_mj = max(0.0, float(solar_w_m2 or 0.0) * 0.0864)
        rns = 0.77 * rs_mj
        # Radiación onda larga neta simplificada para Ecuador (~2.2 MJ/m²/día en día despejado, menor si nublado)
        rnl = min(rns * 0.35, 2.2)
        rn = max(0.0, rns - rnl)
        # Viento mph -> m/s (mínimo 0.5 m/s recomendado FAO-56)
        u2 = max(0.5, float(wind_mph or 0.0) * 0.44704)
        num = 0.408 * delta * rn + gamma * (900.0 / (t + 273.0)) * u2 * max(0.0, es - ea)
        den = delta + gamma * (1.0 + 0.34 * u2)
        eto = num / den
        return round(max(0.0, min(15.0, eto)), 2)
    except Exception:
        return None


def calcular_eto_diario_estacion(station_key, days=14):
    """
    Devuelve la serie diaria de Evapotranspiración ETo (mm/día) para los últimos N días:
    usa `MAX(et_day_mm)` nativo de Davis cuando está disponible, y calcula FAO-56 Penman-Monteith
    desde `weather_readings` cuando la consola no reporta `et_day` (ej. WeatherLink Live en Pyganflor).
    """
    elev = STATION_ELEVATION_M.get(station_key, 2650.0)
    try:
        rows = db.session.execute(
            text(
                """
                SELECT
                    (event_time AT TIME ZONE 'America/Guayaquil')::date AS fecha_ec,
                    MAX(et_day_mm)::float AS et_davis,
                    MAX(temp_celsius)::float AS tmax,
                    MIN(temp_celsius)::float AS tmin,
                    AVG(temp_celsius)::float AS tmean,
                    AVG(humidity)::float AS rhmean,
                    AVG(COALESCE(solar_radiation, 0.0))::float AS solar_avg,
                    AVG(COALESCE(wind_speed, 0.0))::float AS wind_avg
                FROM weather_readings
                WHERE station_key = :sk
                  AND event_time >= NOW() - make_interval(days => :d)
                GROUP BY 1
                ORDER BY 1 ASC
                """
            ),
            {'sk': station_key, 'd': int(days or 14)},
        ).mappings().all()

        out = []
        for r in rows:
            if r['et_davis'] is not None and float(r['et_davis']) > 0:
                val = round(float(r['et_davis']), 2)
                fuente = 'Davis'
            else:
                val = calcular_eto_fao56_desde_stats(
                    r['tmax'], r['tmin'], r['tmean'], r['rhmean'],
                    r['solar_avg'], r['wind_avg'], elev_m=elev,
                )
                fuente = 'FAO-56'
            out.append({
                'date': r['fecha_ec'].isoformat() if r['fecha_ec'] else '',
                'et_mm': val,
                'source': fuente,
            })
        return out
    except Exception:
        db.session.rollback()
        return []


def _iso_or_none(dt):
    if dt is None:
        return None
    if isinstance(dt, str):
        return dt
    return dt.isoformat()


def _safe_float(val):
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (ValueError, TypeError):
        return None


class LocalWeatherDB:
    """Interfaz compatible 1:1 con SupabaseAPI, respaldada por PostgreSQL propio."""

    def has_data(self):
        try:
            cnt = db.session.execute(text('SELECT 1 FROM weather_readings LIMIT 1')).scalar()
            return cnt is not None
        except Exception:
            db.session.rollback()
            return False

    def get_latest_readings(self):
        try:
            rows = db.session.execute(
                text(
                    """
                    SELECT station_key, station_name, station_id, event_time,
                           temp_celsius, humidity, vpd_kpa, solar_radiation,
                           rain_mm, rain_daily_mm, rain_rate_mm_h, is_raining, wind_speed, et_day_mm
                    FROM latest_readings
                    ORDER BY station_key
                    """
                )
            ).mappings().all()

            data = []
            for row in rows:
                data.append({
                    'station': row['station_name'],
                    'station_key': row['station_key'],
                    'ultima_actualizacion': _iso_or_none(row['event_time']),
                    'temperatura_c': float(row['temp_celsius']) if row['temp_celsius'] is not None else None,
                    'humedad': float(row['humidity']) if row['humidity'] is not None else None,
                    'dpv_kpa': float(row['vpd_kpa']) if row['vpd_kpa'] is not None else None,
                    'radiacion_solar': float(row['solar_radiation']) if row['solar_radiation'] is not None else None,
                    'lluvia_mm': float(row['rain_mm']) if row['rain_mm'] is not None else None,
                    'lluvia_diaria_mm': (
                        float(row['rain_daily_mm'])
                        if row['rain_daily_mm'] is not None
                        else float(row['rain_mm'] or 0.0)
                    ),
                    'tasa_lluvia_mm_h': float(row['rain_rate_mm_h']) if row['rain_rate_mm_h'] is not None else 0.0,
                    'esta_lloviendo': bool(row['is_raining']) if row['is_raining'] is not None else False,
                    'velocidad_viento': float(row['wind_speed']) if row['wind_speed'] is not None else None,
                    'et_day_mm': float(row['et_day_mm']) if row['et_day_mm'] is not None else None,
                })
            return {'success': True, 'data': data, 'source': 'postgres'}
        except Exception as e:
            db.session.rollback()
            return {'success': False, 'error': str(e), 'data': []}

    def get_station_history(self, station_key: str, hours: int = 24):
        try:
            rows = db.session.execute(
                text(
                    """
                    SELECT event_time, temp_celsius, humidity, vpd_kpa,
                           rain_mm, rain_rate_mm_h, rain_daily_mm, is_raining, solar_radiation
                    FROM weather_readings
                    WHERE station_key = :sk
                      AND event_time >= NOW() - make_interval(hours => :hrs)
                    ORDER BY event_time ASC
                    """
                ),
                {'sk': station_key, 'hrs': int(hours or 24)},
            ).mappings().all()

            timestamps, temp, humidity, vpd, rain, solar = [], [], [], [], [], []
            for row in rows:
                timestamps.append(_iso_or_none(row['event_time']))
                temp.append(float(row['temp_celsius']) if row['temp_celsius'] is not None else None)
                humidity.append(float(row['humidity']) if row['humidity'] is not None else None)
                vpd.append(float(row['vpd_kpa']) if row['vpd_kpa'] is not None else None)
                rain.append(float(row['rain_mm']) if row['rain_mm'] is not None else None)
                solar.append(float(row['solar_radiation']) if row['solar_radiation'] is not None else None)

            return {
                'success': True,
                'source': 'postgres',
                'data': {
                    'timestamps': timestamps,
                    'temperatura': temp,
                    'humedad': humidity,
                    'dpv': vpd,
                    'lluvia': rain,
                    'radiacion_solar': solar,
                },
            }
        except Exception as e:
            db.session.rollback()
            return {'success': False, 'error': str(e)}

    def get_daily_summary(self, station_key: str, days: int = 7):
        try:
            rows = db.session.execute(
                text(
                    """
                    SELECT
                        (event_time AT TIME ZONE 'America/Guayaquil')::date AS day_date,
                        ROUND(AVG(temp_celsius)::numeric, 2)::float AS avg_temp,
                        ROUND(MIN(temp_celsius)::numeric, 2)::float AS min_temp,
                        ROUND(MAX(temp_celsius)::numeric, 2)::float AS max_temp,
                        ROUND(AVG(humidity)::numeric, 2)::float AS avg_humidity,
                        ROUND(AVG(vpd_kpa)::numeric, 3)::float AS avg_vpd,
                        ROUND(MAX(COALESCE(rain_daily_mm, rain_mm, 0))::numeric, 2)::float AS total_rain,
                        ROUND(AVG(solar_radiation)::numeric, 1)::float AS avg_solar,
                        COUNT(*)::int AS readings_count
                    FROM weather_readings
                    WHERE station_key = :sk
                      AND event_time >= NOW() - make_interval(days => :d)
                    GROUP BY 1
                    ORDER BY 1 DESC
                    """
                ),
                {'sk': station_key, 'd': int(days or 7)},
            ).mappings().all()

            return {
                'success': True,
                'source': 'postgres',
                'data': [
                    {
                        'date': r['day_date'].isoformat() if r['day_date'] else '',
                        'avg_temp': r['avg_temp'],
                        'min_temp': r['min_temp'],
                        'max_temp': r['max_temp'],
                        'avg_humidity': r['avg_humidity'],
                        'avg_vpd': r['avg_vpd'],
                        'total_rain': r['total_rain'],
                        'avg_solar': r['avg_solar'],
                        'readings_count': r['readings_count'],
                    }
                    for r in rows
                ],
            }
        except Exception as e:
            db.session.rollback()
            return {'success': False, 'error': str(e)}

    def get_all_stations_comparison(self):
        latest = self.get_latest_readings()
        if not latest.get('success'):
            return latest
        comparison = {'labels': [], 'temperatura': [], 'humedad': [], 'dpv': [], 'radiacion': []}
        for st in latest['data']:
            comparison['labels'].append(st['station'])
            comparison['temperatura'].append(st['temperatura_c'])
            comparison['humedad'].append(st['humedad'])
            comparison['dpv'].append(st['dpv_kpa'])
            comparison['radiacion'].append(st['radiacion_solar'])
        return {'success': True, 'data': comparison, 'source': 'postgres'}

    def _serialize_rain_event(self, r):
        return {
            'id': r['id'],
            'station_key': r['station_key'],
            'station_name': r['station_name'],
            'event_start': _iso_or_none(r['event_start']),
            'event_end': _iso_or_none(r['event_end']),
            'is_active': bool(r['is_active']),
            'rain_at_start': float(r['rain_at_start']) if r['rain_at_start'] is not None else 0.0,
            'rain_at_end': float(r['rain_at_end']) if r['rain_at_end'] is not None else 0.0,
            'rain_accumulated': float(r['rain_accumulated']) if r['rain_accumulated'] is not None else 0.0,
            'max_intensity': float(r['max_intensity']) if r['max_intensity'] is not None else 0.0,
            'duration_minutes': int(r['duration_minutes']) if r['duration_minutes'] is not None else 0,
            'created_at': _iso_or_none(r['created_at']),
            'updated_at': _iso_or_none(r['updated_at']),
        }

    def get_active_rain_events(self):
        try:
            rows = db.session.execute(
                text(
                    """
                    SELECT id, station_key, station_name, event_start, event_end, is_active,
                           rain_at_start, rain_at_end, rain_accumulated, max_intensity,
                           duration_minutes, created_at, updated_at
                    FROM rain_events
                    WHERE is_active = TRUE
                    ORDER BY event_start DESC
                    """
                )
            ).mappings().all()
            return {'success': True, 'data': [self._serialize_rain_event(r) for r in rows], 'source': 'postgres'}
        except Exception as e:
            db.session.rollback()
            return {'success': False, 'error': str(e), 'data': []}

    def get_rain_events_history(self, station_key=None, limit=50):
        try:
            where_st = 'AND station_key = :sk' if station_key else ''
            params = {'lim': int(limit or 50)}
            if station_key:
                params['sk'] = station_key
            rows = db.session.execute(
                text(
                    f"""
                    SELECT id, station_key, station_name, event_start, event_end, is_active,
                           rain_at_start, rain_at_end, rain_accumulated, max_intensity,
                           duration_minutes, created_at, updated_at
                    FROM rain_events
                    WHERE (COALESCE(rain_accumulated, 0) >= 0.1 OR is_active = TRUE)
                    {where_st}
                    ORDER BY event_start DESC
                    LIMIT :lim
                    """
                ),
                params,
            ).mappings().all()
            return {'success': True, 'data': [self._serialize_rain_event(r) for r in rows], 'source': 'postgres'}
        except Exception as e:
            db.session.rollback()
            return {'success': False, 'error': str(e), 'data': []}

    def get_accumulated_rain(self, weeks=12):
        try:
            rows = db.session.execute(
                text(
                    """
                    SELECT station_key, event_start, rain_accumulated
                    FROM rain_events
                    WHERE event_start >= NOW() - make_interval(weeks => :w)
                      AND COALESCE(rain_accumulated, 0) > 0
                    ORDER BY event_start DESC
                    """
                ),
                {'w': int(weeks or 12)},
            ).mappings().all()

            by_week = defaultdict(lambda: defaultdict(float))
            by_day = defaultdict(lambda: defaultdict(float))

            for r in rows:
                rain = float(r['rain_accumulated'] or 0.0)
                dt = r['event_start']
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                dt_ec = dt.astimezone(ECUADOR_TZ)
                iso_y, iso_w, _ = dt_ec.isocalendar()
                week_key = f'{iso_y % 100:02d}-{iso_w:02d}'
                day_key = dt_ec.strftime('%Y-%m-%d')
                sk = r['station_key']
                by_week[sk][week_key] = round(by_week[sk][week_key] + rain, 2)
                by_day[sk][day_key] = round(by_day[sk][day_key] + rain, 2)

            return {
                'success': True,
                'source': 'postgres',
                'data': {
                    'by_week': {k: dict(v) for k, v in by_week.items()},
                    'by_day': {k: dict(v) for k, v in by_day.items()},
                },
            }
        except Exception as e:
            db.session.rollback()
            return {'success': False, 'error': str(e)}


def recalcular_resumen_semanal_local():
    """Recalcula `clima_resumen_semanal` en PostgreSQL a partir de `weather_readings` y `rain_events`."""
    sql = """
    WITH wr_local AS (
        SELECT
            station_key,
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
        SELECT station_key, anio, sem_num, fecha_ec, MAX(rain_day_counter) AS lluvia_dia_mm
        FROM wr_local
        GROUP BY station_key, anio, sem_num, fecha_ec
    ),
    lluvia_sem_wr AS (
        SELECT station_key, anio, sem_num,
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
            station_key, anio, sem_num,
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
        updated_at = NOW()
    """
    db.session.execute(text(sql))
    db.session.commit()


def guardar_lectura_weatherlink_y_evento(station_key, station_name, station_id, payload):
    """
    Guarda una lectura actual de WeatherLink en `weather_readings` y gestiona
    apertura/actualización/cierre automático de `rain_events` en PostgreSQL propio.
    """
    ts = payload.get('timestamp')
    event_dt = (
        datetime.fromtimestamp(int(ts), tz=timezone.utc)
        if ts
        else datetime.now(timezone.utc)
    )

    temp_f = _safe_float(payload.get('temperature'))
    humidity = _safe_float(payload.get('humidity'))
    temp_c = round((temp_f - 32.0) * 5.0 / 9.0, 2) if temp_f is not None else None
    vpd_kpa = _safe_float(payload.get('vpd'))
    if vpd_kpa is None and temp_c is not None and humidity is not None:
        vpsat = 0.6108 * math.exp((17.27 * temp_c) / (temp_c + 237.3))
        vpd_kpa = round(vpsat - (humidity / 100.0) * vpsat, 3)

    rain_daily = _safe_float(payload.get('rain_daily_mm'))
    rain_rate = _safe_float(payload.get('rain_rate_mm_h')) or 0.0
    rain_15m = _safe_float(payload.get('rain_last_15_min_mm'))
    legacy_rain = _safe_float(payload.get('rain_rate_mm'))
    is_raining = bool(payload.get('is_raining')) if payload.get('is_raining') is not None else (rain_rate > 0)
    rain_daily_eff = rain_daily if rain_daily is not None else (legacy_rain or 0.0)

    et_day_mm = _safe_float(payload.get('et_day_mm'))
    if et_day_mm is None:
        eto_hoy = calcular_eto_diario_estacion(station_key, days=2)
        if eto_hoy:
            et_day_mm = eto_hoy[-1].get('et_mm')

    db.session.execute(
        text(
            """
            INSERT INTO weather_readings (
                created_at, station_key, station_name, station_id, event_time,
                temp_celsius, temp_fahrenheit, humidity, vpd_kpa, dew_point,
                rain_mm, rain_field, solar_radiation, uv_index, wind_speed, wind_dir,
                rain_rate_mm_h, rain_daily_mm, rain_last_15_min_mm, is_raining, et_day_mm
            ) VALUES (
                NOW(), :sk, :sn, :sid, :et,
                :tc, :tf, :hum, :vpd, :dp,
                :rmm, :rf, :sr, :uv, :ws, :wd,
                :rrmh, :rdmm, :r15, :isr, :etmm
            )
            ON CONFLICT (station_key, event_time) DO UPDATE SET
                temp_celsius = EXCLUDED.temp_celsius,
                humidity = EXCLUDED.humidity,
                vpd_kpa = EXCLUDED.vpd_kpa,
                rain_daily_mm = EXCLUDED.rain_daily_mm,
                rain_rate_mm_h = EXCLUDED.rain_rate_mm_h,
                is_raining = EXCLUDED.is_raining,
                et_day_mm = COALESCE(EXCLUDED.et_day_mm, weather_readings.et_day_mm)
            """
        ),
        {
            'sk': station_key,
            'sn': station_name,
            'sid': str(station_id or ''),
            'et': event_dt,
            'tc': temp_c,
            'tf': temp_f,
            'hum': humidity,
            'vpd': vpd_kpa,
            'dp': _safe_float(payload.get('dew_point')),
            'rmm': legacy_rain if legacy_rain is not None else rain_daily,
            'rf': str(payload.get('rain_rate_field')) if payload.get('rain_rate_field') else None,
            'sr': _safe_float(payload.get('solar_radiation')),
            'uv': _safe_float(payload.get('uv_index')),
            'ws': _safe_float(payload.get('wind_speed')),
            'wd': _safe_float(payload.get('wind_dir')),
            'rrmh': rain_rate,
            'rdmm': rain_daily_eff,
            'r15': rain_15m,
            'isr': is_raining,
            'etmm': et_day_mm,
        },
    )

    # Gestión de eventos de lluvia activos en `rain_events`
    active_ev = db.session.execute(
        text(
            """
            SELECT id, event_start, rain_at_start, rain_at_end, rain_accumulated, max_intensity, updated_at
            FROM rain_events
            WHERE station_key = :sk AND is_active = TRUE
            ORDER BY event_start DESC
            LIMIT 1
            """
        ),
        {'sk': station_key},
    ).mappings().first()

    if is_raining:
        if active_ev:
            r_start = float(active_ev['rain_at_start'] or 0.0)
            # Manejo de reinicio de contador diario a medianoche
            delta_acc = rain_daily_eff - r_start if rain_daily_eff >= r_start else rain_daily_eff
            new_acc = max(float(active_ev['rain_accumulated'] or 0.0), round(delta_acc, 2))
            new_max = max(float(active_ev['max_intensity'] or 0.0), round(rain_rate, 2))
            dur = max(0, int((event_dt - active_ev['event_start']).total_seconds() // 60))
            db.session.execute(
                text(
                    """
                    UPDATE rain_events
                    SET rain_at_end = :rend,
                        rain_accumulated = :racc,
                        max_intensity = :mxi,
                        duration_minutes = :dur,
                        updated_at = :nowt
                    WHERE id = :eid
                    """
                ),
                {
                    'rend': rain_daily_eff,
                    'racc': new_acc,
                    'mxi': new_max,
                    'dur': dur,
                    'nowt': event_dt,
                    'eid': active_ev['id'],
                },
            )
        else:
            db.session.execute(
                text(
                    """
                    INSERT INTO rain_events (
                        station_key, station_name, event_start, is_active,
                        rain_at_start, rain_at_end, rain_accumulated, max_intensity,
                        duration_minutes, created_at, updated_at
                    ) VALUES (
                        :sk, :sn, :et, TRUE,
                        :r0, :r0, :racc, :rrmh,
                        0, :et, :et
                    )
                    ON CONFLICT (station_key, event_start) DO NOTHING
                    """
                ),
                {
                    'sk': station_key,
                    'sn': station_name,
                    'et': event_dt,
                    'r0': rain_daily_eff,
                    'racc': round(rain_15m or 0.0, 2),
                    'rrmh': round(rain_rate, 2),
                },
            )
    elif active_ev:
        # Cerrar evento si pasaron >= 30 minutos sin lluvia
        last_upd = active_ev['updated_at'] or active_ev['event_start']
        if (event_dt - last_upd).total_seconds() >= 1800:
            dur = max(1, int((last_upd - active_ev['event_start']).total_seconds() // 60))
            db.session.execute(
                text(
                    """
                    UPDATE rain_events
                    SET is_active = FALSE,
                        event_end = :eend,
                        duration_minutes = :dur,
                        updated_at = :nowt
                    WHERE id = :eid
                    """
                ),
                {'eend': last_upd, 'dur': dur, 'nowt': event_dt, 'eid': active_ev['id']},
            )
