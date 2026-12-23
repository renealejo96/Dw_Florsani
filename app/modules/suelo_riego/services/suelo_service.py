import base64
import csv
import io
import os
import re
import uuid
from collections import Counter
from datetime import date, datetime, timedelta

from flask import current_app
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from sqlalchemy import text

from app.extensions import db
from app.shared.utils import get_local_today
from app.modules.suelo_riego.models import (
    SueloIdealConductividad,
    SueloIdealTensiometro,
    SueloLecturaConductividad,
    SueloLecturaTensiometro,
)

TIPOS_MUESTRA_VALIDOS = ('SONDA', 'GOTEROS', 'PRUEBA_BALDE')
TIPOS_MUESTRA_LABELS = {
    'SONDA': 'Sonda',
    'GOTEROS': 'Goteros',
    'PRUEBA_BALDE': 'Prueba de Balde',
}

TIPOS_GOTERO_VALIDOS = ('KATIFH', 'HIDROGOLD', 'DRIMED')
TIPOS_GOTERO_LABELS = {
    'KATIFH': 'Katifh',
    'HIDROGOLD': 'Hidrogold',
    'DRIMED': 'Drimed',
}


def normalizar_tipo_gotero(raw):
    s = str(raw or '').strip().upper()
    if not s:
        return None
    if 'KATIF' in s:
        return 'KATIFH'
    if 'HIDRO' in s or 'HYDRO' in s:
        return 'HIDROGOLD'
    if 'DRIM' in s:
        return 'DRIMED'
    return s[:40]


def calcular_promedio_tres_puntos(inicio, medio, final):
    vals = [v for v in (inicio, medio, final) if v is not None]
    if not vals:
        return None
    return round(sum(vals) / len(vals), 2)


def parse_float(val):
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip()
    if not s or s.lower() in ('nan', 'none', 'null', '-', 'n/a', 'na'):
        return None
    # Soporta decimales con coma (ej. "1,45")
    s = s.replace(' ', '')
    if ',' in s and '.' in s:
        if s.rfind(',') > s.rfind('.'):
            s = s.replace('.', '').replace(',', '.')
        else:
            s = s.replace(',', '')
    elif ',' in s:
        s = s.replace(',', '.')
    try:
        return float(s)
    except ValueError:
        return None


def parse_int(val):
    f = parse_float(val)
    if f is None:
        return None
    return int(round(f))


def parse_fecha(raw):
    if isinstance(raw, date) and not isinstance(raw, datetime):
        return raw
    if isinstance(raw, datetime):
        return raw.date()
    s = str(raw or '').strip()
    if not s:
        return None
    for fmt in ('%Y-%m-%d', '%d/%m/%Y', '%d-%m-%Y', '%Y/%m/%d', '%m/%d/%Y', '%d.%m.%Y'):
        try:
            return datetime.strptime(s[:10], fmt).date()
        except ValueError:
            continue
    return None


def normalizar_tipo_muestra(raw, permitir_todos=False):
    s = str(raw or '').strip().upper()
    s = re.sub(r'\s+', '_', s)
    if permitir_todos and s in ('', 'TODOS', 'TODO', 'ALL', 'GENERAL'):
        return 'TODOS'
    if 'BALDE' in s:
        return 'PRUEBA_BALDE'
    if 'GOTER' in s or 'RIEGO' in s or 'GOTEO' in s:
        return 'GOTEROS'
    if 'SONDA' in s or 'SUCCION' in s or 'LISIM' in s:
        return 'SONDA'
    return 'SONDA' if not permitir_todos else 'TODOS'


def obtener_semana_por_fecha(fecha_obj=None):
    """Devuelve (semana_yyww, anio, semana_num, semana_abs) usando dim_calendario_agricola con fallback ISO."""
    f = fecha_obj or get_local_today()
    try:
        row = db.session.execute(
            text(
                """
                SELECT semana_campo, anio, semana_del_anio, semana_abs
                FROM dim_calendario_agricola
                WHERE fecha = :f
                LIMIT 1
                """
            ),
            {'f': f},
        ).mappings().first()
        if row and row['semana_campo']:
            return (
                str(row['semana_campo']),
                int(row['anio']),
                int(row['semana_del_anio']),
                int(row['semana_abs']) if row['semana_abs'] is not None else None,
            )
    except Exception:
        db.session.rollback()

    iso_year, iso_week, _ = f.isocalendar()
    yyww = f"{str(iso_year)[-2:]}{iso_week:02d}"
    return yyww, int(iso_year), int(iso_week), None


def obtener_fecha_por_semana(semana_str):
    """Resuelve una fecha representativa (inicio de semana) para una semana YYWW o YYYY-WW."""
    s = re.sub(r'[^0-9]', '', str(semana_str or '').strip())
    if not s:
        return None
    if len(s) == 6:  # YYYYWW -> YYWW
        s = s[2:]
    if len(s) != 4:
        return None
    try:
        row = db.session.execute(
            text(
                """
                SELECT MIN(fecha) AS fecha_ini
                FROM dim_calendario_agricola
                WHERE semana_campo = :sc
                """
            ),
            {'sc': int(s)},
        ).mappings().first()
        if row and row['fecha_ini']:
            return row['fecha_ini']
    except Exception:
        db.session.rollback()
    try:
        anio = 2000 + int(s[:2])
        sem = int(s[2:])
        return date.fromisocalendar(anio, sem, 1)
    except Exception:
        return None


def obtener_mapa_alias_bloques():
    """Mapea codigo_bloque (ej. '12AA', '101A') y blq ('12A', '101') al bloque limpio sin sufijo ('12A', '101')."""
    alias = {}
    try:
        rows = db.session.execute(
            text("SELECT UPPER(TRIM(codigo_bloque)) AS cb, UPPER(TRIM(blq)) AS b FROM dim_bloques WHERE blq IS NOT NULL AND TRIM(blq) <> ''")
        ).mappings().all()
        for r in rows:
            b = r['b']
            cb = r['cb']
            if b:
                alias[b] = b
                if cb:
                    alias[cb] = b
    except Exception:
        db.session.rollback()
    return alias


def normalizar_codigo_bloque(raw, alias_map=None):
    s = str(raw or '').strip().upper()
    s = re.sub(r'^BLQ?\s*', '', s).strip()
    if not s:
        return ''
    amap = alias_map if alias_map is not None else obtener_mapa_alias_bloques()
    return amap.get(s, s)


