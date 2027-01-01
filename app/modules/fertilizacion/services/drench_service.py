import os
import sys
import re
import unicodedata
from datetime import date, datetime
from app.extensions import db
from app.modules.fertilizacion.models import DrenchItem, TecnicoBloque, calcular_semana_formato

def _semana_filter(semana):
    raw = str(semana or '').strip().replace('-', '').replace('_', '')
    candidates = {str(semana).strip(), raw}
    cur_yy = f"{date.today().isocalendar()[0] % 100:02d}"
    if len(raw) == 2 and raw.isdigit():
        candidates.add(f"{cur_yy}{raw}")
        candidates.add(f"20{cur_yy}-{raw}")
        candidates.add(f"20{cur_yy}{raw}")
    elif len(raw) == 4 and raw.isdigit():
        candidates.add(f"20{raw[:2]}-{raw[2:]}")
        candidates.add(raw[2:])
        candidates.add(f"20{raw}")
    elif len(raw) == 6 and raw.isdigit():
        candidates.add(raw[2:])
        candidates.add(f"{raw[:4]}-{raw[4:]}")
        candidates.add(raw[4:])
    return DrenchItem.semana.in_(list(candidates))

def normalizar_clasificacion(texto):
    if not texto:
        return ""
    return ''.join(c for c in unicodedata.normalize('NFD', str(texto)) if unicodedata.category(c) != 'Mn').upper().strip()

def obtener_bloques_de_tecnico(tecnico):
    if not tecnico or str(tecnico).strip().upper() in ('TODOS', 'TODOS LOS TECNICOS', 'TODOS LOS TÉCNICOS', 'ALL'):
        return None
    
    m = re.search(r'([1-5])', str(tecnico))
    if m:
        num = m.group(1)
        filtro = db.or_(
            TecnicoBloque.tecnico_nombre.ilike(f'%{num}%'),
            TecnicoBloque.tecnico_nombre.ilike(f'%C{num}%')
        )
    else:
        filtro = TecnicoBloque.tecnico_nombre.ilike(f'%{str(tecnico).strip()}%')

    rows = TecnicoBloque.query.filter(filtro).all()
    return [r.bloque.strip() for r in rows if r.bloque]

def obtener_items_drench(fecha=None, semana=None, clasificacion=None, bomba=None, bloque=None, completado=None, search=None, tecnico=None):
    query = DrenchItem.query
    if semana:
        query = query.filter(_semana_filter(semana))
    elif fecha:
        query = query.filter(DrenchItem.fecha == fecha)
    
    if tecnico:
        bloques_tec = obtener_bloques_de_tecnico(tecnico)
        if bloques_tec is not None:
            query = query.filter(DrenchItem.bloque.in_(bloques_tec))

    if clasificacion and clasificacion != "TODAS":
        c_norm = normalizar_clasificacion(clasificacion)
        query = query.filter(
            db.or_(
                DrenchItem.clasificacion == c_norm,
                DrenchItem.clasificacion == clasificacion.upper(),
                DrenchItem.clasificacion.ilike(f"%{c_norm}%")
            )
        )

    if bomba and bomba != "TODAS":
        query = query.filter(DrenchItem.bomba == bomba)
        
    if bloque and bloque != "TODOS":
        query = query.filter(DrenchItem.bloque == bloque)
        
    if completado is not None:
        query = query.filter(DrenchItem.completado == completado)

    if search:
        s = f"%{search}%"
        query = query.filter(
            db.or_(
                DrenchItem.bomba.ilike(s),
                DrenchItem.cultivo.ilike(s),
                DrenchItem.bloque.ilike(s),
                DrenchItem.clasificacion.ilike(s),
                DrenchItem.actividad.ilike(s)
            )
        )

    query = query.order_by(
        DrenchItem.clasificacion,
        DrenchItem.bomba,
        DrenchItem.bloque,
        DrenchItem.cama_inicial
    )
    return query.all()

def toggle_completado_drench(item_id, aplicador="Sistema", tecnico="Técnico", nuevo_estado=None):
    item = DrenchItem.query.get(item_id)
    if not item:
        return None, "Item no encontrado"

    if nuevo_estado is not None:
        item.completado = bool(nuevo_estado)
    else:
        item.completado = not item.completado

    if item.completado:
        item.aplicador = aplicador
        item.tecnico = tecnico
        item.fecha_completado = datetime.now()
    else:
        item.fecha_completado = None

    db.session.commit()
    return item, "Estado actualizado con éxito"

