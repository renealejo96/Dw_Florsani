import re
from datetime import date, timedelta
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import text

from app.extensions import db
from app.modules.luces.models import (
    DEFAULT_ALTURAS_HYPERICUM,
    DEFAULT_REGLAS_LUCES,
    LucesCicloSegmento,
    LucesConfigAlturaVariedad,
    LucesConfigRegla,
    LucesRevisionNocturna,
)
from app.shared.utils import get_local_now


_ESQUEMA_OK = False


def asegurar_esquema_y_semillas():
    """Crea tablas si no existen y siembra reglas/alturas por defecto una sola vez."""
    global _ESQUEMA_OK
    if _ESQUEMA_OK:
        return
    try:
        db.create_all()
        db.session.execute(text("ALTER TABLE luces_ciclo_segmento ADD COLUMN IF NOT EXISTS semana_siembra VARCHAR(10)"))
        db.session.execute(text("ALTER TABLE luces_ciclo_segmento ADD COLUMN IF NOT EXISTS semana_poda VARCHAR(10)"))
        db.session.execute(text("ALTER TABLE luces_revision_nocturna ADD COLUMN IF NOT EXISTS segmento_key VARCHAR(220) NOT NULL DEFAULT ''"))
        db.session.execute(text("ALTER TABLE luces_revision_nocturna DROP CONSTRAINT IF EXISTS uq_luces_rev_fecha_bloque"))
        db.session.execute(text("""
            DO $$
            BEGIN
                IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'uq_luces_rev_fecha_bloque_seg') THEN
                    ALTER TABLE luces_revision_nocturna
                    ADD CONSTRAINT uq_luces_rev_fecha_bloque_seg UNIQUE (fecha, bloque, segmento_key);
                END IF;
            END$$;
        """))
        if LucesConfigRegla.query.count() == 0:
            for pm, act, s_ing, s_dur, req_alt, a_min, a_max, crit_agr in DEFAULT_REGLAS_LUCES:
                db.session.add(LucesConfigRegla(
                    producto_maestro=pm,
                    actividad=act,
                    semana_ingreso=s_ing,
                    semanas_duracion_luz=s_dur,
                    requiere_altura=req_alt,
                    altura_min_cm=a_min,
                    altura_max_cm=a_max,
                    salida_criterio_agronomo=crit_agr,
                    activo=True,
                ))
        if LucesConfigAlturaVariedad.query.count() == 0:
            for pm, var, a_min, a_max in DEFAULT_ALTURAS_HYPERICUM:
                db.session.add(LucesConfigAlturaVariedad(
                    producto_maestro=pm,
                    variedad=var,
                    altura_min_cm=a_min,
                    altura_max_cm=a_max,
                    activo=True,
                ))
        db.session.commit()
        _ESQUEMA_OK = True
    except Exception:
        db.session.rollback()


def _semanas_en_anio_iso(anio: int) -> int:
    return date(int(anio), 12, 28).isocalendar()[1]


def parse_yyww(val) -> tuple[int, int, str]:
    """Convierte '2652', '2026-52', 2652 a (anio, semana, 'YYWW')."""
    s = str(val or '').strip().replace('-', '').replace('_', '')
    hoy_iso = get_local_now().date().isocalendar()
    if len(s) == 4 and s.isdigit():
        y = 2000 + int(s[:2])
        w = int(s[2:])
    elif len(s) == 6 and s.isdigit():
        y = int(s[:4])
        w = int(s[4:])
    else:
        y, w = hoy_iso[0], hoy_iso[1]
    max_w = _semanas_en_anio_iso(y)
    w = max(1, min(w, max_w))
    return y, w, f"{y % 100:02d}{w:02d}"