def obtener_catalogo_bloques(finca_id=None, fecha_ref=None):
    """
    Construye el catálogo inteligente de bloques AGRUPADOS por `blq` (SIN sufijos de cama/sección:
    ej. 12AA -> 12A, 101A/101B -> 101).
    Cada bloque trae su zona intrínseca, producto maestro dominante, variedades activas
    y edad de la planta calculada con corte exacto a la semana de `fecha_ref` (ej. Sem 2650),
    reconstruyendo desde `fact_eventos_cultivo` si algún bloque tuvo siembra/poda/tumba posterior.
    """
    sem_ref_str, _, _, sem_abs_ref = obtener_semana_por_fecha(fecha_ref or get_local_today())
    sem_ref_int = parse_int(sem_ref_str)
    bloques_map = {}

    try:
        where_finca = "WHERE id_finca = :fid" if (finca_id and int(finca_id) > 0) else ""
        where_finca_m = "AND m.id_finca = :fid" if (finca_id and int(finca_id) > 0) else ""
        params = {'fid': int(finca_id)} if (finca_id and int(finca_id) > 0) else {}

        # 1. Base completa desde dim_bloques agrupada por blq limpio (sin sufijo)
        dim_rows = db.session.execute(
            text(
                f"""
                SELECT
                    UPPER(TRIM(blq)) AS blq_limpio,
                    MIN(id_finca) AS id_finca,
                    MIN(TRIM(zona)) AS zona,
                    MIN(TRIM(tecnico_de_riego)) AS tecnico_de_riego
                FROM dim_bloques
                {where_finca}
                {"AND" if where_finca else "WHERE"} blq IS NOT NULL AND TRIM(blq) <> ''
                GROUP BY UPPER(TRIM(blq))
                ORDER BY UPPER(TRIM(blq))
                """
            ),
            params,
        ).mappings().all()

        for r in dim_rows:
            cod = str(r['blq_limpio']).strip()
            bloques_map[cod] = {
                'codigo_bloque': cod,
                'id_finca': int(r['id_finca'] or 1),
                'blq': cod,
                'zona': str(r['zona'] or '').strip(),
                'tecnico_riego': str(r['tecnico_de_riego'] or '').strip(),
                'producto_maestro': '',
                'variedad_principal': '',
                'edad_semanas_sugerida': None,
                'variedades': [],
            }

        # 2. Estado del cultivo CON CORTE A `sem_ref_int` (si la cama tuvo un evento posterior a sem_ref_int,
        #    reconstruye su último evento activo <= sem_ref_int desde fact_eventos_cultivo)
        params_mrt = dict(params)
        if sem_ref_int:
            params_mrt['sem_corte'] = int(sem_ref_int)
            mrt_sql = f"""
                WITH cal_sem AS (
                    SELECT semana_campo, MIN(semana_abs)::int AS semana_abs
                    FROM dim_calendario_agricola
                    GROUP BY semana_campo
                ),
                ev_corte AS (
                    SELECT DISTINCT ON (fe.id_cama)
                        fe.id_cama,
                        UPPER(TRIM(COALESCE(fe.producto_maestro, ''))) AS prod_ev,
                        UPPER(TRIM(COALESCE(fe.variedad, ''))) AS var_ev,
                        UPPER(TRIM(COALESCE(fe.tipo_evento, ''))) AS tipo_ev,
                        fe.semana_campo::int AS sem_ev,
                        cs.semana_abs AS sem_abs_ev,
                        COALESCE(fe.num_plantas, 0)::int AS plantas_ev
                    FROM fact_eventos_cultivo fe
                    LEFT JOIN cal_sem cs ON cs.semana_campo = fe.semana_campo
                    WHERE fe.estado_evento = 'ACTIVO'
                      AND fe.semana_campo <= :sem_corte
                      AND EXISTS (
                          SELECT 1 FROM mrt_estado_cultivo_actual mx
                          WHERE mx.id_cama = fe.id_cama
                            AND mx.semana_campo_ultimo_evento > :sem_corte
                      )
                    ORDER BY fe.id_cama, fe.semana_campo DESC, fe.fecha_evento DESC NULLS LAST, fe.id_evento DESC
                ),
                camas_corte AS (
                    SELECT
                        UPPER(TRIM(m.blq)) AS blq_limpio,
                        m.id_finca,
                        TRIM(m.zona) AS zona,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN
                                CASE WHEN ec.tipo_ev IN ('TUMBA', 'VACIO') OR ec.id_cama IS NULL THEN 'VACIO' ELSE ec.prod_ev END
                            ELSE UPPER(TRIM(COALESCE(m.producto_actual, '')))
                        END AS producto_corte,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN
                                CASE WHEN ec.tipo_ev IN ('TUMBA', 'VACIO') OR ec.id_cama IS NULL THEN '' ELSE ec.var_ev END
                            ELSE UPPER(TRIM(COALESCE(m.variedad_actual, '')))
                        END AS variedad_corte,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN COALESCE(ec.tipo_ev, 'VACIO')
                            ELSE UPPER(TRIM(COALESCE(m.ultimo_evento, '')))
                        END AS evento_corte,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN ec.sem_ev
                            ELSE m.semana_campo_ultimo_evento::int
                        END AS sem_ev_corte,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN ec.sem_abs_ev
                            ELSE m.semana_abs_ultimo_evento::int
                        END AS sem_abs_corte,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN NULL
                            ELSE m.edad_semanas_actual::int
                        END AS edad_actual_fallback,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN COALESCE(ec.plantas_ev, 0)
                            ELSE COALESCE(m.num_plantas_actual, 0)::int
                        END AS plantas_corte
                    FROM mrt_estado_cultivo_actual m
                    LEFT JOIN ev_corte ec ON ec.id_cama = m.id_cama
                    WHERE m.blq IS NOT NULL AND TRIM(m.blq) <> ''
                      {where_finca_m}
                )
                SELECT
                    blq_limpio,
                    MIN(id_finca) AS id_finca,
                    MIN(zona) AS zona,
                    producto_corte AS producto_actual,
                    variedad_corte AS variedad_actual,
                    MAX(evento_corte) AS ultimo_evento,
                    ROUND(AVG(sem_ev_corte))::int AS sem_evento,
                    ROUND(AVG(sem_abs_corte))::int AS sem_abs_ev,
                    ROUND(AVG(edad_actual_fallback))::int AS edad_prom,
                    COALESCE(SUM(plantas_corte), 0)::int AS total_plantas,
                    COUNT(*) AS camas
                FROM camas_corte
                WHERE evento_corte NOT IN ('TUMBA', 'VACIO')
                GROUP BY blq_limpio, producto_corte, variedad_corte
                ORDER BY blq_limpio, total_plantas DESC, camas DESC
            """
        else:
            mrt_sql = f"""
                SELECT
                    UPPER(TRIM(blq)) AS blq_limpio,
                    MIN(id_finca) AS id_finca,
                    MIN(TRIM(zona)) AS zona,
                    UPPER(TRIM(producto_actual)) AS producto_actual,
                    UPPER(TRIM(variedad_actual)) AS variedad_actual,
                    MAX(UPPER(TRIM(ultimo_evento))) AS ultimo_evento,
                    ROUND(AVG(semana_campo_ultimo_evento))::int AS sem_evento,
                    ROUND(AVG(semana_abs_ultimo_evento))::int AS sem_abs_ev,
                    ROUND(AVG(edad_semanas_actual))::int AS edad_prom,
                    COALESCE(SUM(COALESCE(num_plantas_actual, 0)), 0)::int AS total_plantas,
                    COUNT(*) AS camas
                FROM mrt_estado_cultivo_actual
                {where_finca}
                {"AND" if where_finca else "WHERE"} blq IS NOT NULL AND TRIM(blq) <> ''
                GROUP BY UPPER(TRIM(blq)), UPPER(TRIM(producto_actual)), UPPER(TRIM(variedad_actual))
                ORDER BY UPPER(TRIM(blq)), total_plantas DESC, camas DESC
            """

        mrt_rows = db.session.execute(text(mrt_sql), params_mrt).mappings().all()

        for r in mrt_rows:
            cod = str(r['blq_limpio'] or '').strip()
            if not cod:
                continue
            prod = str(r['producto_actual'] or '').strip().upper()
            var = str(r['variedad_actual'] or '').strip().upper()
            if not prod or prod in ('VACIO', 'ERRADICADO', 'BARBECHO', 'SIN CULTIVO'):
                continue

            if cod not in bloques_map:
                bloques_map[cod] = {
                    'codigo_bloque': cod,
                    'id_finca': int(r['id_finca'] or 1),
                    'blq': cod,
                    'zona': str(r['zona'] or '').strip(),
                    'tecnico_riego': '',
                    'producto_maestro': '',
                    'variedad_principal': '',
                    'edad_semanas_sugerida': None,
                    'ultimo_evento': '',
                    'semana_evento': None,
                    'semana_abs_evento': None,
                    'variedades': [],
                }

            b = bloques_map[cod]
            if not b['zona'] and r['zona']:
                b['zona'] = str(r['zona']).strip()

            sem_abs_ev = int(r['sem_abs_ev']) if r['sem_abs_ev'] is not None else None
            sem_ev = int(r['sem_evento']) if r['sem_evento'] is not None else None
            ult_ev = str(r['ultimo_evento'] or '').strip().upper()

            edad_calc = None
            if sem_abs_ref is not None and sem_abs_ev is not None:
                diff = int(sem_abs_ref) - sem_abs_ev
                if 0 <= diff <= 150:
                    edad_calc = diff
                elif diff < 0:
                    continue
            elif r['edad_prom'] is not None:
                edad_calc = int(r['edad_prom'])

            b['variedades'].append({
                'producto_maestro': prod,
                'variedad': var,
                'edad_semanas': edad_calc,
                'ultimo_evento': ult_ev,
                'semana_evento': sem_ev,
                'semana_abs_evento': sem_abs_ev,
                'total_plantas': int(r['total_plantas'] or 0),
                'camas': int(r['camas'] or 0),
            })

            if not b['producto_maestro']:
                b['producto_maestro'] = prod
                b['variedad_principal'] = var
                b['edad_semanas_sugerida'] = edad_calc
                b['ultimo_evento'] = ult_ev
                b['semana_evento'] = sem_ev
                b['semana_abs_evento'] = sem_abs_ev
    except Exception:
        db.session.rollback()

    # Orden natural de bloques (ej. 1, 2, 11, 11A, 11B, 12, 12A, 100, 101)
    def sort_key(item):
        m = re.match(r'^(\d+)(.*)$', item['codigo_bloque'])
        if m:
            return (0, int(m.group(1)), m.group(2))
        return (1, 0, item['codigo_bloque'])

    return sorted(bloques_map.values(), key=sort_key)


