"""
Servicio PostgreSQL nativo para Registro y Cálculo de Riegos en mm (L/m²).
Integra:
- Histórico oficial migrado a PostgreSQL (`riego_diario`, `riego_bloques_catalogo`,
  `riego_clima_diario`, `riego_ciclos_finca`, `riego_ciclos_semanal`).
- Catálogo vivo de bloques/cultivos/zonas desde `mrt_estado_cultivo_actual`.
- Precipitación y Evapotranspiración (ETo) diarias automáticas desde la Estación Meteorológica
  nativa (`weather_readings`).
"""
from datetime import date
from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import text

from app.extensions import db
from app.shared.utils import get_local_today
from app.modules.estacion_meteorologica.services.local_weather_db import (
    STATION_ELEVATION_M,
    calcular_eto_fao56_desde_stats,
)
from app.modules.suelo_riego.riegos.calculos import (
    DIAS_SEMANA,
    MAPA_ORDEN_DIA,
    calcular_registro_diario_mm,
    dia_actual_es,
    normalizar_dia,
    normalizar_tipo_riego,
    parametros_tecnicos,
    parsear_numero_campo,
    yyww_actual,
    yyww_dia_to_fecha,
)

MESES_CORTO_ES = [
    '', 'ENE', 'FEB', 'MAR', 'ABR', 'MAY', 'JUN',
    'JUL', 'AGO', 'SEP', 'OCT', 'NOV', 'DIC',
]
DIAS_CORTO_ES = {
    'LUNES': 'LUN', 'MARTES': 'MAR', 'MIERCOLES': 'MIE',
    'JUEVES': 'JUE', 'VIERNES': 'VIE', 'SABADO': 'SAB', 'DOMINGO': 'DOM',
}


def obtener_clima_fecha(semana: int, dia: str, station_key: str = 'finca1') -> dict:
    """
    Obtiene precipitación (mm) y evapotranspiración/evaporación (mm) para (semana, dia):
    1) Para hoy y últimos 14 días: consulta el acumulado diario EXACTO nativo de Davis
       WeatherLink (`/historic/` -> suma horaria de `et` × 25.4 + lluvia diaria, con caché).
    2) Si la fecha es más antigua o no hay conexión WeatherLink: usa `weather_readings`
       en PostgreSQL (`MAX(et_day_mm)` o FAO-56).
    3) Fallback final: `riego_clima_diario`.
    """
    dia_n = normalizar_dia(dia)
    fecha_obj = yyww_dia_to_fecha(int(semana), dia_n)
    elev = STATION_ELEVATION_M.get(station_key, 2650.0)

    # Prioridad #1 en lluvia: Pluviómetro Manual registrado para esta fecha
    lluvia_manual_val = None
    try:
        from app.modules.estacion_meteorologica.services.weather_service import obtener_lluvia_manual_por_fechas
        man_map = obtener_lluvia_manual_por_fechas([fecha_obj], id_finca=1)
        if fecha_obj in man_map:
            lluvia_manual_val = round(float(man_map[fecha_obj]), 2)
    except Exception:
        pass

    def _aplicar_override_manual(res_dict):
        if lluvia_manual_val is not None:
            res_dict['precipitacion_mm'] = lluvia_manual_val
            res_dict['fuente_clima'] = f"PLUVIOMETRO_MANUAL+{res_dict.get('fuente_clima', '')}".rstrip('+')
            res_dict['lluvia_es_manual'] = True
        else:
            res_dict['lluvia_es_manual'] = False
        return res_dict

    # 1. Acumulado nativo Davis WeatherLink (idéntico a la app oficial de WeatherLink)
    try:
        hoy_ec = get_local_today()
        dias_diff = (hoy_ec - fecha_obj).days
        if 0 <= dias_diff <= 14:
            from app.modules.estacion_meteorologica.services.weather_service import get_weatherlink_client
            wl_client, _ = get_weatherlink_client(station_key)
            if wl_client:
                native = wl_client.get_native_daily_clima(fecha_obj)
                if native and (native.get('et_mm') is not None or native.get('rain_mm') is not None):
                    prec = round(max(0.0, float(native.get('rain_mm') or 0.0)), 2)
                    evap = round(max(0.0, float(native.get('et_mm') or 0.0)), 2)
                    return _aplicar_override_manual({
                        'fecha': fecha_obj.isoformat(),
                        'precipitacion_mm': prec,
                        'evaporacion_mm': evap,
                        'fuente_clima': 'WEATHERLINK_DAVIS',
                    })
    except Exception:
        pass

    # 2. Estación meteorológica nativa en PostgreSQL
    try:
        row = db.session.execute(
            text(
                """
                SELECT
                    MAX(COALESCE(rain_daily_mm, rain_mm, 0))::float AS rain_mm,
                    MAX(et_day_mm)::float AS et_davis,
                    MAX(temp_celsius)::float AS tmax,
                    MIN(temp_celsius)::float AS tmin,
                    AVG(temp_celsius)::float AS tmean,
                    AVG(humidity)::float AS rhmean,
                    AVG(COALESCE(solar_radiation, 0.0))::float AS solar_avg,
                    AVG(COALESCE(wind_speed, 0.0))::float AS wind_avg,
                    COUNT(*) AS n_lecturas
                FROM weather_readings
                WHERE station_key = :sk
                  AND (event_time AT TIME ZONE 'America/Guayaquil')::date = :f
                """
            ),
            {'sk': station_key, 'f': fecha_obj},
        ).mappings().first()

        if row and (row['n_lecturas'] or 0) > 0:
            prec = round(max(0.0, float(row['rain_mm'] or 0.0)), 2)
            if row['et_davis'] is not None and float(row['et_davis']) > 0:
                evap = round(float(row['et_davis']), 2)
                fuente = 'ESTACION_DAVIS'
            else:
                eto_calc = calcular_eto_fao56_desde_stats(
                    row['tmax'], row['tmin'], row['tmean'], row['rhmean'],
                    row['solar_avg'], row['wind_avg'], elev_m=elev,
                )
                evap = round(float(eto_calc or 0.0), 2)
                fuente = 'ESTACION_FAO56'
            return _aplicar_override_manual({
                'fecha': fecha_obj.isoformat(),
                'precipitacion_mm': prec,
                'evaporacion_mm': evap,
                'fuente_clima': fuente,
            })
    except Exception:
        db.session.rollback()

    # 3. Fallback: histórico climático de riegos
    try:
        cli = db.session.execute(
            text(
                """
                SELECT precipitacion_mm::float AS prec, evaporacion_mm::float AS evap
                FROM riego_clima_diario
                WHERE semana = :s AND dia = :d
                LIMIT 1
                """
            ),
            {'s': int(semana), 'd': dia_n},
        ).mappings().first()
        if cli:
            return _aplicar_override_manual({
                'fecha': fecha_obj.isoformat(),
                'precipitacion_mm': round(float(cli['prec'] or 0.0), 2),
                'evaporacion_mm': round(float(cli['evap'] or 0.0), 2),
                'fuente_clima': 'HISTORICO_CLIMA',
            })
    except Exception:
        db.session.rollback()

    return _aplicar_override_manual({
        'fecha': fecha_obj.isoformat(),
        'precipitacion_mm': 0.0,
        'evaporacion_mm': 0.0,
        'fuente_clima': 'SIN_DATO',
    })


