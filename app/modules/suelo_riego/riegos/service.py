"""
Servicio PostgreSQL nativo para Registro y Cálculo de Riegos en mm (L/m²).
Integra:
- Histórico oficial migrado a PostgreSQL (`riego_diario`, `riego_bloques_catalogo`,
  `riego_clima_diario`, `riego_ciclos_finca`, `riego_ciclos_semanal`).
- Catálogo vivo de bloques/cultivos/zonas desde `mrt_estado_cultivo_actual`.
- Precipitación y Evapotranspiración (ETo) diarias automáticas desde la Estación Meteorológica
  nativa (`weather_readings`).
"""
from datetime import date, timedelta
from io import BytesIO
from openpyxl import Workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy import text

from app.extensions import db
from app.shared.utils import get_local_today
from app.modules.estacion_meteorologica.services.local_weather_db import (
    STATION_ELEVATION_M,
    calcular_eto_fao56_desde_stats,
)
from app.modules.suelo_riego.riegos.calculos import (
    AREA_CAMA_M2,
    DIAS_SEMANA,
    MAPA_ORDEN_DIA,
    calcular_m3_desde_mm,
    calcular_registro_diario_mm,
    dia_actual_es,
    fecha_to_yyww_dia,
    normalizar_dia,
    normalizar_tipo_riego,
    parametros_tecnicos,
    parsear_numero_campo,
    yyww_actual,
    yyww_dia_to_fecha,
    yyww_to_monday,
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


def _mapa_bloques_todos(id_finca: int = 1) -> dict[str, dict]:
    """
    Retorna TODOS los bloques físicos de la finca para la planilla de registro de riegos:
    - Todos los bloques productivos activos de `_mapa_bloques_vivo()` con `activo_erp=True`.
    - También los bloques que aún figuran como VACIO / TUMBA o cobertura en `mrt_estado_cultivo_actual`,
      `riego_bloques_catalogo` o `dim_bloques` con `activo_erp=False`, para permitir registrar riegos
      en bloques recién sembrados (ej. 51C) antes de cargar el nuevo Excel de Estado de Cultivo,
      SIN alterar el denominador `:n_activos` de los promedios ni el avance de zonas.
    """
    vivos = _mapa_bloques_vivo(id_finca=id_finca)
    todos: dict[str, dict] = {}
    for b_up, info in vivos.items():
        todos[b_up] = {**info, 'activo_erp': True}

    # 1. Respaldo desde riego_bloques_catalogo (para recuperar cultivo histórico de bloques tumbados)
    cat_map = {}
    try:
        rows_cat = db.session.execute(
            text("SELECT bloque, zona, cultivo, camas_activas::float AS camas_activas, es_modelo, semana_ref FROM riego_bloques_catalogo")
        ).mappings().all()
        for r in rows_cat:
            b_orig = str(r['bloque'] or '').strip()
            if not b_orig:
                continue
            cat_map[b_orig.upper()] = {
                'bloque': b_orig,
                'zona': (r['zona'] or 'SIN ZONA').strip(),
                'cultivo': (r['cultivo'] or 'SIN CULTIVO').strip(),
                'camas_activas': round(float(r['camas_activas'] or 0.0), 2),
                'es_modelo': bool(r['es_modelo']),
                'semana_ref': int(r['semana_ref'] or 0),
            }
    except Exception:
        db.session.rollback()

    # 2. Bloques físicos en mrt_estado_cultivo_actual que quedaron fuera de _mapa_bloques_vivo (TUMBA/VACIO/cobertura)
    try:
        rows_inact = db.session.execute(
            text(
                """
                SELECT
                    COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) AS bloque,
                    MAX(COALESCE(NULLIF(TRIM(zona), ''), 'SIN ZONA')) AS zona,
                    MAX(UPPER(COALESCE(NULLIF(TRIM(producto_actual), ''), 'VACIO'))) AS producto,
                    SUM(COALESCE(cama_estandar, 0))::float AS camas
                FROM mrt_estado_cultivo_actual
                WHERE id_finca = :fid
                  AND COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) IS NOT NULL
                  AND COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) <> ''
                GROUP BY 1
                """
            ),
            {'fid': int(id_finca or 1)},
        ).mappings().all()
        for r in rows_inact:
            b_orig = str(r['bloque'] or '').strip()
            b_up = b_orig.upper()
            if not b_up or b_up in todos:
                continue
            cat_prev = cat_map.get(b_up, {})
            prod_raw = (r['producto'] or 'VACIO').strip().upper()
            # Si el ERP dice VACIO/TUMBA, mostrar referencia útil sin engañar al operario
            cultivo_lbl = prod_raw if prod_raw not in ('', 'VACIO', 'TUMBA') else (cat_prev.get('cultivo') or 'VACIO / RECIÉN SEMBRADO')
            camas_val = round(float(r['camas'] or 0.0), 2)
            if camas_val <= 0:
                camas_val = float(cat_prev.get('camas_activas') or 0.0)
            todos[b_up] = {
                'bloque': b_orig,
                'zona': (r['zona'] or cat_prev.get('zona') or 'SIN ZONA').strip(),
                'cultivo': cultivo_lbl,
                'camas_activas': camas_val,
                'es_modelo': bool(cat_prev.get('es_modelo', False)),
                'semana_ref': cat_prev.get('semana_ref', 0),
                'fuente': 'ERP_INACTIVO',
                'activo_erp': False,
            }
    except Exception:
        db.session.rollback()

    # 3. Cualquier bloque restante en riego_bloques_catalogo
    for b_up, cinfo in cat_map.items():
        if b_up not in todos:
            todos[b_up] = {**cinfo, 'fuente': 'CATALOGO', 'activo_erp': False}

    # 4. Cualquier bloque restante en dim_bloques
    try:
        rows_db = db.session.execute(
            text(
                """
                SELECT COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) AS bloque,
                       MAX(COALESCE(NULLIF(TRIM(zona), ''), 'SIN ZONA')) AS zona
                FROM dim_bloques
                WHERE id_finca = :fid
                  AND COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) IS NOT NULL
                  AND COALESCE(NULLIF(TRIM(blq), ''), TRIM(codigo_bloque)) <> ''
                GROUP BY 1
                """
            ),
            {'fid': int(id_finca or 1)},
        ).mappings().all()
        for r in rows_db:
            b_orig = str(r['bloque'] or '').strip()
            b_up = b_orig.upper()
            if not b_up or b_up in todos:
                continue
            todos[b_up] = {
                'bloque': b_orig,
                'zona': (r['zona'] or 'SIN ZONA').strip(),
                'cultivo': 'VACIO / RECIÉN SEMBRADO',
                'camas_activas': 0.0,
                'es_modelo': False,
                'semana_ref': 0,
                'fuente': 'DIM_BLOQUES',
                'activo_erp': False,
            }
    except Exception:
        db.session.rollback()

    return todos


def _sort_bloques_key(item):
    b = item['bloque']
    num = ''
    for ch in b:
        if ch.isdigit():
            num += ch
        else:
            break
    return (item['zona'], int(num) if num else 99999, b)


def listar_bloques_activos(cultivo: str | None = None, zona: str | None = None, id_finca: int = 1) -> list[dict]:
    mapa = _mapa_bloques_vivo(id_finca=id_finca)
    out = [{**v, 'activo_erp': True} for v in mapa.values()]
    if cultivo and cultivo.upper() != 'TODOS':
        c_up = cultivo.strip().upper()
        out = [b for b in out if (b['cultivo'] or '').upper() == c_up]
    if zona and zona.upper() != 'TODAS':
        z_up = zona.strip().upper()
        out = [b for b in out if (b['zona'] or '').upper() == z_up]

    out.sort(key=_sort_bloques_key)
    return out


def listar_bloques_planilla(cultivo: str | None = None, zona: str | None = None, id_finca: int = 1) -> list[dict]:
    """Lista TODOS los bloques físicos de la zona/finca (activos + en tumba/recién sembrados) para la planilla de registro."""
    mapa = _mapa_bloques_todos(id_finca=id_finca)
    out = list(mapa.values())
    if cultivo and cultivo.upper() != 'TODOS':
        c_up = cultivo.strip().upper()
        out = [b for b in out if (b['cultivo'] or '').upper() == c_up]
    if zona and zona.upper() != 'TODAS':
        z_up = zona.strip().upper()
        out = [b for b in out if (b['zona'] or '').upper() == z_up]

    out.sort(key=_sort_bloques_key)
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
    incluye TODOS los bloques físicos de la zona (activos + en descanso/recién sembrados)
    + lo que ya esté guardado en `riego_diario` para esa fecha.
    """
    dia_n = normalizar_dia(dia)
    sem_i = int(semana)
    clima = obtener_clima_fecha(sem_i, dia_n)
    bloques = listar_bloques_planilla(cultivo=cultivo, zona=zona)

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

    mapa_blq = mapa_bloques_cache if mapa_bloques_cache is not None else _mapa_bloques_todos()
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
    mapa_blq = _mapa_bloques_todos()
    clima = obtener_clima_fecha(sem_i, dia_n)

    # Identificar bloques que ya tenían registro guardado ese día (para permitir ponerlos en 0 si se corrige)
    existentes_dia = set(
        str(r[0]).strip().upper()
        for r in db.session.execute(
            text("SELECT bloque FROM riego_diario WHERE semana = :s AND dia = :d"),
            {'s': sem_i, 'd': dia_n},
        ).all()
        if r[0]
    )

    guardados = []
    omitidos_inactivos = []
    for it in items:
        blq = (it.get('bloque') or '').strip()
        if not blq:
            continue
        b_up = blq.upper()
        info_b = mapa_blq.get(b_up)
        veces_val = parsear_numero_campo(it.get('veces_caminos'), 0.0)
        mins_val = parsear_numero_campo(it.get('min_goteo'), 0.0)
        obs_val = (it.get('observaciones') or '').strip()

        # Regla anti-distorsión: si el bloque figura vacío/tumbado en el último censo (`activo_erp=False`)
        # y NO tiene riego ni observaciones ni registro previo ese día, no insertamos fila en cero
        # para no alterar promedios ni indicadores de la zona. Si SÍ recibió riego (ej. 51C recién sembrado),
        # se guarda normalmente!
        es_activo = bool(info_b.get('activo_erp', True)) if info_b else False
        if not es_activo and veces_val <= 0 and mins_val <= 0 and not obs_val and b_up not in existentes_dia:
            omitidos_inactivos.append(blq)
            continue

        reg = guardar_riego_diario(
            semana=sem_i,
            bloque=blq,
            dia=dia_n,
            veces_caminos=veces_val,
            min_goteo=mins_val,
            tipo_riego=it.get('tipo_riego') or 'SOLO_AGUA',
            precipitacion_mm=parsear_numero_campo(precipitacion_mm, 0.0) if precipitacion_mm is not None else clima['precipitacion_mm'],
            evaporacion_mm=parsear_numero_campo(evaporacion_mm, 0.0) if evaporacion_mm is not None else clima['evaporacion_mm'],
            observaciones=obs_val or None,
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


def _mapa_camas_bloques_m3(id_finca: int = 1) -> dict[str, float]:
    """
    Retorna el número de camas estándar activas por bloque (clave en MAYÚSCULAS)
    combinando `riego_bloques_catalogo` (respaldo histórico para bloques ya tumbados)
    y `_mapa_bloques_vivo` (estado vivo del ERP `mrt_estado_cultivo_actual`).
    """
    camas: dict[str, float] = {}
    try:
        rows_cat = db.session.execute(
            text("SELECT UPPER(TRIM(bloque)) AS b, camas_activas::float AS c FROM riego_bloques_catalogo")
        ).mappings().all()
        for r in rows_cat:
            if r['b'] and (r['c'] or 0) > 0:
                camas[str(r['b'])] = float(r['c'])
    except Exception:
        db.session.rollback()

    vivo = _mapa_bloques_todos(id_finca=id_finca)
    for b_up, info in vivo.items():
        c_val = float(info.get('camas_activas') or 0.0)
        if c_val > 0:
            camas[b_up] = c_val
    return camas


def _orden_zona_finca(zname: str) -> tuple:
    z = (zname or 'SIN ZONA').strip().upper()
    digits = ''.join(ch for ch in z if ch.isdigit())
    prefix = ''.join(ch for ch in z if not ch.isdigit()).strip()
    return (prefix, int(digits) if digits else 9999, z)


def generar_excel_riegos(
    semana: int | None = None,
    zona: str | None = None,
    bloque: str | None = None,
    cultivo: str | None = None,
    origen: str | None = None,
    solo_con_riego: bool = False,
    tipo_riego: str | None = None,
    fecha_desde: str | None = None,
    fecha_hasta: str | None = None,
    q: str | None = None,
) -> BytesIO:
    conds, params = [], {}
    if semana:
        conds.append('semana = :semana')
        params['semana'] = int(semana)
    if zona and zona.strip().upper() != 'TODAS':
        conds.append('UPPER(TRIM(zona)) = :zona')
        params['zona'] = zona.strip().upper()
    if bloque and bloque.strip().upper() != 'TODOS':
        conds.append('UPPER(TRIM(bloque)) = :bloque')
        params['bloque'] = bloque.strip().upper()
    if cultivo and cultivo.strip().upper() != 'TODOS':
        conds.append('UPPER(TRIM(cultivo)) = :cultivo')
        params['cultivo'] = cultivo.strip().upper()
    if origen and origen.strip().upper() != 'TODOS':
        conds.append('UPPER(TRIM(origen)) = :origen')
        params['origen'] = origen.strip().upper()
    if tipo_riego and tipo_riego.strip().upper() != 'TODOS':
        conds.append('UPPER(TRIM(tipo_riego)) = :tipo_riego')
        params['tipo_riego'] = normalizar_tipo_riego(tipo_riego)
    if fecha_desde and str(fecha_desde).strip():
        try:
            params['f_desde'] = date.fromisoformat(str(fecha_desde).strip()[:10])
            conds.append('fecha >= :f_desde')
        except Exception:
            pass
    if fecha_hasta and str(fecha_hasta).strip():
        try:
            params['f_hasta'] = date.fromisoformat(str(fecha_hasta).strip()[:10])
            conds.append('fecha <= :f_hasta')
        except Exception:
            pass
    if q and str(q).strip():
        params['q_like'] = f"%{str(q).strip()}%"
        conds.append(
            "(bloque ILIKE :q_like OR cultivo ILIKE :q_like OR zona ILIKE :q_like "
            "OR CAST(semana AS TEXT) ILIKE :q_like OR COALESCE(observaciones, '') ILIKE :q_like)"
        )
    if solo_con_riego:
        conds.append('(veces_caminos > 0 OR min_goteo > 0)')

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ''

    # Para la matriz m³ por Zona × Día: si no hay filtro temporal (ni semana ni fechas),
    # omitir días puramente en cero para no inflar con cientos de columnas vacías.
    tiene_filtro_temporal = bool(semana or 'f_desde' in params or 'f_hasta' in params)
    mat_conds = list(conds) + ['fecha IS NOT NULL']
    if not tiene_filtro_temporal and not solo_con_riego:
        mat_conds.append('(veces_caminos > 0 OR min_goteo > 0)')
    where_mat_sql = f"WHERE {' AND '.join(mat_conds)}"

    camas_map = _mapa_camas_bloques_m3(id_finca=1)

    rows_mat = db.session.execute(
        text(
            f"""
            SELECT semana, fecha, dia,
                   COALESCE(NULLIF(TRIM(zona), ''), 'SIN ZONA') AS zona,
                   UPPER(TRIM(bloque)) AS bloque,
                   COALESCE(riego_caminos_mm, 0)::float AS cam_mm,
                   COALESCE(riego_goteo_mm, 0)::float AS got_mm
            FROM riego_diario
            {where_mat_sql}
            ORDER BY fecha ASC, zona ASC, bloque ASC
            """
        ),
        params,
    ).all()

    # Acumular m³ por (zona, fecha) separado en Caminos y Goteros
    mat_cam: dict[tuple[str, date], float] = {}
    mat_got: dict[tuple[str, date], float] = {}
    fechas_meta: dict[date, tuple[int, str]] = {}
    zonas_set: set[str] = set()

    for r in rows_mat:
        sem_v, f_obj, dia_v, z_v, blq_v, cam_mm, got_mm = r
        if not f_obj:
            continue
        z_clean = str(z_v or 'SIN ZONA').strip().upper()
        zonas_set.add(z_clean)
        if f_obj not in fechas_meta:
            fechas_meta[f_obj] = (int(sem_v or 0), normalizar_dia(dia_v))
        camas_b = camas_map.get(blq_v, 0.0)
        if cam_mm > 0 and camas_b > 0:
            mat_cam[(z_clean, f_obj)] = mat_cam.get((z_clean, f_obj), 0.0) + calcular_m3_desde_mm(cam_mm, camas_b)
        if got_mm > 0 and camas_b > 0:
            mat_got[(z_clean, f_obj)] = mat_got.get((z_clean, f_obj), 0.0) + calcular_m3_desde_mm(got_mm, camas_b)

    # Si no se filtró una zona/bloque/cultivo específico, incluir también zonas activas de la finca aunque tengan 0
    if not (zona and zona.strip().upper() != 'TODAS') and not (bloque and bloque.strip().upper() != 'TODOS') and not (cultivo and cultivo.strip().upper() != 'TODOS') and not (q and str(q).strip()):
        for info_b in _mapa_bloques_vivo(id_finca=1).values():
            z_b = str(info_b.get('zona') or '').strip().upper()
            if z_b and z_b != 'SIN ZONA':
                zonas_set.add(z_b)

    fechas_sorted = sorted(fechas_meta.keys())
    zonas_sorted = sorted(zonas_set, key=_orden_zona_finca)

    wb = Workbook()

    # =========================================================================
    # HOJA 1: MATRIZ ZONAS × DÍAS (m³) — RIEGO CAMINOS Y RIEGO GOTEROS
    # =========================================================================
    ws_m = wb.active
    ws_m.title = 'Matriz_Zonas_m3'

    thin_side = Side(style='thin', color='CBD5E1')
    med_navy = Side(style='medium', color='0F172A')
    border_cell = Border(left=thin_side, right=thin_side, top=thin_side, bottom=thin_side)
    border_sub = Border(left=thin_side, right=thin_side, top=med_navy, bottom=med_navy)

    fill_title = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    fill_subhdr = PatternFill(start_color='E2E8F0', end_color='E2E8F0', fill_type='solid')
    fill_hdr = PatternFill(start_color='1E3A5F', end_color='1E3A5F', fill_type='solid')
    fill_sem_a = PatternFill(start_color='DBEAFE', end_color='DBEAFE', fill_type='solid')
    fill_sem_b = PatternFill(start_color='E0E7FF', end_color='E0E7FF', fill_type='solid')
    fill_cam_lbl = PatternFill(start_color='EFF6FF', end_color='EFF6FF', fill_type='solid')
    fill_cam_sub = PatternFill(start_color='BFDBFE', end_color='BFDBFE', fill_type='solid')
    fill_got_lbl = PatternFill(start_color='FFF7ED', end_color='FFF7ED', fill_type='solid')
    fill_got_sub = PatternFill(start_color='FED7AA', end_color='FED7AA', fill_type='solid')
    fill_tot_lbl = PatternFill(start_color='ECFDF5', end_color='ECFDF5', fill_type='solid')
    fill_tot_grand = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    fill_col_tot = PatternFill(start_color='F8FAFC', end_color='F8FAFC', fill_type='solid')

    font_title = Font(color='FFFFFF', bold=True, size=12)
    font_subinfo = Font(color='334155', italic=True, size=9)
    font_hdr = Font(color='FFFFFF', bold=True, size=10)
    font_sem = Font(color='1E3A8A', bold=True, size=9)
    font_cam_lbl = Font(color='1E40AF', bold=True, size=10)
    font_cam_sub = Font(color='1E3A8A', bold=True, size=10)
    font_got_lbl = Font(color='9A3412', bold=True, size=10)
    font_got_sub = Font(color='7C2D12', bold=True, size=10)
    font_tot_lbl = Font(color='166534', bold=True, size=10)
    font_grand = Font(color='FFFFFF', bold=True, size=10)
    font_zona = Font(color='0F172A', bold=True, size=10)
    font_num = Font(color='0F172A', size=10)
    font_zero = Font(color='94A3B8', size=10)
    font_tot_col = Font(color='0F172A', bold=True, size=10)

    n_fechas = len(fechas_sorted)
    total_col_idx = 3 + n_fechas
    last_col_letter = get_column_letter(max(total_col_idx, 3))

    filtros_txt = []
    if semana:
        filtros_txt.append(f"Semana {semana}")
    if 'f_desde' in params:
        filtros_txt.append(f"Desde {params['f_desde'].isoformat()}")
    if 'f_hasta' in params:
        filtros_txt.append(f"Hasta {params['f_hasta'].isoformat()}")
    if zona and zona.strip().upper() != 'TODAS':
        filtros_txt.append(f"Zona: {zona.strip().upper()}")
    if cultivo and cultivo.strip().upper() != 'TODOS':
        filtros_txt.append(f"Cultivo: {cultivo.strip().upper()}")
    if tipo_riego and tipo_riego.strip().upper() != 'TODOS':
        filtros_txt.append(f"Tipo: {normalizar_tipo_riego(tipo_riego)}")
    alcance_str = ' · '.join(filtros_txt) if filtros_txt else 'Histórico (días con riego registrado)'

    ws_m.merge_cells(f"A1:{last_col_letter}1")
    c_t = ws_m.cell(row=1, column=1, value='VOLUMEN DE RIEGO POR ZONA Y DÍA (m³) — RIEGO CAMINOS Y RIEGO GOTEROS')
    c_t.fill = fill_title
    c_t.font = font_title
    c_t.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws_m.row_dimensions[1].height = 26

    ws_m.merge_cells(f"A2:{last_col_letter}2")
    c_s = ws_m.cell(
        row=2, column=1,
        value=(
            f"Alcance: {alcance_str}  |  Conversión a m³: 1 cama = {int(AREA_CAMA_M2)} m² · "
            "Caminos = veces × 60 L/cama × camas / 1000 · Goteros = min × 7.931 L/min/cama × camas / 1000"
        ),
    )
    c_s.fill = fill_subhdr
    c_s.font = font_subinfo
    c_s.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws_m.row_dimensions[2].height = 19
    ws_m.row_dimensions[3].height = 8

    if not fechas_sorted or not zonas_sorted:
        ws_m.cell(row=4, column=1, value='No se encontraron registros de riego con los filtros seleccionados.').font = Font(italic=True, color='64748B')
    else:
        # Fila 4: Semana ISO sobre cada día
        ws_m.cell(row=4, column=1, value='APLICACIÓN').fill = fill_subhdr
        ws_m.cell(row=4, column=1).font = Font(color='334155', bold=True, size=9)
        ws_m.cell(row=4, column=1).alignment = Alignment(horizontal='center', vertical='center')
        ws_m.cell(row=4, column=1).border = border_cell

        ws_m.cell(row=4, column=2, value='FINCA').fill = fill_subhdr
        ws_m.cell(row=4, column=2).font = Font(color='334155', bold=True, size=9)
        ws_m.cell(row=4, column=2).alignment = Alignment(horizontal='center', vertical='center')
        ws_m.cell(row=4, column=2).border = border_cell

        prev_sem = None
        sem_toggle = False
        for i_f, f_obj in enumerate(fechas_sorted):
            col_i = 3 + i_f
            sem_v, _ = fechas_meta[f_obj]
            if sem_v != prev_sem:
                sem_toggle = not sem_toggle
                prev_sem = sem_v
            c_sem = ws_m.cell(row=4, column=col_i, value=f"Sem {sem_v}" if sem_v else '')
            c_sem.fill = fill_sem_a if sem_toggle else fill_sem_b
            c_sem.font = font_sem
            c_sem.alignment = Alignment(horizontal='center', vertical='center')
            c_sem.border = border_cell

        c_st = ws_m.cell(row=4, column=total_col_idx, value='ACUMULADO')
        c_st.fill = fill_subhdr
        c_st.font = Font(color='0F172A', bold=True, size=9)
        c_st.alignment = Alignment(horizontal='center', vertical='center')
        c_st.border = border_cell
        ws_m.row_dimensions[4].height = 18

        # Fila 5: Encabezado principal (Tipo de Riego | Zona | Días... | Total m³)
        hdrs_m = ['Tipo de Riego', 'Zona']
        for f_obj in fechas_sorted:
            _, dia_n = fechas_meta[f_obj]
            d_corto = DIAS_CORTO_ES.get(dia_n, dia_n[:3])
            hdrs_m.append(f"{d_corto} {f_obj.strftime('%d/%m/%Y')}")
        hdrs_m.append('Total (m³)')

        for col_i, txt_h in enumerate(hdrs_m, 1):
            c_h = ws_m.cell(row=5, column=col_i, value=txt_h)
            c_h.fill = fill_hdr
            c_h.font = font_hdr
            c_h.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)
            c_h.border = border_cell
        ws_m.row_dimensions[5].height = 24

        first_day_col = get_column_letter(3)
        last_day_col = get_column_letter(2 + n_fechas)

        def _escribir_bloque_tipo(start_row: int, etiqueta: str, sub_etiqueta: str, data_map: dict, lbl_fill, lbl_font, sub_fill, sub_font) -> tuple[dict[str, int], int]:
            row_by_zona: dict[str, int] = {}
            cur_r = start_row
            for z_nom in zonas_sorted:
                row_by_zona[z_nom] = cur_r
                c1 = ws_m.cell(row=cur_r, column=1, value=etiqueta)
                c1.fill = lbl_fill
                c1.font = lbl_font
                c1.alignment = Alignment(horizontal='left', vertical='center')
                c1.border = border_cell

                c2 = ws_m.cell(row=cur_r, column=2, value=z_nom)
                c2.font = font_zona
                c2.alignment = Alignment(horizontal='left', vertical='center')
                c2.border = border_cell

                for i_f, f_obj in enumerate(fechas_sorted):
                    col_i = 3 + i_f
                    val_m3 = round(float(data_map.get((z_nom, f_obj), 0.0)), 2)
                    cv = ws_m.cell(row=cur_r, column=col_i, value=val_m3)
                    cv.number_format = '#,##0.00'
                    cv.font = font_num if val_m3 > 0 else font_zero
                    cv.alignment = Alignment(horizontal='right', vertical='center')
                    cv.border = border_cell

                ct = ws_m.cell(row=cur_r, column=total_col_idx, value=f"=SUM({first_day_col}{cur_r}:{last_day_col}{cur_r})")
                ct.number_format = '#,##0.00'
                ct.fill = fill_col_tot
                ct.font = font_tot_col
                ct.alignment = Alignment(horizontal='right', vertical='center')
                ct.border = border_cell
                ws_m.row_dimensions[cur_r].height = 19
                cur_r += 1

            # Fila Subtotal del bloque
            sub_row = cur_r
            cs1 = ws_m.cell(row=sub_row, column=1, value=sub_etiqueta)
            cs1.fill = sub_fill
            cs1.font = sub_font
            cs1.alignment = Alignment(horizontal='left', vertical='center')
            cs1.border = border_sub

            cs2 = ws_m.cell(row=sub_row, column=2, value='TODAS LAS ZONAS')
            cs2.fill = sub_fill
            cs2.font = sub_font
            cs2.alignment = Alignment(horizontal='left', vertical='center')
            cs2.border = border_sub

            for i_f in range(n_fechas):
                col_i = 3 + i_f
                col_l = get_column_letter(col_i)
                cs_v = ws_m.cell(row=sub_row, column=col_i, value=f"=SUM({col_l}{start_row}:{col_l}{sub_row - 1})")
                cs_v.number_format = '#,##0.00'
                cs_v.fill = sub_fill
                cs_v.font = sub_font
                cs_v.alignment = Alignment(horizontal='right', vertical='center')
                cs_v.border = border_sub

            cs_t = ws_m.cell(row=sub_row, column=total_col_idx, value=f"=SUM({first_day_col}{sub_row}:{last_day_col}{sub_row})")
            cs_t.number_format = '#,##0.00'
            cs_t.fill = sub_fill
            cs_t.font = sub_font
            cs_t.alignment = Alignment(horizontal='right', vertical='center')
            cs_t.border = border_sub
            ws_m.row_dimensions[sub_row].height = 22
            return row_by_zona, sub_row

        # Bloque 1: Riego Caminos (m³)
        rows_cam, sub_cam_row = _escribir_bloque_tipo(
            start_row=6,
            etiqueta='Riego Caminos (m³)',
            sub_etiqueta='SUBTOTAL RIEGO CAMINOS (m³)',
            data_map=mat_cam,
            lbl_fill=fill_cam_lbl,
            lbl_font=font_cam_lbl,
            sub_fill=fill_cam_sub,
            sub_font=font_cam_sub,
        )

        # Separador visual
        ws_m.row_dimensions[sub_cam_row + 1].height = 8

        # Bloque 2: Riego Goteros (m³)
        rows_got, sub_got_row = _escribir_bloque_tipo(
            start_row=sub_cam_row + 2,
            etiqueta='Riego Goteros (m³)',
            sub_etiqueta='SUBTOTAL RIEGO GOTEROS (m³)',
            data_map=mat_got,
            lbl_fill=fill_got_lbl,
            lbl_font=font_got_lbl,
            sub_fill=fill_got_sub,
            sub_font=font_got_sub,
        )

        # Separador visual
        ws_m.row_dimensions[sub_got_row + 1].height = 8

        # Bloque 3: Total por Zona (Caminos + Goteros) (m³) con fórmulas vivas
        cur_tot_r = sub_got_row + 2
        for z_nom in zonas_sorted:
            r_cam = rows_cam[z_nom]
            r_got = rows_got[z_nom]
            c1 = ws_m.cell(row=cur_tot_r, column=1, value='Total Zona (Cam + Got) m³')
            c1.fill = fill_tot_lbl
            c1.font = font_tot_lbl
            c1.alignment = Alignment(horizontal='left', vertical='center')
            c1.border = border_cell

            c2 = ws_m.cell(row=cur_tot_r, column=2, value=z_nom)
            c2.font = font_zona
            c2.alignment = Alignment(horizontal='left', vertical='center')
            c2.border = border_cell

            for i_f in range(n_fechas):
                col_i = 3 + i_f
                col_l = get_column_letter(col_i)
                cv = ws_m.cell(row=cur_tot_r, column=col_i, value=f"={col_l}{r_cam}+{col_l}{r_got}")
                cv.number_format = '#,##0.00'
                cv.font = font_num
                cv.alignment = Alignment(horizontal='right', vertical='center')
                cv.border = border_cell

            ct = ws_m.cell(row=cur_tot_r, column=total_col_idx, value=f"=SUM({first_day_col}{cur_tot_r}:{last_day_col}{cur_tot_r})")
            ct.number_format = '#,##0.00'
            ct.fill = fill_col_tot
            ct.font = font_tot_col
            ct.alignment = Alignment(horizontal='right', vertical='center')
            ct.border = border_cell
            ws_m.row_dimensions[cur_tot_r].height = 19
            cur_tot_r += 1

        # Fila TOTAL GENERAL FINCA (m³)
        grand_row = cur_tot_r
        cg1 = ws_m.cell(row=grand_row, column=1, value='TOTAL GENERAL FINCA (m³)')
        cg1.fill = fill_tot_grand
        cg1.font = font_grand
        cg1.alignment = Alignment(horizontal='left', vertical='center')
        cg1.border = border_sub

        cg2 = ws_m.cell(row=grand_row, column=2, value='CAMINOS + GOTEROS')
        cg2.fill = fill_tot_grand
        cg2.font = font_grand
        cg2.alignment = Alignment(horizontal='left', vertical='center')
        cg2.border = border_sub

        for i_f in range(n_fechas):
            col_i = 3 + i_f
            col_l = get_column_letter(col_i)
            cgv = ws_m.cell(row=grand_row, column=col_i, value=f"={col_l}{sub_cam_row}+{col_l}{sub_got_row}")
            cgv.number_format = '#,##0.00'
            cgv.fill = fill_tot_grand
            cgv.font = font_grand
            cgv.alignment = Alignment(horizontal='right', vertical='center')
            cgv.border = border_sub

        cgt = ws_m.cell(row=grand_row, column=total_col_idx, value=f"=SUM({first_day_col}{grand_row}:{last_day_col}{grand_row})")
        cgt.number_format = '#,##0.00'
        cgt.fill = fill_tot_grand
        cgt.font = font_grand
        cgt.alignment = Alignment(horizontal='right', vertical='center')
        cgt.border = border_sub
        ws_m.row_dimensions[grand_row].height = 24

        # Anchos y paneles inmovilizados
        ws_m.column_dimensions['A'].width = 29
        ws_m.column_dimensions['B'].width = 18
        for i_f in range(n_fechas):
            ws_m.column_dimensions[get_column_letter(3 + i_f)].width = 15
        ws_m.column_dimensions[get_column_letter(total_col_idx)].width = 16
        ws_m.freeze_panes = 'C6'

    # =========================================================================
    # HOJA 2: DETALLE POR BLOQUE (mm + m³)
    # =========================================================================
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

    ws = wb.create_sheet(title='Detalle_Riegos')
    headers = [
        'Semana', 'Fecha', 'Día', 'Zona', 'Bloque', 'Cultivo', 'Tipo Riego',
        'Camas Activas', 'Veces Caminos', 'Min Goteo',
        'Caminos (m³)', 'Goteo (m³)', 'Total Riego (m³)',
        'Lluvia (mm)', 'Caminos (mm)', 'Goteo (mm)', 'Aporte Total (mm)',
        'Evaporación/ETo (mm)', 'Balance (mm)', 'Origen', 'Observaciones',
    ]
    fill = PatternFill(start_color='1E3A5F', end_color='1E3A5F', fill_type='solid')
    font = Font(color='FFFFFF', bold=True)
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=h)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(horizontal='center')

    for r_idx, r in enumerate(rows, 2):
        blq_up = str(r[4] or '').strip().upper()
        camas_b = round(camas_map.get(blq_up, 0.0), 2)
        cam_m3 = round(calcular_m3_desde_mm(r[10], camas_b), 3)
        got_m3 = round(calcular_m3_desde_mm(r[11], camas_b), 3)
        tot_m3 = round(cam_m3 + got_m3, 3)
        vals = [
            r[0], r[1].isoformat() if r[1] else '', r[2], r[3], r[4], r[5], r[6],
            camas_b, round(r[7], 2), round(r[8], 2),
            cam_m3, got_m3, tot_m3,
            round(r[9], 2), round(r[10], 3), round(r[11], 3), round(r[12], 3),
            round(r[13], 2), round(r[14], 3), r[15], r[16] or '',
        ]
        for c_idx, v in enumerate(vals, 1):
            ws.cell(row=r_idx, column=c_idx, value=v)

    for col in ws.columns:
        max_len = max((len(str(c.value or '')) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 3, 30)
    ws.freeze_panes = 'A2'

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

    buckets = set()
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
            for r in rows:
                if r[0] is not None:
                    buckets.add(r[0].isoformat())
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
            for r in rows:
                if r[0] is not None:
                    buckets.add(str(int(r[0])))
    except Exception:
        db.session.rollback()

    # Incluir también fechas/semanas con aplicaciones Drench/Trichos completadas en campo
    try:
        from app.modules.fertilizacion.services.drench_service import (
            obtener_mapa_bloques_dim,
            resolver_info_bloque_dim,
            clasificar_categoria_drench,
        )
        mapa_dim = obtener_mapa_bloques_dim()
        pms_set = None
        if pm and pm != 'TODOS':
            pms_l = [t.strip().upper() for t in str(pm).split(',') if t.strip() and t.strip().upper() != 'TODOS']
            if pms_l:
                pms_set = set(pms_l)
        blq_t = bloque_f.strip().upper() if (bloque_f and bloque_f != 'TODOS') else None
        zona_t = zona.strip().upper() if (zona and zona != 'TODAS') else None
        sems_ok = {str(s).strip() for s in semanas_permitidas} if semanas_permitidas else None

        rows_d = db.session.execute(
            text("""
                SELECT semana, fecha, fecha_completado, bloque, cultivo, bomba, clasificacion
                FROM drench_items
                WHERE completado = TRUE
            """)
        ).mappings().all()

        for r in rows_d:
            _, _, vol_c, _ = clasificar_categoria_drench(r['bomba'], r['clasificacion'])
            if vol_c <= 0:
                continue
            blq_raw = str(r['bloque'] or '').strip().upper()
            info_b = resolver_info_bloque_dim(blq_raw, mapa_dim)
            z_b = str(info_b.get('zona') or 'ZONA GENERAL').strip().upper()
            cult_u = str(r['cultivo'] or '').strip().upper()
            if pms_set and cult_u not in pms_set:
                continue
            if blq_t and blq_raw != blq_t and blq_raw.replace('BL ', '').replace('BL', '').strip() != blq_t:
                continue
            if zona_t and z_b != zona_t:
                continue

            dt_ap = r['fecha_completado'].date() if r['fecha_completado'] else r['fecha']
            raw_s = str(r['semana'] or '').strip().replace('-', '').replace('_', '')
            if len(raw_s) == 6 and raw_s.isdigit():
                sem_norm = raw_s[2:]
            elif len(raw_s) == 4 and raw_s.isdigit():
                sem_norm = raw_s
            elif dt_ap:
                iy, iw, _ = dt_ap.isocalendar()
                sem_norm = f"{str(iy)[-2:]}{iw:02d}"
            else:
                continue

            if sems_ok and sem_norm not in sems_ok:
                continue

            if por_dia:
                if not dt_ap:
                    continue
                if fecha_min is not None and dt_ap < fecha_min:
                    continue
                if fecha_max is not None and dt_ap > fecha_max:
                    continue
                buckets.add(dt_ap.isoformat())
            else:
                if fecha_min is not None and dt_ap and dt_ap < fecha_min:
                    continue
                if fecha_max is not None and dt_ap and dt_ap > fecha_max:
                    continue
                buckets.add(sem_norm)
    except Exception:
        db.session.rollback()

    return sorted(buckets)


def _resolver_eto_por_fechas(fechas_lista: list[date], station_key: str = 'finca1') -> dict[date, float]:
    """
    Resuelve la Evapotranspiración diaria ETo (mm/día) real para cada fecha solicitada,
    combinando día por día sin que filas en 0.00 de `riego_clima_diario` bloqueen datos reales:
      1) Base histórica > 0 en `riego_clima_diario`.
      2) Respaldo capturado al guardar riegos en `riego_diario` (> 0).
      3) Lecturas de estación en PostgreSQL `weather_readings` (`MAX(et_day_mm)` o FAO-56,
         evitando que una única lectura matutina < 0.6 mm reemplace un día completo).
      4) Para fechas recientes (últimos 14 días <= hoy) que sigan en <= 0.5 mm: consulta
         el acumulado nativo de Davis WeatherLink (con caché en memoria) y lo persiste en
         `riego_clima_diario` para que las siguientes cargas sean instantáneas.
    """
    if not fechas_lista:
        return {}
    fechas_unicas = sorted({f for f in fechas_lista if f is not None})
    if not fechas_unicas:
        return {}

    eto_dia: dict[date, float] = {}
    elev = STATION_ELEVATION_M.get(station_key, 2650.0)

    # 1. Histórico riego_clima_diario (solo valores > 0; ignora placeholders 0.00)
    rows_cli = db.session.execute(
        text(
            """
            SELECT fecha, MAX(evaporacion_mm)::float AS evap_mm
            FROM riego_clima_diario
            WHERE fecha = ANY(:fechas) AND COALESCE(evaporacion_mm, 0) > 0
            GROUP BY fecha
            """
        ),
        {'fechas': fechas_unicas},
    ).mappings().all()
    for rc in rows_cli:
        if rc['fecha'] and rc['evap_mm']:
            eto_dia[rc['fecha']] = round(float(rc['evap_mm']), 2)

    # 2. Respaldo desde riego_diario (capturado por la app al guardar riegos diarios)
    rows_rd = db.session.execute(
        text(
            """
            SELECT fecha, MAX(evaporacion_mm)::float AS evap_mm
            FROM riego_diario
            WHERE fecha = ANY(:fechas) AND COALESCE(evaporacion_mm, 0) > 0
            GROUP BY fecha
            """
        ),
        {'fechas': fechas_unicas},
    ).mappings().all()
    for rd in rows_rd:
        f_d = rd['fecha']
        val_rd = round(float(rd['evap_mm'] or 0.0), 2)
        if f_d and val_rd > eto_dia.get(f_d, 0.0):
            eto_dia[f_d] = val_rd

    # 3. Estación meteorológica local weather_readings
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
                AVG(COALESCE(wind_speed, 0.0))::float AS wind_avg,
                COUNT(*) AS n_lecturas
            FROM weather_readings
            WHERE station_key = :sk
              AND (event_time AT TIME ZONE 'America/Guayaquil')::date = ANY(:fechas)
            GROUP BY 1
            """
        ),
        {'sk': station_key, 'fechas': fechas_unicas},
    ).mappings().all()
    for rw in rows_wl:
        f_ec = rw['fecha_ec']
        et_dav = float(rw['et_davis']) if (rw['et_davis'] is not None and float(rw['et_davis']) > 0) else 0.0
        calc_et = calcular_eto_fao56_desde_stats(
            rw['tmax'], rw['tmin'], rw['tmean'], rw['rhmean'],
            rw['solar_avg'], rw['wind_avg'], elev_m=elev,
        )
        et_fao = float(calc_et or 0.0) if (rw['n_lecturas'] or 0) >= 48 else 0.0
        # Si et_davis solo capturó la mañana (< 0.8 mm) pero hay día completo de radiación (et_fao > 1.2), usar el mayor
        best_wl = round(et_dav if (et_dav >= 0.8 or et_dav >= et_fao) else et_fao, 2)
        if best_wl > 0 and (f_ec not in eto_dia or best_wl > eto_dia[f_ec]):
            eto_dia[f_ec] = best_wl

    # 4. Consulta viva a Davis WeatherLink para días de las últimas 2 semanas sin ETo completa
    try:
        hoy_ec = get_local_today()
        faltantes_recientes = [
            f for f in fechas_unicas
            if 0 <= (hoy_ec - f).days <= 14 and eto_dia.get(f, 0.0) <= 0.5
        ]
        if faltantes_recientes:
            from app.modules.estacion_meteorologica.services.weather_service import get_weatherlink_client
            wl_client, _ = get_weatherlink_client(station_key)
            if wl_client:
                hubo_persist = False
                for f_miss in faltantes_recientes:
                    native = wl_client.get_native_daily_clima(f_miss)
                    if native and native.get('et_mm') and float(native['et_mm']) > 0:
                        val_nat = round(float(native['et_mm']), 2)
                        if val_nat > eto_dia.get(f_miss, 0.0):
                            eto_dia[f_miss] = val_nat
                        # Persistir en riego_clima_diario si es un día cerrado (< hoy) para caché permanente
                        if f_miss < hoy_ec and val_nat >= 0.5:
                            sem_f, dia_f, ord_f = fecha_to_yyww_dia(f_miss)
                            prec_nat = round(max(0.0, float(native.get('rain_mm') or 0.0)), 2)
                            db.session.execute(
                                text(
                                    """
                                    INSERT INTO riego_clima_diario (semana, dia, orden_dia, fecha, precipitacion_mm, evaporacion_mm)
                                    VALUES (:s, :d, :o, :f, :p, :e)
                                    ON CONFLICT (semana, dia) DO UPDATE SET
                                        fecha = EXCLUDED.fecha,
                                        evaporacion_mm = GREATEST(COALESCE(riego_clima_diario.evaporacion_mm, 0), EXCLUDED.evaporacion_mm),
                                        precipitacion_mm = CASE
                                            WHEN COALESCE(riego_clima_diario.precipitacion_mm, 0) = 0 THEN EXCLUDED.precipitacion_mm
                                            ELSE riego_clima_diario.precipitacion_mm
                                        END
                                    """
                                ),
                                {'s': sem_f, 'd': dia_f, 'o': ord_f, 'f': f_miss, 'p': prec_nat, 'e': val_nat},
                            )
                            hubo_persist = True
                if hubo_persist:
                    db.session.commit()
    except Exception:
        db.session.rollback()

    return eto_dia