def obtener_camas_por_bloque(codigo_bloque, finca_id=None, fecha_ref=None):
    """
    Devuelve el detalle cama por cama COMPLETO del bloque combinando:
    1) Todas las camas físicas del plano en `dim_camas` (para que NINGUNA cama desaparezca,
       incluso si actualmente está en TUMBA / VACÍO / preparación para siembra, ej. Bloque 200).
    2) El estado vivo del cultivo en `mrt_estado_cultivo_actual`.
    Si una cama tiene 2+ variedades activas, la variedad principal es siempre la que tiene MAYOR
    cantidad de plantas (desempate por cama_estandar).
    """
    blq_limpio = normalizar_codigo_bloque(codigo_bloque)
    if not blq_limpio:
        return []

    sem_ref_str, _, _, sem_abs_ref = obtener_semana_por_fecha(fecha_ref or get_local_today())
    sem_ref_int = parse_int(sem_ref_str)
    camas_map = {}

    try:
        where_f_dc = "AND dc.id_finca = :fid" if (finca_id and int(finca_id) > 0) else ""
        where_f_m = "AND m.id_finca = :fid" if (finca_id and int(finca_id) > 0) else ""
        params = {'blq': blq_limpio}
        if finca_id and int(finca_id) > 0:
            params['fid'] = int(finca_id)

        # 1. Esqueleto completo de camas físicas desde el plano (dim_camas)
        try:
            phys_rows = db.session.execute(
                text(
                    f"""
                    SELECT DISTINCT dc.num_cama
                    FROM dim_camas dc
                    WHERE UPPER(TRIM(dc.blq)) = :blq
                      AND dc.num_cama IS NOT NULL
                      AND dc.activa = TRUE
                      {where_f_dc}
                    ORDER BY dc.num_cama ASC
                    """
                ),
                params,
            ).scalars().all()
            for nc in phys_rows:
                num_c = int(nc)
                camas_map[num_c] = {
                    'num_cama': num_c,
                    'producto_maestro': '',
                    'variedad': '',
                    'total_plantas': 0,
                    'ultimo_evento': '',
                    'semana_evento': None,
                    'semana_abs_evento': None,
                    'edad_semanas': None,
                    'estado_cama': 'VACIA',
                    'variedades': [],
                }
        except Exception:
            db.session.rollback()

        # 2. Enriquecer con estado de cultivo CON CORTE A `sem_ref_int` (incluyendo camas vacías/tumbadas)
        params_cam = dict(params)
        if sem_ref_int:
            params_cam['sem_corte'] = int(sem_ref_int)
            cam_sql = f"""
                WITH cal_sem AS (
                    SELECT semana_campo, MIN(semana_abs)::int AS semana_abs
                    FROM dim_calendario_agricola
                    GROUP BY semana_campo
                ),
                ev_corte AS (
                    SELECT DISTINCT ON (fe.id_cama)
                        fe.id_cama,
                        UPPER(TRIM(COALESCE(fe.producto_maestro, ''))) AS prod_ev,
                        UPPER(TRIM(COALESCE(fe.variedad, ''))) AS var_ev,
                        UPPER(TRIM(COALESCE(fe.tipo_evento, ''))) AS tipo_ev,
                        fe.semana_campo::int AS sem_ev,
                        cs.semana_abs AS sem_abs_ev,
                        COALESCE(fe.num_plantas, 0)::int AS plantas_ev
                    FROM fact_eventos_cultivo fe
                    LEFT JOIN cal_sem cs ON cs.semana_campo = fe.semana_campo
                    WHERE fe.estado_evento = 'ACTIVO'
                      AND fe.semana_campo <= :sem_corte
                      AND EXISTS (
                          SELECT 1 FROM mrt_estado_cultivo_actual mx
                          WHERE mx.id_cama = fe.id_cama
                            AND UPPER(TRIM(mx.blq)) = :blq
                            AND mx.semana_campo_ultimo_evento > :sem_corte
                      )
                    ORDER BY fe.id_cama, fe.semana_campo DESC, fe.fecha_evento DESC NULLS LAST, fe.id_evento DESC
                ),
                camas_corte AS (
                    SELECT
                        m.num_cama,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN
                                CASE WHEN ec.tipo_ev IN ('TUMBA', 'VACIO') OR ec.id_cama IS NULL THEN 'VACIO' ELSE ec.prod_ev END
                            ELSE UPPER(TRIM(COALESCE(m.producto_actual, '')))
                        END AS producto_actual,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN
                                CASE WHEN ec.tipo_ev IN ('TUMBA', 'VACIO') OR ec.id_cama IS NULL THEN '' ELSE ec.var_ev END
                            ELSE UPPER(TRIM(COALESCE(m.variedad_actual, '')))
                        END AS variedad_actual,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN COALESCE(ec.tipo_ev, 'VACIO')
                            ELSE UPPER(TRIM(COALESCE(m.ultimo_evento, '')))
                        END AS ultimo_evento,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN ec.sem_ev
                            ELSE m.semana_campo_ultimo_evento::int
                        END AS sem_evento,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN ec.sem_abs_ev
                            ELSE m.semana_abs_ultimo_evento::int
                        END AS sem_abs_ev,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN NULL
                            ELSE m.edad_semanas_actual::int
                        END AS edad_prom,
                        CASE
                            WHEN m.semana_campo_ultimo_evento IS NOT NULL AND m.semana_campo_ultimo_evento > :sem_corte THEN COALESCE(ec.plantas_ev, 0)
                            ELSE COALESCE(m.num_plantas_actual, 0)::int
                        END AS num_plantas_actual,
                        COALESCE(m.cama_estandar, 0)::float AS cama_estandar
                    FROM mrt_estado_cultivo_actual m
                    LEFT JOIN ev_corte ec ON ec.id_cama = m.id_cama
                    WHERE UPPER(TRIM(m.blq)) = :blq
                      AND m.num_cama IS NOT NULL
                      {where_f_m}
                )
                SELECT
                    num_cama,
                    producto_actual,
                    variedad_actual,
                    MAX(ultimo_evento) AS ultimo_evento,
                    ROUND(AVG(sem_evento))::int AS sem_evento,
                    ROUND(AVG(sem_abs_ev))::int AS sem_abs_ev,
                    ROUND(AVG(edad_prom))::int AS edad_prom,
                    COALESCE(SUM(num_plantas_actual), 0)::int AS total_plantas,
                    COALESCE(SUM(cama_estandar), 0)::float AS cama_estandar
                FROM camas_corte
                GROUP BY num_cama, producto_actual, variedad_actual
                ORDER BY num_cama ASC, total_plantas DESC, cama_estandar DESC
            """
        else:
            cam_sql = f"""
                SELECT
                    m.num_cama,
                    UPPER(TRIM(COALESCE(m.producto_actual, ''))) AS producto_actual,
                    UPPER(TRIM(COALESCE(m.variedad_actual, ''))) AS variedad_actual,
                    MAX(UPPER(TRIM(COALESCE(m.ultimo_evento, '')))) AS ultimo_evento,
                    ROUND(AVG(m.semana_campo_ultimo_evento))::int AS sem_evento,
                    ROUND(AVG(m.semana_abs_ultimo_evento))::int AS sem_abs_ev,
                    ROUND(AVG(m.edad_semanas_actual))::int AS edad_prom,
                    COALESCE(SUM(COALESCE(m.num_plantas_actual, 0)), 0)::int AS total_plantas,
                    COALESCE(SUM(COALESCE(m.cama_estandar, 0)), 0)::float AS cama_estandar
                FROM mrt_estado_cultivo_actual m
                WHERE UPPER(TRIM(m.blq)) = :blq
                  AND m.num_cama IS NOT NULL
                  {where_f_m}
                GROUP BY m.num_cama, UPPER(TRIM(COALESCE(m.producto_actual, ''))), UPPER(TRIM(COALESCE(m.variedad_actual, '')))
                ORDER BY m.num_cama ASC, total_plantas DESC, cama_estandar DESC
            """
        rows = db.session.execute(text(cam_sql), params_cam).mappings().all()

        for r in rows:
            num_c = int(r['num_cama'])
            prod = str(r['producto_actual'] or '').strip().upper()
            var = str(r['variedad_actual'] or '').strip().upper()
            ult_ev = str(r['ultimo_evento'] or '').strip().upper()
            sem_abs_ev = int(r['sem_abs_ev']) if r['sem_abs_ev'] is not None else None
            sem_ev = int(r['sem_evento']) if r['sem_evento'] is not None else None

            if num_c not in camas_map:
                camas_map[num_c] = {
                    'num_cama': num_c,
                    'producto_maestro': '',
                    'variedad': '',
                    'total_plantas': 0,
                    'ultimo_evento': ult_ev,
                    'semana_evento': sem_ev,
                    'semana_abs_evento': sem_abs_ev,
                    'edad_semanas': None,
                    'estado_cama': 'VACIA',
                    'variedades': [],
                }

            es_vacia = (not prod) or (prod in ('VACIO', 'ERRADICADO', 'BARBECHO', 'SIN CULTIVO')) or (ult_ev in ('TUMBA', 'VACIO'))
            if es_vacia:
                if not camas_map[num_c]['ultimo_evento'] and ult_ev:
                    camas_map[num_c]['ultimo_evento'] = ult_ev
                continue

            edad_calc = None
            if sem_abs_ref is not None and sem_abs_ev is not None:
                diff = int(sem_abs_ref) - sem_abs_ev
                if 0 <= diff <= 150:
                    edad_calc = diff
                elif diff < 0:
                    continue
            elif r['edad_prom'] is not None:
                edad_calc = int(r['edad_prom'])

            v_info = {
                'producto_maestro': prod,
                'variedad': var,
                'total_plantas': int(r['total_plantas'] or 0),
                'cama_estandar': round(float(r['cama_estandar'] or 0), 3),
                'ultimo_evento': ult_ev,
                'semana_evento': sem_ev,
                'semana_abs_evento': sem_abs_ev,
                'edad_semanas': edad_calc,
            }

            if not camas_map[num_c]['variedades']:
                camas_map[num_c].update({
                    'producto_maestro': prod,
                    'variedad': var,
                    'total_plantas': v_info['total_plantas'],
                    'ultimo_evento': ult_ev,
                    'semana_evento': sem_ev,
                    'semana_abs_evento': sem_abs_ev,
                    'edad_semanas': edad_calc,
                    'estado_cama': 'ACTIVA',
                    'variedades': [v_info],
                })
            else:
                camas_map[num_c]['variedades'].append(v_info)
    except Exception:
        db.session.rollback()

    return [camas_map[k] for k in sorted(camas_map.keys())]


def obtener_productos_maestros():
    """Lista consolidada de productos maestros activos del ERP + ideales configurados."""
    prods = set()
    queries = [
        "SELECT DISTINCT UPPER(TRIM(producto_actual)) FROM mrt_estado_cultivo_actual WHERE producto_actual IS NOT NULL AND UPPER(TRIM(producto_actual)) NOT IN ('', 'VACIO', 'ERRADICADO')",
        "SELECT DISTINCT UPPER(TRIM(producto_maestro)) FROM cat_variedades_maestro WHERE producto_maestro IS NOT NULL AND TRIM(producto_maestro) <> ''",
        "SELECT DISTINCT UPPER(TRIM(producto_maestro)) FROM dim_prod_maestros WHERE producto_maestro IS NOT NULL AND TRIM(producto_maestro) <> ''",
        "SELECT DISTINCT UPPER(TRIM(producto_maestro)) FROM suelo_ideal_conductividad WHERE producto_maestro IS NOT NULL AND TRIM(producto_maestro) <> ''",
        "SELECT DISTINCT UPPER(TRIM(producto_maestro)) FROM suelo_lectura_conductividad WHERE producto_maestro IS NOT NULL AND TRIM(producto_maestro) <> ''",
    ]
    for q in queries:
        try:
            for val in db.session.execute(text(q)).scalars().all():
                if val:
                    prods.add(val)
        except Exception:
            db.session.rollback()
    return sorted(prods)


def obtener_zonas(finca_id=None):
    zonas = set()
    try:
        where_f = "WHERE id_finca = :fid" if (finca_id and int(finca_id) > 0) else ""
        params = {'fid': int(finca_id)} if (finca_id and int(finca_id) > 0) else {}
        for z in db.session.execute(
            text(f"SELECT DISTINCT TRIM(zona) FROM dim_bloques {where_f}"),
            params,
        ).scalars().all():
            if z:
                zonas.add(z)
    except Exception:
        db.session.rollback()
    try:
        for z in db.session.execute(
            text("SELECT DISTINCT TRIM(zona) FROM suelo_lectura_conductividad WHERE zona <> ''")
        ).scalars().all():
            if z:
                zonas.add(z)
    except Exception:
        db.session.rollback()
    return sorted(zonas)


def _norm_variedad(val):
    s = re.sub(r'\s+', ' ', str(val or '').strip().upper())
    if s == 'MILLION STAR':
        return 'MILLION STARS'
    return s


def buscar_ideal_aplicable(producto_maestro, tipo_muestra, edad_semanas, ideales, variedad=None):
    """
    Encuentra la regla ideal más específica:
    1) Coincidencia exacta de producto_maestro
    2) Preferencia por coincidencia exacta de variedad sobre regla general del producto maestro
    3) Preferencia por tipo_muestra exacto sobre 'TODOS'
    4) Preferencia por rango de edad (edad_min..edad_max) sobre regla sin rango de edad
    """
    pm = str(producto_maestro or '').strip().upper()
    var = _norm_variedad(variedad)
    tm = normalizar_tipo_muestra(tipo_muestra)
    candidatos = []
    for ideal in ideales:
        if not ideal.activo:
            continue
        if (ideal.producto_maestro or '').strip().upper() != pm:
            continue

        it_var = _norm_variedad(getattr(ideal, 'variedad', None))
        if it_var:
            if not var or it_var != var:
                continue

        it_tm = (ideal.tipo_muestra or 'TODOS').strip().upper()
        if it_tm != 'TODOS' and it_tm != tm:
            continue

        tiene_rango_edad = ideal.edad_min is not None or ideal.edad_max is not None
        if tiene_rango_edad:
            if edad_semanas is None:
                continue
            if ideal.edad_min is not None and edad_semanas < ideal.edad_min:
                continue
            if ideal.edad_max is not None and edad_semanas > ideal.edad_max:
                continue

        puntaje = (4 if it_var else 0) + (2 if it_tm == tm else 1) + (2 if tiene_rango_edad else 0)
        candidatos.append((puntaje, ideal))

    if not candidatos:
        return None
    candidatos.sort(key=lambda x: x[0], reverse=True)
    return candidatos[0][1]