def _mapa_bloques_vivo(id_finca: int = 1) -> dict[str, dict]:
    """
    Devuelve EXCLUSIVAMENTE los bloques productivos activos según el último Estado de Cultivo
    del ERP (`mrt_estado_cultivo_actual`), excluyendo bloques vacíos, en tumba o con abonos
    verdes / coberturas (MOSTAZA CALIENTE, VICIA-AVENA, EUCALIPTO, etc.) para que no se permita
    cargar riegos que distorsionen el índice.
    Usa `riego_bloques_catalogo` únicamente para enriquecer la bandera `es_modelo` y `semana_ref`
    (o como respaldo solo si el ERP no tuviera filas cargadas).
    """
    meta_cat = {}
    try:
        rows_cat = db.session.execute(
            text(
                """
                SELECT bloque, zona, cultivo, camas_activas::float AS camas_activas,
                       es_modelo, semana_ref
                FROM riego_bloques_catalogo
                """
            )
        ).mappings().all()
        for r in rows_cat:
            b = str(r['bloque']).strip().upper()
            meta_cat[b] = {
                'bloque': str(r['bloque']).strip(),
                'zona': (r['zona'] or 'SIN ZONA').strip(),
                'cultivo': (r['cultivo'] or 'SIN CULTIVO').strip(),
                'camas_activas': round(float(r['camas_activas'] or 0.0), 2),
                'es_modelo': bool(r['es_modelo']),
                'semana_ref': int(r['semana_ref'] or 0),
                'fuente': 'CATALOGO',
            }
    except Exception:
        db.session.rollback()

    bloques = {}
    erp_tiene_datos = False
    try:
        erp_total = db.session.execute(
            text("SELECT COUNT(*) FROM mrt_estado_cultivo_actual WHERE id_finca = :fid"),
            {'fid': int(id_finca or 1)},
        ).scalar() or 0
        erp_tiene_datos = erp_total > 0

        rows_erp = db.session.execute(
            text(
                """
                WITH agrupado AS (
                    SELECT
                        COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) AS bloque,
                        COALESCE(NULLIF(TRIM(zona), ''), 'SIN ZONA') AS zona,
                        UPPER(COALESCE(NULLIF(TRIM(producto_actual), ''), 'SIN CULTIVO')) AS cultivo,
                        SUM(COALESCE(cama_estandar, 0))::float AS camas
                    FROM mrt_estado_cultivo_actual
                    WHERE id_finca = :fid
                      AND COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) IS NOT NULL
                      AND COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) <> ''
                      AND COALESCE(cama_estandar, 0) > 0
                      AND UPPER(COALESCE(ultimo_evento, '')) NOT IN ('TUMBA', 'VACIO')
                      AND UPPER(COALESCE(producto_actual, '')) NOT IN ('', 'VACIO', 'TUMBA')
                      AND UPPER(COALESCE(producto_actual, '')) NOT LIKE '%MOSTAZA%'
                      AND UPPER(COALESCE(producto_actual, '')) NOT LIKE '%VICIA%'
                      AND UPPER(COALESCE(producto_actual, '')) NOT LIKE '%AVENA%'
                      AND UPPER(COALESCE(producto_actual, '')) NOT LIKE '%EUCALIPTO%'
                    GROUP BY 1, 2, 3
                ),
                ranked AS (
                    SELECT
                        bloque, zona, cultivo, camas,
                        SUM(camas) OVER (PARTITION BY bloque) AS camas_totales,
                        ROW_NUMBER() OVER (PARTITION BY bloque ORDER BY camas DESC) AS rn
                    FROM agrupado
                )
                SELECT bloque, zona, cultivo, camas_totales
                FROM ranked
                WHERE rn = 1
                """
            ),
            {'fid': int(id_finca or 1)},
        ).mappings().all()

        for r in rows_erp:
            b_orig = str(r['bloque']).strip()
            b_key = b_orig.upper()
            prev = meta_cat.get(b_key, {})
            bloques[b_key] = {
                'bloque': b_orig,
                'zona': (r['zona'] or prev.get('zona') or 'SIN ZONA').strip(),
                'cultivo': (r['cultivo'] or prev.get('cultivo') or 'SIN CULTIVO').strip(),
                'camas_activas': round(float(r['camas_totales'] or 0.0), 2),
                'es_modelo': bool(prev.get('es_modelo', False)),
                'semana_ref': prev.get('semana_ref', 0),
                'fuente': 'ERP_EN_VIVO',
            }
    except Exception:
        db.session.rollback()

    # Solo usar el catálogo histórico si el ERP no tiene ninguna fila cargada en mrt_estado_cultivo_actual
    if not erp_tiene_datos and not bloques:
        return meta_cat
    return bloques


def listar_bloques_activos(cultivo: str | None = None, zona: str | None = None, id_finca: int = 1) -> list[dict]:
    mapa = _mapa_bloques_vivo(id_finca=id_finca)
    out = list(mapa.values())
    if cultivo and cultivo.upper() != 'TODOS':
        c_up = cultivo.strip().upper()
        out = [b for b in out if (b['cultivo'] or '').upper() == c_up]
    if zona and zona.upper() != 'TODAS':
        z_up = zona.strip().upper()
        out = [b for b in out if (b['zona'] or '').upper() == z_up]

    def _sort_key(item):
        b = item['bloque']
        num = ''
        for ch in b:
            if ch.isdigit():
                num += ch
            else:
                break
        return (item['zona'], int(num) if num else 99999, b)

    out.sort(key=_sort_key)
    return out


def obtener_resumen() -> dict:
    stats = db.session.execute(
        text(
            """
            SELECT
                COUNT(*)::int AS total_registros,
                MIN(semana)::int AS semana_min,
                MAX(semana)::int AS semana_max,
                COUNT(DISTINCT bloque)::int AS total_bloques,
                COUNT(DISTINCT zona)::int AS total_zonas,
                COUNT(*) FILTER (WHERE origen = 'FORMULARIO_WEB')::int AS registros_web
            FROM riego_diario
            """
        )
    ).mappings().first()

    cultivos = [
        r[0]
        for r in db.session.execute(
            text("SELECT DISTINCT cultivo FROM riego_diario WHERE cultivo IS NOT NULL AND cultivo <> '' ORDER BY 1")
        ).all()
    ]
    zonas = [
        r[0]
        for r in db.session.execute(
            text("SELECT DISTINCT zona FROM riego_diario WHERE zona IS NOT NULL AND zona <> '' ORDER BY 1")
        ).all()
    ]
    total_ciclos = db.session.execute(text('SELECT COUNT(*)::int FROM riego_ciclos_finca')).scalar() or 0

    # Asegurar que cultivos/zonas vivos del ERP también aparezcan
    bloques_vivos = _mapa_bloques_vivo()
    cult_set = sorted(set(cultivos) | {b['cultivo'] for b in bloques_vivos.values() if b.get('cultivo')})
    zona_set = sorted(set(zonas) | {b['zona'] for b in bloques_vivos.values() if b.get('zona')})

    return {
        'total_registros': stats['total_registros'] if stats else 0,
        'semana_min': stats['semana_min'] if stats else None,
        'semana_max': stats['semana_max'] if stats else None,
        'total_bloques': stats['total_bloques'] if stats else 0,
        'total_zonas': stats['total_zonas'] if stats else 0,
        'registros_web': stats['registros_web'] if stats else 0,
        'total_ciclos': total_ciclos,
        'cultivos': cult_set,
        'zonas': zona_set,
        'parametros': parametros_tecnicos(),
    }