def resolver_lluvia_por_fechas(
    fechas_lista: list[date],
    station_key: str = 'finca1',
    id_finca: int = 1,
) -> dict[date, float]:
    """
    Resuelve la Precipitación diaria (mm/día) real día por día sin huecos:
      1) Pluviómetro manual (`clima_lluvia_manual`) si fue registrado ese día (prioridad absoluta).
      2) Estación meteorológica local (`rain_events` / `weather_readings`) en los días con lecturas reales.
      3) Para días sin lecturas en `weather_readings`: usa `riego_clima_diario` / `riego_diario`, y si es
         una fecha reciente (últimos 14 días <= hoy) aún no cerrada en caché, consulta Davis WeatherLink
         en vivo (`get_native_daily_clima`, cacheado en memoria y persistido en `riego_clima_diario`).
    """
    if not fechas_lista:
        return {}
    fechas_unicas = sorted({f for f in fechas_lista if f is not None})
    if not fechas_unicas:
        return {}

    lluvia_dia: dict[date, float] = {}
    cubierto_manual: set[date] = set()
    cubierto_estacion_local: set[date] = set()

    # 1. Pluviómetro manual (prioridad #1 incluso si registraron 0.0 mm explícito)
    try:
        rows_man = db.session.execute(
            text(
                """
                SELECT fecha, ROUND(COALESCE(lluvia_mm, 0)::numeric, 2)::float AS mm
                FROM clima_lluvia_manual
                WHERE id_finca = :fid AND fecha = ANY(:fechas)
                """
            ),
            {'fid': int(id_finca or 1), 'fechas': fechas_unicas},
        ).mappings().all()
        for rm in rows_man:
            if rm['fecha']:
                lluvia_dia[rm['fecha']] = max(0.0, float(rm['mm'] or 0.0))
                cubierto_manual.add(rm['fecha'])
    except Exception:
        db.session.rollback()

    # 2. Estación meteorológica local (`weather_readings` + `rain_events`)
    try:
        rows_wr = db.session.execute(
            text(
                """
                SELECT
                    (event_time AT TIME ZONE 'America/Guayaquil')::date AS fecha_ec,
                    ROUND(MAX(COALESCE(rain_daily_mm, rain_mm, 0))::numeric, 2)::float AS rain_max,
                    COUNT(*)::int AS n_lec
                FROM weather_readings
                WHERE station_key = :sk
                  AND (event_time AT TIME ZONE 'America/Guayaquil')::date = ANY(:fechas)
                GROUP BY 1
                """
            ),
            {'sk': station_key, 'fechas': fechas_unicas},
        ).mappings().all()
        for r in rows_wr:
            f_ec = r['fecha_ec']
            if f_ec and f_ec not in cubierto_manual and (r['n_lec'] or 0) > 0:
                lluvia_dia[f_ec] = max(0.0, float(r['rain_max'] or 0.0))
                if (r['n_lec'] or 0) >= 48 or lluvia_dia[f_ec] > 0:
                    cubierto_estacion_local.add(f_ec)

        rows_ev = db.session.execute(
            text(
                """
                SELECT
                    (event_start AT TIME ZONE 'America/Guayaquil')::date AS fecha_ec,
                    ROUND(SUM(COALESCE(rain_accumulated, 0))::numeric, 2)::float AS rain_ev
                FROM rain_events
                WHERE station_key = :sk
                  AND COALESCE(rain_accumulated, 0) > 0
                  AND (event_start AT TIME ZONE 'America/Guayaquil')::date = ANY(:fechas)
                GROUP BY 1
                """
            ),
            {'sk': station_key, 'fechas': fechas_unicas},
        ).mappings().all()
        for r in rows_ev:
            f_ec = r['fecha_ec']
            if f_ec and f_ec not in cubierto_manual and f_ec not in cubierto_estacion_local and float(r['rain_ev'] or 0.0) > 0:
                lluvia_dia[f_ec] = round(float(r['rain_ev']), 2)
                cubierto_estacion_local.add(f_ec)
    except Exception:
        db.session.rollback()

    # 3. Respaldo día a día en `riego_clima_diario` y `riego_diario` para fechas sin estación local
    fechas_sin_est = [f for f in fechas_unicas if f not in cubierto_manual and f not in cubierto_estacion_local]
    clima_cerrado_cache: set[date] = set()
    if fechas_sin_est:
        try:
            rows_rc = db.session.execute(
                text(
                    """
                    SELECT fecha,
                           ROUND(MAX(COALESCE(precipitacion_mm, 0))::numeric, 2)::float AS ll_mm,
                           MAX(COALESCE(evaporacion_mm, 0))::float AS ev_mm
                    FROM riego_clima_diario
                    WHERE fecha = ANY(:fechas)
                    GROUP BY fecha
                    """
                ),
                {'fechas': fechas_sin_est},
            ).mappings().all()
            for rc in rows_rc:
                f_d = rc['fecha']
                if not f_d:
                    continue
                ll_v = max(0.0, float(rc['ll_mm'] or 0.0))
                if ll_v > lluvia_dia.get(f_d, 0.0):
                    lluvia_dia[f_d] = ll_v
                if float(rc['ev_mm'] or 0.0) >= 0.5:
                    clima_cerrado_cache.add(f_d)

            rows_rd = db.session.execute(
                text(
                    """
                    SELECT fecha, ROUND(MAX(COALESCE(precipitacion_mm, 0))::numeric, 2)::float AS ll_mm
                    FROM riego_diario
                    WHERE fecha = ANY(:fechas) AND COALESCE(precipitacion_mm, 0) > 0
                    GROUP BY fecha
                    """
                ),
                {'fechas': fechas_sin_est},
            ).mappings().all()
            for rd in rows_rd:
                f_d = rd['fecha']
                ll_v = max(0.0, float(rd['ll_mm'] or 0.0))
                if f_d and ll_v > lluvia_dia.get(f_d, 0.0):
                    lluvia_dia[f_d] = ll_v
        except Exception:
            db.session.rollback()

    # 4. Consulta viva a Davis WeatherLink para días recientes (<= 14 días) sin estación local (o día de HOY en curso)
    try:
        hoy_ec = get_local_today()
        faltantes_wl = [
            f for f in fechas_sin_est
            if 0 <= (hoy_ec - f).days <= 14 and (f == hoy_ec or f not in clima_cerrado_cache)
        ]
        if faltantes_wl:
            from app.modules.estacion_meteorologica.services.weather_service import get_weatherlink_client
            wl_client, _ = get_weatherlink_client(station_key)
            if wl_client:
                hubo_persist = False
                for f_miss in faltantes_wl:
                    native = wl_client.get_native_daily_clima(f_miss)
                    if not native:
                        continue
                    prec_nat = round(max(0.0, float(native.get('rain_mm') or 0.0)), 2)
                    evap_nat = round(max(0.0, float(native.get('et_mm') or 0.0)), 2)
                    if prec_nat > lluvia_dia.get(f_miss, 0.0) or f_miss not in lluvia_dia:
                        lluvia_dia[f_miss] = prec_nat
                    if f_miss < hoy_ec and (evap_nat >= 0.5 or prec_nat > 0):
                        sem_f, dia_f, ord_f = fecha_to_yyww_dia(f_miss)
                        db.session.execute(
                            text(
                                """
                                INSERT INTO riego_clima_diario (semana, dia, orden_dia, fecha, precipitacion_mm, evaporacion_mm)
                                VALUES (:s, :d, :o, :f, :p, :e)
                                ON CONFLICT (semana, dia) DO UPDATE SET
                                    fecha = EXCLUDED.fecha,
                                    evaporacion_mm = GREATEST(COALESCE(riego_clima_diario.evaporacion_mm, 0), EXCLUDED.evaporacion_mm),
                                    precipitacion_mm = GREATEST(COALESCE(riego_clima_diario.precipitacion_mm, 0), EXCLUDED.precipitacion_mm)
                                """
                            ),
                            {'s': sem_f, 'd': dia_f, 'o': ord_f, 'f': f_miss, 'p': prec_nat, 'e': evap_nat},
                        )
                        hubo_persist = True
                if hubo_persist:
                    db.session.commit()
    except Exception:
        db.session.rollback()

    return lluvia_dia


