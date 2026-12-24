from datetime import date
import re
from sqlalchemy import text
from app.extensions import db
from app.modules.fertilizacion.models import DrenchItem
from app.modules.fertilizacion.services.drench_service import (
    _semana_filter,
    obtener_bloques_de_tecnico,
    obtener_mapa_bloques_dim,
    resolver_info_bloque_dim,
    calcular_aporte_drench_item,
    AREA_CAMA_ESTANDAR_M2,
)


def _semana_to_int(semana):
    raw = str(semana or '').strip().replace('-', '').replace('_', '')
    if len(raw) == 6 and raw.isdigit():
        return int(raw[2:])
    if len(raw) == 4 and raw.isdigit():
        return int(raw)
    return None


def generar_datos_reporte_powerbi(fecha=None, tecnico=None, semana=None):
    """
    Calcula métricas ejecutivas para el Dashboard del Módulo 6 (Gestión de Fertilización):
    - Cumplimiento de Drench y desglose por clasificación.
    - Aporte Hídrico Drench (Enraizantes, Trichos, Biológicos, Drench Hierro + Sólidos/Moshe/Alcaplant) en L, m³ y mm.
    - Consolidado de Riegos (Ducha/Caminos y Goteros/Válvulas) leído directamente desde Módulo 10 (`riego_diario`),
      eliminando la duplicidad de captura manual.
    """
    mapa_dim = obtener_mapa_bloques_dim()
    drench_query = DrenchItem.query

    if fecha:
        drench_query = drench_query.filter(DrenchItem.fecha == fecha)

    if semana and semana != "TODAS":
        drench_query = drench_query.filter(_semana_filter(semana))

    bloques_tec = None
    if tecnico and tecnico != "TODOS":
        bloques_tec = obtener_bloques_de_tecnico(tecnico)
        if bloques_tec is not None:
            drench_query = drench_query.filter(
                db.or_(
                    DrenchItem.bloque.in_(bloques_tec),
                    DrenchItem.tecnico == tecnico
                )
            )
        else:
            drench_query = drench_query.filter(DrenchItem.tecnico == tecnico)

    drench_items = drench_query.all()

    # 1. KPIs Globales de Drench + Aporte Hídrico Drench
    total_drench = len(drench_items)
    completados_drench = sum(1 for it in drench_items if it.completado)
    pendientes_drench = total_drench - completados_drench
    pct_global_drench = round((completados_drench / total_drench * 100), 1) if total_drench > 0 else 0.0

    camas_estandar_total = round(sum(float(it.cama_estandar or 0.0) for it in drench_items), 2)
    camas_estandar_completadas = round(sum(float(it.cama_estandar or 0.0) for it in drench_items if it.completado), 2)
    pct_camas_estandar = round((camas_estandar_completadas / camas_estandar_total * 100), 1) if camas_estandar_total > 0 else 0.0

    clasificaciones_data = {}
    aporte_cat_map = {}
    aporte_bloque_map = {}
    detalle_camas_drench = []

    drench_liq_l_ap = 0.0
    drench_liq_l_prog = 0.0
    drench_liq_std_ap = 0.0
    solidos_l_ap = 0.0
    solidos_l_prog = 0.0

    from app.modules.suelo_riego.riegos.service import _contar_bloques_activos_filtro
    if bloques_tec is not None:
        n_bloques_ref = max(1, len(set(str(b).strip().upper() for b in bloques_tec if b)))
    else:
        n_bloques_ref = max(1, int(_contar_bloques_activos_filtro() or 1))

    drench_liq_mm_ap_sum = 0.0
    drench_liq_mm_prog_sum = 0.0
    solidos_mm_ap_sum = 0.0
    solidos_mm_prog_sum = 0.0

    for it in drench_items:
        c = it.clasificacion or 'DRENCH'
        if c not in clasificaciones_data:
            clasificaciones_data[c] = {
                "clasificacion": c,
                "total": 0,
                "completados": 0,
                "pendientes": 0,
                "porcentaje": 0.0,
                "camas_estandar_total": 0.0,
                "camas_estandar_completadas": 0.0
            }
        clasificaciones_data[c]["total"] += 1
        clasificaciones_data[c]["camas_estandar_total"] += float(it.cama_estandar or 0.0)
        if it.completado:
            clasificaciones_data[c]["completados"] += 1
            clasificaciones_data[c]["camas_estandar_completadas"] += float(it.cama_estandar or 0.0)

        ap = calcular_aporte_drench_item(it, mapa_dim)
        ck = ap['categoria_key']
        if ck not in aporte_cat_map:
            aporte_cat_map[ck] = {
                "categoria_key": ck,
                "categoria": ap['categoria_label'],
                "es_drench_liquido": ap['es_drench_liquido'],
                "vol_cama_l": ap['vol_cama_l'],
                "lamina_cama_mm": ap['lamina_camas_mm'],
                "items_total": 0,
                "items_aplicados": 0,
                "camas_std_total": 0.0,
                "camas_std_aplicadas": 0.0,
                "litros_programados": 0.0,
                "litros_aplicados": 0.0,
            }
        ac = aporte_cat_map[ck]
        ac["items_total"] += 1
        ac["camas_std_total"] += ap['camas_base']
        ac["litros_programados"] += ap['litros']
        ac["mm_prog_sum"] = ac.get("mm_prog_sum", 0.0) + ap['lamina_bloque_mm']
        if ap['es_drench_liquido']:
            drench_liq_l_prog += ap['litros']
            drench_liq_mm_prog_sum += ap['lamina_bloque_mm']
        elif ck != 'PRESIEMBRA':
            solidos_l_prog += ap['litros']
            solidos_mm_prog_sum += ap['lamina_bloque_mm']

        if ap['litros'] > 0:
            info_b = resolver_info_bloque_dim(it.bloque, mapa_dim)
            detalle_camas_drench.append({
                "bloque": str(it.bloque or '').strip().upper(),
                "zona": info_b['zona'],
                "categoria_key": ck,
                "categoria": ap['categoria_label'],
                "es_drench_liquido": ap['es_drench_liquido'],
                "bomba": it.bomba or '-',
                "camas_rango": f"C{it.cama_inicial}-C{it.cama_final}",
                "camas_fisicas": int(it.cantidad_camas or 0),
                "camas_std": ap['camas_base'],
                "camas_bloque_std": round(float(info_b.get('camas_std') or 0.0), 2),
                "segmento_edades": (it.segmento_edades or '').strip() or f"Sem {it.edad}",
                "litros": ap['litros'],
                "m3": round(ap['litros'] / 1000.0, 3),
                "lamina_camas_mm": ap['lamina_camas_mm'],
                "lamina_bloque_mm": ap['lamina_bloque_mm'],
                "completado": bool(it.completado),
            })

        if it.completado:
            ac["items_aplicados"] += 1
            ac["camas_std_aplicadas"] += ap['camas_base']
            ac["litros_aplicados"] += ap['litros']
            ac["mm_ap_sum"] = ac.get("mm_ap_sum", 0.0) + ap['lamina_bloque_mm']
            if ap['es_drench_liquido']:
                drench_liq_l_ap += ap['litros']
                drench_liq_std_ap += ap['camas_base']
                drench_liq_mm_ap_sum += ap['lamina_bloque_mm']
            elif ck != 'PRESIEMBRA':
                solidos_l_ap += ap['litros']
                solidos_mm_ap_sum += ap['lamina_bloque_mm']

            if ap['litros'] > 0:
                b_key = str(it.bloque or '').strip().upper()
                b_row = aporte_bloque_map.setdefault(b_key, {
                    "bloque": b_key,
                    "zona": info_b['zona'],
                    "aplicaciones": 0,
                    "litros": 0.0,
                    "lamina_mm": 0.0,
                    "categorias": set()
                })
                b_row["aplicaciones"] += 1
                b_row["litros"] += ap['litros']
                b_row["lamina_mm"] += ap['lamina_bloque_mm']
                b_row["categorias"].add(ap['categoria_label'])

    for c, d in clasificaciones_data.items():
        d["pendientes"] = d["total"] - d["completados"]
        d["porcentaje"] = round((d["completados"] / d["total"] * 100), 1) if d["total"] > 0 else 0.0
        d["camas_estandar_total"] = round(d["camas_estandar_total"], 2)
        d["camas_estandar_completadas"] = round(d["camas_estandar_completadas"], 2)
    clasificaciones_list = sorted(clasificaciones_data.values(), key=lambda x: x["clasificacion"])

    orden_cats = ['ENRAIZANTES', 'TRICHOS', 'BIOLOGICOS', 'DRENCH_HIERRO', 'DRENCH_OTROS', 'MOSHE', 'ALCAPLANT', 'SOLIDOS', 'PRESIEMBRA']
    aporte_categorias_list = []
    for k in orden_cats:
        if k in aporte_cat_map:
            a = aporte_cat_map[k]
            a["camas_std_total"] = round(a["camas_std_total"], 2)
            a["camas_std_aplicadas"] = round(a["camas_std_aplicadas"], 2)
            a["litros_programados"] = round(a["litros_programados"], 1)
            a["litros_aplicados"] = round(a["litros_aplicados"], 1)
            a["m3_programados"] = round(a["litros_programados"] / 1000.0, 2)
            a["m3_aplicados"] = round(a["litros_aplicados"] / 1000.0, 2)
            a["mm_aplicados"] = round(a.get("mm_ap_sum", 0.0) / n_bloques_ref, 2)
            a["mm_programados"] = round(a.get("mm_prog_sum", 0.0) / n_bloques_ref, 2)
            a["pct_avance"] = round((a["items_aplicados"] / a["items_total"] * 100), 1) if a["items_total"] > 0 else 0.0
            aporte_categorias_list.append(a)

    top_bloques_drench = []
    for b_row in sorted(aporte_bloque_map.values(), key=lambda x: -x["litros"])[:12]:
        top_bloques_drench.append({
            "bloque": b_row["bloque"],
            "zona": b_row["zona"],
            "aplicaciones": b_row["aplicaciones"],
            "litros": round(b_row["litros"], 1),
            "m3": round(b_row["litros"] / 1000.0, 2),
            "lamina_mm": round(b_row["lamina_mm"], 2),
            "categorias": ", ".join(sorted(b_row["categorias"]))
        })

    # 2. Consolidado de Riegos directamente desde Módulo 10 (`riego_diario`)
    riego_mod10 = {
        "total_registros": 0,
        "bloques_regados": 0,
        "total_pases_ducha": 0.0,
        "total_min_goteo": 0.0,
        "ducha_m3_total": 0.0,
        "goteo_m3_total": 0.0,
        "riego_m3_total": 0.0,
        "ducha_mm_prom": 0.0,
        "goteo_mm_prom": 0.0,
        "por_zona": [],
    }
    try:
        conds = ["(COALESCE(veces_caminos, 0) > 0 OR COALESCE(min_goteo, 0) > 0)"]
        params = {}
        if fecha:
            conds.append("fecha = :fecha")
            params["fecha"] = fecha
        if semana and semana != "TODAS":
            sem_i = _semana_to_int(semana)
            if sem_i is not None:
                conds.append("semana = :sem")
                params["sem"] = sem_i
        if bloques_tec is not None:
            blq_up = [str(b).strip().upper() for b in bloques_tec if b]
            if blq_up:
                conds.append("UPPER(TRIM(bloque)) = ANY(:blqs)")
                params["blqs"] = blq_up
            else:
                conds.append("1 = 0")

        where_sql = " AND ".join(conds)
        rows_r = db.session.execute(
            text(f"""
                SELECT
                    UPPER(TRIM(COALESCE(zona, 'ZONA GENERAL'))) AS zona,
                    UPPER(TRIM(bloque)) AS bloque,
                    COALESCE(veces_caminos, 0)::float AS veces_caminos,
                    COALESCE(min_goteo, 0)::float AS min_goteo,
                    COALESCE(riego_caminos_mm, 0)::float AS cam_mm,
                    COALESCE(riego_goteo_mm, 0)::float AS got_mm
                FROM riego_diario
                WHERE {where_sql}
            """),
            params,
        ).mappings().all()

        zonas_r = {}
        bloques_r_set = set()
        sum_pases = 0.0
        sum_min = 0.0
        sum_ducha_m3 = 0.0
        sum_got_m3 = 0.0
        sum_cam_mm = 0.0
        sum_got_mm = 0.0
        n_reg = len(rows_r)

        for r in rows_r:
            z = r['zona'] or 'ZONA GENERAL'
            b = r['bloque'] or ''
            bloques_r_set.add(b)
            info_b = resolver_info_bloque_dim(b, mapa_dim)
            camas_std = float(info_b.get('camas_std') or 0.0)
            if camas_std <= 0:
                camas_std = 20.0  # fallback conservador si bloque no está en dim_bloques

            ducha_m3 = (r['cam_mm'] * camas_std * AREA_CAMA_ESTANDAR_M2) / 1000.0
            got_m3 = (r['got_mm'] * camas_std * AREA_CAMA_ESTANDAR_M2) / 1000.0

            sum_pases += r['veces_caminos']
            sum_min += r['min_goteo']
            sum_ducha_m3 += ducha_m3
            sum_got_m3 += got_m3
            sum_cam_mm += r['cam_mm']
            sum_got_mm += r['got_mm']

            z_acc = zonas_r.setdefault(z, {
                "zona": z,
                "tecnico": info_b['tecnico'],
                "registros": 0,
                "bloques_set": set(),
                "pases_ducha": 0.0,
                "min_goteo": 0.0,
                "ducha_m3": 0.0,
                "goteo_m3": 0.0,
                "cam_mm_sum": 0.0,
                "got_mm_sum": 0.0,
            })
            z_acc["registros"] += 1
            z_acc["bloques_set"].add(b)
            z_acc["pases_ducha"] += r['veces_caminos']
            z_acc["min_goteo"] += r['min_goteo']
            z_acc["ducha_m3"] += ducha_m3
            z_acc["goteo_m3"] += got_m3
            z_acc["cam_mm_sum"] += r['cam_mm']
            z_acc["got_mm_sum"] += r['got_mm']

        por_zona_list = []
        for z_acc in sorted(zonas_r.values(), key=lambda x: -(x["ducha_m3"] + x["goteo_m3"])):
            nb = max(1, len(z_acc["bloques_set"]))
            por_zona_list.append({
                "zona": z_acc["zona"],
                "tecnico": z_acc["tecnico"],
                "registros": z_acc["registros"],
                "bloques_regados": len(z_acc["bloques_set"]),
                "pases_ducha": round(z_acc["pases_ducha"], 1),
                "min_goteo": round(z_acc["min_goteo"], 1),
                "ducha_m3": round(z_acc["ducha_m3"], 2),
                "goteo_m3": round(z_acc["goteo_m3"], 2),
                "total_m3": round(z_acc["ducha_m3"] + z_acc["goteo_m3"], 2),
                "lamina_prom_mm": round((z_acc["cam_mm_sum"] + z_acc["got_mm_sum"]) / nb, 2),
            })

        # Mismo denominador que Tensiómetros (GREATEST(bloques_regados, n_activos)) para 100% consistencia en mm
        nb_tot = max(len(bloques_r_set), n_bloques_ref)
        riego_mod10 = {
            "total_registros": n_reg,
            "bloques_regados": len(bloques_r_set),
            "total_pases_ducha": round(sum_pases, 1),
            "total_min_goteo": round(sum_min, 1),
            "ducha_m3_total": round(sum_ducha_m3, 2),
            "goteo_m3_total": round(sum_got_m3, 2),
            "riego_m3_total": round(sum_ducha_m3 + sum_got_m3, 2),
            "ducha_mm_prom": round(sum_cam_mm / nb_tot, 2) if bloques_r_set else 0.0,
            "goteo_mm_prom": round(sum_got_mm / nb_tot, 2) if bloques_r_set else 0.0,
            "riego_mm_total": round((sum_cam_mm + sum_got_mm) / nb_tot, 2) if bloques_r_set else 0.0,
            "por_zona": por_zona_list,
        }
    except Exception:
        db.session.rollback()

    return {
        "kpis_drench": {
            "total_items": total_drench,
            "completados": completados_drench,
            "pendientes": pendientes_drench,
            "porcentaje_cumplimiento": pct_global_drench,
            "camas_estandar_total": camas_estandar_total,
            "camas_estandar_completadas": camas_estandar_completadas,
            "porcentaje_camas_estandar": pct_camas_estandar,
        },
        "aporte_drench": {
            "drench_litros_aplicados": round(drench_liq_l_ap, 1),
            "drench_m3_aplicados": round(drench_liq_l_ap / 1000.0, 2),
            "drench_mm_aplicados": round(drench_liq_mm_ap_sum / n_bloques_ref, 2),
            "drench_litros_programados": round(drench_liq_l_prog, 1),
            "drench_m3_programados": round(drench_liq_l_prog / 1000.0, 2),
            "drench_mm_programados": round(drench_liq_mm_prog_sum / n_bloques_ref, 2),
            "drench_camas_std_aplicadas": round(drench_liq_std_ap, 2),
            "solidos_litros_aplicados": round(solidos_l_ap, 1),
            "solidos_m3_aplicados": round(solidos_l_ap / 1000.0, 2),
            "solidos_mm_aplicados": round(solidos_mm_ap_sum / n_bloques_ref, 2),
            "solidos_m3_programados": round(solidos_l_prog / 1000.0, 2),
            "total_m3_aplicados": round((drench_liq_l_ap + solidos_l_ap) / 1000.0, 2),
            "total_mm_aplicados": round((drench_liq_mm_ap_sum + solidos_mm_ap_sum) / n_bloques_ref, 2),
            "total_m3_programados": round((drench_liq_l_prog + solidos_l_prog) / 1000.0, 2),
            "total_mm_programados": round((drench_liq_mm_prog_sum + solidos_mm_prog_sum) / n_bloques_ref, 2),
            "por_categoria": aporte_categorias_list,
            "top_bloques": top_bloques_drench,
            "detalle_camas": sorted(detalle_camas_drench, key=lambda x: (not x['completado'], x['zona'], x['bloque'], x['camas_rango'])),
        },
        "clasificaciones": clasificaciones_list,
        "riegos_mod10": riego_mod10,
    }