def obtener_planilla_dia(semana: int, dia: str, zona: str | None = None, cultivo: str | None = None) -> dict:
    """
    Devuelve la planilla de trabajo diaria para carga masiva de operarios por zona/cultivo:
    incluye todos los bloques activos + lo que ya esté guardado en `riego_diario` para esa fecha.
    """
    dia_n = normalizar_dia(dia)
    sem_i = int(semana)
    clima = obtener_clima_fecha(sem_i, dia_n)
    bloques = listar_bloques_activos(cultivo=cultivo, zona=zona)

    existentes_rows = db.session.execute(
        text(
            """
            SELECT id, bloque, veces_caminos::float AS veces_caminos, min_goteo::float AS min_goteo,
                   tipo_riego, precipitacion_mm::float AS precipitacion_mm,
                   riego_caminos_mm::float AS riego_caminos_mm,
                   riego_goteo_mm::float AS riego_goteo_mm,
                   evaporacion_mm::float AS evaporacion_mm,
                   aporte_total_mm::float AS aporte_total_mm,
                   balance_mm::float AS balance_mm,
                   observaciones, origen, usuario
            FROM riego_diario
            WHERE semana = :s AND dia = :d
            """
        ),
        {'s': sem_i, 'd': dia_n},
    ).mappings().all()
    existentes = {str(r['bloque']).strip().upper(): dict(r) for r in existentes_rows}

    filas = []
    for b in bloques:
        ex = existentes.get(b['bloque'].upper())
        filas.append({
            **b,
            'guardado': bool(ex),
            'registro_id': ex['id'] if ex else None,
            'veces_caminos': round(ex['veces_caminos'], 2) if ex else 0.0,
            'min_goteo': round(ex['min_goteo'], 2) if ex else 0.0,
            'tipo_riego': ex['tipo_riego'] if ex else 'SOLO_AGUA',
            'riego_caminos_mm': round(ex['riego_caminos_mm'], 3) if ex else 0.0,
            'riego_goteo_mm': round(ex['riego_goteo_mm'], 3) if ex else 0.0,
            'aporte_total_mm': round(ex['aporte_total_mm'], 3) if ex else clima['precipitacion_mm'],
            'balance_mm': round(ex['balance_mm'], 3) if ex else round(clima['precipitacion_mm'] - clima['evaporacion_mm'], 3),
            'observaciones': ex['observaciones'] if ex else '',
            'origen': ex['origen'] if ex else None,
        })

    return {
        'semana': sem_i,
        'dia': dia_n,
        'clima': clima,
        'filas': filas,
        'total_bloques': len(filas),
    }


def guardar_riego_diario(
    semana: int,
    bloque: str,
    dia: str,
    veces_caminos: float = 0.0,
    min_goteo: float = 0.0,
    tipo_riego: str = 'SOLO_AGUA',
    precipitacion_mm: float | None = None,
    evaporacion_mm: float | None = None,
    observaciones: str | None = None,
    usuario: str | None = None,
    commit: bool = True,
    mapa_bloques_cache: dict | None = None,
    clima_cache: dict | None = None,
) -> dict:
    """
    Calcula las láminas en mm desde los datos de campo (veces caminos + minutos goteo)
    y realiza UPSERT en `riego_diario` (PostgreSQL).
    """
    sem_i = int(semana)
    dia_n = normalizar_dia(dia)
    orden_dia = MAPA_ORDEN_DIA.get(dia_n, 0)
    fecha_obj = yyww_dia_to_fecha(sem_i, dia_n)
    bloque_norm = str(bloque).strip()
    veces_num = parsear_numero_campo(veces_caminos, 0.0)
    mins_num = parsear_numero_campo(min_goteo, 0.0)
    # Caminos siempre va con agua; tipo_riego (Agua vs Comida/Fertilizante) aplica al goteo
    tipo_norm = normalizar_tipo_riego(tipo_riego) if mins_num > 0 else 'SOLO_AGUA'

    mapa_blq = mapa_bloques_cache if mapa_bloques_cache is not None else _mapa_bloques_vivo()
    info_blq = mapa_blq.get(bloque_norm.upper(), {})
    zona = info_blq.get('zona') or 'SIN ZONA'
    cultivo = info_blq.get('cultivo') or 'SIN CULTIVO'
    bloque_canon = info_blq.get('bloque') or bloque_norm

    if precipitacion_mm is None or evaporacion_mm is None:
        clima = clima_cache if clima_cache is not None else obtener_clima_fecha(sem_i, dia_n)
        if precipitacion_mm is None:
            precipitacion_mm = clima['precipitacion_mm']
        if evaporacion_mm is None:
            evaporacion_mm = clima['evaporacion_mm']

    calc = calcular_registro_diario_mm(
        veces_caminos=veces_num,
        min_goteo=mins_num,
        precipitacion_mm=precipitacion_mm,
        evaporacion_mm=evaporacion_mm,
    )

    obs_clean = (observaciones or '').strip() or None

    row = db.session.execute(
        text(
            """
            INSERT INTO riego_diario (
                finca, semana, fecha, zona, bloque, cultivo, dia, orden_dia,
                veces_caminos, min_goteo, tipo_riego, precipitacion_mm,
                riego_caminos_mm, riego_goteo_mm, evaporacion_mm,
                aporte_total_mm, balance_mm, observaciones, origen, usuario, updated_at
            ) VALUES (
                'PYGAN', :semana, :fecha, :zona, :bloque, :cultivo, :dia, :orden_dia,
                :veces_caminos, :min_goteo, :tipo_riego, :precipitacion_mm,
                :riego_caminos_mm, :riego_goteo_mm, :evaporacion_mm,
                :aporte_total_mm, :balance_mm, :observaciones, 'FORMULARIO_WEB', :usuario, CURRENT_TIMESTAMP
            )
            ON CONFLICT (semana, bloque, dia) DO UPDATE SET
                fecha = EXCLUDED.fecha,
                zona = EXCLUDED.zona,
                cultivo = EXCLUDED.cultivo,
                orden_dia = EXCLUDED.orden_dia,
                veces_caminos = EXCLUDED.veces_caminos,
                min_goteo = EXCLUDED.min_goteo,
                tipo_riego = EXCLUDED.tipo_riego,
                precipitacion_mm = EXCLUDED.precipitacion_mm,
                riego_caminos_mm = EXCLUDED.riego_caminos_mm,
                riego_goteo_mm = EXCLUDED.riego_goteo_mm,
                evaporacion_mm = EXCLUDED.evaporacion_mm,
                aporte_total_mm = EXCLUDED.aporte_total_mm,
                balance_mm = EXCLUDED.balance_mm,
                observaciones = EXCLUDED.observaciones,
                origen = 'FORMULARIO_WEB',
                usuario = EXCLUDED.usuario,
                updated_at = CURRENT_TIMESTAMP
            RETURNING id
            """
        ),
        {
            'semana': sem_i,
            'fecha': fecha_obj,
            'zona': zona,
            'bloque': bloque_canon,
            'cultivo': cultivo,
            'dia': dia_n,
            'orden_dia': orden_dia,
            'veces_caminos': calc['veces_caminos'],
            'min_goteo': calc['min_goteo'],
            'tipo_riego': tipo_norm,
            'precipitacion_mm': calc['precipitacion_mm'],
            'riego_caminos_mm': calc['riego_caminos_mm'],
            'riego_goteo_mm': calc['riego_goteo_mm'],
            'evaporacion_mm': calc['evaporacion_mm'],
            'aporte_total_mm': calc['aporte_total_mm'],
            'balance_mm': calc['balance_mm'],
            'observaciones': obs_clean,
            'usuario': usuario,
        },
    ).first()

    if commit:
        db.session.commit()

    return {
        'id': row[0] if row else None,
        'semana': sem_i,
        'fecha': fecha_obj.isoformat(),
        'bloque': bloque_canon,
        'dia': dia_n,
        'zona': zona,
        'cultivo': cultivo,
        'tipo_riego': tipo_norm,
        'observaciones': obs_clean,
        'origen': 'FORMULARIO_WEB',
        **calc,
    }


