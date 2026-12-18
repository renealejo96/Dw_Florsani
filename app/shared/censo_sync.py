"""
Servicio centralizado de reconciliación de Censo / Estado de Cultivo con dim_camas y fact_eventos_cultivo.
Garantiza que cualquier siembra, poda, tumba, erradicación o cambio de cultivo registrado en el último
plano de `crop_state_records` se propague inmediatamente (< 0.5s) a `dim_camas`, `fact_eventos_cultivo`
y la vista viva `mrt_estado_cultivo_actual` (usada por Conductividades, Tensiometría, Riegos, Satelital,
Fenogramas y TPSR).
"""
from datetime import date, timedelta
import re
import time

from sqlalchemy import text
from app.extensions import db

_MRT_CACHE_ROWS = None
_MRT_CACHE_TIME = 0.0


def invalidate_mrt_cache():
    """Invalida la caché en memoria de mrt_estado_cultivo_actual tras cambios de campo o censo."""
    global _MRT_CACHE_ROWS, _MRT_CACHE_TIME
    _MRT_CACHE_ROWS = None
    _MRT_CACHE_TIME = 0.0
    try:
        from app.modules.fumigacion.services.calculation_engine import CalculationEngine
        CalculationEngine.invalidate_projected_cache()
    except Exception:
        pass