def diff_semanas_yyww(orig_yyww, dest_yyww) -> int:
    y1, w1, _ = parse_yyww(orig_yyww)
    y2, w2, _ = parse_yyww(dest_yyww)
    d1 = date.fromisocalendar(y1, w1, 1)
    d2 = date.fromisocalendar(y2, w2, 1)
    return int((d2 - d1).days // 7)


def sumar_semanas_yyww(base_yyww, delta_semanas: int) -> str:
    y, w, _ = parse_yyww(base_yyww)
    d = date.fromisocalendar(y, w, 1) + timedelta(weeks=int(delta_semanas))
    iy, iw, _ = d.isocalendar()
    return f"{iy % 100:02d}{iw:02d}"


def semana_actual_yyww() -> str:
    iy, iw, _ = get_local_now().date().isocalendar()
    return f"{iy % 100:02d}{iw:02d}"


def normalizar_producto_luces(raw_prod: str) -> str:
    p = (raw_prod or '').strip().upper()
    if not p:
        return ''
    if any(k in p for k in ('GYPSO', 'BILLION', 'XLENCE', 'SMALL BLOOM', 'MILLION')) or p in ('G5', 'G49'):
        return 'GYPSOPHILA'
    if 'SOLIDAGO' in p:
        return 'SOLIDAGO'
    if 'HYPERICUM' in p or 'HIPERICUM' in p:
        return 'HYPERICUM'
    if 'VERONICA' in p:
        return 'VERONICA'
    if 'ASTER' in p:
        return 'ASTER'
    return p


def _orden_zona(z: str):
    z_u = (z or 'SIN ZONA').strip().upper()
    digs = ''.join(ch for ch in z_u if ch.isdigit())
    pref = ''.join(ch for ch in z_u if not ch.isdigit()).strip()
    return (pref, int(digs) if digs else 9999, z_u)


def _orden_bloque(b: str):
    s = str(b or '').strip().upper()
    m = re.match(r'^(\d+)(.*)$', s)
    return (0, int(m.group(1)), m.group(2)) if m else (1, 0, s)


def _resolver_altura_objetivo(pm: str, variedad: str, regla: LucesConfigRegla, alturas_map: dict) -> tuple[float | None, float | None]:
    if not regla or not regla.requiere_altura:
        return None, None
    pm_u = (pm or '').strip().upper()
    # Soporta una variedad única o listado consolidado "VAR1, VAR2"
    var_parts = [v.strip().upper() for v in str(variedad or '').split(',') if v.strip()]
    for var_u in var_parts:
        if (pm_u, var_u) in alturas_map:
            return alturas_map[(pm_u, var_u)]
        for (k_pm, k_var), rng in alturas_map.items():
            if k_pm == pm_u and (var_u in k_var or k_var in var_u):
                return rng
    return regla.altura_min_cm, regla.altura_max_cm


def obtener_segmentos_erp(id_finca: int = 1, reglas_map: dict | None = None, alturas_map: dict | None = None) -> list[dict]:
    """
    Lee `mrt_estado_cultivo_actual` y agrupa camas físicamente contiguas por
    (zona, bloque, producto_maestro, actividad, semana_evento_origen, parametro_altura).
    - Variedades contiguas con la misma semana de evento y el MISMO parámetro de altura
      se consolidan en un solo rango (ej. Camas 1-11) listando sus variedades.
    - Solo se separan en segmentos distintos cuando tienen otro parámetro de altura
      (ej. MAGICAL MAJESTIC PINK 35-40 cm vs MAGICAL RENATA GREEN 40-45 cm vs resto 35-45 cm).
    """
    asegurar_esquema_y_semillas()
    if reglas_map is None:
        reglas_map = {
            (r.producto_maestro.upper(), r.actividad.upper()): r
            for r in LucesConfigRegla.query.filter_by(activo=True).all()
        }
    if alturas_map is None:
        alturas_map = {
            (a.producto_maestro.upper(), a.variedad.upper()): (float(a.altura_min_cm), float(a.altura_max_cm))
            for a in LucesConfigAlturaVariedad.query.filter_by(activo=True).all()
        }

    rows = db.session.execute(
        text(
            """
            WITH ult_siembra AS (
                SELECT DISTINCT ON (id_cama)
                    id_cama,
                    semana_campo AS sem_siembra_hist
                FROM fact_eventos_cultivo
                WHERE estado_evento = 'ACTIVO'
                  AND UPPER(tipo_evento) = 'SIEMBRA'
                  AND semana_campo IS NOT NULL
                ORDER BY id_cama, fecha_evento DESC, id_evento DESC
            )
            SELECT
                COALESCE(NULLIF(TRIM(m.zona), ''), 'SIN ZONA') AS zona,
                COALESCE(NULLIF(TRIM(m.blq), ''), TRIM(m.codigo_bloque)) AS bloque,
                m.num_cama::int AS num_cama,
                COALESCE(m.cama_estandar, 1.0)::float AS cama_estandar,
                UPPER(COALESCE(NULLIF(TRIM(m.producto_actual), ''), '')) AS producto_actual,
                UPPER(COALESCE(NULLIF(TRIM(m.variedad_actual), ''), 'ESTANDAR')) AS variedad_actual,
                CASE WHEN UPPER(COALESCE(m.ultimo_evento, '')) LIKE '%PODA%' THEN 'PODA' ELSE 'SIEMBRA' END AS actividad,
                m.semana_campo_ultimo_evento,
                m.fecha_ultimo_evento,
                us.sem_siembra_hist
            FROM mrt_estado_cultivo_actual m
            LEFT JOIN ult_siembra us ON us.id_cama = m.id_cama
            WHERE m.id_finca = :fid
              AND m.num_cama IS NOT NULL
              AND UPPER(COALESCE(m.ultimo_evento, '')) IN ('SIEMBRA', 'PODA')
              AND UPPER(COALESCE(m.producto_actual, '')) NOT IN ('', 'VACIO', 'ERRADICADO', 'TUMBA', 'NAN')
            ORDER BY zona, bloque, m.num_cama
            """
        ),
        {'fid': int(id_finca or 1)},
    ).mappings().all()

    # Agrupar por bloque, cultivo, actividad, semana del evento y parámetro de altura (NO separar variedades que comparten parámetro)
    grupos: dict[tuple, list[dict]] = {}
    for r in rows:
        pm = normalizar_producto_luces(r['producto_actual'])
        if not pm:
            continue
        sem_ev = r['semana_campo_ultimo_evento']
        if sem_ev:
            _, _, sem_orig = parse_yyww(sem_ev)
        elif r['fecha_ultimo_evento']:
            iy, iw, _ = r['fecha_ultimo_evento'].isocalendar()
            sem_orig = f"{iy % 100:02d}{iw:02d}"
        else:
            continue
        act_str = str(r['actividad']).strip().upper()
        var_str = str(r['variedad_actual']).strip()
        if act_str == 'PODA':
            sem_poda = sem_orig
            sem_siem = parse_yyww(r['sem_siembra_hist'])[2] if r['sem_siembra_hist'] else ''
        else:
            sem_siem = sem_orig
            sem_poda = ''

        regla = reglas_map.get((pm, act_str))
        alt_min, alt_max = _resolver_altura_objetivo(pm, var_str, regla, alturas_map)
        param_alt_key = (
            round(float(alt_min), 1) if alt_min is not None else None,
            round(float(alt_max), 1) if alt_max is not None else None,
        )

        key = (
            str(r['zona']).strip(),
            str(r['bloque']).strip().upper(),
            pm,
            act_str,
            sem_orig,
            param_alt_key,
        )
        grupos.setdefault(key, []).append({
            'num_cama': int(r['num_cama']),
            'cama_estandar': float(r['cama_estandar'] or 1.0),
            'variedad': var_str,
            'sem_siem': sem_siem,
            'sem_poda': sem_poda,
        })

    segmentos = []
    for (zona, bloque, pm, act, sem_orig, param_alt_key), camas in grupos.items():
        camas.sort(key=lambda x: x['num_cama'])
        por_cama: dict[int, dict] = {}
        for c in camas:
            nc = c['num_cama']
            if nc not in por_cama:
                por_cama[nc] = {'std': 0.0, 'vars': set(), 'siems': set(), 'podas': set()}
            por_cama[nc]['std'] += c['cama_estandar']
            if c['variedad']:
                por_cama[nc]['vars'].add(c['variedad'])
            if c['sem_siem']:
                por_cama[nc]['siems'].add(c['sem_siem'])
            if c['sem_poda']:
                por_cama[nc]['podas'].add(c['sem_poda'])
        nums = sorted(por_cama.keys())

        tramo = [nums[0]]
        for n in nums[1:]:
            if n == tramo[-1] + 1:
                tramo.append(n)
            else:
                segmentos.append(_build_seg(zona, bloque, pm, act, sem_orig, param_alt_key, tramo, por_cama))
                tramo = [n]
        segmentos.append(_build_seg(zona, bloque, pm, act, sem_orig, param_alt_key, tramo, por_cama))

    segmentos.sort(key=lambda s: (_orden_zona(s['zona']), _orden_bloque(s['bloque']), s['cama_inicio']))
    return segmentos


def _build_seg(zona, bloque, pm, act, sem_orig, param_alt_key, tramo, por_cama) -> dict:
    c_ini, c_fin = tramo[0], tramo[-1]
    rango = f"Camas {c_ini}-{c_fin}" if c_ini != c_fin else f"Cama {c_ini}"
    c_std = round(sum(por_cama[n]['std'] for n in tramo), 2)
    vars_list = sorted({v for n in tramo for v in por_cama[n]['vars']})
    vars_str = ', '.join(vars_list)[:100]
    siems = sorted({s for n in tramo for s in por_cama[n]['siems']})
    podas = sorted({p for n in tramo for p in por_cama[n]['podas']})
    sem_siem = siems[-1] if siems else ''
    sem_poda = podas[-1] if podas else ''
    alt_tag = f"{param_alt_key[0]}-{param_alt_key[1]}" if param_alt_key[0] is not None else 'STD'
    seg_key = f"{bloque}|{c_ini}-{c_fin}|{pm}|{act}|{sem_orig}|{alt_tag}"
    return {
        'segmento_key': seg_key[:220],
        'zona': zona,
        'bloque': bloque,
        'cama_inicio': c_ini,
        'cama_fin': c_fin,
        'rango_camas': rango,
        'cantidad_camas': len(tramo),
        'camas_estandar': c_std,
        'producto_maestro': pm,
        'variedad': vars_str,
        'actividad': act,
        'semana_evento_origen': sem_orig,
        'semana_siembra': sem_siem,
        'semana_poda': sem_poda,
        'altura_min_cm': param_alt_key[0],
        'altura_max_cm': param_alt_key[1],
    }


def sincronizar_y_obtener_tablero(semana_corte: str, id_finca: int = 1, zona: str = 'TODAS', producto: str = 'TODOS', forzar_reconciliacion: bool = False) -> dict:
    """
    Sincroniza los segmentos del ERP con las reglas de luz para `semana_corte` (YYWW):
    - Si `forzar_reconciliacion=True`, reconcilia primero el último Estado de Cultivo cargado
      (`reconciliar_censo_vigente` + `invalidate_mrt_cache`) para traer siembras y podas recién subidas.
    - Crea ciclos `PENDIENTE_INGRESO` para los segmentos que alcanzan su edad exacta de ingreso en `semana_corte`.
    - Mantiene arrastrados `RETRASADO_INGRESO` hasta que cumplan altura/criterio e ingresen.
    - Calcula `semanas_en_luz` para todos los ciclos `CON_LUZ` / `PENDIENTE_SALIDA` y alerta salidas.
    """
    asegurar_esquema_y_semillas()
    _, _, sem_corte = parse_yyww(semana_corte)

    if forzar_reconciliacion:
        try:
            from app.shared.censo_sync import invalidate_mrt_cache, reconciliar_censo_vigente
            reconciliar_censo_vigente(force=True)
            invalidate_mrt_cache()
        except TypeError:
            try:
                from app.shared.censo_sync import invalidate_mrt_cache, reconciliar_censo_vigente
                reconciliar_censo_vigente()
                invalidate_mrt_cache()
            except Exception:
                pass
        except Exception:
            pass

    max_sem_ev = db.session.execute(
        text("SELECT MAX(semana_campo) FROM fact_eventos_cultivo WHERE estado_evento = 'ACTIVO'")
    ).scalar()
    ultima_semana_censo = str(max_sem_ev) if max_sem_ev else '-'

    reglas = {
        (r.producto_maestro.upper(), r.actividad.upper()): r
        for r in LucesConfigRegla.query.filter_by(activo=True).all()
    }
    alturas_map = {
        (a.producto_maestro.upper(), a.variedad.upper()): (float(a.altura_min_cm), float(a.altura_max_cm))
        for a in LucesConfigAlturaVariedad.query.filter_by(activo=True).all()
    }

    existentes = {c.segmento_key: c for c in LucesCicloSegmento.query.filter_by(id_finca=id_finca).all()}
    segs_erp = obtener_segmentos_erp(id_finca=id_finca, reglas_map=reglas, alturas_map=alturas_map)
    seg_keys_actuales = {s['segmento_key'] for s in segs_erp}

    # Limpiar pendientes/retrasados automáticos (sin acción de usuario) cuya semana programada no sea esta semana
    eliminados = 0
    for sk_old, c_old in list(existentes.items()):
        if (
            c_old.estado in ('PENDIENTE_INGRESO', 'RETRASADO_INGRESO')
            and not c_old.semana_ingreso_real
            and not c_old.usuario_registro
            and (sk_old not in seg_keys_actuales or c_old.semana_ingreso_programada != sem_corte)
        ):
            db.session.delete(c_old)
            existentes.pop(sk_old, None)
            eliminados += 1

    nuevos = 0
    for seg in segs_erp:
        regla = reglas.get((seg['producto_maestro'], seg['actividad']))
        if not regla:
            continue
        edad_en_corte = diff_semanas_yyww(seg['semana_evento_origen'], sem_corte)
        sem_ing_prog = sumar_semanas_yyww(seg['semana_evento_origen'], regla.semana_ingreso)

        if seg['segmento_key'] not in existentes:
            # Respetar EXACTAMENTE la semana de corte: solo entran a Ingreso los que cumplen
            # la edad exacta de ingreso en `semana_corte` (ej. Hyp Siembra 10 sem en 2652 => solo los de 2642).
            if edad_en_corte == regla.semana_ingreso:
                ciclo = LucesCicloSegmento(
                    id_finca=id_finca,
                    segmento_key=seg['segmento_key'],
                    zona=seg['zona'],
                    bloque=seg['bloque'],
                    cama_inicio=seg['cama_inicio'],
                    cama_fin=seg['cama_fin'],
                    rango_camas=seg['rango_camas'],
                    cantidad_camas=seg['cantidad_camas'],
                    camas_estandar=seg['camas_estandar'],
                    producto_maestro=seg['producto_maestro'],
                    variedad=seg['variedad'],
                    actividad=seg['actividad'],
                    semana_evento_origen=seg['semana_evento_origen'],
                    semana_siembra=seg['semana_siembra'] or None,
                    semana_poda=seg['semana_poda'] or None,
                    estado='PENDIENTE_INGRESO',
                    semana_ingreso_programada=sem_ing_prog,
                    semanas_retraso_ingreso=0,
                )
                db.session.add(ciclo)
                existentes[seg['segmento_key']] = ciclo
                nuevos += 1
        else:
            c = existentes[seg['segmento_key']]
            if not c.semana_siembra and seg['semana_siembra']:
                c.semana_siembra = seg['semana_siembra']
            if not c.semana_poda and seg['semana_poda']:
                c.semana_poda = seg['semana_poda']
            if c.estado in ('PENDIENTE_INGRESO', 'RETRASADO_INGRESO'):
                c.zona = seg['zona']
                c.camas_estandar = seg['camas_estandar']
                c.cantidad_camas = seg['cantidad_camas']
                c.semana_ingreso_programada = sem_ing_prog
                retraso = max(0, diff_semanas_yyww(sem_ing_prog, sem_corte))
                c.semanas_retraso_ingreso = retraso
                if retraso > 0 and c.estado == 'PENDIENTE_INGRESO':
                    c.estado = 'RETRASADO_INGRESO'

    if nuevos > 0 or existentes:
        db.session.commit()

    # Recargar ciclos activos (y los cerrados en esta semana_corte para historial visible)
    ciclos_all = LucesCicloSegmento.query.filter_by(id_finca=id_finca).all()

    ingresos = []
    con_luz = []
    salidas_pendientes = []
    cerrados_semana = []
    zonas_set = set()
    prods_set = set()
    conteo_prods_ing = {}
    conteo_prods_luz = {}

    z_f = (zona or 'TODAS').strip().upper()
    p_f = (producto or 'TODOS').strip().upper()

    for c in ciclos_all:
        zonas_set.add(c.zona)
        prods_set.add(c.producto_maestro)
        if z_f != 'TODAS' and (c.zona or '').upper() != z_f:
            continue

        # Contar por producto antes de aplicar el filtro de producto (para badges del segmentador por producto)
        if c.estado in ('PENDIENTE_INGRESO', 'RETRASADO_INGRESO') and diff_semanas_yyww(c.semana_ingreso_programada, sem_corte) >= 0:
            conteo_prods_ing[c.producto_maestro] = conteo_prods_ing.get(c.producto_maestro, 0) + 1
        elif c.estado in ('CON_LUZ', 'PENDIENTE_SALIDA'):
            conteo_prods_luz[c.producto_maestro] = conteo_prods_luz.get(c.producto_maestro, 0) + 1

        if p_f != 'TODOS' and (c.producto_maestro or '').upper() != p_f:
            continue

        regla = reglas.get((c.producto_maestro.upper(), c.actividad.upper()))
        edad_corte = diff_semanas_yyww(c.semana_evento_origen, sem_corte)
        alt_min, alt_max = _resolver_altura_objetivo(c.producto_maestro, c.variedad, regla, alturas_map)

        d = c.to_dict()
        d['edad_en_corte'] = edad_corte
        d['requiere_altura'] = bool(regla.requiere_altura) if regla else False
        d['altura_min_cm'] = alt_min
        d['altura_max_cm'] = alt_max
        d['salida_criterio_agronomo'] = bool(regla.salida_criterio_agronomo) if regla else False
        d['duracion_objetivo_sem'] = int(regla.semanas_duracion_luz) if (regla and regla.semanas_duracion_luz is not None) else None

        if c.estado in ('PENDIENTE_INGRESO', 'RETRASADO_INGRESO'):
            # Mostrar solo si su semana programada <= semana_corte (arrastra los pendientes/retrasados!)
            if diff_semanas_yyww(c.semana_ingreso_programada, sem_corte) >= 0:
                d['es_arrastre'] = diff_semanas_yyww(c.semana_ingreso_programada, sem_corte) > 0 or c.estado == 'RETRASADO_INGRESO'
                ingresos.append(d)
        elif c.estado in ('CON_LUZ', 'PENDIENTE_SALIDA'):
            sem_en_luz = max(0, diff_semanas_yyww(c.semana_ingreso_real or c.semana_ingreso_programada, sem_corte))
            d['semanas_en_luz'] = sem_en_luz
            dur = d['duracion_objetivo_sem']
            ext = int(c.semanas_extension_salida or 0)
            # Evaluar si ya cumple para salida
            toca_salida = False
            alerta_salida_txt = ''
            if dur is not None:
                sem_sal_obj = sumar_semanas_yyww(c.semana_ingreso_real or c.semana_ingreso_programada, dur + ext)
                d['semana_salida_objetivo'] = sem_sal_obj
                if sem_en_luz >= (dur + ext):
                    toca_salida = True
                    alerta_salida_txt = (
                        f"Sugerido salida ({sem_en_luz} sem en luz · criterio agrónomo)"
                        if d['salida_criterio_agronomo']
                        else f"Toca sacar luz ({sem_en_luz}/{dur} sem" + (f" +{ext} ext)" if ext else ")")
                    )
                elif d['salida_criterio_agronomo'] and sem_en_luz >= dur:
                    alerta_salida_txt = f"En rango sugerido ({sem_en_luz} sem en luz)"
            else:
                d['semana_salida_objetivo'] = None
                alerta_salida_txt = f"Criterio agrónomo ({sem_en_luz} sem en luz)"

            d['toca_salida'] = toca_salida
            d['alerta_salida_txt'] = alerta_salida_txt
            con_luz.append(d)
            if toca_salida or c.estado == 'PENDIENTE_SALIDA':
                salidas_pendientes.append(d)
        elif c.estado == 'CERRADO' and c.semana_salida_real == sem_corte:
            sem_en_luz = max(0, diff_semanas_yyww(c.semana_ingreso_real or c.semana_ingreso_programada, c.semana_salida_real))
            d['semanas_en_luz'] = sem_en_luz
            cerrados_semana.append(d)

    sort_fn = lambda x: (_orden_zona(x['zona']), _orden_bloque(x['bloque']), x['cama_inicio'])
    ingresos.sort(key=lambda x: (0 if x.get('es_arrastre') else 1, *sort_fn(x)))
    salidas_pendientes.sort(key=sort_fn)
    con_luz.sort(key=sort_fn)
    cerrados_semana.sort(key=sort_fn)

    return {
        'semana_corte': sem_corte,
        'ultima_semana_censo': ultima_semana_censo,
        'sync_info': {
            'nuevos_segmentos': nuevos,
            'eliminados_obsoletos': eliminados,
            'ultima_semana_censo': ultima_semana_censo,
        },
        'zonas': sorted(zonas_set, key=_orden_zona),
        'productos': sorted(prods_set),
        'conteo_prods_ing': conteo_prods_ing,
        'conteo_prods_luz': conteo_prods_luz,
        'ingresos': ingresos,
        'salidas_pendientes': salidas_pendientes,
        'con_luz': con_luz,
        'cerrados_semana': cerrados_semana,
        'kpis': {
            'pendientes_ingreso': len(ingresos),
            'retrasados_ingreso': sum(1 for x in ingresos if x.get('es_arrastre')),
            'bloques_con_luz': len({x['bloque'] for x in con_luz}),
            'segmentos_con_luz': len(con_luz),
            'pendientes_salida': len(salidas_pendientes),
            'cerrados_semana': len(cerrados_semana),
        },
    }


def sembrar_en_luz_activos_arranque(semana_corte: str, id_finca: int = 1, usuario: str = 'Sistema') -> dict:
    """
    Acción opcional de arranque inicial (para semana 52):
    Detecta los segmentos del ERP cuya edad en `semana_corte` ya está DENTRO de la ventana activa de luz
    (edad > semana_ingreso y edad <= semana_ingreso + duracion_luz) y los registra como `CON_LUZ`
    con su semana de ingreso estimada, para que aparezcan de inmediato en Salidas y Ronda Nocturna.
    """
    asegurar_esquema_y_semillas()
    _, _, sem_corte = parse_yyww(semana_corte)
    reglas = {
        (r.producto_maestro.upper(), r.actividad.upper()): r
        for r in LucesConfigRegla.query.filter_by(activo=True).all()
    }
    alturas_map = {
        (a.producto_maestro.upper(), a.variedad.upper()): (float(a.altura_min_cm), float(a.altura_max_cm))
        for a in LucesConfigAlturaVariedad.query.filter_by(activo=True).all()
    }
    existentes = {c.segmento_key: c for c in LucesCicloSegmento.query.filter_by(id_finca=id_finca).all()}
    segs_erp = obtener_segmentos_erp(id_finca=id_finca, reglas_map=reglas, alturas_map=alturas_map)

    cargados = 0
    for seg in segs_erp:
        regla = reglas.get((seg['producto_maestro'], seg['actividad']))
        if not regla:
            continue
        edad = diff_semanas_yyww(seg['semana_evento_origen'], sem_corte)
        dur = regla.semanas_duracion_luz if regla.semanas_duracion_luz is not None else 6
        if regla.semana_ingreso < edad <= (regla.semana_ingreso + dur):
            if seg['segmento_key'] in existentes:
                continue
            sem_ing_est = sumar_semanas_yyww(seg['semana_evento_origen'], regla.semana_ingreso)
            sem_sal_est = sumar_semanas_yyww(sem_ing_est, regla.semanas_duracion_luz) if regla.semanas_duracion_luz is not None else None
            ciclo = LucesCicloSegmento(
                id_finca=id_finca,
                segmento_key=seg['segmento_key'],
                zona=seg['zona'],
                bloque=seg['bloque'],
                cama_inicio=seg['cama_inicio'],
                cama_fin=seg['cama_fin'],
                rango_camas=seg['rango_camas'],
                cantidad_camas=seg['cantidad_camas'],
                camas_estandar=seg['camas_estandar'],
                producto_maestro=seg['producto_maestro'],
                variedad=seg['variedad'],
                actividad=seg['actividad'],
                semana_evento_origen=seg['semana_evento_origen'],
                semana_siembra=seg['semana_siembra'] or None,
                semana_poda=seg['semana_poda'] or None,
                estado='CON_LUZ',
                semana_ingreso_programada=sem_ing_est,
                semana_ingreso_real=sem_ing_est,
                fecha_ingreso_real=get_local_now().date(),
                semana_salida_programada=sem_sal_est,
                observaciones=f'Carga inicial arranque Sem {sem_corte}',
                usuario_registro=usuario,
            )
            db.session.add(ciclo)
            cargados += 1

    if cargados:
        db.session.commit()
    return {'cargados': cargados, 'semana_corte': sem_corte}


def obtener_ronda_nocturna(fecha_obj: date, zona: str | None = None, bloque: str | None = None, incluir_todos_bloques: bool = False, id_finca: int = 1) -> dict:
    """
    Construye:
    1. Botonera por Zonas (con avance).
    2. Botonera por Bloques dentro de la zona activa (para calificar bloque por bloque limpio).
    3. Formulario detallado por segmento con Edad (sem), Rango Camas y Variedades.
    """
    asegurar_esquema_y_semillas()
    iy, iw, _ = fecha_obj.isocalendar()
    sem_yyww = f"{iy % 100:02d}{iw:02d}"

    # 1. Segmentos que tienen ciclos activos con luz (CON_LUZ / PENDIENTE_SALIDA)
    ciclos_luz = LucesCicloSegmento.query.filter(
        LucesCicloSegmento.id_finca == id_finca,
        LucesCicloSegmento.estado.in_(['CON_LUZ', 'PENDIENTE_SALIDA'])
    ).all()

    segs_por_zona: dict[str, dict[str, dict]] = {}
    for c in ciclos_luz:
        z = (c.zona or 'SIN ZONA').strip()
        sk = c.segmento_key
        edad_hoy = max(0, diff_semanas_yyww(c.semana_evento_origen, sem_yyww))
        sem_en_luz = max(0, diff_semanas_yyww(c.semana_ingreso_real or c.semana_ingreso_programada, sem_yyww))
        segs_por_zona.setdefault(z, {})[sk] = {
            'segmento_key': sk,
            'zona': z,
            'bloque': c.bloque.strip().upper(),
            'cama_inicio': int(c.cama_inicio or 0),
            'cama_fin': int(c.cama_fin or 0),
            'rango_camas': c.rango_camas,
            'producto_maestro': c.producto_maestro,
            'variedad': c.variedad or '',
            'actividad': c.actividad or '',
            'semana_siembra': c.semana_siembra or '',
            'semana_poda': c.semana_poda or '',
            'edad_semanas': edad_hoy,
            'semanas_en_luz': sem_en_luz,
            'con_ciclo_luz': True,
        }

    # 2. Si aún no hay ciclos con luz o el usuario activó "Mostrar todos los segmentos activos"
    if incluir_todos_bloques or not segs_por_zona:
        for seg in obtener_segmentos_erp(id_finca=id_finca):
            z = seg['zona']
            sk = seg['segmento_key']
            if sk not in segs_por_zona.setdefault(z, {}):
                edad_hoy = max(0, diff_semanas_yyww(seg['semana_evento_origen'], sem_yyww))
                segs_por_zona[z][sk] = {
                    'segmento_key': sk,
                    'zona': z,
                    'bloque': seg['bloque'],
                    'cama_inicio': seg['cama_inicio'],
                    'cama_fin': seg['cama_fin'],
                    'rango_camas': seg['rango_camas'],
                    'producto_maestro': seg['producto_maestro'],
                    'variedad': seg['variedad'],
                    'actividad': seg['actividad'],
                    'semana_siembra': seg['semana_siembra'],
                    'semana_poda': seg['semana_poda'],
                    'edad_semanas': edad_hoy,
                    'semanas_en_luz': None,
                    'con_ciclo_luz': False,
                }

    # 3. Revisiones guardadas para esta fecha
    rev_rows = LucesRevisionNocturna.query.filter_by(id_finca=id_finca, fecha=fecha_obj).all()
    rev_by_seg = {}
    rev_by_blq_legacy = {}
    for r in rev_rows:
        d_rv = r.to_dict()
        if d_rv['segmento_key']:
            rev_by_seg[d_rv['segmento_key']] = d_rv
        else:
            rev_by_blq_legacy[d_rv['bloque'].upper()] = d_rv

    zonas_sorted = sorted(segs_por_zona.keys(), key=_orden_zona)
    zona_sel = None
    if zona:
        for z in zonas_sorted:
            if z.upper() == zona.strip().upper():
                zona_sel = z
                break
    if not zona_sel and zonas_sorted:
        zona_sel = zonas_sorted[0]

    zonas_estado = []
    tot_ok = 0
    tot_lamparas_menos = 0
    tot_apagados = 0
    for z in zonas_sorted:
        z_segs = segs_por_zona[z]
        total_s = len(z_segs)
        revisados = 0
        novs = 0
        for sk, sinfo in z_segs.items():
            rv = rev_by_seg.get(sk) or rev_by_blq_legacy.get(sinfo['bloque'])
            if rv:
                revisados += 1
                if rv['estado_luz'] == 'ENCENDIDA_OK':
                    tot_ok += 1
                elif rv['estado_luz'] == 'LAMPARAS_MENOS':
                    novs += 1
                    tot_lamparas_menos += int(rv.get('lamparas_menos') or 0)
                elif rv['estado_luz'] == 'BLOQUE_APAGADO':
                    novs += 1
                    tot_apagados += 1
        zonas_estado.append({
            'zona': z,
            'total_bloques': total_s,
            'revisados': revisados,
            'novedades': novs,
            'completo': (total_s > 0 and revisados >= total_s),
        })

    # 4. Botonera de Bloques dentro de la zona activa
    bloques_estado = []
    bloque_sel = None
    filas = []
    if zona_sel and zona_sel in segs_por_zona:
        por_blq: dict[str, list[dict]] = {}
        for info in segs_por_zona[zona_sel].values():
            por_blq.setdefault(info['bloque'], []).append(info)

        blqs_sorted = sorted(por_blq.keys(), key=_orden_bloque)
        if bloque and bloque.strip().upper() == 'TODOS':
            bloque_sel = 'TODOS'
        elif bloque:
            b_req = bloque.strip().upper()
            if b_req in por_blq:
                bloque_sel = b_req
        if not bloque_sel and blqs_sorted:
            # Por defecto seleccionar el primer bloque de la zona para vista limpia y ágil
            bloque_sel = blqs_sorted[0]

        for b_code in blqs_sorted:
            b_segs = por_blq[b_code]
            b_rev = 0
            b_nov = 0
            for sinfo in b_segs:
                rv = rev_by_seg.get(sinfo['segmento_key']) or rev_by_blq_legacy.get(b_code)
                if rv:
                    b_rev += 1
                    if rv['estado_luz'] != 'ENCENDIDA_OK':
                        b_nov += 1
            bloques_estado.append({
                'bloque': b_code,
                'total_segs': len(b_segs),
                'revisados': b_rev,
                'novedades': b_nov,
                'completo': (len(b_segs) > 0 and b_rev >= len(b_segs)),
            })

        target_segs = (
            list(segs_por_zona[zona_sel].values())
            if bloque_sel == 'TODOS'
            else por_blq.get(bloque_sel, [])
        )
        target_segs.sort(key=lambda x: (_orden_bloque(x['bloque']), x['cama_inicio'], x['variedad']))
        for info in target_segs:
            rv = rev_by_seg.get(info['segmento_key']) or rev_by_blq_legacy.get(info['bloque'])
            filas.append({
                **info,
                'guardado': bool(rv),
                'estado_luz': rv['estado_luz'] if rv else 'ENCENDIDA_OK',
                'lamparas_menos': rv['lamparas_menos'] if rv else 0,
                'observaciones': rv['observaciones'] if rv else '',
                'responsable': rv['responsable'] if rv else '',
            })

    return {
        'fecha': fecha_obj.isoformat(),
        'semana': sem_yyww,
        'zona_activa': zona_sel,
        'bloque_activo': bloque_sel,
        'tiene_ciclos_luz': bool(ciclos_luz),
        'zonas_estado': zonas_estado,
        'bloques_estado': bloques_estado,
        'filas': filas,
        'resumen_dia': {
            'revisados_total': len(rev_rows),
            'encendidas_ok': tot_ok,
            'lamparas_menos_total': tot_lamparas_menos,
            'bloques_apagados': tot_apagados,
        },
    }


def exportar_excel_luces(semana_corte: str, id_finca: int = 1) -> tuple[BytesIO, str]:
    data = sincronizar_y_obtener_tablero(semana_corte, id_finca=id_finca)
    wb = Workbook()
    fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    font = Font(color='FFFFFF', bold=True)

    def _write_sheet(ws, title, headers, rows):
        ws.title = title[:31]
        for ci, h in enumerate(headers, 1):
            c = ws.cell(1, ci, h)
            c.fill = fill
            c.font = font
            c.alignment = Alignment(horizontal='center')
        for ri, rv in enumerate(rows, 2):
            for ci, v in enumerate(rv, 1):
                ws.cell(ri, ci, v)
        for col in ws.columns:
            ml = max((len(str(c.value or '')) for c in col), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(ml + 3, 32)

    ws1 = wb.active
    _write_sheet(
        ws1,
        'Ingresos_y_Salidas',
        ['Tipo', 'Zona', 'Bloque', 'Rango Camas', 'Camas Std', 'Cultivo', 'Variedad', 'Actividad', 'Edad (sem)', 'Estado', 'Sem Ing. Prog', 'Sem Ing. Real', 'Altura Ing (cm)', 'Sem en Luz', 'Retraso/Ext', 'Observaciones'],
        [
            [
                'INGRESO', x['zona'], x['bloque'], x['rango_camas'], x['camas_estandar'],
                x['producto_maestro'], x['variedad'], x['actividad'], x['edad_en_corte'],
                x['estado'], x['semana_ingreso_programada'], x['semana_ingreso_real'] or '',
                x['altura_ingreso_cm'] or '', '', x['semanas_retraso_ingreso'], x['observaciones'],
            ]
            for x in data['ingresos']
        ] + [
            [
                'CON_LUZ / SALIDA', x['zona'], x['bloque'], x['rango_camas'], x['camas_estandar'],
                x['producto_maestro'], x['variedad'], x['actividad'], x['edad_en_corte'],
                x['estado'], x['semana_ingreso_programada'], x['semana_ingreso_real'] or '',
                x['altura_ingreso_cm'] or '', x.get('semanas_en_luz', ''), x['semanas_extension_salida'], x['observaciones'],
            ]
            for x in data['con_luz']
        ],
    )

    revs = LucesRevisionNocturna.query.filter_by(id_finca=id_finca, semana=data['semana_corte']).order_by(
        LucesRevisionNocturna.fecha.desc(), LucesRevisionNocturna.zona, LucesRevisionNocturna.bloque
    ).all()
    ws2 = wb.create_sheet()
    _write_sheet(
        ws2,
        'Ronda_Nocturna',
        ['Fecha', 'Semana', 'Zona', 'Bloque', 'Rango Camas', 'Cultivo', 'Estado Luz', 'Lámparas Menos', 'Responsable', 'Observaciones'],
        [
            [r.fecha.isoformat() if r.fecha else '', r.semana, r.zona, r.bloque, r.rango_camas or '', r.producto_maestro or '', r.estado_luz, r.lamparas_menos, r.responsable or '', r.observaciones or '']
            for r in revs
        ],
    )

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf, f"control_luces_sem_{data['semana_corte']}.xlsx"


def obtener_dashboard_luces(
    dias: int = 30,
    zona: str = 'TODAS',
    producto: str = 'TODOS',
    bloque_traza: str = '',
    id_finca: int = 1,
) -> dict:
    """
    Tablero Gerencial de Control de Luces:
    - KPIs de cumplimiento nocturno, lámparas faltantes, bloques apagados, retrasos y salidas.
    - Tendencia diaria de cumplimiento vs novedades.
    - Ranking de bloques críticos (apagados / lámparas menos).
    - Distribución de fotoperíodo por cultivo.
    - Trazabilidad histórica día por día + ciclos de fotoperíodo para cualquier bloque.
    """
    asegurar_esquema_y_semillas()
    dias = max(7, min(180, int(dias or 30)))
    hoy = get_local_now().date()
    f_desde = hoy - timedelta(days=dias - 1)
    sem_hoy = semana_actual_yyww()

    zona_f = (zona or 'TODAS').strip()
    prod_f = (producto or 'TODOS').strip().upper()

    # 1. Revisiones nocturnas del período
    q_rev = LucesRevisionNocturna.query.filter(
        LucesRevisionNocturna.id_finca == id_finca,
        LucesRevisionNocturna.fecha >= f_desde,
        LucesRevisionNocturna.fecha <= hoy,
    )
    if zona_f and zona_f.upper() != 'TODAS':
        q_rev = q_rev.filter(LucesRevisionNocturna.zona == zona_f)
    if prod_f and prod_f != 'TODOS':
        q_rev = q_rev.filter(LucesRevisionNocturna.producto_maestro == prod_f)
    revs = q_rev.order_by(LucesRevisionNocturna.fecha.asc(), LucesRevisionNocturna.id.asc()).all()

    # 2. Ciclos de fotoperíodo activos e históricos
    q_cic = LucesCicloSegmento.query.filter(LucesCicloSegmento.id_finca == id_finca)
    if zona_f and zona_f.upper() != 'TODAS':
        q_cic = q_cic.filter(LucesCicloSegmento.zona == zona_f)
    if prod_f and prod_f != 'TODOS':
        q_cic = q_cic.filter(LucesCicloSegmento.producto_maestro == prod_f)
    ciclos = q_cic.all()

    zonas_set = set()
    prods_set = set()
    for r in revs:
        if r.zona:
            zonas_set.add(r.zona)
        if r.producto_maestro:
            prods_set.add(r.producto_maestro)
    for c in ciclos:
        if c.zona:
            zonas_set.add(c.zona)
        if c.producto_maestro:
            prods_set.add(c.producto_maestro)

    # 3. Tendencia diaria y ranking de bloques críticos
    dias_cortos = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']
    dia_map = {}
    blq_acc = {}

    tot_rev = len(revs)
    tot_ok = 0
    tot_lamp_menos = 0
    tot_apag = 0

    for r in revs:
        f_iso = r.fecha.isoformat()
        if f_iso not in dia_map:
            dia_map[f_iso] = {
                'fecha': f_iso,
                'label': f"{dias_cortos[r.fecha.weekday()]} {r.fecha.strftime('%d/%m')}",
                'total': 0,
                'ok': 0,
                'lamparas_menos': 0,
                'eventos_lamparas': 0,
                'apagados': 0,
            }
        dm = dia_map[f_iso]
        dm['total'] += 1

        blq = (r.bloque or '').strip().upper()
        ba = blq_acc.setdefault(blq, {
            'bloque': blq,
            'zona': r.zona or '',
            'producto': r.producto_maestro or '',
            'total_rev': 0,
            'ok': 0,
            'apagados': 0,
            'eventos_lamparas': 0,
            'lamparas_menos_total': 0,
            'ultimo_estado': r.estado_luz,
            'ultima_fecha': f_iso,
            'ultima_obs': r.observaciones or '',
        })
        ba['total_rev'] += 1
        ba['ultimo_estado'] = r.estado_luz
        ba['ultima_fecha'] = f_iso
        if r.observaciones:
            ba['ultima_obs'] = r.observaciones
        if not ba['producto'] and r.producto_maestro:
            ba['producto'] = r.producto_maestro

        if r.estado_luz == 'ENCENDIDA_OK':
            tot_ok += 1
            dm['ok'] += 1
            ba['ok'] += 1
        elif r.estado_luz == 'BLOQUE_APAGADO':
            tot_apag += 1
            dm['apagados'] += 1
            ba['apagados'] += 1
        elif r.estado_luz == 'LAMPARAS_MENOS':
            lm = max(1, int(r.lamparas_menos or 0))
            tot_lamp_menos += int(r.lamparas_menos or 0)
            dm['lamparas_menos'] += int(r.lamparas_menos or 0)
            dm['eventos_lamparas'] += 1
            ba['eventos_lamparas'] += 1
            ba['lamparas_menos_total'] += int(r.lamparas_menos or 0)

    tendencia_diaria = []
    for f_iso in sorted(dia_map.keys()):
        it = dia_map[f_iso]
        it['pct_ok'] = round((it['ok'] / it['total']) * 100.0, 1) if it['total'] > 0 else 0.0
        tendencia_diaria.append(it)

    ranking_criticos = []
    for ba in blq_acc.values():
        score = ba['apagados'] * 10 + ba['eventos_lamparas'] * 3 + ba['lamparas_menos_total']
        ba['score_criticidad'] = score
        ba['pct_ok'] = round((ba['ok'] / ba['total_rev']) * 100.0, 1) if ba['total_rev'] > 0 else 0.0
        if score > 0:
            ranking_criticos.append(ba)
    ranking_criticos.sort(key=lambda x: (-x['score_criticidad'], -x['apagados'], -x['lamparas_menos_total'], x['bloque']))

    # 4. Estado del fotoperíodo por cultivo + alertas de retraso/extensión
    est_por_prod = {}
    bloques_con_luz = set()
    ingresos_retrasados = 0
    salidas_pendientes = 0
    salidas_extendidas = 0
    alertas_ciclos = []

    for c in ciclos:
        pm = (c.producto_maestro or 'OTRO').strip().upper()
        ep = est_por_prod.setdefault(pm, {
            'producto': pm,
            'con_luz': 0,
            'pendiente_ingreso': 0,
            'retrasado_ingreso': 0,
            'pendiente_salida': 0,
        })
        if c.estado == 'CON_LUZ':
            ep['con_luz'] += 1
            bloques_con_luz.add(c.bloque)
        elif c.estado == 'PENDIENTE_SALIDA':
            ep['pendiente_salida'] += 1
            bloques_con_luz.add(c.bloque)
            salidas_pendientes += 1
        elif c.estado == 'RETRASADO_INGRESO':
            ep['retrasado_ingreso'] += 1
            ingresos_retrasados += 1
        elif c.estado == 'PENDIENTE_INGRESO':
            ep['pendiente_ingreso'] += 1

        if int(c.semanas_extension_salida or 0) > 0 and c.estado in ('CON_LUZ', 'PENDIENTE_SALIDA'):
            salidas_extendidas += 1

        if c.estado in ('RETRASADO_INGRESO', 'PENDIENTE_SALIDA') or int(c.semanas_extension_salida or 0) > 0:
            alertas_ciclos.append({
                'zona': c.zona,
                'bloque': c.bloque,
                'rango_camas': c.rango_camas,
                'producto': pm,
                'variedad': c.variedad or '',
                'actividad': c.actividad or '',
                'estado': c.estado,
                'semanas_retraso': int(c.semanas_retraso_ingreso or 0),
                'semanas_extension': int(c.semanas_extension_salida or 0),
                'altura_ingreso_cm': c.altura_ingreso_cm,
                'semana_ingreso_prog': c.semana_ingreso_programada,
                'semana_salida_prog': c.semana_salida_programada or '',
                'observaciones': c.observaciones or '',
            })

    alertas_ciclos.sort(key=lambda x: (-x['semanas_retraso'], -x['semanas_extension'], x['bloque']))

    # 5. Trazabilidad histórica del bloque seleccionado (o el #1 más crítico por defecto)
    bloques_disp = sorted(set(blq_acc.keys()) | {c.bloque.strip().upper() for c in ciclos if c.bloque})
    blq_sel = (bloque_traza or '').strip().upper()
    if not blq_sel or blq_sel not in bloques_disp:
        blq_sel = ranking_criticos[0]['bloque'] if ranking_criticos else (bloques_disp[0] if bloques_disp else '')

    trazabilidad = {'bloque': blq_sel, 'zona': '', 'producto': '', 'timeline': [], 'ciclos': []}
    if blq_sel:
        revs_blq = LucesRevisionNocturna.query.filter(
            LucesRevisionNocturna.id_finca == id_finca,
            LucesRevisionNocturna.bloque == blq_sel,
        ).order_by(LucesRevisionNocturna.fecha.desc(), LucesRevisionNocturna.id.desc()).limit(90).all()

        cic_blq = LucesCicloSegmento.query.filter(
            LucesCicloSegmento.id_finca == id_finca,
            LucesCicloSegmento.bloque == blq_sel,
        ).order_by(LucesCicloSegmento.updated_at.desc()).limit(25).all()

        if revs_blq:
            trazabilidad['zona'] = revs_blq[0].zona or ''
            trazabilidad['producto'] = revs_blq[0].producto_maestro or ''
        elif cic_blq:
            trazabilidad['zona'] = cic_blq[0].zona or ''
            trazabilidad['producto'] = cic_blq[0].producto_maestro or ''

        for r in reversed(revs_blq):
            trazabilidad['timeline'].append({
                'fecha': r.fecha.isoformat() if r.fecha else '',
                'dia_label': f"{dias_cortos[r.fecha.weekday()]} {r.fecha.strftime('%d/%m')}" if r.fecha else '',
                'semana': r.semana or '',
                'rango_camas': r.rango_camas or '',
                'variedad': r.variedad or '',
                'estado_luz': r.estado_luz,
                'lamparas_menos': int(r.lamparas_menos or 0),
                'observaciones': r.observaciones or '',
                'responsable': r.responsable or '',
            })

        for c in cic_blq:
            trazabilidad['ciclos'].append({
                'rango_camas': c.rango_camas,
                'producto': c.producto_maestro,
                'variedad': c.variedad or '',
                'actividad': c.actividad or '',
                'semana_siembra': c.semana_siembra or '-',
                'semana_poda': c.semana_poda or '-',
                'semana_ingreso_prog': c.semana_ingreso_programada,
                'semana_ingreso_real': c.semana_ingreso_real or '-',
                'semanas_retraso': int(c.semanas_retraso_ingreso or 0),
                'altura_ingreso_cm': c.altura_ingreso_cm,
                'semana_salida_prog': c.semana_salida_programada or 'Agrónomo',
                'semana_salida_real': c.semana_salida_real or '-',
                'semanas_extension': int(c.semanas_extension_salida or 0),
                'estado': c.estado,
                'observaciones': c.observaciones or '',
            })

    pct_cumpl = round((tot_ok / tot_rev) * 100.0, 1) if tot_rev > 0 else 0.0

    return {
        'dias': dias,
        'fecha_desde': f_desde.isoformat(),
        'fecha_hasta': hoy.isoformat(),
        'semana_actual': sem_hoy,
        'zonas': sorted(zonas_set),
        'productos': sorted(prods_set),
        'kpis': {
            'total_revisiones': tot_rev,
            'pct_cumplimiento_ok': pct_cumpl,
            'total_lamparas_menos': tot_lamp_menos,
            'total_bloques_apagados': tot_apag,
            'bloques_criticos_cnt': len(ranking_criticos),
            'bloques_con_luz': len(bloques_con_luz),
            'ingresos_retrasados': ingresos_retrasados,
            'salidas_pendientes': salidas_pendientes,
            'salidas_extendidas': salidas_extendidas,
        },
        'tendencia_diaria': tendencia_diaria,
        'ranking_criticos': ranking_criticos[:15],
        'estado_por_producto': sorted(est_por_prod.values(), key=lambda x: x['producto']),
        'alertas_ciclos': alertas_ciclos[:30],
        'bloques_disponibles': bloques_disp,
        'trazabilidad': trazabilidad,
    }

