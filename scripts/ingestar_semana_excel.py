"""
==============================================================================
PROYECTO: DATA WAREHOUSE & BACKEND TRANSACCIONAL - GRUPO FLORICULTOR FLORSANI
ARCHIVO: scripts/ingestar_semana_excel.py
DESCRIPCIÓN: Ingestión incremental segura de eventos de campo desde Excel de Estado
             de Cultivo (ej. PYGAN 2026-39.xlsx).
             - Conexión directa a PostgreSQL en la nube (Neon) vía .env
             - NO trunca ni borra el historial histórico.
             - Detecta y agrega únicamente NUEVOS eventos (Siembras, Podas, Tumbas).
             - Sincroniza la vista viva mrt_estado_cultivo_actual y crop_state_records.
USO:
    python scripts/ingestar_semana_excel.py "estados de cultivo/Estado Cultivo PYGAN 2026-39.xlsx"
==============================================================================
"""

import os
import sys
import re
import unicodedata
from pathlib import Path
from datetime import datetime, date
import pandas as pd
import numpy as np
from sqlalchemy import create_engine, text
from dotenv import load_dotenv

# Cargar variables de entorno del proyecto (sin fallar al importar si el ERP inyecta engine=db.engine)
BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / '.env.production')
load_dotenv(BASE_DIR / '.env')

DATABASE_URL = (os.environ.get('DATABASE_URL') or os.environ.get('SQLALCHEMY_DATABASE_URI') or '').strip()
if DATABASE_URL.startswith('postgres://'):
    DATABASE_URL = DATABASE_URL.replace('postgres://', 'postgresql://', 1)


def normalizar_encabezado(col: str) -> str:
    col = str(col)
    col = unicodedata.normalize('NFKD', col).encode('ASCII', 'ignore').decode('utf-8')
    col = col.lower().strip()
    col = re.sub(r'#', 'num_', col)
    col = re.sub(r'[^a-z0-9]+', '_', col)
    return re.sub(r'_+', '_', col).strip('_')


