import os
import re
import time
from collections import defaultdict
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text

from app.extensions import db
from app.modules.estacion_meteorologica.models import ClimaLluviaManual, ClimaResumenSemanal
from app.modules.estacion_meteorologica.services.local_weather_db import (
    LocalWeatherDB,
    guardar_lectura_weatherlink_y_evento,
    recalcular_resumen_semanal_local,
)
from app.modules.estacion_meteorologica.services.supabase_api import SupabaseAPI
from app.modules.estacion_meteorologica.services.weatherlink_client import WeatherLinkClient

# Mapeo oficial de las 3 estaciones meteorológicas con id_finca del ERP
FINCA_TO_STATION = {
    1: 'finca1',  # Pyganflor
    3: 'finca2',  # Urcuquí
    2: 'finca3',  # Malchinguí
}
STATION_TO_FINCA = {v: k for k, v in FINCA_TO_STATION.items()}

_CACHE = {}
_LAST_SYNC_TS = 0.0
_SYNC_TTL_SEC = 600  # 10 min entre sincronizaciones automáticas


def get_stations_config():
    """Lee credenciales WeatherLink desde variables de entorno dinámicamente."""
    return {
        'finca1': {
            'name': 'PYGANFLOR',
            'id_finca': 1,
            'api_key': (os.getenv('FINCA1_API_KEY') or '').strip(),
            'api_secret': (os.getenv('FINCA1_API_SECRET') or '').strip(),
            'station_id': (os.getenv('FINCA1_STATION_ID') or '').strip(),
        },
        'finca2': {
            'name': 'Urcuquí',
            'id_finca': 3,
            'api_key': (os.getenv('FINCA2_API_KEY') or '').strip(),
            'api_secret': (os.getenv('FINCA2_API_SECRET') or '').strip(),
            'station_id': (os.getenv('FINCA2_STATION_ID') or '').strip(),
        },
        'finca3': {
            'name': 'Malchinguí',
            'id_finca': 2,
            'api_key': (os.getenv('FINCA3_API_KEY') or '').strip(),
            'api_secret': (os.getenv('FINCA3_API_SECRET') or '').strip(),
            'station_id': (os.getenv('FINCA3_STATION_ID') or '').strip(),
        },
    }


def is_station_configured(station_cfg):
    if not station_cfg:
        return False
    for k in ('api_key', 'api_secret', 'station_id'):
        v = (station_cfg.get(k) or '').strip()
        if not v or v.startswith('tu_'):
            return False
    return True


def get_weatherlink_client(station_key):
    stations = get_stations_config()
    cfg = stations.get(station_key)
    if not cfg or not is_station_configured(cfg):
        return None, cfg
    return WeatherLinkClient(cfg['api_key'], cfg['api_secret'], cfg['station_id']), cfg


def get_supabase_client():
    url = (os.getenv('SUPABASE_URL') or '').strip()
    key = (os.getenv('SUPABASE_KEY') or '').strip()
    if not url or not key or 'tu-proyecto' in url:
        return None
    return SupabaseAPI(url, key, timeout=15)


def get_weather_db():
    """
    Devuelve el cliente de almacenamiento climático activo:
    1) Prioridad: PostgreSQL nativo del ERP (`LocalWeatherDB`) si tiene datos o si no hay Supabase.
    2) Fallback: SupabaseAPI solo si `weather_readings` aún está vacío y Supabase está configurado.
    """
    local_db = LocalWeatherDB()
    if local_db.has_data():
        return local_db
    sb = get_supabase_client()
    if sb:
        return sb
    return local_db


def get_config_status():
    stations = get_stations_config()
    wl_ok = {k: is_station_configured(v) for k, v in stations.items()}
    local_ok = LocalWeatherDB().has_data()
    sb_ok = get_supabase_client() is not None
    return {
        'weatherlink_stations': wl_ok,
        'any_weatherlink': any(wl_ok.values()),
        'postgres_local_enabled': local_ok,
        'supabase_enabled': local_ok or sb_ok,
        'storage_backend': 'POSTGRES_LOCAL' if local_ok else ('SUPABASE' if sb_ok else 'PENDIENTE'),
    }


def get_cache_ttl(start_ts, end_ts):
    days = (end_ts - start_ts) / 86400.0
    if days >= 25:
        return 7200
    if days >= 10:
        return 3600
    if days >= 5:
        return 1800
    return 300