def guardar_lote_riegos(
    semana: int,
    dia: str,
    items: list[dict],
    precipitacion_mm: float | None = None,
    evaporacion_mm: float | None = None,
    usuario: str | None = None,
) -> dict:
    sem_i = int(semana)
    dia_n = normalizar_dia(dia)
    mapa_blq = _mapa_bloques_vivo()
    clima = obtener_clima_fecha(sem_i, dia_n)
    guardados = []
    omitidos_inactivos = []
    for it in items:
        blq = (it.get('bloque') or '').strip()
        if not blq:
            continue
        if mapa_blq and blq.upper() not in mapa_blq:
            omitidos_inactivos.append(blq)
            continue
        reg = guardar_riego_diario(
            semana=sem_i,
            bloque=blq,
            dia=dia_n,
            veces_caminos=parsear_numero_campo(it.get('veces_caminos'), 0.0),
            min_goteo=parsear_numero_campo(it.get('min_goteo'), 0.0),
            tipo_riego=it.get('tipo_riego') or 'SOLO_AGUA',
            precipitacion_mm=parsear_numero_campo(precipitacion_mm, 0.0) if precipitacion_mm is not None else clima['precipitacion_mm'],
            evaporacion_mm=parsear_numero_campo(evaporacion_mm, 0.0) if evaporacion_mm is not None else clima['evaporacion_mm'],
            observaciones=it.get('observaciones'),
            usuario=usuario,
            commit=False,
            mapa_bloques_cache=mapa_blq,
            clima_cache=clima,
        )
        guardados.append(reg)
    db.session.commit()
    return {'guardados': len(guardados), 'omitidos_inactivos': omitidos_inactivos, 'registros': guardados}