def evaluar_estado_tensiometro(tension_kpa, profundidad_cm, ideales_tens=None):
    """Evalúa estado de humedad usando los rangos ideales por profundidad de suelo_ideal_tensiometro."""
    defaults = {
        15: (8.0, 15.0),
        20: (8.0, 15.0),
        40: (15.0, 25.0),
        60: (15.0, 25.0),
    }
    prof = int(profundidad_cm or 15)
    tmin, tmax = defaults.get(prof, (8.0, 15.0))
    if ideales_tens:
        for it in ideales_tens:
            p_it = it.profundidad_cm if hasattr(it, 'profundidad_cm') else it.get('profundidad_cm')
            if int(p_it or 0) == prof:
                tmin = float(it.tension_min if hasattr(it, 'tension_min') else it.get('tension_min'))
                tmax = float(it.tension_max if hasattr(it, 'tension_max') else it.get('tension_max'))
                break
    if tension_kpa is None:
        return 'SIN_DATO', tmin, tmax
    val = float(tension_kpa)
    if val < tmin:
        return 'SATURADO', tmin, tmax
    if val <= tmax:
        return 'OPTIMO', tmin, tmax
    if val <= tmax + 10.0:
        return 'REGAR', tmin, tmax
    return 'SECO', tmin, tmax


def evaluar_valor_vs_rango(val, vmin, vmax):
    if val is None or (vmin is None and vmax is None):
        return 'SIN_IDEAL'
    if vmin is not None and val < vmin:
        return 'BAJO'
    if vmax is not None and val > vmax:
        return 'ALTO'
    return 'OPTIMO'


def enriquecer_lectura_con_ideal(lectura_dict, ideales):
    ideal = buscar_ideal_aplicable(
        lectura_dict.get('producto_maestro'),
        lectura_dict.get('tipo_muestra'),
        lectura_dict.get('edad_semanas'),
        ideales,
        variedad=lectura_dict.get('variedad'),
    )
    estados = {}
    rangos = {}
    for param in ('ce', 'ph', 'nho2', 'nho3'):
        vmin = getattr(ideal, f'{param}_min', None) if ideal else None
        vmax = getattr(ideal, f'{param}_max', None) if ideal else None
        estados[param] = evaluar_valor_vs_rango(lectura_dict.get(param), vmin, vmax)
        rangos[param] = {'min': vmin, 'max': vmax}
    lectura_dict['estado_ideal'] = estados
    lectura_dict['rangos_ideal'] = rangos
    return lectura_dict


def guardar_foto_evidencia(file_storage=None, foto_base64=None, subcarpeta='conductividades', prefijo='evid'):
    """Guarda evidencia fotográfica en uploads/suelo_riego/<subcarpeta>/ y retorna la ruta relativa."""
    base_dir = os.path.join(current_app.root_path, '..', 'uploads', 'suelo_riego', subcarpeta)
    base_dir = os.path.abspath(base_dir)
    os.makedirs(base_dir, exist_ok=True)

    ts = datetime.now().strftime('%Y%m%d_%H%M%S')
    uid = uuid.uuid4().hex[:8]
    safe_pref = re.sub(r'[^A-Za-z0-9_-]', '', str(prefijo or 'evid'))[:24]

    if file_storage and getattr(file_storage, 'filename', ''):
        ext = os.path.splitext(file_storage.filename)[1].lower()
        if ext not in ('.jpg', '.jpeg', '.png', '.webp'):
            ext = '.jpg'
        fname = f'{safe_pref}_{ts}_{uid}{ext}'
        file_storage.save(os.path.join(base_dir, fname))
        return f'{subcarpeta}/{fname}'

    if foto_base64 and isinstance(foto_base64, str) and ',' in foto_base64:
        header, b64data = foto_base64.split(',', 1)
        ext = '.jpg'
        if 'image/png' in header.lower():
            ext = '.png'
        elif 'image/webp' in header.lower():
            ext = '.webp'
        raw = base64.b64decode(b64data)
        fname = f'{safe_pref}_{ts}_{uid}{ext}'
        with open(os.path.join(base_dir, fname), 'wb') as f:
            f.write(raw)
        return f'{subcarpeta}/{fname}'

    return None


def _decodificar_csv(file_bytes):
    for enc in ('utf-8-sig', 'utf-8', 'latin-1', 'cp1252'):
        try:
            text_content = file_bytes.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    else:
        text_content = file_bytes.decode('utf-8', errors='replace')

    sample = text_content[:2048]
    delim = ';' if sample.count(';') > sample.count(',') else ','
    reader = csv.DictReader(io.StringIO(text_content), delimiter=delim)
    return reader


def _norm_col(name):
    s = str(name or '').strip().lower()
    repl = {'á': 'a', 'é': 'e', 'í': 'i', 'ó': 'o', 'ú': 'u', 'ñ': 'n', '°': '', ' ': '_'}
    for k, v in repl.items():
        s = s.replace(k, v)
    s = re.sub(r'[^a-z0-9_]', '', s)
    return s


def importar_csv_conductividades(file_bytes, default_finca_id=1, responsable='Importación CSV', user_id=None):
    """Importa lecturas históricas limpias de Conductividades desde CSV hacia suelo_lectura_conductividad."""
    reader = _decodificar_csv(file_bytes)
    hdrs_norm = {_norm_col(h) for h in (reader.fieldnames or []) if h}
    if not hdrs_norm:
        raise ValueError('⚠️ El archivo CSV está vacío o no tiene encabezados válidos.')
    tiene_blq = bool(hdrs_norm & {'codigo_bloque', 'bloque', 'blq', 'block'})
    tiene_param = bool(hdrs_norm & {'ce', 'conductividad', 'ec', 'ce_ms', 'ph', 'nho2', 'no2', 'nitritos', 'nho3', 'no3', 'nitratos'})
    if not tiene_blq or not tiene_param:
        raise ValueError(
            '⚠️ Archivo CSV incorrecto para Conductividades: debe incluir columna de bloque y al menos un parámetro (ce, ph, nho2 o nho3). '
            f'Columnas detectadas: {", ".join(sorted(hdrs_norm)[:10])}.'
        )
    alias_bloques = obtener_mapa_alias_bloques()
    bloques_idx = {b['codigo_bloque'].upper(): b for b in obtener_catalogo_bloques()}

    insertados = 0
    omitidos = 0
    duplicados_existentes = 0
    errores = []

    def _r2(v):
        return round(float(v), 2) if v is not None else None

    existentes_cond = Counter()
    for row_ex in db.session.query(
        SueloLecturaConductividad.fecha,
        SueloLecturaConductividad.codigo_bloque,
        SueloLecturaConductividad.tipo_muestra,
        SueloLecturaConductividad.ce,
        SueloLecturaConductividad.ph,
        SueloLecturaConductividad.nho2,
        SueloLecturaConductividad.nho3,
    ).all():
        ex_k = (
            row_ex[0],
            str(row_ex[1] or '').strip().upper(),
            str(row_ex[2] or '').strip().upper(),
            _r2(row_ex[3]),
            _r2(row_ex[4]),
            _r2(row_ex[5]),
            _r2(row_ex[6]),
        )
        existentes_cond[ex_k] += 1

    alias_map = {
        'fecha': ('fecha', 'date', 'fecha_muestreo', 'fecha_lectura'),
        'semana': ('semana', 'sem', 'semana_campo', 'week'),
        'codigo_bloque': ('codigo_bloque', 'bloque', 'blq', 'block'),
        'zona': ('zona', 'zone', 'area'),
        'producto_maestro': ('producto_maestro', 'producto', 'cultivo', 'crop'),
        'variedad': ('variedad', 'variety'),
        'edad_semanas': ('edad_semanas', 'edad', 'edad_planta', 'edad_real', 'age'),
        'tipo_muestra': ('tipo_muestra', 'muestra', 'metodo', 'origen_muestra', 'tipo'),
        'punto_muestreo': ('punto_muestreo', 'punto', 'sonda', 'cama'),
        'ce': ('ce', 'conductividad', 'ec', 'ce_ms'),
        'ph': ('ph',),
        'nho2': ('nho2', 'no2', 'nitritos', 'nitrito'),
        'nho3': ('nho3', 'no3', 'nitratos', 'nitrato'),
        'observaciones': ('observaciones', 'observacion', 'notas', 'comentarios'),
        'id_finca': ('id_finca', 'finca_id'),
    }

    def pick(row_norm, field):
        for cand in alias_map[field]:
            if cand in row_norm and str(row_norm[cand] or '').strip() != '':
                return str(row_norm[cand]).strip()
        return ''

    for idx, raw_row in enumerate(reader, start=2):
        row_norm = {_norm_col(k): v for k, v in (raw_row or {}).items() if k is not None}
        if not any(str(v or '').strip() for v in row_norm.values()):
            continue

        bloque = normalizar_codigo_bloque(pick(row_norm, 'codigo_bloque'), alias_bloques)
        prod = pick(row_norm, 'producto_maestro').upper()
        fecha_obj = parse_fecha(pick(row_norm, 'fecha'))
        sem_raw = pick(row_norm, 'semana')

        if not fecha_obj and sem_raw:
            fecha_obj = obtener_fecha_por_semana(sem_raw)
        if not fecha_obj:
            omitidos += 1
            errores.append(f'Fila {idx}: fecha/semana inválida o vacía.')
            continue

        sem_calc, anio_calc, sem_num_calc, sem_abs_fila = obtener_semana_por_fecha(fecha_obj)
        if sem_raw:
            digits = re.sub(r'[^0-9]', '', sem_raw)
            if len(digits) == 6:
                digits = digits[2:]
            if len(digits) == 4:
                sem_calc = digits
                anio_calc = 2000 + int(digits[:2])
                sem_num_calc = int(digits[2:])
                f_sem = obtener_fecha_por_semana(digits)
                if f_sem:
                    _, _, _, sem_abs_fila = obtener_semana_por_fecha(f_sem)

        b_info = bloques_idx.get(bloque)
        if not prod and b_info:
            prod = b_info.get('producto_maestro', '')
        zona = pick(row_norm, 'zona').upper() or (b_info.get('zona', '') if b_info else '')
        variedad = pick(row_norm, 'variedad').upper() or (b_info.get('variedad_principal', '') if b_info else '')
        edad = parse_int(pick(row_norm, 'edad_semanas'))
        if edad is None and b_info:
            sem_abs_ev = b_info.get('semana_abs_evento')
            if sem_abs_fila is not None and sem_abs_ev is not None:
                diff_ed = int(sem_abs_fila) - int(sem_abs_ev)
                if 0 <= diff_ed <= 150:
                    edad = diff_ed
            if edad is None:
                edad = b_info.get('edad_semanas_sugerida')

        ce = parse_float(pick(row_norm, 'ce'))
        ph = parse_float(pick(row_norm, 'ph'))
        nho2 = parse_float(pick(row_norm, 'nho2'))
        nho3 = parse_float(pick(row_norm, 'nho3'))

        if not bloque or not prod:
            omitidos += 1
            errores.append(f'Fila {idx}: falta bloque o producto_maestro.')
            continue
        if ce is None and ph is None and nho2 is None and nho3 is None:
            omitidos += 1
            errores.append(f'Fila {idx}: sin valores numéricos (ce, ph, nho2 o nho3).')
            continue

        finca_val = parse_int(pick(row_norm, 'id_finca')) or int(default_finca_id or 1)
        if finca_val == 0:
            finca_val = 1

        tm_norm = normalizar_tipo_muestra(pick(row_norm, 'tipo_muestra'))
        k_dup = (fecha_obj, bloque.upper(), tm_norm.upper(), _r2(ce), _r2(ph), _r2(nho2), _r2(nho3))
        if existentes_cond[k_dup] > 0:
            existentes_cond[k_dup] -= 1
            duplicados_existentes += 1
            continue

        reg = SueloLecturaConductividad(
            id_finca=finca_val,
            fecha=fecha_obj,
            semana=sem_calc,
            anio=anio_calc,
            semana_num=sem_num_calc,
            codigo_bloque=bloque,
            zona=zona,
            producto_maestro=prod,
            variedad=variedad,
            edad_semanas=edad,
            tipo_muestra=tm_norm,
            punto_muestreo=pick(row_norm, 'punto_muestreo') or None,
            ce=ce,
            ph=ph,
            nho2=nho2,
            nho3=nho3,
            observaciones=pick(row_norm, 'observaciones') or None,
            responsable=responsable,
            user_id=user_id,
            origen='IMPORT_CSV',
        )
        db.session.add(reg)
        insertados += 1

    db.session.commit()
    return {
        'insertados': insertados,
        'duplicados_existentes': duplicados_existentes,
        'omitidos': omitidos,
        'errores': errores[:20],
    }