def _contar_bloques_activos_filtro(
    pm: str | None = None,
    bloque_f: str | None = None,
    zona: str | None = None,
) -> int:
    """
    Devuelve la cantidad real de bloques activos que corresponden al filtro activo
    (Toda la finca, Zona, Producto Maestro o 1 Bloque específico).
    Garantiza que en días/semanas 100% ingresados por la app (donde solo se guardan las zonas
    regadas ese día y no existen filas en 0.00 para el resto de la finca), la lámina promedio
    de la finca/zona divida siempre entre el universo real de bloques activos y no se infle.
    """
    if bloque_f and str(bloque_f).strip().upper() != 'TODOS':
        return 1
    try:
        mapa = _mapa_bloques_vivo()
        if not mapa:
            return 1
        items = list(mapa.values())
        if pm and str(pm).strip().upper() != 'TODOS':
            pms_set = {t.strip().upper() for t in str(pm).split(',') if t.strip() and t.strip().upper() != 'TODOS'}
            if pms_set:
                items = [b for b in items if str(b.get('cultivo') or '').strip().upper() in pms_set]
        if zona and str(zona).strip().upper() != 'TODAS':
            z_up = str(zona).strip().upper()
            items = [b for b in items if str(b.get('zona') or '').strip().upper() == z_up]
        return max(1, len(items))
    except Exception:
        return 1