def listar_registros_riegos(
    semana: int | None = None,
    zona: str | None = None,
    bloque: str | None = None,
    cultivo: str | None = None,
    origen: str | None = None,
    tipo_riego: str | None = None,
    solo_con_riego: bool = False,
    page: int = 1,
    per_page: int = 50,
) -> dict:
    conds = []
    params = {}
    if semana:
        conds.append('semana = :semana')
        params['semana'] = int(semana)
    if zona and zona.upper() != 'TODAS':
        conds.append('UPPER(zona) = :zona')
        params['zona'] = zona.strip().upper()
    if bloque and bloque.upper() != 'TODOS':
        conds.append('UPPER(bloque) = :bloque')
        params['bloque'] = bloque.strip().upper()
    if cultivo and cultivo.upper() != 'TODOS':
        conds.append('UPPER(cultivo) = :cultivo')
        params['cultivo'] = cultivo.strip().upper()
    if origen and origen.upper() != 'TODOS':
        conds.append('origen = :origen')
        params['origen'] = origen.strip().upper()
    if tipo_riego and tipo_riego.upper() != 'TODOS':
        conds.append('tipo_riego = :tipo_riego')
        params['tipo_riego'] = normalizar_tipo_riego(tipo_riego)
    if solo_con_riego:
        conds.append('(veces_caminos > 0 OR min_goteo > 0)')

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ''
    total = db.session.execute(text(f'SELECT COUNT(*)::int FROM riego_diario {where_sql}'), params).scalar() or 0

    page = max(1, int(page or 1))
    per_page = max(10, min(int(per_page or 50), 200))
    offset = (page - 1) * per_page

    rows = db.session.execute(
        text(
            f"""
            SELECT id, semana, fecha, zona, bloque, cultivo, dia, orden_dia,
                   veces_caminos::float AS veces_caminos,
                   min_goteo::float AS min_goteo,
                   tipo_riego,
                   precipitacion_mm::float AS precipitacion_mm,
                   riego_caminos_mm::float AS riego_caminos_mm,
                   riego_goteo_mm::float AS riego_goteo_mm,
                   evaporacion_mm::float AS evaporacion_mm,
                   aporte_total_mm::float AS aporte_total_mm,
                   balance_mm::float AS balance_mm,
                   observaciones, origen, usuario, updated_at
            FROM riego_diario
            {where_sql}
            ORDER BY semana DESC, orden_dia DESC, bloque ASC
            LIMIT :lim OFFSET :off
            """
        ),
        {**params, 'lim': per_page, 'off': offset},
    ).mappings().all()

    items = []
    for r in rows:
        d = dict(r)
        d['fecha'] = d['fecha'].isoformat() if d.get('fecha') else None
        d['updated_at'] = d['updated_at'].isoformat() if d.get('updated_at') else None
        items.append(d)

    return {
        'total': total,
        'page': page,
        'per_page': per_page,
        'pages': max(1, (total + per_page - 1) // per_page),
        'items': items,
    }


def eliminar_registro_web(rec_id: int) -> tuple[bool, str]:
    row = db.session.execute(
        text('SELECT id, origen FROM riego_diario WHERE id = :id'),
        {'id': int(rec_id)},
    ).mappings().first()
    if not row:
        return False, 'Registro no encontrado.'
    if row['origen'] != 'FORMULARIO_WEB':
        return False, 'Solo se pueden eliminar registros ingresados desde el formulario web (el histórico está protegido).'
    db.session.execute(text('DELETE FROM riego_diario WHERE id = :id'), {'id': int(rec_id)})
    db.session.commit()
    return True, 'Registro de riego eliminado.'


def generar_excel_riegos(
    semana: int | None = None,
    zona: str | None = None,
    bloque: str | None = None,
    cultivo: str | None = None,
    origen: str | None = None,
    solo_con_riego: bool = False,
) -> BytesIO:
    res = listar_registros_riegos(
        semana=semana, zona=zona, bloque=bloque, cultivo=cultivo,
        origen=origen, solo_con_riego=solo_con_riego, page=1, per_page=200,
    )
    # Si hay más de 200 registros, traer hasta 15,000 para Excel
    conds, params = [], {}
    if semana:
        conds.append('semana = :semana'); params['semana'] = int(semana)
    if zona and zona.upper() != 'TODAS':
        conds.append('UPPER(zona) = :zona'); params['zona'] = zona.strip().upper()
    if bloque and bloque.upper() != 'TODOS':
        conds.append('UPPER(bloque) = :bloque'); params['bloque'] = bloque.strip().upper()
    if cultivo and cultivo.upper() != 'TODOS':
        conds.append('UPPER(cultivo) = :cultivo'); params['cultivo'] = cultivo.strip().upper()
    if origen and origen.upper() != 'TODOS':
        conds.append('origen = :origen'); params['origen'] = origen.strip().upper()
    if solo_con_riego:
        conds.append('(veces_caminos > 0 OR min_goteo > 0)')
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ''
    rows = db.session.execute(
        text(
            f"""
            SELECT semana, fecha, dia, zona, bloque, cultivo, tipo_riego,
                   veces_caminos::float, min_goteo::float,
                   precipitacion_mm::float, riego_caminos_mm::float, riego_goteo_mm::float,
                   aporte_total_mm::float, evaporacion_mm::float, balance_mm::float,
                   origen, observaciones
            FROM riego_diario
            {where_sql}
            ORDER BY semana DESC, orden_dia DESC, bloque ASC
            LIMIT 15000
            """
        ),
        params,
    ).all()

    wb = Workbook()
    ws = wb.active
    ws.title = 'Riegos_mm'
    headers = [
        'Semana', 'Fecha', 'Día', 'Zona', 'Bloque', 'Cultivo', 'Tipo Riego',
        'Veces Caminos', 'Min Goteo', 'Lluvia (mm)', 'Caminos (mm)',
        'Goteo (mm)', 'Aporte Total (mm)', 'Evaporación/ETo (mm)',
        'Balance (mm)', 'Origen', 'Observaciones',
    ]
    fill = PatternFill(start_color='1E3A5F', end_color='1E3A5F', fill_type='solid')
    font = Font(color='FFFFFF', bold=True)
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=h)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(horizontal='center')

    for r_idx, r in enumerate(rows, 2):
        vals = [
            r[0], r[1].isoformat() if r[1] else '', r[2], r[3], r[4], r[5], r[6],
            round(r[7], 2), round(r[8], 2), round(r[9], 2), round(r[10], 3),
            round(r[11], 3), round(r[12], 3), round(r[13], 2), round(r[14], 3),
            r[15], r[16] or '',
        ]
        for c_idx, v in enumerate(vals, 1):
            ws.cell(row=r_idx, column=c_idx, value=v)

    for col in ws.columns:
        max_len = max((len(str(c.value or '')) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 3, 30)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def listar_ciclos(cultivo: str | None = None, solo_modelos: bool = False) -> list[dict]:
    conds, params = [], {}
    if cultivo and cultivo.upper() != 'TODOS':
        conds.append('UPPER(cultivo_ciclo) = :cultivo')
        params['cultivo'] = cultivo.strip().upper()
    if solo_modelos:
        conds.append("tipo_bloque = 'bq_modelo'")
    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ''
    rows = db.session.execute(
        text(f'SELECT * FROM riego_ciclos_finca {where_sql} ORDER BY bloque, orden_ciclo'),
        params,
    ).mappings().all()
    return [dict(r) for r in rows]


def obtener_comparativo_ciclo(id_ciclo_bloque: str, id_ciclo_modelo: str) -> dict:
    def _serie(id_ciclo: str) -> dict[int, dict]:
        rows = db.session.execute(
            text(
                """
                SELECT
                    cs.num_semana_ciclo,
                    cs.semana_ciclo_txt,
                    cs.semana,
                    cs.etapa_semana,
                    cs.tallos_semana,
                    ROUND(COALESCE(SUM(rd.precipitacion_mm), 0)::numeric, 2)::float AS precipitacion_mm,
                    ROUND(COALESCE(SUM(rd.riego_caminos_mm), 0)::numeric, 2)::float AS riego_caminos_mm,
                    ROUND(COALESCE(SUM(rd.riego_goteo_mm), 0)::numeric, 2)::float AS riego_goteo_mm,
                    ROUND(COALESCE(SUM(rd.aporte_total_mm), 0)::numeric, 2)::float AS aporte_total_mm,
                    ROUND(COALESCE(SUM(rd.evaporacion_mm), 0)::numeric, 2)::float AS evaporacion_mm,
                    ROUND(COALESCE(SUM(rd.min_goteo), 0)::numeric, 1)::float AS min_goteo_sem,
                    ROUND(COALESCE(SUM(rd.veces_caminos), 0)::numeric, 1)::float AS veces_caminos_sem
                FROM riego_ciclos_semanal cs
                LEFT JOIN riego_diario rd
                    ON rd.bloque = cs.bloque AND rd.semana = cs.semana
                WHERE cs.id_ciclo = :idc
                GROUP BY cs.num_semana_ciclo, cs.semana_ciclo_txt, cs.semana, cs.etapa_semana, cs.tallos_semana
                ORDER BY cs.num_semana_ciclo
                """
            ),
            {'idc': id_ciclo},
        ).mappings().all()
        return {int(r['num_semana_ciclo']): dict(r) for r in rows}

    s_blq = _serie(id_ciclo_bloque)
    s_mod = _serie(id_ciclo_modelo)
    todas_sem = sorted(set(s_blq.keys()) | set(s_mod.keys()))

    comparativo = []
    for n in todas_sem:
        b = s_blq.get(n)
        m = s_mod.get(n)
        comparativo.append({
            'num_semana_ciclo': n,
            'semana_ciclo': f'Sem {n:02d}',
            'semana_real_bloque': b['semana'] if b else None,
            'etapa_semana': b['etapa_semana'] if b else (m['etapa_semana'] if m else None),
            'tallos_semana': b['tallos_semana'] if b else 0,
            'min_goteo_sem': b['min_goteo_sem'] if b else 0.0,
            'veces_caminos_sem': b['veces_caminos_sem'] if b else 0.0,
            'precipitacion_mm': b['precipitacion_mm'] if b else 0.0,
            'riego_caminos_mm': b['riego_caminos_mm'] if b else 0.0,
            'riego_goteo_mm': b['riego_goteo_mm'] if b else 0.0,
            'evaporacion_mm': b['evaporacion_mm'] if b else 0.0,
            'aporte_bloque_mm': b['aporte_total_mm'] if b else 0.0,
            'meta_modelo_mm': m['aporte_total_mm'] if m else None,
        })

    return {
        'id_ciclo_bloque': id_ciclo_bloque,
        'id_ciclo_modelo': id_ciclo_modelo,
        'semanas': comparativo,
    }


def obtener_estado_zonas_semana(semana: int, dia: str, zona_activa: str | None = None) -> dict:
    """
    Retorna:
    - Estado de avance por cada zona para (semana, dia) (para la barra deslizable estilo Fenogramas).
    - Tira de los 7 días calendario de esa semana con bandera `es_hoy`, `es_futuro` y estado de carga.
    """
    sem_i = int(semana)
    dia_n = normalizar_dia(dia)
    hoy = get_local_today()
    fecha_sel = yyww_dia_to_fecha(sem_i, dia_n)

    bloques = listar_bloques_activos()
    zonas_bloques: dict[str, list[str]] = {}
    for b in bloques:
        z = (b.get('zona') or 'SIN ZONA').strip()
        zonas_bloques.setdefault(z, []).append(b['bloque'].upper())

    # Registros de toda la semana seleccionada (para estado de zonas del día y estado de los 7 días)
    rows_sem = db.session.execute(
        text(
            """
            SELECT dia, UPPER(TRIM(zona)) AS zona_up, UPPER(TRIM(bloque)) AS blq_up,
                   origen, veces_caminos::float AS veces_caminos, min_goteo::float AS min_goteo,
                   riego_goteo_mm::float AS goteo_mm, riego_caminos_mm::float AS caminos_mm
            FROM riego_diario
            WHERE semana = :s
            """
        ),
        {'s': sem_i},
    ).mappings().all()

    por_dia_blq: dict[str, dict[str, dict]] = {d: {} for d in DIAS_SEMANA}
    for r in rows_sem:
        d_k = normalizar_dia(r['dia'])
        por_dia_blq[d_k][r['blq_up']] = dict(r)

    def _ord_zona(zname):
        digits = ''.join(ch for ch in zname if ch.isdigit())
        prefix = ''.join(ch for ch in zname if not ch.isdigit()).strip()
        return (prefix, int(digits) if digits else 9999, zname)

    zonas_sorted = sorted(zonas_bloques.keys(), key=_ord_zona)
    zona_sel_canon = None
    if zona_activa:
        for z in zonas_sorted:
            if z.upper() == zona_activa.strip().upper():
                zona_sel_canon = z
                break
    if not zona_sel_canon and zonas_sorted:
        zona_sel_canon = zonas_sorted[0]

    # Estado por zona para el día seleccionado
    day_map = por_dia_blq.get(dia_n, {})
    zonas_estado = []
    for z in zonas_sorted:
        blqs = zonas_bloques[z]
        total_b = len(blqs)
        cargados_web = 0
        cargados_total = 0
        regados = 0
        sum_got = 0.0
        sum_cam = 0.0
        for b_up in blqs:
            rec = day_map.get(b_up)
            if rec:
                cargados_total += 1
                if rec['origen'] == 'FORMULARIO_WEB':
                    cargados_web += 1
                if (rec['min_goteo'] or 0) > 0 or (rec['veces_caminos'] or 0) > 0:
                    regados += 1
                sum_got += float(rec['goteo_mm'] or 0.0)
                sum_cam += float(rec['caminos_mm'] or 0.0)
        zonas_estado.append({
            'zona': z,
            'total_bloques': total_b,
            'cargados_web': cargados_web,
            'cargados_total': cargados_total,
            'regados': regados,
            'completo': (total_b > 0 and cargados_total >= total_b),
            'completo_web': (total_b > 0 and cargados_web >= total_b),
            'goteo_prom_mm': round(sum_got / total_b, 2) if total_b else 0.0,
            'caminos_prom_mm': round(sum_cam / total_b, 2) if total_b else 0.0,
        })

    # Tira de los 7 días de la semana
    dias_info = []
    blqs_zona_sel = zonas_bloques.get(zona_sel_canon, []) if zona_sel_canon else []
    for d in DIAS_SEMANA:
        f_d = yyww_dia_to_fecha(sem_i, d)
        dm = por_dia_blq.get(d, {})
        z_carg = sum(1 for b_up in blqs_zona_sel if b_up in dm)
        z_web = sum(1 for b_up in blqs_zona_sel if b_up in dm and dm[b_up]['origen'] == 'FORMULARIO_WEB')
        zonas_con_datos = 0
        for z in zonas_sorted:
            if any(b_up in dm for b_up in zonas_bloques[z]):
                zonas_con_datos += 1
        dias_info.append({
            'dia': d,
            'dia_corto': DIAS_CORTO_ES.get(d, d[:3]),
            'fecha': f_d.isoformat(),
            'dia_num': f'{f_d.day:02d}',
            'mes_corto': MESES_CORTO_ES[f_d.month],
            'fecha_larga': f"{d} {f_d.day:02d} {MESES_CORTO_ES[f_d.month]} {f_d.year}",
            'es_hoy': (f_d == hoy),
            'es_futuro': (f_d > hoy),
            'zona_cargada': (len(blqs_zona_sel) > 0 and z_carg >= len(blqs_zona_sel)),
            'zona_cargada_web': (len(blqs_zona_sel) > 0 and z_web >= len(blqs_zona_sel)),
            'zonas_con_datos': zonas_con_datos,
            'total_zonas': len(zonas_sorted),
        })

    return {
        'semana': sem_i,
        'dia': dia_n,
        'zona_activa': zona_sel_canon,
        'fecha_sel': fecha_sel.isoformat(),
        'fecha_sel_larga': f"{dia_n} {fecha_sel.day:02d} DE {MESES_CORTO_ES[fecha_sel.month]} {fecha_sel.year}",
        'es_hoy': (fecha_sel == hoy),
        'es_futuro': (fecha_sel > hoy),
        'es_pasado': (fecha_sel < hoy),
        'hoy_iso': hoy.isoformat(),
        'hoy_semana': yyww_actual(),
        'hoy_dia': dia_actual_es(),
        'dias_semana': dias_info,
        'zonas': zonas_estado,
    }


def obtener_buckets_con_riego(
    por_dia: bool = True,
    pm: str | None = None,
    bloque_f: str | None = None,
    zona: str | None = None,
    fecha_min: date | None = None,
    fecha_max: date | None = None,
    semanas_permitidas: list[str] | None = None,
) -> list[str]:
    """
    Devuelve fechas (ISO) o semanas (YYWW) presentes en `riego_diario` que coinciden con los
    filtros activos, para incluir días/semanas recientes con riegos registrados (ej. HOY) en la
    gráfica de Tensiometría aunque todavía no existan lecturas de tensiómetros para ese día.
    """
    conds = ["(riego_goteo_mm > 0 OR riego_caminos_mm > 0 OR origen = 'FORMULARIO_WEB')"]
    params = {}
    if pm and pm != 'TODOS':
        pms_list = [t.strip().upper() for t in str(pm).split(',') if t.strip() and t.strip().upper() != 'TODOS']
        if pms_list:
            conds.append('UPPER(TRIM(cultivo)) = ANY(:pms)')
            params['pms'] = pms_list
    if bloque_f and bloque_f != 'TODOS':
        conds.append('UPPER(TRIM(bloque)) = :blq')
        params['blq'] = bloque_f.strip().upper()
    if zona and zona != 'TODAS':
        conds.append('UPPER(TRIM(zona)) = :zona')
        params['zona'] = zona.strip().upper()

    try:
        if por_dia:
            if fecha_min is not None:
                conds.append('fecha >= :fmin')
                params['fmin'] = fecha_min
            if fecha_max is not None:
                conds.append('fecha <= :fmax')
                params['fmax'] = fecha_max
            if semanas_permitidas:
                sems_i = [int(s) for s in semanas_permitidas if str(s).strip().isdigit()]
                if sems_i:
                    conds.append('semana = ANY(:sems)')
                    params['sems'] = sems_i
            where_sql = ' AND '.join(conds)
            rows = db.session.execute(
                text(f"SELECT DISTINCT fecha FROM riego_diario WHERE {where_sql} ORDER BY fecha ASC"),
                params,
            ).all()
            return [r[0].isoformat() for r in rows if r[0] is not None]
        else:
            if semanas_permitidas:
                sems_i = [int(s) for s in semanas_permitidas if str(s).strip().isdigit()]
                if sems_i:
                    conds.append('semana = ANY(:sems)')
                    params['sems'] = sems_i
            if fecha_min is not None:
                conds.append('fecha >= :fmin')
                params['fmin'] = fecha_min
            if fecha_max is not None:
                conds.append('fecha <= :fmax')
                params['fmax'] = fecha_max
            where_sql = ' AND '.join(conds)
            rows = db.session.execute(
                text(f"SELECT DISTINCT semana FROM riego_diario WHERE {where_sql} ORDER BY semana ASC"),
                params,
            ).all()
            return [str(int(r[0])) for r in rows if r[0] is not None]
    except Exception:
        db.session.rollback()
        return []


def obtener_series_riego_para_tensiometria(
    buckets_sorted: list[str],
    por_dia: bool = True,
    pm: str | None = None,
    bloque_f: str | None = None,
    zona: str | None = None,
) -> dict:
    """
    Devuelve las series alineadas 1:1 con `buckets_sorted` para el gráfico combinado de Tensiometría:
    - `riego_goteo_mm`: lámina de aporte por goteros (mm).
    - `riego_caminos_mm`: lámina de aporte por riego de caminos / ducha (mm).
    - `riego_total_mm`: suma `riego_goteo_mm + riego_caminos_mm` (mm).

    Por Día (`por_dia=True`): lámina diaria exacta del bloque (o promedio diario de los bloques filtrados).
    Por Semana (`por_dia=False`): SUMA los aportes diarios de cada bloque en la semana (mm/semana),
    y promedia entre bloques si hay varios seleccionados.
    """
    n = len(buckets_sorted)
    if n == 0:
        return {
            'riego_goteo_mm': [],
            'riego_caminos_mm': [],
            'riego_total_mm': [],
            'eto_mm': [],
            'goteo_total_mm': 0.0,
            'caminos_total_mm': 0.0,
            'riego_total_periodo_mm': 0.0,
            'eto_total_mm': 0.0,
        }

    conds = []
    params = {}
    if pm and pm != 'TODOS':
        pms_list = [t.strip().upper() for t in str(pm).split(',') if t.strip() and t.strip().upper() != 'TODOS']
        if pms_list:
            conds.append('UPPER(TRIM(cultivo)) = ANY(:pms)')
            params['pms'] = pms_list
    if bloque_f and bloque_f != 'TODOS':
        conds.append('UPPER(TRIM(bloque)) = :blq')
        params['blq'] = bloque_f.strip().upper()
    if zona and zona != 'TODAS':
        conds.append('UPPER(TRIM(zona)) = :zona')
        params['zona'] = zona.strip().upper()

    mapa_got = {}
    mapa_cam = {}
    mapa_eto = {}

    try:
        if por_dia:
            fechas_ok = []
            for b in buckets_sorted:
                try:
                    fechas_ok.append(date.fromisoformat(str(b)[:10]))
                except Exception:
                    pass
            if fechas_ok:
                conds.append('fecha = ANY(:fechas)')
                params['fechas'] = fechas_ok
                where_sql = ' AND '.join(conds)
                rows = db.session.execute(
                    text(
                        f"""
                        SELECT fecha,
                               ROUND(AVG(riego_goteo_mm)::numeric, 2)::float AS goteo_mm,
                               ROUND(AVG(riego_caminos_mm)::numeric, 2)::float AS caminos_mm
                        FROM riego_diario
                        WHERE {where_sql}
                        GROUP BY fecha
                        """
                    ),
                    params,
                ).mappings().all()
                for r in rows:
                    k = r['fecha'].isoformat()
                    mapa_got[k] = float(r['goteo_mm'] or 0.0)
                    mapa_cam[k] = float(r['caminos_mm'] or 0.0)

                # Evapotranspiración diaria: 1) base histórica clima_diario, 2) sobre-escritura en vivo WeatherLink
                rows_cli = db.session.execute(
                    text(
                        """
                        SELECT fecha, MAX(evaporacion_mm)::float AS evap_mm
                        FROM riego_clima_diario
                        WHERE fecha = ANY(:fechas)
                        GROUP BY fecha
                        """
                    ),
                    {'fechas': fechas_ok},
                ).mappings().all()
                for rc in rows_cli:
                    if rc['fecha'] and rc['evap_mm'] is not None:
                        mapa_eto[rc['fecha'].isoformat()] = round(float(rc['evap_mm']), 2)

                elev = STATION_ELEVATION_M.get('finca1', 2650.0)
                rows_wl = db.session.execute(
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
                        WHERE station_key = 'finca1'
                          AND (event_time AT TIME ZONE 'America/Guayaquil')::date = ANY(:fechas)
                        GROUP BY 1
                        """
                    ),
                    {'fechas': fechas_ok},
                ).mappings().all()
                for rw in rows_wl:
                    fk = rw['fecha_ec'].isoformat()
                    if rw['et_davis'] is not None and float(rw['et_davis']) > 0:
                        mapa_eto[fk] = round(float(rw['et_davis']), 2)
                    elif fk not in mapa_eto:
                        calc_et = calcular_eto_fao56_desde_stats(
                            rw['tmax'], rw['tmin'], rw['tmean'], rw['rhmean'],
                            rw['solar_avg'], rw['wind_avg'], elev_m=elev,
                        )
                        if calc_et is not None:
                            mapa_eto[fk] = round(float(calc_et), 2)
        else:
            sems_int = []
            for b in buckets_sorted:
                try:
                    sems_int.append(int(str(b).strip()))
                except Exception:
                    pass
            if sems_int:
                conds.append('semana = ANY(:semanas)')
                params['semanas'] = sems_int
                where_sql = ' AND '.join(conds)
                rows = db.session.execute(
                    text(
                        f"""
                        WITH semanal_bloque AS (
                            SELECT semana, bloque,
                                   SUM(riego_goteo_mm) AS sum_got,
                                   SUM(riego_caminos_mm) AS sum_cam
                            FROM riego_diario
                            WHERE {where_sql}
                            GROUP BY semana, bloque
                        )
                        SELECT semana,
                               ROUND(AVG(sum_got)::numeric, 2)::float AS goteo_mm,
                               ROUND(AVG(sum_cam)::numeric, 2)::float AS caminos_mm
                        FROM semanal_bloque
                        GROUP BY semana
                        """
                    ),
                    params,
                ).mappings().all()
                for r in rows:
                    k = str(int(r['semana']))
                    mapa_got[k] = float(r['goteo_mm'] or 0.0)
                    mapa_cam[k] = float(r['caminos_mm'] or 0.0)

                # Suma semanal de Evapotranspiración (ETo mm/semana)
                rows_eto_s = db.session.execute(
                    text(
                        """
                        SELECT semana, ROUND(SUM(evaporacion_mm)::numeric, 2)::float AS eto_sem
                        FROM riego_clima_diario
                        WHERE semana = ANY(:semanas)
                        GROUP BY semana
                        """
                    ),
                    {'semanas': sems_int},
                ).mappings().all()
                for re_s in rows_eto_s:
                    mapa_eto[str(int(re_s['semana']))] = float(re_s['eto_sem'] or 0.0)

                # Fallback para semanas más recientes que aún no estén en riego_clima_diario: WeatherLink diario sumado por semana ISO
                sems_falt = [s for s in sems_int if str(s) not in mapa_eto]
                if sems_falt:
                    elev = STATION_ELEVATION_M.get('finca1', 2650.0)
                    rows_wl_d = db.session.execute(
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
                            WHERE station_key = 'finca1'
                              AND event_time >= NOW() - INTERVAL '180 days'
                            GROUP BY 1
                            """
                        )
                    ).mappings().all()
                    eto_por_sem = {}
                    for rw in rows_wl_d:
                        f_ec = rw['fecha_ec']
                        iso_y, iso_w, _ = f_ec.isocalendar()
                        sk = str((iso_y % 100) * 100 + iso_w)
                        if int(sk) not in sems_falt:
                            continue
                        if rw['et_davis'] is not None and float(rw['et_davis']) > 0:
                            val = float(rw['et_davis'])
                        else:
                            val = float(calcular_eto_fao56_desde_stats(
                                rw['tmax'], rw['tmin'], rw['tmean'], rw['rhmean'],
                                rw['solar_avg'], rw['wind_avg'], elev_m=elev,
                            ) or 0.0)
                        eto_por_sem[sk] = round(eto_por_sem.get(sk, 0.0) + val, 2)
                    mapa_eto.update(eto_por_sem)
    except Exception:
        db.session.rollback()

    serie_got = [round(mapa_got.get(str(b), 0.0), 2) for b in buckets_sorted]
    serie_cam = [round(mapa_cam.get(str(b), 0.0), 2) for b in buckets_sorted]
    serie_tot = [round(g + c, 2) for g, c in zip(serie_got, serie_cam)]
    serie_eto = [mapa_eto.get(str(b)) for b in buckets_sorted]
    eto_nums = [v for v in serie_eto if v is not None]

    return {
        'riego_goteo_mm': serie_got,
        'riego_caminos_mm': serie_cam,
        'riego_total_mm': serie_tot,
        'eto_mm': serie_eto,
        'goteo_total_mm': round(sum(serie_got), 2),
        'caminos_total_mm': round(sum(serie_cam), 2),
        'riego_total_periodo_mm': round(sum(serie_tot), 2),
        'eto_total_mm': round(sum(eto_nums), 2) if eto_nums else 0.0,
    }