def get_mrt_rows_cached(ttl_seconds=25):
    """
    Retorna las filas de mrt_estado_cultivo_actual con caché en memoria ultrarrápida (25s TTL),
    evitando escaneos repetitivos en ráfagas de navegación entre módulos.
    """
    global _MRT_CACHE_ROWS, _MRT_CACHE_TIME
    now = time.time()
    if _MRT_CACHE_ROWS is not None and (now - _MRT_CACHE_TIME) < ttl_seconds:
        return _MRT_CACHE_ROWS

    with db.engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT
                COALESCE(blq, codigo_bloque) AS blq,
                COALESCE(sufijo, 'A') AS sufijo,
                num_cama,
                producto_actual,
                variedad_actual,
                ultimo_evento,
                semana_campo_ultimo_evento,
                fecha_ultimo_evento,
                cama_estandar,
                zona,
                ha,
                id_cama,
                codigo_bloque
            FROM mrt_estado_cultivo_actual
            WHERE num_cama IS NOT NULL;
        """)).fetchall()
    _MRT_CACHE_ROWS = rows
    _MRT_CACHE_TIME = now
    return rows


def _parse_week_info(conn, week_raw):
    """Devuelve (anio, semana_iso, semana_campo_yyww, fecha_lunes) reales para una semana de censo."""
    nums = re.findall(r'\d+', str(week_raw or ''))
    anio, sem = date.today().isocalendar()[0], date.today().isocalendar()[1]
    if len(nums) >= 2:
        a = int(nums[0])
        anio = a if a >= 100 else (2000 + a)
        sem = int(nums[1])
    elif len(nums) == 1:
        v = int(nums[0])
        if v >= 2000:
            anio = 2000 + (v // 100)
            sem = v % 100
        else:
            sem = v
    sem = max(1, min(53, sem))
    sc_num = (anio % 100) * 100 + sem

    fecha_lunes = conn.execute(
        text("SELECT MIN(fecha) FROM dim_calendario_agricola WHERE semana_campo = :sc"),
        {'sc': sc_num},
    ).scalar()
    if not fecha_lunes:
        try:
            max_w = date(anio, 12, 28).isocalendar()[1]
            fecha_lunes = date.fromisocalendar(anio, min(sem, max_w), 1)
        except Exception:
            fecha_lunes = date.today()
    return anio, sem, sc_num, fecha_lunes


def reconciliar_censo_vigente(startup_only_if_needed=False):
    """
    Reconciliación bidireccional ultrarrápida (< 0.5s) del último plano cargado en `crop_state_records`:
    1. Usa siempre la fecha real (lunes de la semana del censo, NUNCA CURRENT_DATE).
    2. Camas ACTIVAS en el censo vigente:
       - Anula cualquier `TUMBA` obsoleta/mal fechada en `fact_eventos_cultivo` que tape la `SIEMBRA`/`PODA` real.
       - Sincroniza `dim_camas` (`area_producto_comercial`, `variedad_comercial`).
       - Si una cama activa aún no tiene evento vigente coincidente con su cultivo en el último plano,
         registra el evento `SIEMBRA` con fecha coherente a su `real_age`.
    3. Camas/bloques VACÍOS en el censo vigente:
       - Marca `dim_camas` como `VACIO` respetando el sufijo exacto (`blq`, `sufijo`, `num_cama`).
       - Registra `TUMBA` con la fecha real de la semana solo si la cama aún no estaba tumbada.
    """
    try:
        t0 = time.time()
        with db.engine.begin() as conn:
            # 1. Semana más reciente de censo disponible
            latest_week = conn.execute(text("""
                SELECT week
                FROM crop_state_records
                WHERE week IS NOT NULL AND week != ''
                ORDER BY
                    CASE
                        WHEN week ~ '^20[0-9]{2}-[0-9]{1,2}$' THEN (SUBSTRING(week, 1, 4)::int * 100 + SUBSTRING(week, 6, 2)::int)
                        WHEN week ~ '^[0-9]{4}$' THEN (2000 + SUBSTRING(week, 1, 2)::int) * 100 + SUBSTRING(week, 3, 2)::int
                        ELSE 202640
                    END DESC
                LIMIT 1;
            """)).scalar()

            if not latest_week:
                return {"success": False, "message": "No hay semanas en crop_state_records"}

            mig_key = f"censo_reconciled_v2_{latest_week}"
            if startup_only_if_needed:
                already_done = conn.execute(text(
                    "SELECT 1 FROM _system_one_time_migrations WHERE migration_key = :mk"
                ), {'mk': mig_key}).scalar()
                if already_done:
                    return {"success": True, "latest_week": latest_week, "skipped": True, "bloques_tumbados": []}

            _, _, sc_num, fecha_semana_censo = _parse_week_info(conn, latest_week)

            # 2. Cargar registros del censo vigente en memoria
            csr_rows = conn.execute(text("""
                SELECT
                    COALESCE(NULLIF(TRIM(block_num), ''), TRIM(block_full)) AS blq,
                    COALESCE(NULLIF(TRIM(suffix), ''), 'A') AS suf,
                    bed_num,
                    COALESCE(TRIM(crop_master), '') AS crop_master,
                    COALESCE(TRIM(variety), '') AS variety,
                    COALESCE(TRIM(status_raw), '') AS status_raw,
                    real_age,
                    COALESCE(standard_bed, 0) AS std_bed
                FROM crop_state_records
                WHERE week = :w;
            """), {'w': latest_week}).fetchall()

            if not csr_rows:
                return {"success": False, "message": f"Sin registros para semana {latest_week}"}

            total_filas = len(csr_rows)
            vacio_keywords = ('VACIO', 'DESCARTE', 'TUMBAR', 'ERRADICADO', 'NAN', 'TOTAL', 'TOTAL GENERAL', '', 'SIN CULTIVO', 'NONE')

            active_blocks = set()
            camas_activas = {}      # (blq, suf, num_cama) -> dict
            camas_vacias = set()    # (blq, suf, num_cama)

            for r in csr_rows:
                cm = str(r[3] or '').strip().upper()
                var = str(r[4] or '').strip().upper()
                st = str(r[5] or '').strip().upper()
                age_val = r[6]
                std_bed = float(r[7] or 0.0)
                is_v = (cm in vacio_keywords) or (st in ('VACIO', 'ERRADICADO', 'TUMBA', 'TUMBAR', 'DESCARTE'))

                raw_b = str(r[0] or '').strip().upper()
                clean_b = re.sub(r'^BLQ?\s*', '', raw_b).strip()
                suf = str(r[1] or 'A').strip().upper() or 'A'
                cod_bloque = f"{clean_b}{suf}"
                n_cama = int(r[2]) if r[2] is not None and str(r[2]).isdigit() else None
                if n_cama is None:
                    continue

                key = (clean_b, suf, n_cama)
                if is_v:
                    camas_vacias.add(key)
                else:
                    active_blocks.add(clean_b)
                    active_blocks.add(cod_bloque)
                    prev = camas_activas.get(key)
                    if prev is None or std_bed > prev['std_bed']:
                        camas_activas[key] = {
                            'crop_master': cm,
                            'variety': var if var and var not in vacio_keywords else cm,
                            'real_age': float(age_val) if age_val is not None else None,
                            'std_bed': std_bed,
                            'status_raw': st,
                        }

            # Si una cama (blq, suf, num_cama) tiene fila activa, prevalece sobre vacía
            camas_vacias -= set(camas_activas.keys())

            # Auto-registrar cultivos nuevos en catálogo `crops`
            try:
                crops_censo = {v['crop_master'] for v in camas_activas.values() if v['crop_master']}
                existing_set = {
                    row[0] for row in conn.execute(text("SELECT UPPER(TRIM(name)) FROM crops")).fetchall() if row[0]
                }
                for c_name_raw in crops_censo:
                    if c_name_raw not in existing_set:
                        conn.execute(text("""
                            INSERT INTO crops (name, category, is_active, veg_min_age, veg_max_age, prod_min_age, prod_max_age, aliases_json, created_at, updated_at)
                            VALUES (:name, 'PRODUCTOS_NUEVOS', TRUE, 0, 12, 13, 99, '[]', NOW(), NOW())
                            ON CONFLICT (name) DO NOTHING;
                        """), {'name': c_name_raw.capitalize()})
                        existing_set.add(c_name_raw)
            except Exception as e_cr:
                print(f"[CENSO_SYNC] Nota al sincronizar catálogo crops: {e_cr}")

            # 3. Cargar snapshot ligero de dim_camas (9.5k filas, ~15ms) y últimos eventos por id_cama (~60ms)
            dim_rows = conn.execute(text("""
                SELECT
                    id_cama,
                    codigo_bloque,
                    UPPER(TRIM(COALESCE(blq, ''))) AS blq,
                    COALESCE(NULLIF(UPPER(TRIM(sufijo)), ''), 'A') AS suf,
                    num_cama,
                    UPPER(TRIM(COALESCE(area_producto_comercial, ''))) AS prod_dim,
                    UPPER(TRIM(COALESCE(variedad_comercial, ''))) AS var_dim
                FROM dim_camas
                WHERE activa = TRUE AND num_cama IS NOT NULL;
            """)).fetchall()

            # Último evento vigente por cama + último SIEMBRA/PODA vigente por cama (1 sola pasada rápida)
            ev_rows = conn.execute(text("""
                SELECT DISTINCT ON (id_cama)
                    id_cama,
                    tipo_evento,
                    fecha_evento,
                    UPPER(TRIM(COALESCE(producto_maestro, ''))) AS prod_ev,
                    UPPER(TRIM(COALESCE(variedad, ''))) AS var_ev
                FROM fact_eventos_cultivo
                WHERE estado_evento = 'ACTIVO'
                ORDER BY id_cama, fecha_evento DESC, id_evento DESC;
            """)).fetchall()
            ult_ev_map = {r[0]: r for r in ev_rows}

            sp_rows = conn.execute(text("""
                SELECT DISTINCT ON (id_cama)
                    id_cama,
                    tipo_evento,
                    fecha_evento,
                    UPPER(TRIM(COALESCE(producto_maestro, ''))) AS prod_ev,
                    UPPER(TRIM(COALESCE(variedad, ''))) AS var_ev
                FROM fact_eventos_cultivo
                WHERE estado_evento = 'ACTIVO'
                  AND tipo_evento IN ('SIEMBRA', 'PODA')
                ORDER BY id_cama, fecha_evento DESC, id_evento DESC;
            """)).fetchall()
            ult_sp_map = {r[0]: r for r in sp_rows}

            # 4. Calcular diff exacto en Python (cero joins lentos en Postgres)
            ids_anular_tumbas = []         # camas activas cuya última fila es TUMBA
            dim_updates_activas = []       # (id_cama, prod, var)
            siembras_a_insertar = []       # dicts para INSERT
            ids_dim_vaciar = []            # camas vacías a actualizar en dim_camas
            tumbas_a_insertar = []         # dicts para INSERT
            bloques_tumbados_set = set()

            for id_cama, cod_blq, blq, suf, num_cama, prod_dim, var_dim in dim_rows:
                clean_b = re.sub(r'^BLQ?\s*', '', blq).strip()
                key = (clean_b, suf, int(num_cama))
                ult_ev = ult_ev_map.get(id_cama)
                ult_sp = ult_sp_map.get(id_cama)

                if key in camas_activas:
                    info = camas_activas[key]
                    prod_c = info['crop_master']
                    var_c = info['variety']

                    if prod_dim != prod_c or var_dim != var_c:
                        dim_updates_activas.append({'id_cama': id_cama, 'prod': prod_c, 'var': var_c})

                    # Si la cama tiene una TUMBA o evento VACIO tapando su estado activo, anular ese evento obsoleto
                    estaba_bloqueada = (
                        ult_ev is not None
                        and (ult_ev[1] == 'TUMBA' or ult_ev[3] in ('', 'VACIO', 'ERRADICADO'))
                    )
                    if estaba_bloqueada:
                        ids_anular_tumbas.append(id_cama)

                    # Verificar si el evento SIEMBRA/PODA subyacente ya coincide con el cultivo y edad del censo
                    necesita_siembra = False
                    tipo_nuevo_ev = 'SIEMBRA'
                    if ult_sp is None:
                        necesita_siembra = True
                    elif ult_sp[3] != prod_c:
                        necesita_siembra = True
                    elif info['real_age'] is not None and ult_sp[2] is not None:
                        try:
                            edad_censo = float(info['real_age'])
                            edad_ev = (fecha_semana_censo - ult_sp[2]).days / 7.0
                            # Si el censo marca edad reciente (<= 3 sem) pero el evento en BD tiene >= 8 sem,
                            # significa que hubo una PODA o RESIEMBRA no reflejada aún en fact_eventos_cultivo.
                            if edad_censo <= 3.0 and edad_ev >= 8.0:
                                necesita_siembra = True
                                tipo_nuevo_ev = 'PODA' if 'PODA' in str(info.get('status_raw', '')).upper() else 'PODA'
                        except Exception:
                            pass

                    if necesita_siembra:
                        edad_wks = 0
                        if info['real_age'] is not None:
                            try:
                                e_i = int(round(float(info['real_age'])))
                                if 0 <= e_i <= 150:
                                    edad_wks = e_i
                            except Exception:
                                edad_wks = 0
                        f_siem_est = fecha_semana_censo - timedelta(days=edad_wks * 7)
                        iso_y, iso_w, _ = f_siem_est.isocalendar()
                        sc_est = (iso_y % 100) * 100 + iso_w
                        siembras_a_insertar.append({
                            'id_cama': id_cama,
                            'cod_blq': cod_blq,
                            'f_ev': f_siem_est,
                            'sc': sc_est,
                            'tipo_ev': tipo_nuevo_ev,
                            'prod': prod_c,
                            'var': var_c,
                            'orig': f'Sincronización censo activo semana {latest_week}',
                        })

                elif key in camas_vacias:
                    if prod_dim != 'VACIO' or var_dim != 'VACIO':
                        ids_dim_vaciar.append(id_cama)
                    # Solo insertar TUMBA si actualmente NO está ya en TUMBA
                    if ult_ev is not None and ult_ev[1] != 'TUMBA':
                        tumbas_a_insertar.append({
                            'id_cama': id_cama,
                            'cod_blq': cod_blq,
                            'f_ev': fecha_semana_censo,
                            'sc': sc_num,
                            'orig': f'Cama vacía detectada por censo semana {latest_week}',
                        })

                elif total_filas > 1000:
                    # Bloque completo ausente del censo vigente
                    cod_u = str(cod_blq or '').strip().upper()
                    if (
                        prod_dim not in ('', 'VACIO', 'ERRADICADO', 'TOTAL', 'NAN', 'DESCARTE', 'SIN CULTIVO')
                        and cod_u not in active_blocks
                        and clean_b not in active_blocks
                    ):
                        bloques_tumbados_set.add(cod_u)
                        ids_dim_vaciar.append(id_cama)
                        if ult_ev is not None and ult_ev[1] != 'TUMBA':
                            tumbas_a_insertar.append({
                                'id_cama': id_cama,
                                'cod_blq': cod_blq,
                                'f_ev': fecha_semana_censo,
                                'sc': sc_num,
                                'orig': f'Tumba detectada por censo semana {latest_week}',
                            })

            # 5. Ejecutar únicamente las mutaciones mínimas necesarias (ultraligeras)
            tumbas_anuladas = 0
            if ids_anular_tumbas:
                # Anular cualquier TUMBA o evento VACIO activo cuya fecha sea >= última SIEMBRA/PODA real válida
                res_a = conn.execute(text("""
                    WITH ult_sp AS (
                        SELECT id_cama, MAX(fecha_evento) AS max_sp
                        FROM fact_eventos_cultivo
                        WHERE id_cama = ANY(:ids)
                          AND estado_evento = 'ACTIVO'
                          AND tipo_evento IN ('SIEMBRA', 'PODA')
                          AND UPPER(TRIM(COALESCE(producto_maestro, ''))) NOT IN ('', 'VACIO', 'ERRADICADO')
                        GROUP BY id_cama
                    )
                    UPDATE fact_eventos_cultivo f
                    SET estado_evento = 'ANULADO',
                        fecha_anulacion = NOW(),
                        motivo_anulacion = :motivo
                    FROM (SELECT unnest(:ids) AS id_cama) t
                    LEFT JOIN ult_sp u ON u.id_cama = t.id_cama
                    WHERE f.id_cama = t.id_cama
                      AND f.estado_evento = 'ACTIVO'
                      AND (
                          f.tipo_evento = 'TUMBA'
                          OR UPPER(TRIM(COALESCE(f.producto_maestro, ''))) IN ('', 'VACIO', 'ERRADICADO')
                      )
                      AND (u.max_sp IS NULL OR f.fecha_evento >= u.max_sp);
                """), {
                    'ids': ids_anular_tumbas,
                    'motivo': f'Evento vacío/tumba obsoleto anulado por censo activo semana {latest_week}',
                })
                tumbas_anuladas = int(res_a.rowcount or 0)

            if dim_updates_activas:
                conn.execute(text("""
                    UPDATE dim_camas
                    SET area_producto_comercial = :prod,
                        variedad_comercial = :var
                    WHERE id_cama = :id_cama;
                """), dim_updates_activas)

            if ids_dim_vaciar:
                conn.execute(text("""
                    UPDATE dim_camas
                    SET area_producto_comercial = 'VACIO',
                        variedad_comercial = 'VACIO'
                    WHERE id_cama = ANY(:ids);
                """), {'ids': list(set(ids_dim_vaciar))})

            if siembras_a_insertar:
                conn.execute(text("""
                    INSERT INTO fact_eventos_cultivo (
                        id_cama, codigo_bloque, fecha_evento, semana_campo,
                        tipo_evento, num_poda, producto_maestro, variedad,
                        origen_evento, estado_evento
                    )
                    VALUES (
                        :id_cama, :cod_blq, :f_ev, :sc,
                        :tipo_ev, CASE WHEN :tipo_ev = 'PODA' THEN 1 ELSE 0 END, :prod, :var,
                        :orig, 'ACTIVO'
                    )
                    ON CONFLICT (id_cama, tipo_evento, fecha_evento, num_poda) DO UPDATE SET
                        producto_maestro = EXCLUDED.producto_maestro,
                        variedad = EXCLUDED.variedad,
                        semana_campo = EXCLUDED.semana_campo,
                        estado_evento = 'ACTIVO',
                        fecha_anulacion = NULL,
                        motivo_anulacion = NULL;
                """), siembras_a_insertar)

            if tumbas_a_insertar:
                conn.execute(text("""
                    INSERT INTO fact_eventos_cultivo (
                        id_cama, codigo_bloque, fecha_evento, semana_campo,
                        tipo_evento, num_poda, producto_maestro, variedad,
                        origen_evento, estado_evento
                    )
                    VALUES (
                        :id_cama, :cod_blq, :f_ev, :sc,
                        'TUMBA', 0, 'VACIO', 'ERRADICADO',
                        :orig, 'ACTIVO'
                    )
                    ON CONFLICT DO NOTHING;
                """), tumbas_a_insertar)

            try:
                conn.execute(text("""
                    INSERT INTO _system_one_time_migrations (migration_key)
                    VALUES (:mk)
                    ON CONFLICT (migration_key) DO NOTHING;
                """), {'mk': mig_key})
            except Exception:
                pass

        invalidate_mrt_cache()
        elapsed = round(time.time() - t0, 2)
        bloques_tumbados_list = sorted(bloques_tumbados_set)
        print(
            f"[CENSO_SYNC] Reconciliación completada con semana {latest_week} ({fecha_semana_censo}) en {elapsed}s: "
            f"{tumbas_anuladas} tumbas obsoletas anuladas, {len(siembras_a_insertar)} siembras sincronizadas, "
            f"{len(tumbas_a_insertar)} tumbas nuevas, {len(bloques_tumbados_list)} bloques tumbados ({bloques_tumbados_list})."
        )
        return {
            "success": True,
            "latest_week": latest_week,
            "tumbas_anuladas": tumbas_anuladas,
            "siembras_completadas": len(siembras_a_insertar),
            "tumbas_nuevas": len(tumbas_a_insertar),
            "bloques_tumbados": bloques_tumbados_list,
        }
    except Exception as e:
        print(f"[WARN] Error en reconciliar_censo_vigente: {e}")
        return {"success": False, "error": str(e)}