def _calcular_mapa_drench_tensiometria(
    buckets_sorted: list[str],
    por_dia: bool = True,
    pm: str | None = None,
    bloque_f: str | None = None,
    zona: str | None = None,
    n_activos: int = 1,
) -> dict[str, float]:
    """
    Calcula la lámina de aporte hídrico de Drench/Trichos/Biológicos/Sólidos (mm = L/m²)
    desde `drench_items` donde `completado = TRUE` (ejecutados en campo), alineada con `buckets_sorted`.
    - Trichos / Biológicos / Enraizantes / Drench Hierro: 41.7 L/cama estándar.
    - Moshe / Alcaplant / Sólidos: 30.0 L/cama estándar.
    - Presiembra (seco): 0 L/cama.
    - Prorrateo a nivel bloque: litros_aplicados / (max(camas_std_bloque, camas_std_aplicadas) * 33.0 m²).
    """
    if not buckets_sorted:
        return {}

    from app.modules.fertilizacion.services.drench_service import (
        obtener_mapa_bloques_dim,
        resolver_info_bloque_dim,
        clasificar_categoria_drench,
        AREA_CAMA_ESTANDAR_M2,
    )

    mapa_dim = obtener_mapa_bloques_dim()
    pms_set = None
    if pm and pm != 'TODOS':
        pms_list = [t.strip().upper() for t in str(pm).split(',') if t.strip() and t.strip().upper() != 'TODOS']
        if pms_list:
            pms_set = set(pms_list)
    blq_target = bloque_f.strip().upper() if (bloque_f and bloque_f != 'TODOS') else None
    zona_target = zona.strip().upper() if (zona and zona != 'TODAS') else None

    buckets_set = {str(b).strip() for b in buckets_sorted}
    por_bucket_bloque: dict[str, dict[str, float]] = {}

    try:
        rows = db.session.execute(
            text("""
                SELECT semana, fecha, fecha_completado, bloque, cultivo, bomba, clasificacion,
                       COALESCE(cama_estandar, 0)::float AS cama_estandar,
                       COALESCE(cantidad_camas, 0)::float AS cantidad_camas
                FROM drench_items
                WHERE completado = TRUE
            """)
        ).mappings().all()

        for r in rows:
            cat_key, _, vol_cama, _ = clasificar_categoria_drench(r['bomba'], r['clasificacion'])
            if vol_cama <= 0:
                continue

            blq_raw = str(r['bloque'] or '').strip().upper()
            info_b = resolver_info_bloque_dim(blq_raw, mapa_dim)
            z_b = str(info_b.get('zona') or 'ZONA GENERAL').strip().upper()
            cult_u = str(r['cultivo'] or '').strip().upper()

            if pms_set and cult_u not in pms_set:
                continue
            if blq_target and blq_raw != blq_target and blq_raw.replace('BL ', '').replace('BL', '').strip() != blq_target:
                continue
            if zona_target and z_b != zona_target:
                continue

            if por_dia:
                dt_ap = r['fecha_completado'].date() if r['fecha_completado'] else r['fecha']
                if not dt_ap:
                    continue
                b_key = dt_ap.isoformat()
            else:
                raw_s = str(r['semana'] or '').strip().replace('-', '').replace('_', '')
                if len(raw_s) == 6 and raw_s.isdigit():
                    b_key = raw_s[2:]
                elif len(raw_s) == 4 and raw_s.isdigit():
                    b_key = raw_s
                else:
                    dt_ap = r['fecha_completado'].date() if r['fecha_completado'] else r['fecha']
                    if not dt_ap:
                        continue
                    iso_y, iso_w, _ = dt_ap.isocalendar()
                    b_key = f"{str(iso_y)[-2:]}{iso_w:02d}"

            if b_key not in buckets_set:
                continue

            camas_ap = float(r['cama_estandar'] or 0.0)
            if camas_ap <= 0:
                camas_ap = float(r['cantidad_camas'] or 0.0)
            if camas_ap <= 0:
                continue

            litros = camas_ap * vol_cama
            camas_blq = float(info_b.get('camas_std') or 0.0)
            denom = max(camas_blq, camas_ap) if camas_blq > 0 else camas_ap
            mm_blq = litros / (denom * AREA_CAMA_ESTANDAR_M2) if denom > 0 else 0.0

            b_map = por_bucket_bloque.setdefault(b_key, {})
            b_map[blq_raw] = b_map.get(blq_raw, 0.0) + mm_blq
    except Exception:
        db.session.rollback()
        return {}

    res: dict[str, float] = {}
    for b_key, blq_dict in por_bucket_bloque.items():
        denom_blqs = max(len(blq_dict), int(max(1, n_activos)))
        res[b_key] = round(sum(blq_dict.values()) / denom_blqs, 2)
    return res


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
    - `riego_drench_mm`: lámina de aporte por Drench / Trichos / Biológicos / Sólidos aplicados (mm).
    - `riego_total_mm`: suma `riego_goteo_mm + riego_caminos_mm + riego_drench_mm` (mm).

    Por Día (`por_dia=True`): lámina diaria exacta del bloque (o promedio diario de los bloques filtrados).
    Por Semana (`por_dia=False`): SUMA los aportes diarios de cada bloque en la semana (mm/semana),
    y promedia entre bloques si hay varios seleccionados.
    """
    n = len(buckets_sorted)
    if n == 0:
        return {
            'riego_goteo_mm': [],
            'riego_caminos_mm': [],
            'riego_drench_mm': [],
            'riego_total_mm': [],
            'eto_mm': [],
            'goteo_total_mm': 0.0,
            'caminos_total_mm': 0.0,
            'drench_total_mm': 0.0,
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

    n_activos = _contar_bloques_activos_filtro(pm=pm, bloque_f=bloque_f, zona=zona)
    params['n_activos'] = int(max(1, n_activos))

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
                               ROUND((SUM(riego_goteo_mm) / GREATEST(COUNT(DISTINCT bloque), :n_activos))::numeric, 2)::float AS goteo_mm,
                               ROUND((SUM(riego_caminos_mm) / GREATEST(COUNT(DISTINCT bloque), :n_activos))::numeric, 2)::float AS caminos_mm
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

                # Evapotranspiración diaria unificada (ignora 0.00 vacíos y combina clima_diario + riego_diario + WeatherLink)
                eto_por_f = _resolver_eto_por_fechas(fechas_ok)
                for f_d in fechas_ok:
                    if f_d in eto_por_f:
                        mapa_eto[f_d.isoformat()] = round(float(eto_por_f[f_d]), 2)
                    else:
                        mapa_eto[f_d.isoformat()] = 0.0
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
                               ROUND((SUM(sum_got) / GREATEST(COUNT(*), :n_activos))::numeric, 2)::float AS goteo_mm,
                               ROUND((SUM(sum_cam) / GREATEST(COUNT(*), :n_activos))::numeric, 2)::float AS caminos_mm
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

                # Suma semanal de Evapotranspiración (ETo mm/semana) resolviendo DÍA POR DÍA cada semana
                # para que semanas mixtas (ej. Sem 2650 con Lun-Mar en clima_diario y Mié-Dom en WeatherLink/riego_diario)
                # sumen los 7 días reales completos en lugar de quedarse truncadas en ~4.9 mm.
                hoy_ec = get_local_today()
                fechas_por_sem: dict[int, list[date]] = {}
                todas_fechas_sem: list[date] = []
                for s_yyww in sems_int:
                    lun = yyww_to_monday(s_yyww)
                    dias_s = [lun + timedelta(days=i) for i in range(7) if (lun + timedelta(days=i)) <= hoy_ec]
                    fechas_por_sem[s_yyww] = dias_s
                    todas_fechas_sem.extend(dias_s)

                eto_diario_map = _resolver_eto_por_fechas(todas_fechas_sem)

                # Respaldo adicional para semanas históricas antiguas donde riego_clima_diario pudiera no tener columna fecha
                rows_eto_hist = db.session.execute(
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
                hist_sem_map = {int(r['semana']): float(r['eto_sem'] or 0.0) for r in rows_eto_hist}

                for s_yyww in sems_int:
                    suma_dias = round(sum(eto_diario_map.get(f_d, 0.0) for f_d in fechas_por_sem.get(s_yyww, [])), 2)
                    val_sem = max(suma_dias, hist_sem_map.get(s_yyww, 0.0))
                    mapa_eto[str(s_yyww)] = round(val_sem, 2)
    except Exception:
        db.session.rollback()

    mapa_drench = _calcular_mapa_drench_tensiometria(
        buckets_sorted=buckets_sorted,
        por_dia=por_dia,
        pm=pm,
        bloque_f=bloque_f,
        zona=zona,
        n_activos=n_activos,
    )

    serie_got = [round(mapa_got.get(str(b), 0.0), 2) for b in buckets_sorted]
    serie_cam = [round(mapa_cam.get(str(b), 0.0), 2) for b in buckets_sorted]
    serie_dr = [round(mapa_drench.get(str(b), 0.0), 2) for b in buckets_sorted]
    serie_tot = [round(g + c + d, 2) for g, c, d in zip(serie_got, serie_cam, serie_dr)]
    serie_eto = [mapa_eto.get(str(b)) for b in buckets_sorted]
    eto_nums = [v for v in serie_eto if v is not None]

    return {
        'riego_goteo_mm': serie_got,
        'riego_caminos_mm': serie_cam,
        'riego_drench_mm': serie_dr,
        'riego_total_mm': serie_tot,
        'eto_mm': serie_eto,
        'goteo_total_mm': round(sum(serie_got), 2),
        'caminos_total_mm': round(sum(serie_cam), 2),
        'drench_total_mm': round(sum(serie_dr), 2),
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
    n_activos = _contar_bloques_activos_filtro(pm=pm, bloque_f=bloque_f, zona=zona)
    params['n_activos'] = int(max(1, n_activos))
    try:
        row = db.session.execute(
            text(
                f"""
                SELECT
                    fecha,
                    ROUND(MAX(precipitacion_mm)::numeric, 2)::float AS lluvia_mm,
                    ROUND((SUM(riego_goteo_mm) / GREATEST(COUNT(DISTINCT bloque), :n_activos))::numeric, 2)::float AS goteros_mm,
                    ROUND((SUM(riego_caminos_mm) / GREATEST(COUNT(DISTINCT bloque), :n_activos))::numeric, 2)::float AS caminos_mm,
                    ROUND(MAX(evaporacion_mm)::numeric, 2)::float AS evap_hist_mm,
                    COUNT(DISTINCT bloque)::int AS bloques_n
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

        # Resolver lluvia y ETo con la cadena blindada día por día (Pluviómetro manual > Estación > clima_diario > WeatherLink en vivo)
        ll_res_map = resolver_lluvia_por_fechas([f_ult], station_key='finca1', id_finca=1)
        if f_ult in ll_res_map:
            lluvia = round(float(ll_res_map[f_ult]), 2)
        if eto < 0.8:
            eto_res = _resolver_eto_por_fechas([f_ult]).get(f_ult, 0.0)
            if eto_res > eto:
                eto = round(float(eto_res), 2)

        drench_map_ult = _calcular_mapa_drench_tensiometria(
            buckets_sorted=[f_ult.isoformat()],
            por_dia=True,
            pm=pm,
            bloque_f=bloque_f,
            zona=zona,
            n_activos=n_activos,
        )
        drench_mm = round(float(drench_map_ult.get(f_ult.isoformat(), 0.0)), 2)

        aporte = round(lluvia + goteros + caminos + drench_mm, 2)
        balance = round(aporte - eto, 2)
        pct = round((aporte / eto) * 100.0, 1) if eto > 0 else (100.0 if aporte > 0 else 0.0)

        return {
            'fecha': f_ult.isoformat(),
            'lluvia_mm': round(lluvia, 2),
            'goteros_mm': round(goteros, 2),
            'caminos_mm': round(caminos, 2),
            'drench_mm': drench_mm,
            'riego_mm': round(goteros + caminos + drench_mm, 2),
            'aporte_total_mm': aporte,
            'eto_mm': round(eto, 2),
            'balance_mm': balance,
            'cumplimiento_pct': pct,
            'bloques_n': int(row['bloques_n'] or 0),
        }
    except Exception:
        db.session.rollback()
        return None