def obtener_bombas_por_clasificacion(fecha=None, semana=None, clasificacion=None, tecnico=None):
    query = DrenchItem.query
    if semana:
        query = query.filter(_semana_filter(semana))
    elif fecha:
        query = query.filter(DrenchItem.fecha == fecha)
    if tecnico:
        bloques_tec = obtener_bloques_de_tecnico(tecnico)
        if bloques_tec is not None:
            query = query.filter(DrenchItem.bloque.in_(bloques_tec))
    if clasificacion and clasificacion != "TODAS":
        c_norm = normalizar_clasificacion(clasificacion)
        query = query.filter(
            db.or_(
                DrenchItem.clasificacion == c_norm,
                DrenchItem.clasificacion == clasificacion.upper(),
                DrenchItem.clasificacion.ilike(f"%{c_norm}%")
            )
        )

    items = query.all()
    bombas_map = {}

    for it in items:
        b = it.bomba
        if b not in bombas_map:
            bombas_map[b] = {
                "bomba": b,
                "clasificacion": it.clasificacion,
                "total": 0,
                "completados": 0,
                "pendientes": 0,
                "camas_estandar_total": 0.0,
                "camas_estandar_completadas": 0.0,
                "porcentaje": 0.0,
                "cultivos": set(),
                "edades": set(),
                "bloques": set()
            }
        bombas_map[b]["total"] += 1
        bombas_map[b]["camas_estandar_total"] += it.cama_estandar or 0.0
        bombas_map[b]["cultivos"].add(it.cultivo)
        bombas_map[b]["edades"].add(it.edad)
        bombas_map[b]["bloques"].add(it.bloque)
        if it.completado:
            bombas_map[b]["completados"] += 1
            bombas_map[b]["camas_estandar_completadas"] += it.cama_estandar or 0.0

    resultado = []
    for b, data in bombas_map.items():
        data["pendientes"] = data["total"] - data["completados"]
        data["porcentaje"] = round((data["completados"] / data["total"] * 100), 1) if data["total"] > 0 else 0.0
        data["camas_estandar_total"] = round(data["camas_estandar_total"], 2)
        data["camas_estandar_completadas"] = round(data["camas_estandar_completadas"], 2)
        data["cultivos"] = sorted(list(data["cultivos"]))
        data["edades"] = sorted(list(data["edades"]))
        data["total_bloques"] = len(data["bloques"])
        data["bloques"] = sorted(list(data["bloques"]))
        resultado.append(data)

    resultado.sort(key=lambda x: (-x["total"], x["bomba"]))
    return resultado

def obtener_resumen_clasificaciones(fecha=None, semana=None, tecnico=None):
    query = DrenchItem.query
    if semana:
        query = query.filter(_semana_filter(semana))
    elif fecha:
        query = query.filter(DrenchItem.fecha == fecha)
    if tecnico:
        bloques_tec = obtener_bloques_de_tecnico(tecnico)
        if bloques_tec is not None:
            query = query.filter(DrenchItem.bloque.in_(bloques_tec))
        
    items = query.all()
    resumen = {}
    for it in items:
        c = it.clasificacion
        if c not in resumen:
            resumen[c] = {
                "total": 0,
                "completados": 0,
                "pendientes": 0,
                "camas_estandar_total": 0.0,
                "camas_estandar_completadas": 0.0,
                "porcentaje": 0.0,
                "total_bombas": set()
            }
        resumen[c]["total"] += 1
        resumen[c]["camas_estandar_total"] += it.cama_estandar or 0.0
        resumen[c]["total_bombas"].add(it.bomba)
        if it.completado:
            resumen[c]["completados"] += 1
            resumen[c]["camas_estandar_completadas"] += it.cama_estandar or 0.0

    for c, d in resumen.items():
        d["pendientes"] = d["total"] - d["completados"]
        d["porcentaje"] = round((d["completados"] / d["total"] * 100), 1) if d["total"] > 0 else 0.0
        d["camas_estandar_total"] = round(d["camas_estandar_total"], 2)
        d["camas_estandar_completadas"] = round(d["camas_estandar_completadas"], 2)
        d["total_bombas"] = len(d["total_bombas"])

    return resumen