def importar_csv_ideales(file_bytes):
    """Importa o actualiza tabla de ideales por Producto Maestro desde CSV."""
    reader = _decodificar_csv(file_bytes)
    hdrs_norm = {_norm_col(h) for h in (reader.fieldnames or []) if h}
    tiene_pm = bool(hdrs_norm & {'producto_maestro', 'producto', 'cultivo'})
    tiene_rng = bool(hdrs_norm & {'ce_min', 'ce_max', 'ph_min', 'ph_max', 'nho2_min', 'nho2_max', 'nho3_min', 'nho3_max'})
    if not tiene_pm or not tiene_rng:
        raise ValueError(
            '⚠️ Archivo CSV incorrecto para Ideales: debe contener producto_maestro y rangos (ce_min/ce_max, ph_min/ph_max, etc.). '
            f'Columnas detectadas: {", ".join(sorted(hdrs_norm)[:10])}.'
        )
    guardados = 0
    errores = []

    for idx, raw_row in enumerate(reader, start=2):
        row_norm = {_norm_col(k): v for k, v in (raw_row or {}).items() if k is not None}
        if not any(str(v or '').strip() for v in row_norm.values()):
            continue

        pm = str(row_norm.get('producto_maestro') or row_norm.get('producto') or row_norm.get('cultivo') or '').strip().upper()
        if not pm:
            errores.append(f'Fila {idx}: falta producto_maestro.')
            continue

        tm = normalizar_tipo_muestra(row_norm.get('tipo_muestra') or 'TODOS', permitir_todos=True)
        var_val = _norm_variedad(row_norm.get('variedad')) or None
        emin = parse_int(row_norm.get('edad_min'))
        emax = parse_int(row_norm.get('edad_max'))

        existente = SueloIdealConductividad.query.filter_by(
            producto_maestro=pm,
            variedad=var_val,
            tipo_muestra=tm,
            edad_min=emin,
            edad_max=emax,
        ).first()
        if not existente:
            existente = SueloIdealConductividad(
                producto_maestro=pm,
                variedad=var_val,
                tipo_muestra=tm,
                edad_min=emin,
                edad_max=emax,
            )
            db.session.add(existente)

        existente.ce_min = parse_float(row_norm.get('ce_min'))
        existente.ce_max = parse_float(row_norm.get('ce_max'))
        existente.ph_min = parse_float(row_norm.get('ph_min'))
        existente.ph_max = parse_float(row_norm.get('ph_max'))
        existente.nho2_min = parse_float(row_norm.get('nho2_min'))
        existente.nho2_max = parse_float(row_norm.get('nho2_max'))
        existente.nho3_min = parse_float(row_norm.get('nho3_min'))
        existente.nho3_max = parse_float(row_norm.get('nho3_max'))
        existente.observaciones = str(row_norm.get('observaciones') or '').strip() or None
        existente.activo = True
        guardados += 1

    db.session.commit()
    return {'guardados': guardados, 'errores': errores[:20]}


_DIA_OFFSET = {
    'LUNES': 0,
    'MARTES': 1,
    'MIERCOLES': 2,
    'MIÉRCOLES': 2,
    'JUEVES': 3,
    'VIERNES': 4,
    'SABADO': 5,
    'SÁBADO': 5,
    'DOMINGO': 6,
}

# Mapeo explícito de nombres usados en Excel histórico -> (producto_maestro ERP, variedad_especifica_o_None)
_EXCEL_VARIEDAD_MAP = {
    'XLENCE': ('GYPSOPHILA', 'XLENCE'),
    'MILLION STARS': ('GYPSOPHILA', 'MILLION STARS'),
    'MILLION STAR': ('GYPSOPHILA', 'MILLION STARS'),
    'BILLION LIGHTS': ('GYPSOPHILA', 'BILLION LIGHTS'),
    'G49': ('GYPSOPHILA', 'G49'),
    'G5': ('GYPSOPHILA', 'G5'),
    'SMALL BLOOM': ('GYPSOPHILA', 'SMALL BLOOM'),
    'VERONICAS': ('VERONICA', None),
    'VERONICA': ('VERONICA', None),
    'GIRASOL': ('SUNFLOWER', None),
    'SUNFLOWER': ('SUNFLOWER', None),
    'HYPERICUM': ('HYPERICUM', None),
    'SOLIDAGO': ('SOLIDAGO', None),
    'LYSIMACHIA': ('LYSIMACHIA', None),
    'RUMEX': ('RUMEX', None),
    'DELPHINIUM': ('DELPHINIUM', None),
    'BRILLANTINA': ('BRILLANTINA', None),
    'RUSCUS': ('RUSCUS', None),
    'CRASPEDIAS': ('CRASPEDIA', None),
    'CRASPEDIA': ('CRASPEDIA', None),
    'ASTER': ('ASTER', None),
    'ASTRANCIAS': ('ASTRANTIA', None),
    'ASTRANCIAS(15CM)': ('ASTRANTIA', 'ASTRANCIAS(15CM)'),
    'RANUNCULOS': ('RANUNCULUS', None),
    'CALLAS': ('CALLA', None),
    'LIRIOS': ('LILIUM', None),
    'ANEMONAS': ('ANEMONE', None),
    'GERBERAS': ('GERBERA', None),
    'SCABIOSA FOCAL': ('SCABIOSA', 'SCABIOSA FOCAL'),
}


def _cargar_mapa_cat_variedades():
    cat = {}
    try:
        rows = db.session.execute(
            text(
                """
                SELECT UPPER(TRIM(variedad)) AS v, UPPER(TRIM(producto_maestro)) AS pm
                FROM cat_variedades_maestro
                WHERE variedad IS NOT NULL AND producto_maestro IS NOT NULL
                """
            )
        ).mappings().all()
        for r in rows:
            if r['v'] and r['pm']:
                cat[r['v']] = r['pm']
    except Exception:
        db.session.rollback()
    return cat


def _resolver_pm_y_variedad_excel(raw_var, cat_var_map):
    v = _norm_variedad(raw_var)
    if not v or v in ('VACIO', 'SIN CULTIVO', 'ERRADICADO', 'BARBECHO'):
        return None, None
    if v in _EXCEL_VARIEDAD_MAP:
        return _EXCEL_VARIEDAD_MAP[v]
    if v in cat_var_map:
        pm = cat_var_map[v]
        return pm, (None if pm == v else v)
    return v, None


def _cargar_mapa_semanas_calendario():
    cal = {}
    try:
        rows = db.session.execute(
            text(
                """
                SELECT semana_campo, MIN(fecha) AS lunes
                FROM dim_calendario_agricola
                GROUP BY semana_campo
                """
            )
        ).mappings().all()
        for r in rows:
            if r['semana_campo'] is not None and r['lunes'] is not None:
                cal[int(r['semana_campo'])] = r['lunes']
    except Exception:
        db.session.rollback()
    return cal


def _resolver_fecha_desde_semana_y_dia(anio_s_raw, dia_raw, cal_map):
    digits = re.sub(r'[^0-9]', '', str(anio_s_raw or '').strip())
    if len(digits) == 6:
        digits = digits[2:]
    if len(digits) != 4:
        return None, None, None, None
    sc_int = int(digits)
    anio = 2000 + int(digits[:2])
    sem_num = int(digits[2:])
    lunes = cal_map.get(sc_int)
    if lunes is None:
        try:
            lunes = date.fromisocalendar(anio, sem_num, 1)
        except ValueError:
            # Semana 53 en año de 52 semanas -> último lunes de diciembre
            lunes = date.fromisocalendar(anio, 52, 1)
    dia_norm = str(dia_raw or '').strip().upper()
    offset = _DIA_OFFSET.get(dia_norm, 0)
    return lunes + timedelta(days=offset), digits, anio, sem_num