def obtener_balance_ultimo_dia(
    pm: str | None = None,
    bloque_f: str | None = None,
    zona: str | None = None,
) -> dict | None:
    """
    Calcula el aporte hídrico y balance (Aporte Total - ETo) del ÚLTIMO DÍA con datos
    para el filtro activo (Cultivo, Bloque, Zona), alimentando el gráfico Bullet Chart
    estilo Power BI en el Dashboard de Tensiometría.
    """
    conds = ['fecha IS NOT NULL']
    params = {}
    if pm and pm != 'TODOS':
        pms_list = [t.strip().upper() for t in str(pm).split(',') if t.strip() and t.strip().upper() != 'TODOS']
        if pms_list:
            conds.append('UPPER(TRIM(cultivo)) = ANY(:pms)')
            params['pms'] = pms_list
    if bloque_f and bloque_f != 'TODOS':
        conds.append('UPPER(TRIM(bloque)) = :blq')
        params['blq'] = bloque_f.strip().upper()
    if zona and zona != 'TODAS':
        conds.append('UPPER(TRIM(zona)) = :zona')
        params['zona'] = zona.strip().upper()

    where_sql = ' AND '.join(conds)
    try:
        row = db.session.execute(
            text(
                f"""
                SELECT
                    fecha,
                    ROUND(AVG(precipitacion_mm)::numeric, 2)::float AS lluvia_mm,
                    ROUND(AVG(riego_goteo_mm)::numeric, 2)::float AS goteros_mm,
                    ROUND(AVG(riego_caminos_mm)::numeric, 2)::float AS caminos_mm,
                    ROUND(AVG(evaporacion_mm)::numeric, 2)::float AS evap_hist_mm,
                    COUNT(*)::int AS bloques_n
                FROM riego_diario
                WHERE {where_sql}
                  AND fecha <= (NOW() AT TIME ZONE 'America/Guayaquil')::date
                GROUP BY fecha
                HAVING AVG(evaporacion_mm) > 0
                    OR AVG(precipitacion_mm) > 0
                    OR AVG(riego_goteo_mm) > 0
                    OR AVG(riego_caminos_mm) > 0
                    OR fecha = (NOW() AT TIME ZONE 'America/Guayaquil')::date
                ORDER BY fecha DESC
                LIMIT 1
                """
            ),
            params,
        ).mappings().first()

        if not row or not row['fecha']:
            return None

        f_ult = row['fecha']
        lluvia = float(row['lluvia_mm'] or 0.0)
        goteros = float(row['goteros_mm'] or 0.0)
        caminos = float(row['caminos_mm'] or 0.0)
        eto = float(row['evap_hist_mm'] or 0.0)

        # Sobrescribir lluvia y ETo con la estación WeatherLink nativa si tiene lecturas para ese día
        elev = STATION_ELEVATION_M.get('finca1', 2650.0)
        rw = db.session.execute(
            text(
                """
                SELECT
                    MAX(COALESCE(rain_daily_mm, rain_mm, 0))::float AS rain_wl,
                    MAX(et_day_mm)::float AS et_davis,
                    MAX(temp_celsius)::float AS tmax,
                    MIN(temp_celsius)::float AS tmin,
                    AVG(temp_celsius)::float AS tmean,
                    AVG(humidity)::float AS rhmean,
                    AVG(COALESCE(solar_radiation, 0.0))::float AS solar_avg,
                    AVG(COALESCE(wind_speed, 0.0))::float AS wind_avg,
                    COUNT(*) AS n_wl
                FROM weather_readings
                WHERE station_key = 'finca1'
                  AND (event_time AT TIME ZONE 'America/Guayaquil')::date = :f
                """
            ),
            {'f': f_ult},
        ).mappings().first()

        if rw and (rw['n_wl'] or 0) > 0:
            if rw['rain_wl'] is not None:
                lluvia = round(max(0.0, float(rw['rain_wl'])), 2)
            if rw['et_davis'] is not None and float(rw['et_davis']) > 0:
                eto = round(float(rw['et_davis']), 2)
            elif eto <= 0:
                calc_et = calcular_eto_fao56_desde_stats(
                    rw['tmax'], rw['tmin'], rw['tmean'], rw['rhmean'],
                    rw['solar_avg'], rw['wind_avg'], elev_m=elev,
                )
                if calc_et is not None:
                    eto = round(float(calc_et), 2)

        aporte = round(lluvia + goteros + caminos, 2)
        balance = round(aporte - eto, 2)
        pct = round((aporte / eto) * 100.0, 1) if eto > 0 else (100.0 if aporte > 0 else 0.0)

        return {
            'fecha': f_ult.isoformat(),
            'lluvia_mm': round(lluvia, 2),
            'goteros_mm': round(goteros, 2),
            'caminos_mm': round(caminos, 2),
            'riego_mm': round(goteros + caminos, 2),
            'aporte_total_mm': aporte,
            'eto_mm': round(eto, 2),
            'balance_mm': balance,
            'cumplimiento_pct': pct,
            'bloques_n': int(row['bloques_n'] or 0),
        }
    except Exception:
        db.session.rollback()
        return None