def obtener_bloques_disponibles(fecha=None, semana=None, clasificacion=None, bomba=None, tecnico=None):
    query = db.session.query(DrenchItem.bloque).distinct()
    if semana:
        query = query.filter(_semana_filter(semana))
    elif fecha:
        query = query.filter(DrenchItem.fecha == fecha)
    if tecnico:
        bloques_tec = obtener_bloques_de_tecnico(tecnico)
        if bloques_tec is not None:
            query = query.filter(DrenchItem.bloque.in_(bloques_tec))
    if clasificacion and clasificacion != "TODAS":
        c_norm = normalizar_clasificacion(clasificacion)
        query = query.filter(
            db.or_(
                DrenchItem.clasificacion == c_norm,
                DrenchItem.clasificacion == clasificacion.upper(),
                DrenchItem.clasificacion.ilike(f"%{c_norm}%")
            )
        )
    if bomba and bomba != "TODAS":
        query = query.filter(DrenchItem.bomba == bomba)
    rows = query.order_by(DrenchItem.bloque).all()
    return [r[0] for r in rows if r[0]]


# ==============================================================================
# CÁLCULO UNIFICADO DE APORTE HÍDRICO DRENCH / TRICHOS / BIOLÓGICOS / SÓLIDOS
# ==============================================================================
AREA_CAMA_ESTANDAR_M2 = 33.0
VOL_CAMA_DRENCH_L = 41.7      # Trichos, Biológicos, Enraizantes, Drench Hierro
VOL_CAMA_SOLIDOS_L = 30.0     # Moshe, Alcaplant, Sulfatos / Sólidos Edáficos


def obtener_mapa_bloques_dim():
    """
    Retorna diccionario normalizado {codigo_bloque/blq: {zona, tecnico, camas_std}}
    sumando correctamente las camas estándar activas desde `dim_camas` (evitando que
    sufijos 75B..75F en 0 sobreescriban el bloque físico 75).
    """
    from sqlalchemy import text
    mapa = {}
    try:
        # 1. Sumar camas estándar activas reales por codigo_bloque y por blq desde dim_camas
        std_by_cod = {}
        std_by_blq = {}
        rows_c = db.session.execute(text("""
            SELECT UPPER(TRIM(b.codigo_bloque)) AS cod,
                   UPPER(TRIM(COALESCE(b.blq, b.codigo_bloque))) AS blq,
                   COALESCE(SUM(c.cama_estandar), 0.0)::float AS camas_std
            FROM dim_bloques b
            LEFT JOIN dim_camas c
              ON c.codigo_bloque = b.codigo_bloque AND c.activa = TRUE
            GROUP BY UPPER(TRIM(b.codigo_bloque)), UPPER(TRIM(COALESCE(b.blq, b.codigo_bloque)))
        """)).fetchall()
        for r in rows_c:
            cod = r[0] or ''
            blq = r[1] or cod
            val = float(r[2] or 0.0)
            if cod:
                std_by_cod[cod] = std_by_cod.get(cod, 0.0) + val
            if blq:
                std_by_blq[blq] = std_by_blq.get(blq, 0.0) + val

        # 2. Cargar metadatos de zona y técnico desde dim_bloques
        rows = db.session.execute(text("""
            SELECT UPPER(TRIM(codigo_bloque)) AS cod,
                   UPPER(TRIM(COALESCE(blq, codigo_bloque))) AS blq,
                   zona,
                   tecnico_de_riego,
                   COALESCE(total_camas_estandar, 0.0)::float AS fallback_std
            FROM dim_bloques
        """)).fetchall()
        for r in rows:
            cod = r[0] or ''
            blq = r[1] or cod
            zona = str(r[2] or 'ZONA GENERAL').strip()
            tec_raw = str(r[3] or 'C1').strip().upper()
            m = re.search(r'([1-5])', tec_raw)
            tec = f"Técnico {m.group(1)} (C{m.group(1)})" if m else f"Técnico {tec_raw}"
            fb_std = float(r[4] or 0.0)

            camas_cod = round(std_by_cod.get(cod, 0.0) or fb_std, 2)
            camas_blq = round(std_by_blq.get(blq, 0.0) or camas_cod, 2)

            info_cod = {'zona': zona, 'tecnico': tec, 'camas_std': camas_cod, 'codigo': cod}
            info_blq = {'zona': zona, 'tecnico': tec, 'camas_std': camas_blq, 'codigo': blq}

            for k in (cod, cod.replace(' ', ''), f"BL {cod}", f"BL{cod}"):
                if k and (k not in mapa or info_cod['camas_std'] > mapa[k]['camas_std']):
                    mapa[k] = info_cod
            for k in (blq, blq.replace(' ', ''), f"BL {blq}", f"BL{blq}"):
                if k and (k not in mapa or info_blq['camas_std'] >= mapa[k]['camas_std']):
                    mapa[k] = info_blq
    except Exception:
        pass
    return mapa