def importar_excel_historico_conductividades(
    file_or_path,
    default_finca_id=1,
    responsable='Importación Histórica Excel',
    user_id=None,
    reemplazar_historico=False,
):
    """
    Importa el libro Excel histórico de finca con 3 hojas:
      - `tensiometro`: rangos ideales por profundidad (15, 20, 40, 60 cm) -> suelo_ideal_tensiometro
      - `cond`: rangos ideales de CE por variedad / cultivo -> suelo_ideal_conductividad
      - `bd`: histórico largo (CE, PH, N02-N, N03-N) -> pivotea y carga en suelo_lectura_conductividad
              mapeando AÑO/S + Día -> fecha exacta.
    Es 100% idempotente: solo reemplaza filas con origen='IMPORT_EXCEL_HISTORICO' y preserva
    intactos los registros tomados en campo (origen='CAMPO').
    """
    if isinstance(file_or_path, (bytes, bytearray)):
        wb = load_workbook(io.BytesIO(file_or_path), read_only=True, data_only=True)
    else:
        wb = load_workbook(file_or_path, read_only=True, data_only=True)

    sheet_names_lower = {s.strip().lower(): s for s in wb.sheetnames}
    hojas_esperadas = {'bd', 'cond', 'tensiometro'}
    hojas_encontradas = set(sheet_names_lower.keys()) & hojas_esperadas

    # Validar que no se haya subido el Excel de lecturas de tensiómetros por error
    def _parece_excel_lecturas_tensiometro(ws_check):
        first_row = next(ws_check.iter_rows(values_only=True), None) or []
        hset = {_norm_col(h) for h in first_row if h is not None}
        return bool(hset & {'data_tensiometro', 'tension_kpa', 'tension'}) and bool(hset & {'bloque', 'blq', 'codigo_bloque'})

    if not hojas_encontradas:
        primera_ws = wb[wb.sheetnames[0]] if wb.sheetnames else None
        es_tens = _parece_excel_lecturas_tensiometro(primera_ws) if primera_ws else False
        hojas_txt = ', '.join(wb.sheetnames)
        wb.close()
        if es_tens:
            raise ValueError(
                '⚠️ Archivo incorrecto para este cargador: subiste un Excel de lecturas de Tensiometría '
                f'(hojas: {hojas_txt}). Súbelo en el recuadro "Importar Histórico de Tensiometría (.xlsx)".'
            )
        raise ValueError(
            f'⚠️ Archivo incorrecto: no contiene las hojas esperadas (bd, cond o tensiometro). '
            f'Hojas encontradas: {hojas_txt}.'
        )

    if hojas_encontradas == {'tensiometro'} and _parece_excel_lecturas_tensiometro(wb[sheet_names_lower['tensiometro']]):
        wb.close()
        raise ValueError(
            '⚠️ Archivo incorrecto para este cargador: la hoja "tensiometro" contiene lecturas diarias de tensiómetros, '
            'no rangos ideales. Súbelo en el recuadro "Importar Histórico de Tensiometría (.xlsx)".'
        )

    cat_var_map = _cargar_mapa_cat_variedades()
    cal_map = _cargar_mapa_semanas_calendario()
    alias_bloques = obtener_mapa_alias_bloques()

    # Mapa de finca por bloque limpio desde dim_bloques
    finca_por_bloque = {}
    try:
        rows_fb = db.session.execute(
            text("SELECT UPPER(TRIM(blq)) AS b, MIN(id_finca) AS fid FROM dim_bloques WHERE blq IS NOT NULL GROUP BY UPPER(TRIM(blq))")
        ).mappings().all()
        for r in rows_fb:
            if r['b'] and r['fid']:
                finca_por_bloque[r['b']] = int(r['fid'])
    except Exception:
        db.session.rollback()

    res = {
        'ideales_tensiometro': 0,
        'ideales_ce': 0,
        'lecturas_insertadas': 0,
        'filas_bd_procesadas': 0,
        'filas_bd_omitidas_vacio': 0,
        'filas_bd_omitidas_otras': 0,
        'semanas_rango': [],
    }

    # ------------------------------------------------------------------
    # 1. HOJA `tensiometro` -> suelo_ideal_tensiometro
    # ------------------------------------------------------------------
    if 'tensiometro' in sheet_names_lower:
        ws_t = wb[sheet_names_lower['tensiometro']]
        t_iter = ws_t.iter_rows(values_only=True)
        next(t_iter, None)  # header
        for row in t_iter:
            if not row or row[0] is None:
                continue
            etiqueta_raw = str(row[0]).strip()
            m_cm = re.search(r'(\d+)', etiqueta_raw)
            if not m_cm:
                continue
            prof_cm = int(m_cm.group(1))
            tmin = parse_float(row[1] if len(row) > 1 else None)
            tmax = parse_float(row[2] if len(row) > 2 else None)
            if tmin is None or tmax is None:
                continue
            etiqueta = f'{prof_cm} cm'
            obj = SueloIdealTensiometro.query.filter_by(profundidad_cm=prof_cm).first()
            if not obj:
                obj = SueloIdealTensiometro(profundidad_cm=prof_cm)
                db.session.add(obj)
            obj.etiqueta = etiqueta
            obj.tension_min = tmin
            obj.tension_max = tmax
            obj.activo = True
            res['ideales_tensiometro'] += 1

    # ------------------------------------------------------------------
    # 2. HOJA `cond` -> suelo_ideal_conductividad
    # ------------------------------------------------------------------
    if 'cond' in sheet_names_lower:
        ws_c = wb[sheet_names_lower['cond']]
        c_iter = ws_c.iter_rows(values_only=True)
        next(c_iter, None)  # header
        seen_ideales = set()
        pm_ranges_for_fallback = {}

        for row in c_iter:
            if not row or row[0] is None:
                continue
            var_raw = str(row[0]).strip()
            ce_min = parse_float(row[1] if len(row) > 1 else None)
            ce_max = parse_float(row[2] if len(row) > 2 else None)
            if ce_min is None and ce_max is None:
                continue

            pm, var_spec = _resolver_pm_y_variedad_excel(var_raw, cat_var_map)
            if not pm:
                continue

            key = (pm, var_spec or '')
            if key in seen_ideales:
                continue
            seen_ideales.add(key)

            obj = SueloIdealConductividad.query.filter_by(
                producto_maestro=pm,
                variedad=var_spec,
                tipo_muestra='TODOS',
                edad_min=None,
                edad_max=None,
            ).first()
            if not obj:
                obj = SueloIdealConductividad(
                    producto_maestro=pm,
                    variedad=var_spec,
                    tipo_muestra='TODOS',
                    edad_min=None,
                    edad_max=None,
                )
                db.session.add(obj)
            obj.ce_min = ce_min
            obj.ce_max = ce_max
            obj.observaciones = 'Importado desde hoja cond (histórico CE)'
            obj.activo = True
            res['ideales_ce'] += 1

            # Registra rango de referencia por Producto Maestro (ej. GYPSOPHILA -> 3.0 - 3.8)
            if var_spec is not None and pm not in pm_ranges_for_fallback:
                pm_ranges_for_fallback[pm] = (ce_min, ce_max)

        # Garantizar regla general (variedad=None) para cada producto maestro con variedades específicas
        # (ej. GYPSOPHILA = 3.0 - 3.8 para líneas de referencia en el Dashboard por Cultivo)
        for pm, (cmin, cmax) in pm_ranges_for_fallback.items():
            if (pm, '') not in seen_ideales:
                obj = SueloIdealConductividad.query.filter_by(
                    producto_maestro=pm,
                    variedad=None,
                    tipo_muestra='TODOS',
                    edad_min=None,
                    edad_max=None,
                ).first()
                if not obj:
                    obj = SueloIdealConductividad(
                        producto_maestro=pm,
                        variedad=None,
                        tipo_muestra='TODOS',
                        edad_min=None,
                        edad_max=None,
                    )
                    db.session.add(obj)
                obj.ce_min = cmin
                obj.ce_max = cmax
                obj.observaciones = 'Referencia general Producto Maestro (hoja cond)'
                obj.activo = True
                res['ideales_ce'] += 1

    db.session.flush()

    # ------------------------------------------------------------------
    # 3. HOJA `bd` -> suelo_lectura_conductividad (CARGA INCREMENTAL SEGURA)
    # ------------------------------------------------------------------
    if 'bd' in sheet_names_lower:
        # Carga 100% incremental: NUNCA elimina históricos previos.
        # Solo agrega registros nuevos y omite llaves coincidentes ya existentes en BD.
        def _r2_bd(v):
            return round(float(v), 2) if v is not None else None

        existentes_bd = Counter()
        for row_ex in db.session.query(
            SueloLecturaConductividad.fecha,
            SueloLecturaConductividad.codigo_bloque,
            SueloLecturaConductividad.tipo_muestra,
            SueloLecturaConductividad.ce,
            SueloLecturaConductividad.ph,
            SueloLecturaConductividad.nho2,
            SueloLecturaConductividad.nho3,
        ).all():
            ex_k = (
                row_ex[0],
                str(row_ex[1] or '').strip().upper(),
                str(row_ex[2] or '').strip().upper(),
                _r2_bd(row_ex[3]),
                _r2_bd(row_ex[4]),
                _r2_bd(row_ex[5]),
                _r2_bd(row_ex[6]),
            )
            existentes_bd[ex_k] += 1

        ws_b = wb[sheet_names_lower['bd']]
        b_iter = ws_b.iter_rows(values_only=True)
        next(b_iter, None)  # header

        # Columnas de `bd`:
        # 0:AÑO, 1:AÑO/S, 2:Semana, 3:Día, 4:Bloque, 5:ZONA, 6:VARIEDAD,
        # 7:UBICACIÓN, 8:Parámetro, 9:Valor, 10:EDAD DE PLANTA, 11:LOTE,
        # 12:# Poda, 13:IDEAL, 14:TIPO, 15:DETALLE
        param_col_map = {
            'CE': 'ce',
            'PH': 'ph',
            'N02-N': 'nho2',
            'NO2-N': 'nho2',
            'NHO2': 'nho2',
            'N03-N': 'nho3',
            'NO3-N': 'nho3',
            'NHO3': 'nho3',
        }

        buckets_by_key = {}
        ordered_samples = []
        semanas_vistas = set()

        for row in b_iter:
            if not row or not any(v is not None for v in row):
                continue
            res['filas_bd_procesadas'] += 1

            anio_s_raw = row[1] if len(row) > 1 else None
            dia_raw = row[3] if len(row) > 3 else None
            bloque_raw = row[4] if len(row) > 4 else None
            zona_raw = row[5] if len(row) > 5 else None
            var_raw = row[6] if len(row) > 6 else None
            ubic_raw = row[7] if len(row) > 7 else None
            param_raw = row[8] if len(row) > 8 else None
            val_raw = row[9] if len(row) > 9 else None
            edad_raw = row[10] if len(row) > 10 else None
            lote_raw = row[11] if len(row) > 11 else None
            poda_raw = row[12] if len(row) > 12 else None
            detalle_raw = row[15] if len(row) > 15 else None

            pm, var_spec = _resolver_pm_y_variedad_excel(var_raw, cat_var_map)
            if not pm:
                res['filas_bd_omitidas_vacio'] += 1
                continue

            fecha_obj, sem_str, anio_val, sem_num = _resolver_fecha_desde_semana_y_dia(
                anio_s_raw, dia_raw, cal_map
            )
            bloque = normalizar_codigo_bloque(bloque_raw, alias_bloques)
            p_field = param_col_map.get(str(param_raw or '').strip().upper())
            val_num = parse_float(val_raw)

            if not fecha_obj or not bloque or not p_field or val_num is None:
                res['filas_bd_omitidas_otras'] += 1
                continue

            zona = str(zona_raw or '').strip().upper()
            tipo_muestra = normalizar_tipo_muestra(ubic_raw)
            edad_int = parse_int(edad_raw)
            if edad_int is not None and (edad_int < 0 or edad_int > 250):
                edad_int = None
            variedad_final = var_spec or _norm_variedad(var_raw)

            lote_s = str(lote_raw or '').strip()
            poda_s = str(poda_raw or '').strip()
            det_s = str(detalle_raw or '').strip()

            sample_key = (
                sem_str,
                fecha_obj,
                bloque,
                zona,
                pm,
                variedad_final,
                tipo_muestra,
                edad_int,
                lote_s,
                poda_s,
                det_s,
            )

            bucket_list = buckets_by_key.setdefault(sample_key, [])
            target_sample = None
            for cand in bucket_list:
                if cand[p_field] is None:
                    target_sample = cand
                    break

            if target_sample is None:
                obs_parts = []
                if lote_s:
                    obs_parts.append(f'Lote: {lote_s}')
                if poda_s:
                    obs_parts.append(f'Poda: {poda_s}')
                if det_s and det_s.upper() not in ('0', 'NONE', 'NA'):
                    obs_parts.append(det_s)
                target_sample = {
                    'id_finca': finca_por_bloque.get(bloque, int(default_finca_id or 1)),
                    'fecha': fecha_obj,
                    'semana': sem_str,
                    'anio': anio_val,
                    'semana_num': sem_num,
                    'codigo_bloque': bloque,
                    'zona': zona,
                    'producto_maestro': pm,
                    'variedad': variedad_final,
                    'edad_semanas': edad_int,
                    'tipo_muestra': tipo_muestra,
                    'ce': None,
                    'ph': None,
                    'nho2': None,
                    'nho3': None,
                    'observaciones': ' | '.join(obs_parts) if obs_parts else None,
                }
                bucket_list.append(target_sample)
                ordered_samples.append(target_sample)
                semanas_vistas.add(sem_str)

            target_sample[p_field] = val_num

        # Inserción masiva incremental en bloques de 1000 (omite llaves ya existentes)
        batch = []
        insertados_nuevos = 0
        duplicados_existentes = 0
        for s in ordered_samples:
            k_dup = (
                s['fecha'],
                str(s['codigo_bloque'] or '').strip().upper(),
                str(s['tipo_muestra'] or '').strip().upper(),
                _r2_bd(s['ce']),
                _r2_bd(s['ph']),
                _r2_bd(s['nho2']),
                _r2_bd(s['nho3']),
            )
            if existentes_bd[k_dup] > 0:
                existentes_bd[k_dup] -= 1
                duplicados_existentes += 1
                continue
            batch.append(
                SueloLecturaConductividad(
                    id_finca=s['id_finca'],
                    fecha=s['fecha'],
                    semana=s['semana'],
                    anio=s['anio'],
                    semana_num=s['semana_num'],
                    codigo_bloque=s['codigo_bloque'],
                    zona=s['zona'],
                    producto_maestro=s['producto_maestro'],
                    variedad=s['variedad'],
                    edad_semanas=s['edad_semanas'],
                    tipo_muestra=s['tipo_muestra'],
                    ce=s['ce'],
                    ph=s['ph'],
                    nho2=s['nho2'],
                    nho3=s['nho3'],
                    observaciones=s['observaciones'],
                    responsable=responsable,
                    user_id=user_id,
                    origen='IMPORT_EXCEL_HISTORICO',
                )
            )
            insertados_nuevos += 1
            if len(batch) >= 1000:
                db.session.bulk_save_objects(batch)
                batch = []
        if batch:
            db.session.bulk_save_objects(batch)

        res['lecturas_insertadas'] = insertados_nuevos
        res['duplicados_existentes'] = duplicados_existentes
        if semanas_vistas:
            res['semanas_rango'] = [min(semanas_vistas), max(semanas_vistas)]

    wb.close()
    db.session.commit()
    return res


