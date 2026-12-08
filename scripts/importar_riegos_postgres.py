#!/usr/bin/env python3
"""
Importa el histórico oficial del módulo de Riegos (`calculo_riegos` -> Parquet)
directamente hacia las tablas nativas PostgreSQL del ERP (`sql/09_riegos.sql`).

Idempotente y seguro para producción:
- Nunca borra ni sobreescribe registros capturados por operarios (`origen = 'FORMULARIO_WEB'`).
- Carga las 5 tablas en pocos segundos usando psycopg2.extras.execute_values.

Uso:
    .venv/bin/python scripts/importar_riegos_postgres.py
"""
import math
import os
import sys
import time
from pathlib import Path

import pandas as pd
import psycopg2
from psycopg2.extras import execute_values

ROOT_DIR = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DIR))

from dotenv import load_dotenv

load_dotenv(ROOT_DIR / '.env')

from app.modules.suelo_riego.riegos.calculos import yyww_dia_to_fecha

HISTORICO_DIR = ROOT_DIR / 'app' / 'modules' / 'suelo_riego' / 'riegos' / 'historico'
SQL_SCHEMA = ROOT_DIR / 'sql' / '09_riegos.sql'


def _clean_int(v):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return None
    try:
        return int(round(float(v)))
    except Exception:
        return None


def _clean_float(v, default=0.0):
    if v is None or (isinstance(v, float) and math.isnan(v)):
        return default
    try:
        return float(v)
    except Exception:
        return default


def _get_pg_conn():
    db_url = os.getenv('DATABASE_URL')
    if db_url:
        db_url = db_url.replace('postgresql+psycopg2://', 'postgresql://')
        return psycopg2.connect(db_url)
    return psycopg2.connect(
        host=os.getenv('PGHOST', 'localhost'),
        port=int(os.getenv('PGPORT', '5438')),
        dbname=os.getenv('PGDATABASE', 'florsani'),
        user=os.getenv('PGUSER', 'postgres'),
        password=os.getenv('PGPASSWORD', 'postgres'),
    )