def resolver_info_bloque_dim(bloque, mapa_dim):
    raw = str(bloque or '').strip().upper()
    clean = raw.replace('BL ', '').replace('BL', '').strip()
    return (
        mapa_dim.get(raw)
        or mapa_dim.get(clean)
        or mapa_dim.get(raw.replace(' ', ''))
        or {'zona': 'ZONA GENERAL', 'tecnico': 'Técnico 1 (C1)', 'camas_std': 0.0, 'codigo': raw}
    )


def clasificar_categoria_drench(bomba, clasificacion):
    """
    Clasifica cada DrenchItem en su categoría de aporte hídrico y devuelve:
    (categoria_key, categoria_label, vol_l_por_cama, es_grupo_drench_liquido)
    """
    b_u = normalizar_clasificacion(bomba)
    c_u = normalizar_clasificacion(clasificacion)
    comb = f"{c_u} {b_u}"

    if 'PRESIEMBRA' in comb:
        return 'PRESIEMBRA', 'Presiembra (Seco)', 0.0, False
    if 'ALCAPLANT' in comb:
        return 'ALCAPLANT', 'Alcaplant (Sólidos)', VOL_CAMA_SOLIDOS_L, False
    if 'MOSHE' in comb:
        return 'MOSHE', 'Moshe (Sólidos)', VOL_CAMA_SOLIDOS_L, False
    if any(k in comb for k in ('SULFATO', 'POTASIO', 'MAGNESIO', 'CALCIO', 'SOLIDO')):
        return 'SOLIDOS', 'Sólidos Edáficos', VOL_CAMA_SOLIDOS_L, False
    if any(k in comb for k in ('ENRAIZ', 'RAIZAL', 'PILATUS', 'TURBO ROOT')):
        return 'ENRAIZANTES', 'Enraizantes', VOL_CAMA_DRENCH_L, True
    if any(k in comb for k in ('TRICHO', 'GLIO')):
        return 'TRICHOS', 'Trichos', VOL_CAMA_DRENCH_L, True
    if 'BIOLOG' in comb or any(k in b_u for k in ('BACILLUS', 'PAECILOMYCES', 'BEAUVERIA', 'METARHIZIUM', 'PSEUDOMONAS')):
        return 'BIOLOGICOS', 'Biológicos', VOL_CAMA_DRENCH_L, True
    if 'HIERRO' in comb or 'DRENCH' in comb:
        return 'DRENCH_HIERRO', 'Drench / Hierro', VOL_CAMA_DRENCH_L, True
    return 'DRENCH_OTROS', 'Drench / Biológicos', VOL_CAMA_DRENCH_L, True


def calcular_aporte_drench_item(item, mapa_dim=None):
    """
    Calcula volumen (L, m³) y lámina (mm = L/m²) de un DrenchItem.
    - lamina_camas_mm: lámina exacta sobre las camas aplicadas (vol_cama / 33.0 m²).
    - lamina_bloque_mm: lámina prorrateada sobre el bloque completo para sumar al balance hídrico del bloque.
    """
    cat_key, cat_lbl, vol_cama, es_drench_liq = clasificar_categoria_drench(item.bomba, item.clasificacion)
    camas_base = float(item.cama_estandar or 0.0)
    if camas_base <= 0:
        camas_base = float(item.cantidad_camas or 0.0)

    litros = round(camas_base * vol_cama, 1) if vol_cama > 0 else 0.0
    m3 = round(litros / 1000.0, 4) if litros > 0 else 0.0
    lamina_camas_mm = round(vol_cama / AREA_CAMA_ESTANDAR_M2, 3) if (vol_cama > 0 and camas_base > 0) else 0.0

    camas_bloque_std = 0.0
    if mapa_dim is not None:
        info_b = resolver_info_bloque_dim(item.bloque, mapa_dim)
        camas_bloque_std = float(info_b.get('camas_std') or 0.0)

    denom_camas = max(camas_bloque_std, camas_base) if camas_bloque_std > 0 else camas_base
    lamina_bloque_mm = round(litros / (denom_camas * AREA_CAMA_ESTANDAR_M2), 3) if (litros > 0 and denom_camas > 0) else 0.0

    return {
        'categoria_key': cat_key,
        'categoria_label': cat_lbl,
        'es_drench_liquido': es_drench_liq,
        'vol_cama_l': vol_cama,
        'camas_base': round(camas_base, 2),
        'litros': litros,
        'm3': m3,
        'lamina_camas_mm': lamina_camas_mm,
        'lamina_bloque_mm': lamina_bloque_mm,
    }