def ingestar_archivo(excel_path: str, target_week: str = None, sync_crop_state: bool = True, engine=None, sheet_name: str = "DATOS", header_row: int = 4):
    if not os.path.exists(excel_path):
        # Intentar en subcarpeta 'estados de cultivo'
        alt_path = os.path.join(BASE_DIR, "estados de cultivo", os.path.basename(excel_path))
        if os.path.exists(alt_path):
            excel_path = alt_path
        else:
            raise FileNotFoundError(f"Archivo no encontrado: {excel_path}")

    filename = os.path.basename(excel_path)
    print("=" * 80)
    print(f"INGESTIÓN INCREMENTAL: {filename}")
    print("=" * 80)

    # Extraer semana del parámetro target_week o del nombre de archivo
    source_str = f"{target_week or ''} {filename}"
    match_semana = re.search(r'(\d{4})[-_](\d{1,2})', source_str)
    if match_semana:
        anio_int = int(match_semana.group(1))
        sem_int = int(match_semana.group(2))
    else:
        now = datetime.now()
        anio_int, sem_int = now.year, now.isocalendar()[1]

    semana_campo_val = (anio_int % 100) * 100 + sem_int
    semana_iso_str = f"{anio_int}-{sem_int:02d}"
    try:
        max_w = date(anio_int, 12, 28).isocalendar()[1]
        fecha_semana = date.fromisocalendar(anio_int, min(max(1, sem_int), max_w), 1)
    except Exception:
        fecha_semana = datetime.now().date()

    print(f"  • Semana detectada: {semana_iso_str} (semana_campo: {semana_campo_val})")

    if engine is None:
        if not DATABASE_URL:
            raise ValueError("ERROR: DATABASE_URL no encontrada en el entorno.")
        engine = create_engine(DATABASE_URL)

    # 1. Leer Excel (Hoja indicada o DATOS, encabezado header_row)
    print(f"  • Leyendo hoja {sheet_name} (fila {header_row}) del archivo Excel...")
    try:
        df_raw = pd.read_excel(excel_path, sheet_name=sheet_name, header=int(header_row))
    except Exception:
        df_raw = pd.read_excel(excel_path, sheet_name=0, header=int(header_row))
    df = df_raw.rename(columns={c: normalizar_encabezado(c) for c in df_raw.columns})
    df = df[df['blq'].notna() & df['num_cama'].notna()].copy()

    df['blq_clean'] = df['blq'].astype(str).str.strip()
    df['sufijo_clean'] = df['sufijo'].fillna('').astype(str).str.strip().str.upper()
    df['num_cama_int'] = pd.to_numeric(df['num_cama'], errors='coerce').fillna(0).astype(int)

    # Código bloque y cama
    df['codigo_bloque'] = np.where(
        df['sufijo_clean'] != '',
        df['blq_clean'] + df['sufijo_clean'],
        df['blq_clean']
    )
    df['id_cama_base'] = df['codigo_bloque'] + '-' + df['sufijo_clean'] + '-C' + df['num_cama_int'].astype(str)
    df['consecutivo'] = df.groupby('id_cama_base').cumcount() + 1
    df['id_cama'] = np.where(
        df['consecutivo'] > 1,
        df['id_cama_base'] + '_' + df['consecutivo'].astype(str),
        df['id_cama_base']
    )

    print(f"  • Filas procesadas en Excel: {len(df):,}")

    # 2. Consultar eventos existentes y estado actual en la base de datos
    with engine.connect() as conn:
        q_exist = text("SELECT id_cama, tipo_evento, fecha_evento, COALESCE(num_poda, 0), semana_campo FROM fact_eventos_cultivo WHERE estado_evento = 'ACTIVO';")
        existing_rows = conn.execute(q_exist).fetchall()
        existing_sc_map = {(r[0], r[1], r[2], r[3]): r[4] for r in existing_rows}
        existing_set = set(existing_sc_map.keys())

        # Cargar camas existentes en dim_camas
        q_camas = text("SELECT id_cama FROM dim_camas;")
        camas_db = set(r[0] for r in conn.execute(q_camas).fetchall())

        # Estado actual previo por cama para detectar transiciones a VACIO (TUMBA)
        q_prev = text("SELECT id_cama, estado_cultivo FROM mrt_estado_cultivo_actual;")
        estado_previo_camas = {r[0]: str(r[1] or '').strip().upper() for r in conn.execute(q_prev).fetchall()}

    print(f"  • Eventos activos previamente en base de datos: {len(existing_set):,}")

    nuevos_eventos = []
    eventos_fix_sc = []
    camas_a_sincronizar = {}

    for _, row in df.iterrows():
        id_cama = row['id_cama']
        cod_bloque = row['codigo_bloque']
        actividad = str(row.get('ac', '')).strip().upper()
        num_poda_raw = str(row.get('num_poda', '')).strip().upper()
        prod_maestro = str(row.get('producto_maestro', '')).strip()
        variedad = str(row.get('variedades_elite', '')).strip() or str(row.get('variedad', '')).strip()
        if not variedad or variedad.upper() == 'NAN':
            variedad = 'DESCONOCIDA'

        f_siem = pd.to_datetime(row.get('fecha_siem'), errors='coerce')
        f_poda = pd.to_datetime(row.get('fecha_poda'), errors='coerce')
        sem_siem_excel = pd.to_numeric(row.get('sem_siem'), errors='coerce')
        sem_poda_excel = pd.to_numeric(row.get('sema_poda'), errors='coerce')

        # Fallback robusto: Si fecha_siem es texto/blanco pero existe semana de siembra
        if pd.isnull(f_siem) and pd.notnull(sem_siem_excel) and sem_siem_excel > 0:
            s_val = int(sem_siem_excel)
            y_s = 2000 + (s_val // 100) if s_val >= 2000 else 2026
            w_s = s_val % 100 if s_val >= 2000 else s_val
            if 1 <= w_s <= 53:
                try:
                    f_siem = pd.to_datetime(datetime.combine(date.fromisocalendar(y_s, w_s, 1), datetime.min.time()))
                except Exception:
                    pass

        # Fallback robusto: Si fecha_poda es texto/blanco pero existe semana de poda
        if pd.isnull(f_poda) and pd.notnull(sem_poda_excel) and sem_poda_excel > 0:
            p_val = int(sem_poda_excel)
            y_p = 2000 + (p_val // 100) if p_val >= 2000 else 2026
            w_p = p_val % 100 if p_val >= 2000 else p_val
            if 1 <= w_p <= 53:
                try:
                    f_poda = pd.to_datetime(datetime.combine(date.fromisocalendar(y_p, w_p, 1), datetime.min.time()))
                except Exception:
                    pass

        is_empty_or_tumba = (
            actividad in ('VACIO', 'TUMBA', 'ERRADICADO', 'DESCARTE', 'TUMBAR') or
            prod_maestro.upper() in ('VACIO', 'ERRADICADO', 'NAN', '', 'DESCARTE', 'TUMBAR', 'SIN CULTIVO') or
            str(row.get('estado', '')).strip().upper() in ('VACIO', 'ERRADICADO', 'TUMBA', 'TUMBAR', 'DESCARTE')
        )
        area_prod_val = 'VACIO' if is_empty_or_tumba else (prod_maestro or 'GYPSOPHILA')
        var_val = 'VACIO' if is_empty_or_tumba else variedad

        # Mantener métricas físicas de la cama sincronizadas con el archivo (particiones, cama estándar, metros)
        camas_a_sincronizar[id_cama] = {
            'id_cama': str(id_cama)[:50],
            'codigo_bloque': str(cod_bloque)[:20],
            'id_finca': 1,
            'blq': str(row['blq_clean'])[:10],
            'sufijo': str(row['sufijo_clean'])[:10],
            'num_cama': int(row['num_cama_int']),
            'cama_estandar': float(pd.to_numeric(row.get('cama_estandar', 1.0), errors='coerce') or 1.0),
            'metros_netos': float(pd.to_numeric(row.get('metros_netos', 30.0), errors='coerce') or 30.0),
            'metros_brutos': float(pd.to_numeric(row.get('metros_brutos', 30.0), errors='coerce') or 30.0),
            'ha': float(pd.to_numeric(row.get('ha', 0.0), errors='coerce') or 0.0),
            'zona': str(row.get('zona', 'SIN ZONA')).strip()[:50],
            'tecnico_de_riego': str(row.get('tecnico_de_riego', 'C1')).strip()[:50],
            'area_producto_comercial': str(area_prod_val)[:60],
            'variedad_comercial': str(var_val)[:60]
        }

        # 1. SIEMBRA
        if pd.notnull(f_siem):
            f_siem_date = f_siem.date()
            iso_ys, iso_ws, _ = f_siem_date.isocalendar()
            sc_siem = int(sem_siem_excel) if pd.notnull(sem_siem_excel) and 2000 <= int(sem_siem_excel) <= 3000 else ((iso_ys % 100) * 100 + iso_ws)
            key_s = (id_cama, 'SIEMBRA', f_siem_date, 0)
            if key_s not in existing_set:
                existing_set.add(key_s)
                nuevos_eventos.append({
                    'id_cama': str(id_cama)[:50],
                    'codigo_bloque': str(cod_bloque)[:20],
                    'fecha_evento': f_siem_date,
                    'semana_campo': int(sc_siem),
                    'tipo_evento': 'SIEMBRA',
                    'num_poda': 0,
                    'producto_maestro': str(prod_maestro)[:100],
                    'variedad': str(variedad)[:100],
                    'origen_evento': str(filename)[:100],
                    'estado_evento': 'ACTIVO'
                })
            elif existing_sc_map.get(key_s) != sc_siem:
                eventos_fix_sc.append({'ic': str(id_cama)[:50], 'te': 'SIEMBRA', 'fe': f_siem_date, 'np': 0, 'sc': int(sc_siem)})

        # 2. PODA
        if pd.notnull(f_poda) and ('PODA' in actividad or (not is_empty_or_tumba and pd.notnull(f_siem) and f_poda > f_siem)):
            f_poda_date = f_poda.date()
            poda_digits = re.findall(r'\d+', num_poda_raw)
            poda_num_val = int(poda_digits[0]) if poda_digits else 1
            iso_yp, iso_wp, _ = f_poda_date.isocalendar()
            sc_poda = int(sem_poda_excel) if pd.notnull(sem_poda_excel) and 2000 <= int(sem_poda_excel) <= 3000 else ((iso_yp % 100) * 100 + iso_wp)

            key_p = (id_cama, 'PODA', f_poda_date, poda_num_val)
            if key_p not in existing_set:
                existing_set.add(key_p)
                nuevos_eventos.append({
                    'id_cama': str(id_cama)[:50],
                    'codigo_bloque': str(cod_bloque)[:20],
                    'fecha_evento': f_poda_date,
                    'semana_campo': int(sc_poda),
                    'tipo_evento': 'PODA',
                    'num_poda': int(poda_num_val),
                    'producto_maestro': str(prod_maestro)[:100],
                    'variedad': str(variedad)[:100],
                    'origen_evento': str(filename)[:100],
                    'estado_evento': 'ACTIVO'
                })
            elif existing_sc_map.get(key_p) != sc_poda:
                eventos_fix_sc.append({'ic': str(id_cama)[:50], 'te': 'PODA', 'fe': f_poda_date, 'np': int(poda_num_val), 'sc': int(sc_poda)})

        # 3. TUMBA (Transición a VACIO respecto al estado previo en TPSR)
        estado_anterior = (estado_previo_camas.get(id_cama) or '').upper()
        is_prev_active = bool(
            estado_anterior
            and not any(k in estado_anterior for k in ('VACIO', 'ERRADICAD', 'DISPONIBLE', 'TUMBA', 'SIN REGISTRO', 'NONE'))
        )
        if is_empty_or_tumba and is_prev_active:
            key_t = (id_cama, 'TUMBA', fecha_semana, 0)
            if key_t not in existing_set:
                existing_set.add(key_t)
                nuevos_eventos.append({
                    'id_cama': str(id_cama)[:50],
                    'codigo_bloque': str(cod_bloque)[:20],
                    'fecha_evento': fecha_semana,
                    'semana_campo': int(semana_campo_val),
                    'tipo_evento': 'TUMBA',
                    'num_poda': 0,
                    'producto_maestro': 'VACIO',
                    'variedad': 'ERRADICADO',
                    'origen_evento': f"Transición a VACIO en {filename}"[:100],
                    'estado_evento': 'ACTIVO'
                })

    # Si se cargó un censo completo (>5000 camas), detectar bloques/camas que estaban activas y fueron tumbadas/omitidas del archivo
    if len(camas_a_sincronizar) > 5000:
        camas_en_archivo = set(camas_a_sincronizar.keys())
        for c_id, est_ant in estado_previo_camas.items():
            if c_id not in camas_en_archivo:
                est_u = (est_ant or '').upper()
                is_prev_act = bool(
                    est_u
                    and not any(k in est_u for k in ('VACIO', 'ERRADICAD', 'DISPONIBLE', 'TUMBA', 'SIN REGISTRO', 'NONE'))
                )
                if is_prev_act:
                    key_t = (c_id, 'TUMBA', fecha_semana, 0)
                    if key_t not in existing_set:
                        existing_set.add(key_t)
                        b_cod = c_id.split('-')[0] if '-' in c_id else c_id
                        nuevos_eventos.append({
                            'id_cama': str(c_id)[:50],
                            'codigo_bloque': str(b_cod)[:20],
                            'fecha_evento': fecha_semana,
                            'semana_campo': int(semana_campo_val),
                            'tipo_evento': 'TUMBA',
                            'num_poda': 0,
                            'producto_maestro': 'VACIO',
                            'variedad': 'ERRADICADO',
                            'origen_evento': f"Bloque/Cama omitida (TUMBA) en {filename}"[:100],
                            'estado_evento': 'ACTIVO'
                        })
                        # Asegurar que dim_camas también se actualice a VACIO
                        camas_a_sincronizar[c_id] = {
                            'id_cama': str(c_id)[:50],
                            'codigo_bloque': str(b_cod)[:20],
                            'id_finca': 1,
                            'blq': str(b_cod.rstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ'))[:10],
                            'sufijo': str(b_cod[len(b_cod.rstrip('ABCDEFGHIJKLMNOPQRSTUVWXYZ')):] or 'A')[:10],
                            'num_cama': int(re.findall(r'\d+', c_id.split('-')[-1])[0]) if re.findall(r'\d+', c_id.split('-')[-1]) else 1,
                            'cama_estandar': 1.0,
                            'metros_netos': 30.0,
                            'metros_brutos': 30.0,
                            'ha': 0.0,
                            'zona': 'SIN ZONA',
                            'tecnico_de_riego': 'C1',
                            'area_producto_comercial': 'VACIO',
                            'variedad_comercial': 'VACIO'
                        }

    # Guardar en base de datos
    with engine.begin() as conn:
        # Sincronizar o insertar camas físicas
        if camas_a_sincronizar:
            print(f"  • Sincronizando {len(camas_a_sincronizar)} camas físicas en 'dim_camas'...")
            for c in camas_a_sincronizar.values():
                conn.execute(text("""
                    INSERT INTO dim_bloques (codigo_bloque, id_finca, blq, sufijo, zona, tecnico_de_riego)
                    VALUES (:cb, 1, :blq, :suf, :z, :t)
                    ON CONFLICT (codigo_bloque) DO NOTHING;
                """), {'cb': c['codigo_bloque'], 'blq': c['blq'], 'suf': c['sufijo'], 'z': c['zona'], 't': c['tecnico_de_riego']})

                conn.execute(text("""
                    INSERT INTO dim_camas (
                        id_cama, codigo_bloque, id_finca, blq, sufijo, num_cama,
                        cama_estandar, metros_netos, metros_brutos, ha, zona, tecnico_de_riego,
                        area_producto_comercial, variedad_comercial
                    ) VALUES (
                        :id_cama, :codigo_bloque, :id_finca, :blq, :sufijo, :num_cama,
                        :cama_estandar, :metros_netos, :metros_brutos, :ha, :zona, :tecnico_de_riego,
                        :area_producto_comercial, :variedad_comercial
                    ) ON CONFLICT (id_cama) DO UPDATE SET
                        cama_estandar = EXCLUDED.cama_estandar,
                        metros_netos = EXCLUDED.metros_netos,
                        metros_brutos = EXCLUDED.metros_brutos,
                        ha = EXCLUDED.ha,
                        zona = COALESCE(EXCLUDED.zona, dim_camas.zona),
                        area_producto_comercial = EXCLUDED.area_producto_comercial,
                        variedad_comercial = EXCLUDED.variedad_comercial;
                """), c)

        # Insertar nuevos eventos
        if eventos_fix_sc:
            conn.execute(text("""
                UPDATE fact_eventos_cultivo
                SET semana_campo = :sc
                WHERE id_cama = :ic
                  AND tipo_evento = :te
                  AND fecha_evento = :fe
                  AND COALESCE(num_poda, 0) = :np
                  AND estado_evento = 'ACTIVO';
            """), eventos_fix_sc)

        if nuevos_eventos:
            print(f"  • Insertando {len(nuevos_eventos)} nuevos eventos en 'fact_eventos_cultivo'...")
            conn.execute(text("""
                INSERT INTO fact_eventos_cultivo (
                    id_cama, codigo_bloque, fecha_evento, semana_campo,
                    tipo_evento, num_poda, producto_maestro, variedad,
                    origen_evento, estado_evento
                ) VALUES (
                    :id_cama, :codigo_bloque, :fecha_evento, :semana_campo,
                    :tipo_evento, :num_poda, :producto_maestro, :variedad,
                    :origen_evento, :estado_evento
                )
                ON CONFLICT (id_cama, tipo_evento, fecha_evento, num_poda) DO UPDATE SET
                    semana_campo = EXCLUDED.semana_campo,
                    producto_maestro = EXCLUDED.producto_maestro,
                    variedad = EXCLUDED.variedad,
                    origen_evento = EXCLUDED.origen_evento,
                    estado_evento = 'ACTIVO',
                    fecha_anulacion = NULL,
                    motivo_anulacion = NULL;
            """), nuevos_eventos)
            print("    [OK] Nuevos eventos guardados exitosamente.")
        else:
            print("  • No se detectaron eventos nuevos (todos ya constan en la base).")

        if sync_crop_state:
            print(f"  • Sincronizando semana {semana_iso_str} en 'crop_state_records' desde 'mrt_estado_cultivo_actual'...")
            conn.execute(text("DELETE FROM crop_state_records WHERE week IN (:w_iso, :w_raw);"), {
                'w_iso': semana_iso_str,
                'w_raw': str(semana_campo_val)
            })
            conn.execute(text("""
                INSERT INTO crop_state_records (
                    week, block_full, block_num, bed_num, suffix, crop_master, 
                    product_name, variety, standard_bed, zone, real_age, status_raw, created_at
                )
                SELECT 
                    :w_iso,
                    codigo_bloque,
                    blq,
                    num_cama,
                    COALESCE(sufijo, 'A'),
                    producto_actual,
                    producto_actual,
                    variedad_actual,
                    cama_estandar,
                    zona,
                    edad_semanas_actual,
                    estado_cultivo,
                    NOW()
                FROM mrt_estado_cultivo_actual;
            """), {'w_iso': semana_iso_str})

    n_siembras = sum(1 for ev in nuevos_eventos if ev.get('tipo_evento') == 'SIEMBRA')
    n_podas = sum(1 for ev in nuevos_eventos if ev.get('tipo_evento') == 'PODA')
    n_tumbas = sum(1 for ev in nuevos_eventos if ev.get('tipo_evento') == 'TUMBA')
    return {
        'nuevos_eventos': len(nuevos_eventos),
        'nuevas_siembras': n_siembras,
        'nuevas_podas': n_podas,
        'nuevas_tumbas': n_tumbas,
        'semanas_corregidas': len(eventos_fix_sc),
        'nuevas_camas': len(camas_a_sincronizar),
        'semana_iso': semana_iso_str,
        'semana_campo': semana_campo_val
    }


if __name__ == '__main__':
    archivo = sys.argv[1] if len(sys.argv) > 1 else "estados de cultivo/Estado Cultivo PYGAN 2026-39.xlsx"
    ingestar_archivo(archivo)