def get_cache_key(station_key, start_ts, end_ts):
    norm_start = (start_ts // 300) * 300
    norm_end = (end_ts // 300) * 300
    return f'{station_key}_{norm_start}_{norm_end}'


def get_cached_data(cache_key, start_ts, end_ts):
    if cache_key in _CACHE:
        cached_time, cached_data = _CACHE[cache_key]
        if time.time() - cached_time < get_cache_ttl(start_ts, end_ts):
            return cached_data
    return None


def set_cached_data(cache_key, data):
    _CACHE[cache_key] = (time.time(), data)


def normalizar_semana_yyww(raw):
    """Convierte '26-49', '2026-49', '2649' -> ('2649', 2026, 49)."""
    digits = re.sub(r'[^0-9]', '', str(raw or '').strip())
    if len(digits) == 6:
        digits = digits[2:]
    if len(digits) != 4:
        return None, None, None
    anio = 2000 + int(digits[:2])
    snum = int(digits[2:])
    return digits, anio, snum


def _upsert_semana(station_key, semana_raw, lluvia_mm, fuente='SUPABASE', **extras):
    sem, anio, snum = normalizar_semana_yyww(semana_raw)
    if not sem:
        return
    id_finca = STATION_TO_FINCA.get(station_key, 1)
    row = ClimaResumenSemanal.query.filter_by(station_key=station_key, semana=sem).first()
    if not row:
        row = ClimaResumenSemanal(
            station_key=station_key,
            id_finca=id_finca,
            semana=sem,
            anio=anio,
            semana_num=snum,
        )
        db.session.add(row)
    row.lluvia_mm = round(float(lluvia_mm or 0.0), 2)
    row.fuente = fuente
    for col in ('temp_prom_c', 'humedad_prom', 'dpv_prom_kpa', 'viento_prom_kmh', 'radiacion_prom'):
        if col in extras and extras[col] is not None:
            setattr(row, col, round(float(extras[col]), 2))
    row.updated_at = datetime.utcnow()


def recolectar_desde_weatherlink_a_postgres():
    """
    Consulta WeatherLink API v2 para todas las estaciones configuradas,
    guarda lecturas en `weather_readings`, actualiza `rain_events` y recalcula `clima_resumen_semanal`.
    """
    stations = get_stations_config()
    guardadas = 0
    errores = []
    for st_key, cfg in stations.items():
        if not is_station_configured(cfg):
            continue
        try:
            client = WeatherLinkClient(cfg['api_key'], cfg['api_secret'], cfg['station_id'])
            payload = client.get_current_conditions()
            if payload and isinstance(payload, dict) and payload.get('timestamp'):
                # En estaciones WeatherLink Live, /current no envía et_day; obtener el acumulado nativo Davis desde /historic
                if payload.get('et_day_mm') is None:
                    native_et = client.get_native_et_day_mm()
                    if native_et is not None:
                        payload['et_day_mm'] = native_et
                        payload['et_source'] = 'Davis'
                guardar_lectura_weatherlink_y_evento(
                    st_key, cfg['name'], cfg['station_id'], payload
                )
                guardadas += 1
        except Exception as e:
            errores.append(f'{st_key}: {e}')

    if guardadas > 0:
        db.session.commit()
        recalcular_resumen_semanal_local()
    return {'guardadas': guardadas, 'errores': errores}


def sincronizar_lluvia_semanal(force=False, weeks=26):
    """
    Sincroniza acumulados semanales de lluvia en `clima_resumen_semanal`:
    1) Prioridad: recalcula directo desde PostgreSQL nativo (`weather_readings` + `rain_events`)
       y, si force=True, además recolecta la lectura fresca actual desde WeatherLink API v2.
    2) Fallback: Supabase o WeatherLink histórico si las tablas locales aún están vacías.
    """
    global _LAST_SYNC_TS
    if not force and (time.time() - _LAST_SYNC_TS < _SYNC_TTL_SEC):
        return {'synced': False, 'reason': 'cache_vigente'}

    synced_count = 0
    fuente_usada = None

    # 1. Fuente prioritaria: PostgreSQL nativo del ERP
    local_db = LocalWeatherDB()
    if local_db.has_data():
        try:
            if force:
                recolectar_desde_weatherlink_a_postgres()
            else:
                recalcular_resumen_semanal_local()
            synced_count = ClimaResumenSemanal.query.count()
            fuente_usada = 'POSTGRES_LOCAL'
        except Exception:
            db.session.rollback()

    # 2. Fallback: Supabase (solo si aún no se ha migrado a PostgreSQL local)
    if not fuente_usada:
        sb = get_supabase_client()
        if sb:
            try:
                res = sb.get_accumulated_rain(weeks=weeks)
                if res.get('success'):
                    by_week = (res.get('data') or {}).get('by_week') or {}
                    for st_key, wk_map in by_week.items():
                        for wk_raw, mm in wk_map.items():
                            _upsert_semana(st_key, wk_raw, mm, fuente='SUPABASE')
                            synced_count += 1
                    db.session.commit()
                    fuente_usada = 'SUPABASE'
            except Exception:
                db.session.rollback()

    # 3. Fallback: WeatherLink API v2 directa (últimos 28 días)
    if not fuente_usada:
        stations = get_stations_config()
        ecuador_tz = timezone(timedelta(hours=-5))
        end_ts = int(time.time())
        start_ts = end_ts - (28 * 86400)
        for st_key, cfg in stations.items():
            if not is_station_configured(cfg):
                continue
            try:
                client = WeatherLinkClient(cfg['api_key'], cfg['api_secret'], cfg['station_id'])
                hist = client.get_historic_data(start_ts, end_ts)
                recs = hist.get('records') or []
                lluvia_sem = defaultdict(float)
                temps_sem = defaultdict(list)
                hums_sem = defaultdict(list)
                dpv_sem = defaultdict(list)
                viento_sem = defaultdict(list)
                for r in recs:
                    ts = r.get('timestamp')
                    if not ts:
                        continue
                    dt_ec = datetime.fromtimestamp(ts, tz=ecuador_tz)
                    iso_y, iso_w, _ = dt_ec.isocalendar()
                    sem_k = f'{iso_y % 100:02d}{iso_w:02d}'
                    if r.get('rain_mm') is not None:
                        lluvia_sem[sem_k] += float(r['rain_mm'])
                    if r.get('temperature') is not None:
                        tc = (float(r['temperature']) - 32.0) * 5.0 / 9.0
                        temps_sem[sem_k].append(tc)
                        if r.get('humidity') is not None:
                            h = float(r['humidity'])
                            hums_sem[sem_k].append(h)
                            vpd = client._calculate_vpd(float(r['temperature']), h)
                            if vpd is not None:
                                dpv_sem[sem_k].append(vpd)
                    if r.get('wind_speed') is not None:
                        viento_sem[sem_k].append(float(r['wind_speed']) * 1.60934)

                for sem_k in set(list(lluvia_sem.keys()) + list(temps_sem.keys())):
                    _upsert_semana(
                        st_key,
                        sem_k,
                        lluvia_sem.get(sem_k, 0.0),
                        fuente='WEATHERLINK',
                        temp_prom_c=(sum(temps_sem[sem_k]) / len(temps_sem[sem_k])) if temps_sem[sem_k] else None,
                        humedad_prom=(sum(hums_sem[sem_k]) / len(hums_sem[sem_k])) if hums_sem[sem_k] else None,
                        dpv_prom_kpa=(sum(dpv_sem[sem_k]) / len(dpv_sem[sem_k])) if dpv_sem[sem_k] else None,
                        viento_prom_kmh=(sum(viento_sem[sem_k]) / len(viento_sem[sem_k])) if viento_sem[sem_k] else None,
                    )
                    synced_count += 1
                db.session.commit()
                fuente_usada = 'WEATHERLINK'
            except Exception:
                db.session.rollback()

    _LAST_SYNC_TS = time.time()
    return {'synced': synced_count > 0, 'registros': synced_count, 'fuente': fuente_usada or 'LOCAL'}


def obtener_lluvia_manual_por_fechas(fechas, id_finca=1):
    """Devuelve {date: lluvia_mm} desde `clima_lluvia_manual` para una lista de fechas."""
    fechas_ok = [f for f in (fechas or []) if f is not None]
    if not fechas_ok:
        return {}
    try:
        rows = (
            ClimaLluviaManual.query
            .filter(
                ClimaLluviaManual.id_finca == int(id_finca or 1),
                ClimaLluviaManual.fecha.in_(fechas_ok),
            )
            .all()
        )
        return {r.fecha: round(float(r.lluvia_mm or 0.0), 2) for r in rows if r.fecha}
    except Exception:
        db.session.rollback()
        return {}


def obtener_precipitacion_semanal(semanas_yyww, id_finca=1):
    """
    Devuelve la suma de precipitación (mm) por semana YYWW para la finca activa.
    Intenta refrescar desde Supabase/WeatherLink si hay credenciales configuradas
    y siempre respalda contra la tabla local `clima_resumen_semanal`.
    """
    semanas_limpias = []
    for s in (semanas_yyww or []):
        sem, _, _ = normalizar_semana_yyww(s)
        if sem:
            semanas_limpias.append(sem)

    st_key = FINCA_TO_STATION.get(int(id_finca or 1), 'finca1')
    status = get_config_status()
    if status['supabase_enabled'] or status['any_weatherlink']:
        sincronizar_lluvia_semanal(force=False, weeks=26)

    por_semana = {s: 0.0 for s in semanas_limpias}
    fuentes = set()
    try:
        if semanas_limpias:
            rows = (
                ClimaResumenSemanal.query
                .filter(
                    ClimaResumenSemanal.station_key == st_key,
                    ClimaResumenSemanal.semana.in_(semanas_limpias),
                )
                .all()
            )
            for r in rows:
                por_semana[r.semana] = round(float(r.lluvia_mm or 0.0), 2)
                if r.fuente:
                    fuentes.add(r.fuente)
    except Exception:
        db.session.rollback()

    # Respaldo y consolidación DÍA POR DÍA (Pluviómetro manual > Estación local > riego_clima_diario/riego_diario > WeatherLink en vivo)
    # para que semanas mixtas o recientes (ej. Sem 2650/2651 con algunos días en riego_clima_diario/WeatherLink)
    # sumen siempre los 7 días reales completos de la semana.
    try:
        from app.modules.suelo_riego.riegos.calculos import yyww_to_monday
        from app.modules.suelo_riego.riegos.service import resolver_lluvia_por_fechas
        from app.shared.utils import get_local_today

        hoy_ec = get_local_today()
        fechas_por_sem: dict[str, list[date]] = {}
        todas_fechas: list[date] = []
        for s_k in semanas_limpias:
            if len(s_k) == 4 and s_k.isdigit():
                lun = yyww_to_monday(int(s_k))
                dias_s = [lun + timedelta(days=i) for i in range(7) if (lun + timedelta(days=i)) <= hoy_ec]
                if dias_s:
                    fechas_por_sem[s_k] = dias_s
                    todas_fechas.extend(dias_s)

        if todas_fechas:
            lluvia_diaria = resolver_lluvia_por_fechas(todas_fechas, station_key=st_key, id_finca=int(id_finca or 1))
            man_sems = set()
            man_rows = (
                ClimaLluviaManual.query
                .filter(
                    ClimaLluviaManual.id_finca == int(id_finca or 1),
                    ClimaLluviaManual.semana.in_(semanas_limpias),
                )
                .all()
            )
            for mr in man_rows:
                man_sems.add(mr.semana)

            for s_k, dias_s in fechas_por_sem.items():
                tiene_dias_en_mapa = any(d in lluvia_diaria for d in dias_s)
                if not tiene_dias_en_mapa:
                    continue
                suma_7d = round(sum(lluvia_diaria.get(d, 0.0) for d in dias_s), 2)
                if s_k in man_sems:
                    por_semana[s_k] = suma_7d
                    fuentes.add('PLUVIOMETRO_MANUAL')
                elif suma_7d > float(por_semana.get(s_k) or 0.0):
                    por_semana[s_k] = suma_7d
                    fuentes.add('WEATHERLINK_CONSOLIDADO')
    except Exception:
        db.session.rollback()

    total_mm = round(sum(por_semana.values()), 2)
    if fuentes:
        fuente = ', '.join(sorted(fuentes))
    elif status['supabase_enabled'] or status['any_weatherlink']:
        fuente = 'ESTACION_ACTIVA'
    else:
        fuente = 'PENDIENTE_ENV'

    return {
        'station_key': st_key,
        'por_semana': por_semana,
        'valores_ordenados': [por_semana.get(s, 0.0) for s in semanas_limpias],
        'total_mm': total_mm,
        'fuente': fuente,
        'configurado': bool(status['supabase_enabled'] or status['any_weatherlink']),
    }