def importar_riegos(historico_dir: Path = HISTORICO_DIR) -> dict:
    t0 = time.time()
    resumen = {}
    conn = _get_pg_conn()
    try:
        with conn.cursor() as cur:
            # 0. Aplicar DDL idempotente
            cur.execute(SQL_SCHEMA.read_text(encoding='utf-8'))

            # 1. Catálogo de bloques
            p_blq = historico_dir / 'bloques_catalogo.parquet'
            if p_blq.exists():
                df_b = pd.read_parquet(p_blq)
                rows_b = [
                    (
                        str(r['BLOQUE']).strip(),
                        str(r['ZONA'] or 'SIN ZONA').strip(),
                        str(r['CULTIVO'] or 'SIN CULTIVO').strip(),
                        _clean_float(r['CAMAS_ACTIVAS'], 0.0),
                        bool(int(r['ES_MODELO'] or 0)),
                        int(r['SEMANA']),
                    )
                    for _, r in df_b.iterrows()
                ]
                execute_values(
                    cur,
                    """
                    INSERT INTO riego_bloques_catalogo
                        (bloque, zona, cultivo, camas_activas, es_modelo, semana_ref, updated_at)
                    VALUES %s
                    ON CONFLICT (bloque) DO UPDATE SET
                        zona = EXCLUDED.zona,
                        cultivo = EXCLUDED.cultivo,
                        camas_activas = EXCLUDED.camas_activas,
                        es_modelo = EXCLUDED.es_modelo,
                        semana_ref = EXCLUDED.semana_ref,
                        updated_at = CURRENT_TIMESTAMP
                    """,
                    rows_b,
                    template='(%s, %s, %s, %s, %s, %s, CURRENT_TIMESTAMP)',
                    page_size=500,
                )
                resumen['riego_bloques_catalogo'] = len(rows_b)

            # 2. Clima diario histórico
            p_cli = historico_dir / 'clima_diario_mm.parquet'
            if p_cli.exists():
                df_c = pd.read_parquet(p_cli)
                rows_c = [
                    (
                        int(r['SEMANA']),
                        str(r['DIA']).strip().upper(),
                        int(r['ORDEN_DIA']),
                        yyww_dia_to_fecha(int(r['SEMANA']), str(r['DIA'])),
                        _clean_float(r['PREC_MM'], 0.0),
                        _clean_float(r['EVAP_MM'], 0.0),
                    )
                    for _, r in df_c.iterrows()
                ]
                execute_values(
                    cur,
                    """
                    INSERT INTO riego_clima_diario
                        (semana, dia, orden_dia, fecha, precipitacion_mm, evaporacion_mm)
                    VALUES %s
                    ON CONFLICT (semana, dia) DO UPDATE SET
                        orden_dia = EXCLUDED.orden_dia,
                        fecha = EXCLUDED.fecha,
                        precipitacion_mm = EXCLUDED.precipitacion_mm,
                        evaporacion_mm = EXCLUDED.evaporacion_mm
                    """,
                    rows_c,
                    page_size=1000,
                )
                resumen['riego_clima_diario'] = len(rows_c)

            # 3. Histórico completo de riegos diarios (protegiendo origen = 'FORMULARIO_WEB')
            p_rie = historico_dir / 'riegos_diarios_mm.parquet'
            if p_rie.exists():
                df_r = pd.read_parquet(p_rie)
                # Cachear (semana, dia) -> fecha para velocidad instantánea
                fecha_cache = {}
                rows_r = []
                for tup in df_r[
                    [
                        'FINCA', 'SEMANA', 'ZONA', 'BLOQUE', 'CULTIVO', 'DIA', 'ORDEN_DIA',
                        'VECES_CAMINOS', 'MIN_GOTEO', 'PRECIPITACION',
                        'RIEGO CAMINOS/MM BLOQUE', 'RIEGO GOTEO/MM BLOQUE', 'EVAPORACION',
                        'APORTE_TOTAL_MM', 'BALANCE_MM',
                    ]
                ].itertuples(index=False, name=None):
                    (
                        finca, semana, zona, bloque, cultivo, dia, orden_dia,
                        veces_cam, min_got, prec_mm, cam_mm, got_mm, evap_mm,
                        aporte_mm, balance_mm,
                    ) = tup
                    sem_i = int(semana)
                    dia_s = str(dia).strip().upper()
                    key_f = (sem_i, dia_s)
                    f_obj = fecha_cache.get(key_f)
                    if f_obj is None:
                        f_obj = yyww_dia_to_fecha(sem_i, dia_s)
                        fecha_cache[key_f] = f_obj
                    rows_r.append((
                        str(finca or 'PYGAN').strip(),
                        sem_i,
                        f_obj,
                        str(zona or 'SIN ZONA').strip(),
                        str(bloque).strip(),
                        str(cultivo or 'SIN CULTIVO').strip(),
                        dia_s,
                        int(orden_dia),
                        _clean_float(veces_cam, 0.0),
                        _clean_float(min_got, 0.0),
                        'SOLO_AGUA',
                        _clean_float(prec_mm, 0.0),
                        _clean_float(cam_mm, 0.0),
                        _clean_float(got_mm, 0.0),
                        _clean_float(evap_mm, 0.0),
                        _clean_float(aporte_mm, 0.0),
                        _clean_float(balance_mm, 0.0),
                        'HISTORICO_EXCEL',
                    ))

                execute_values(
                    cur,
                    """
                    INSERT INTO riego_diario (
                        finca, semana, fecha, zona, bloque, cultivo, dia, orden_dia,
                        veces_caminos, min_goteo, tipo_riego, precipitacion_mm,
                        riego_caminos_mm, riego_goteo_mm, evaporacion_mm,
                        aporte_total_mm, balance_mm, origen
                    ) VALUES %s
                    ON CONFLICT (semana, bloque, dia) DO UPDATE SET
                        fecha = EXCLUDED.fecha,
                        zona = EXCLUDED.zona,
                        cultivo = EXCLUDED.cultivo,
                        orden_dia = EXCLUDED.orden_dia,
                        veces_caminos = EXCLUDED.veces_caminos,
                        min_goteo = EXCLUDED.min_goteo,
                        precipitacion_mm = EXCLUDED.precipitacion_mm,
                        riego_caminos_mm = EXCLUDED.riego_caminos_mm,
                        riego_goteo_mm = EXCLUDED.riego_goteo_mm,
                        evaporacion_mm = EXCLUDED.evaporacion_mm,
                        aporte_total_mm = EXCLUDED.aporte_total_mm,
                        balance_mm = EXCLUDED.balance_mm,
                        updated_at = CURRENT_TIMESTAMP
                    WHERE riego_diario.origen = 'HISTORICO_EXCEL'
                    """,
                    rows_r,
                    page_size=2500,
                )
                resumen['riego_diario'] = len(rows_r)

            # 4. Ciclos productivos
            p_cf = historico_dir / 'ciclos_finca.parquet'
            if p_cf.exists():
                df_cf = pd.read_parquet(p_cf)
                rows_cf = [
                    (
                        str(r['ID_CICLO']).strip(),
                        str(r['BLOQUE']).strip(),
                        str(r['ZONA'] or 'SIN ZONA').strip(),
                        str(r['TIPO_BLOQUE'] or 'bq_normal').strip(),
                        int(r['ANIO_INICIO']),
                        int(r['NUM_CICLO_ANIO']),
                        str(r['CICLO_CORTO']).strip(),
                        str(r['ETIQUETA_CICLO']).strip(),
                        str(r['RANGO_SEMANAS']).strip(),
                        str(r['TIPO_EVENTO']).strip(),
                        str(r['CULTIVO_CICLO']).strip(),
                        int(r['SEM_INICIO']),
                        _clean_int(r['SEM_FIN_SIEMBRA_PODA']),
                        _clean_int(r['SEM_PRIMERA_COSECHA']),
                        _clean_int(r['SEM_ULTIMA_COSECHA']),
                        int(r['SEM_FIN_CICLO']),
                        int(r['TOTAL_SEMANAS_CICLO']),
                        int(r['TALLOS_COSECHADOS'] or 0),
                        int(r['PLANTAS_TPSR'] or 0),
                        str(r['ESTADO_CICLO']).strip(),
                        int(r['ORDEN_CICLO']),
                    )
                    for _, r in df_cf.iterrows()
                ]
                execute_values(
                    cur,
                    """
                    INSERT INTO riego_ciclos_finca (
                        id_ciclo, bloque, zona, tipo_bloque, anio_inicio, num_ciclo_anio,
                        ciclo_corto, etiqueta_ciclo, rango_semanas, tipo_evento, cultivo_ciclo,
                        sem_inicio, sem_fin_siembra_poda, sem_primera_cosecha, sem_ultima_cosecha,
                        sem_fin_ciclo, total_semanas_ciclo, tallos_cosechados, plantas_tpsr,
                        estado_ciclo, orden_ciclo
                    ) VALUES %s
                    ON CONFLICT (id_ciclo) DO UPDATE SET
                        bloque = EXCLUDED.bloque,
                        zona = EXCLUDED.zona,
                        tipo_bloque = EXCLUDED.tipo_bloque,
                        etiqueta_ciclo = EXCLUDED.etiqueta_ciclo,
                        rango_semanas = EXCLUDED.rango_semanas,
                        sem_fin_ciclo = EXCLUDED.sem_fin_ciclo,
                        total_semanas_ciclo = EXCLUDED.total_semanas_ciclo,
                        tallos_cosechados = EXCLUDED.tallos_cosechados,
                        estado_ciclo = EXCLUDED.estado_ciclo
                    """,
                    rows_cf,
                    page_size=500,
                )
                resumen['riego_ciclos_finca'] = len(rows_cf)

            # 5. Semanas 1..N de cada ciclo
            p_cs = historico_dir / 'ciclos_finca_semanal.parquet'
            if p_cs.exists():
                df_cs = pd.read_parquet(p_cs)
                rows_cs = [
                    (
                        str(r['ID_CICLO']).strip(),
                        str(r['BLOQUE']).strip(),
                        int(r['SEMANA']),
                        str(r['BLOQUE_SEMANA']).strip(),
                        int(r['NUM_SEMANA_CICLO']),
                        str(r['SEMANA_CICLO_TXT']).strip(),
                        str(r['DETALLE_SEMANA_CICLO']).strip(),
                        str(r['ETAPA_SEMANA']).strip(),
                        int(r['TALLOS_SEMANA'] or 0),
                    )
                    for _, r in df_cs.iterrows()
                ]
                execute_values(
                    cur,
                    """
                    INSERT INTO riego_ciclos_semanal (
                        id_ciclo, bloque, semana, bloque_semana, num_semana_ciclo,
                        semana_ciclo_txt, detalle_semana_ciclo, etapa_semana, tallos_semana
                    ) VALUES %s
                    ON CONFLICT (id_ciclo, num_semana_ciclo) DO UPDATE SET
                        semana = EXCLUDED.semana,
                        detalle_semana_ciclo = EXCLUDED.detalle_semana_ciclo,
                        etapa_semana = EXCLUDED.etapa_semana,
                        tallos_semana = EXCLUDED.tallos_semana
                    """,
                    rows_cs,
                    page_size=2000,
                )
                resumen['riego_ciclos_semanal'] = len(rows_cs)

        conn.commit()
        resumen['segundos'] = round(time.time() - t0, 2)
        return resumen
    finally:
        conn.close()


if __name__ == '__main__':
    res = importar_riegos()
    print('IMPORTACION RIEGOS -> POSTGRES COMPLETADA:', res)