def obtener_mapa_clima_diario(station_key='finca1'):
    """
    Devuelve un diccionario {date: {'dpv_kpa': avg_vpd_dia, 'precipitacion_mm': rain_dia}}
    calculado desde PostgreSQL nativo (`weather_readings` + `rain_events`) en hora Ecuador (UTC-5).
    """
    mapa = {}
    try:
        rows = db.session.execute(
            text(
                """
                SELECT
                    (event_time AT TIME ZONE 'America/Guayaquil')::date AS fecha_ec,
                    ROUND(AVG(vpd_kpa)::numeric, 3)::float AS dpv_prom,
                    ROUND(MAX(COALESCE(rain_daily_mm, rain_mm, 0.0))::numeric, 2)::float AS rain_max
                FROM weather_readings
                WHERE station_key = :sk
                GROUP BY 1
                """
            ),
            {'sk': station_key},
        ).mappings().all()
        for r in rows:
            if r['fecha_ec']:
                mapa[r['fecha_ec']] = {
                    'dpv_kpa': r['dpv_prom'],
                    'precipitacion_mm': r['rain_max'],
                }
        # Priorizar suma diaria de `rain_events` cuando existe para coherencia con el módulo Estación
        ev_rows = db.session.execute(
            text(
                """
                SELECT
                    (event_start AT TIME ZONE 'America/Guayaquil')::date AS fecha_ec,
                    ROUND(SUM(COALESCE(rain_accumulated, 0.0))::numeric, 2)::float AS rain_ev
                FROM rain_events
                WHERE station_key = :sk AND COALESCE(rain_accumulated, 0.0) > 0
                GROUP BY 1
                """
            ),
            {'sk': station_key},
        ).mappings().all()
        for r in ev_rows:
            f = r['fecha_ec']
            if f:
                if f not in mapa:
                    mapa[f] = {'dpv_kpa': None, 'precipitacion_mm': r['rain_ev']}
                else:
                    mapa[f]['precipitacion_mm'] = r['rain_ev']
    except Exception:
        db.session.rollback()
    return mapa


def _parse_fecha_excel(raw):
    if raw is None:
        return None
    if isinstance(raw, datetime):
        return raw.date()
    if isinstance(raw, date):
        return raw
    if isinstance(raw, (int, float)):
        if 20000 <= raw <= 80000:
            return (datetime(1899, 12, 30) + timedelta(days=int(round(raw)))).date()
        return None
    return parse_fecha(raw)


def importar_excel_historico_tensiometros(
    file_or_path,
    default_finca_id=1,
    responsable='Importación Histórica Excel',
    user_id=None,
    reemplazar_historico=False,
):
    """
    Importa de forma 100% INCREMENTAL el libro de Tensiometría hacia `suelo_lectura_tensiometro`.
    - NUNCA borra registros históricos ni de campo existentes.
    - Si una llave (fecha, bloque, profundidad_cm) ya existe en base de datos, no hace nada (la omite).
    - Si es nueva, la inserta enriquecida con DPV diario real y precipitación de la Estación Meteorológica.
    """
    if isinstance(file_or_path, (bytes, bytearray)):
        wb = load_workbook(io.BytesIO(file_or_path), read_only=True, data_only=True)
    else:
        wb = load_workbook(file_or_path, read_only=True, data_only=True)

    ws = wb[wb.sheetnames[0]]
    it = ws.iter_rows(values_only=True)
    hdr_raw = next(it, None) or []
    hdr_idx = {_norm_col(h): i for i, h in enumerate(hdr_raw) if h is not None}

    # Validación estricta de estructura para evitar subir archivos equivocados
    sheets_low = {s.strip().lower() for s in wb.sheetnames}
    tiene_fecha = 'fecha' in hdr_idx
    tiene_bloque = any(c in hdr_idx for c in ('bloque', 'blq', 'codigo_bloque'))
    tiene_tension = any(c in hdr_idx for c in ('data_tensiometro', 'tension_kpa', 'tension', 'valor'))
    if not (tiene_fecha and tiene_bloque and tiene_tension):
        cols_det = ', '.join(str(h).strip() for h in hdr_raw if h is not None)[:180] or '(sin encabezados)'
        wb.close()
        if {'bd', 'cond'} & sheets_low:
            raise ValueError(
                '⚠️ Archivo incorrecto para Tensiometría: este archivo parece ser el Libro Histórico de Conductividades/Ideales '
                '(hojas bd/cond). Súbelo en el recuadro "1. Importar Libro Histórico Completo (.xlsx)".'
            )
        raise ValueError(
            '⚠️ Archivo incorrecto para Tensiometría: faltan columnas obligatorias (fecha, bloque y data_tensiometro/tension). '
            f'Columnas detectadas: {cols_det}.'
        )

    def col_val(row, *cands):
        for c in cands:
            idx = hdr_idx.get(c)
            if idx is not None and idx < len(row):
                return row[idx]
        return None

    alias_bloques = obtener_mapa_alias_bloques()
    ideales_tens = SueloIdealTensiometro.query.filter_by(activo=True).all()

    # Mapa de zona y finca por bloque desde dim_bloques
    blq_meta = {}
    try:
        rows_bm = db.session.execute(
            text(
                """
                SELECT UPPER(TRIM(blq)) AS b, MIN(id_finca) AS fid, MIN(TRIM(zona)) AS zona
                FROM dim_bloques
                WHERE blq IS NOT NULL AND TRIM(blq) <> ''
                GROUP BY UPPER(TRIM(blq))
                """
            )
        ).mappings().all()
        for r in rows_bm:
            blq_meta[r['b']] = {
                'id_finca': int(r['fid'] or default_finca_id or 1),
                'zona': str(r['zona'] or '').strip().upper(),
            }
    except Exception:
        db.session.rollback()

    finca_to_station = {1: 'finca1', 3: 'finca2', 2: 'finca3'}
    clima_cache = {sk: obtener_mapa_clima_diario(sk) for sk in set(finca_to_station.values())}

    # Carga 100% incremental: precargar llaves existentes (fecha, bloque, profundidad_cm) en BD
    # para NO borrar jamás históricos y omitir cualquier llave que ya exista en BD.
    llaves_existentes_db = {
        (r_ex[0], str(r_ex[1] or '').strip().upper(), int(r_ex[2] or 20))
        for r_ex in db.session.query(
            SueloLecturaTensiometro.fecha,
            SueloLecturaTensiometro.codigo_bloque,
            SueloLecturaTensiometro.profundidad_cm,
        ).all()
    }
    llaves_lote_actual = set()

    insertados = 0
    duplicados_existentes = 0
    omitidos = 0
    con_dpv = 0
    con_lluvia = 0
    semanas_vistas = set()
    batch = []

    for row in it:
        if not row or not any(v is not None for v in row):
            continue

        fecha_obj = _parse_fecha_excel(col_val(row, 'fecha'))
        bloque = normalizar_codigo_bloque(col_val(row, 'bloque', 'blq', 'codigo_bloque'), alias_bloques)
        cultivo = str(col_val(row, 'cultivo', 'producto_maestro', 'producto') or '').strip().upper()
        prof = parse_int(col_val(row, 'profundidad_cm', 'profundidad', 'prof'))
        tension = parse_float(col_val(row, 'data_tensiometro', 'tension_kpa', 'tension', 'valor'))

        if not fecha_obj or not bloque or not cultivo or tension is None:
            omitidos += 1
            continue
        if prof is None:
            prof = 20

        llave_fbp = (fecha_obj, bloque.upper(), int(prof))
        llave_exacta = (fecha_obj, bloque.upper(), int(prof), round(float(tension), 2))
        if llave_fbp in llaves_existentes_db or llave_exacta in llaves_lote_actual:
            duplicados_existentes += 1
            continue
        llaves_lote_actual.add(llave_exacta)

        sem_raw = col_val(row, 'semana', 'sem')
        digits = re.sub(r'[^0-9]', '', str(sem_raw or '').strip())
        if len(digits) == 6:
            digits = digits[2:]
        if len(digits) == 4:
            sem_str = digits
            anio_val = 2000 + int(digits[:2])
            sem_num = int(digits[2:])
        else:
            sem_str, anio_val, sem_num, _ = obtener_semana_por_fecha(fecha_obj)

        edad = parse_int(col_val(row, 'edad_sm', 'edad_semanas', 'edad'))
        if edad is not None and (edad < 0 or edad > 250):
            edad = None

        obs = str(col_val(row, 'observacion', 'observaciones') or '').strip() or None
        meta = blq_meta.get(bloque, {})
        fid = meta.get('id_finca', int(default_finca_id or 1))
        zona = meta.get('zona', '')

        st_key = finca_to_station.get(fid, 'finca1')
        clima_dia = clima_cache.get(st_key, {}).get(fecha_obj)

        dpv_excel = parse_float(col_val(row, 'dpv', 'dpv_kpa'))
        prec_excel = parse_float(col_val(row, 'precipitacion', 'precipitacion_mm', 'lluvia'))

        dpv_val = clima_dia['dpv_kpa'] if (clima_dia and clima_dia.get('dpv_kpa') is not None) else dpv_excel
        prec_val = clima_dia['precipitacion_mm'] if (clima_dia and clima_dia.get('precipitacion_mm') is not None) else prec_excel

        if dpv_val is not None:
            con_dpv += 1
        if prec_val is not None:
            con_lluvia += 1

        estado_h, _, _ = evaluar_estado_tensiometro(tension, prof, ideales_tens)
        semanas_vistas.add(sem_str)

        batch.append(
            SueloLecturaTensiometro(
                id_finca=fid,
                fecha=fecha_obj,
                semana=sem_str,
                anio=anio_val,
                semana_num=sem_num,
                codigo_bloque=bloque,
                zona=zona,
                producto_maestro=cultivo,
                variedad='',
                edad_semanas=edad,
                profundidad_cm=prof,
                tension_kpa=tension,
                estado_humedad=estado_h,
                dpv_kpa=dpv_val,
                precipitacion_mm=prec_val,
                observaciones=obs,
                responsable=responsable,
                user_id=user_id,
                origen='IMPORT_EXCEL_HISTORICO',
            )
        )
        insertados += 1
        if len(batch) >= 1000:
            db.session.bulk_save_objects(batch)
            batch = []

    if batch:
        db.session.bulk_save_objects(batch)

    wb.close()
    db.session.commit()
    return {
        'insertados': insertados,
        'duplicados_existentes': duplicados_existentes,
        'omitidos': omitidos,
        'con_dpv_weatherlink': con_dpv,
        'con_precipitacion': con_lluvia,
        'semanas_rango': [min(semanas_vistas), max(semanas_vistas)] if semanas_vistas else [],
    }


def generar_plantilla_csv_conductividades():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'fecha',
        'semana',
        'codigo_bloque',
        'zona',
        'producto_maestro',
        'variedad',
        'edad_semanas',
        'tipo_muestra',
        'ce',
        'ph',
        'nho2',
        'nho3',
        'punto_muestreo',
        'observaciones',
    ])
    writer.writerow([
        '2026-12-01',
        '2649',
        '101',
        'STA TERESA1',
        'GYPSOPHILA',
        'BILLION LIGHTS',
        '5',
        'SONDA',
        '1.45',
        '6.20',
        '0.5',
        '120',
        'Sonda 1',
        'Muestra dentro de rango',
    ])
    writer.writerow([
        '2026-12-01',
        '2649',
        '71',
        'PALMERAS1',
        'HYPERICUM',
        'MAGICAL CHERRY',
        '8',
        'GOTEROS',
        '1.30',
        '6.10',
        '0.2',
        '95',
        'Gotero Cama 4',
        '',
    ])
    return ('\ufeff' + output.getvalue()).encode('utf-8')


def generar_plantilla_csv_ideales():
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'producto_maestro',
        'tipo_muestra',
        'edad_min',
        'edad_max',
        'ce_min',
        'ce_max',
        'ph_min',
        'ph_max',
        'nho2_min',
        'nho2_max',
        'nho3_min',
        'nho3_max',
        'observaciones',
    ])
    writer.writerow([
        'GYPSOPHILA',
        'TODOS',
        '1',
        '9',
        '1.20',
        '1.80',
        '5.80',
        '6.50',
        '0',
        '5',
        '80',
        '180',
        'Etapa vegetativa inicial',
    ])
    writer.writerow([
        'HYPERICUM',
        'TODOS',
        '',
        '',
        '1.10',
        '1.70',
        '5.80',
        '6.40',
        '0',
        '5',
        '70',
        '160',
        'Rango general',
    ])
    return ('\ufeff' + output.getvalue()).encode('utf-8')


def generar_excel_conductividades(lecturas, ideales):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Conductividades'

    headers = [
        'Semana', 'Fecha', 'Bloque', 'Zona', 'Producto Maestro', 'Variedad',
        'Edad (sem)', 'Tipo Muestra', 'Tipo Gotero', 'Pase (min)',
        'Aforo (mL)', 'Aforo Inicio', 'Aforo Medio', 'Aforo Final',
        'Punto',
        'CE (mS/cm)', 'CE Inicio', 'CE Medio', 'CE Final',
        'pH', 'pH Inicio', 'pH Medio', 'pH Final',
        'NHO2 (Nitritos)', 'NHO3 (Nitratos)', 'Estado CE', 'Estado pH',
        'Responsable', 'Origen', 'Observaciones',
    ]
    header_fill = PatternFill('solid', fgColor='0F172A')
    header_font = Font(bold=True, color='FFFFFF', size=10)
    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = border

    for r in lecturas:
        d = enriquecer_lectura_con_ideal(r.to_dict(), ideales)
        ws.append([
            d['semana'],
            d['fecha'],
            d['codigo_bloque'],
            d['zona'],
            d['producto_maestro'],
            d['variedad'],
            d['edad_semanas'],
            TIPOS_MUESTRA_LABELS.get(d['tipo_muestra'], d['tipo_muestra']),
            TIPOS_GOTERO_LABELS.get(d.get('tipo_gotero'), d.get('tipo_gotero') or ''),
            d.get('tiempo_riego_min'),
            d.get('aforo'),
            d.get('aforo_inicio'),
            d.get('aforo_medio'),
            d.get('aforo_final'),
            d['punto_muestreo'],
            d['ce'],
            d.get('ce_inicio'),
            d.get('ce_medio'),
            d.get('ce_final'),
            d['ph'],
            d.get('ph_inicio'),
            d.get('ph_medio'),
            d.get('ph_final'),
            d['nho2'],
            d['nho3'],
            d['estado_ideal'].get('ce', ''),
            d['estado_ideal'].get('ph', ''),
            d['responsable'],
            d['origen'],
            d['observaciones'],
        ])
        row_num = ws.max_row
        for col_idx in range(1, len(headers) + 1):
            ws.cell(row=row_num, column=col_idx).border = border

    widths = [10, 12, 11, 15, 18, 22, 11, 15, 13, 11, 12, 11, 11, 11, 14, 12, 10, 10, 10, 9, 10, 10, 10, 14, 14, 11, 11, 20, 12, 28]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w

    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf


def generar_excel_tensiometros(lecturas):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Tensiometros'

    headers = [
        'Semana', 'Fecha', 'Bloque', 'Zona', 'Producto Maestro', 'Variedad',
        'Edad (sem)', 'Profundidad (cm)', 'Tensión (kPa)', 'Estado Humedad',
        'DPV Día (kPa)', 'Precipitación (mm)', 'Responsable', 'Observaciones',
    ]
    header_fill = PatternFill('solid', fgColor='0F172A')
    header_font = Font(bold=True, color='FFFFFF', size=10)
    thin = Side(style='thin', color='CBD5E1')
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')
        cell.border = border

    for r in lecturas:
        d = r.to_dict()
        ws.append([
            d['semana'], d['fecha'], d['codigo_bloque'], d['zona'],
            d['producto_maestro'], d['variedad'], d['edad_semanas'],
            d['profundidad_cm'], d['tension_kpa'], d['estado_humedad'],
            d['dpv_kpa'], d['precipitacion_mm'],
            d['responsable'], d['observaciones'],
        ])
        row_num = ws.max_row
        for col_idx in range(1, len(headers) + 1):
            ws.cell(row=row_num, column=col_idx).border = border

    widths = [10, 12, 11, 15, 18, 22, 11, 16, 14, 15, 14, 16, 20, 28]
    for i, w in enumerate(widths, start=1):
        ws.column_dimensions[ws.cell(row=1, column=i).column_letter].width = w

    ws.freeze_panes = 'A2'
    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf
