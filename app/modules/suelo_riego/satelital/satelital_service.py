"""
Servicio de Análisis Satelital (PyGan AgroSat) integrado al ERP Dw_Florsani.
Expone:
  - carga de `datos_procesados.json` (polígonos GeoJSON, NDVI, NDRE, NDWI, MSI, EVI, cobertura RF)
  - Radar en vivo de pasadas Sentinel-2 L2A (Microsoft Planetary Computer STAC + SCL nube local)
  - Procesamiento en 1 clic de nuevas fechas satelitales + inferencia Random Forest
"""
from datetime import datetime, timedelta
import json
from pathlib import Path

SATELITAL_DIR = Path(__file__).resolve().parent
DATA_FILE = SATELITAL_DIR / "datos_procesados.json"
SHP_DIR = SATELITAL_DIR / "shapefile"
SHP_PATH = SHP_DIR / "Pygan.shp" if (SHP_DIR / "Pygan.shp").exists() else (SHP_DIR / "pygan.shp")
RADAR_CACHE_FILE = SATELITAL_DIR / "modelos" / "radar_nubes_cache.json"


def _normalizar_nombre_bloque_sat(b):
    b_str = str(b or "").strip().upper()
    if b_str == "39D-1":
        return "39D1"
    return b_str


def _normalizar_producto_sat(prod_val, var_val=""):
    p = str(prod_val or "").strip().upper()
    v = str(var_val or "").strip().upper()
    if p in ("VACIO", "TUMBA", "NAN", "", "NONE", "ERRADICADO", "BARBECHO"):
        return "VACIO"
    if "PROD.NUEVOS" in p or "ENSAYO" in p:
        return "PROD.NUEVOS"
    hypericum_patterns = (
        "HYPERICUM", "MAGICAL", "H20-", "H21-", "17091", "17020", "17079", "18039",
        "18125", "19088", "19089", "20099", "COD-S/N", "ROYAL RED", "150010",
        "150020", "17088", "19114", "RED SEWEL", "20105", "SUNSET SEWET", "19098",
        "IE-114", "20013",
    )
    for pat in hypericum_patterns:
        if pat in p or pat in v:
            if "HYPERICUM" not in p and not any(x in p for x in ("GYPSO", "VERONICA", "SOLIDAGO", "EUCALIPTO")):
                return "HYPERICUM"
    return p


def _construir_mapa_cultivos_desde_erp(id_finca=1):
    """
    Reemplaza `bq_sentinel.csv` leyendo en vivo `mrt_estado_cultivo_actual` del ERP.
    Agrupa cama por cama cada bloque y calcula exactamente los mismos indicadores
    agronómicos de PyGan AgroSat (cultivo, variedades, camas siembra/poda/vacías, categoría y estrella).
    """
    from collections import defaultdict
    from sqlalchemy import text
    from app.extensions import db

    try:
        rows = db.session.execute(
            text(
                """
                SELECT
                    UPPER(TRIM(blq)) AS blq,
                    num_cama,
                    UPPER(TRIM(COALESCE(ultimo_evento, ''))) AS evento,
                    UPPER(TRIM(COALESCE(producto_actual, ''))) AS prod,
                    UPPER(TRIM(COALESCE(variedad_actual, ''))) AS variedad,
                    edad_semanas_actual AS edad
                FROM mrt_estado_cultivo_actual
                WHERE id_finca = :fid
                  AND blq IS NOT NULL
                  AND TRIM(blq) <> ''
                """
            ),
            {"fid": int(id_finca or 1)},
        ).mappings().all()
    except Exception:
        db.session.rollback()
        return {}

    por_bloque_cama = defaultdict(lambda: defaultdict(list))
    for r in rows:
        blq = _normalizar_nombre_bloque_sat(r["blq"])
        cama_key = r["num_cama"] if r["num_cama"] is not None else -1
        por_bloque_cama[blq][cama_key].append(r)

    resumen = {}
    for blq, camas_dict in por_bloque_cama.items():
        total_camas = len(camas_dict)
        if total_camas == 0:
            continue

        siembra = 0
        poda = 0
        vacio = 0
        ensayos = 0
        comerciales_counts = {}
        variedades_counts = {}
        edades = []

        for _, c_rows in camas_dict.items():
            evs = [cr["evento"] for cr in c_rows]
            prods = [_normalizar_producto_sat(cr["prod"], cr["variedad"]) for cr in c_rows]
            vars_c = [
                ("VACIO" if p == "VACIO" else (cr["variedad"] or "SIN VARIEDAD"))
                for cr, p in zip(c_rows, prods)
            ]
            for cr in c_rows:
                if cr["edad"] is not None:
                    edades.append(int(cr["edad"]))

            is_vacio = all(p == "VACIO" or e in ("VACIO", "TUMBA", "ERRADICACION") for p, e in zip(prods, evs))
            is_siembra = any("SIEMBRA" in e for e in evs) and not is_vacio
            is_poda = any("PODA" in e for e in evs) and not is_siembra and not is_vacio
            has_ensayo = any(p == "PROD.NUEVOS" for p in prods)

            if is_vacio:
                vacio += 1
            elif is_siembra:
                siembra += 1
            elif is_poda:
                poda += 1
            else:
                siembra += 1

            if has_ensayo:
                ensayos += 1

            for cp in set(p for p in prods if p not in ("VACIO", "PROD.NUEVOS")):
                comerciales_counts[cp] = comerciales_counts.get(cp, 0) + 1
            for cv in set(v for v in vars_c if v not in ("VACIO", "PROD.NUEVOS", "SIN VARIEDAD", "")):
                variedades_counts[cv] = variedades_counts.get(cv, 0) + 1

        activas = siembra + poda
        tiene_ensayos = ensayos > 0
        num_cultivos = len(comerciales_counts)
        num_variedades = len(variedades_counts)

        if num_cultivos > 0:
            sorted_prods = sorted(comerciales_counts.items(), key=lambda x: x[1], reverse=True)
            producto_principal = sorted_prods[0][0]
        elif vacio == total_camas:
            producto_principal = "VACIO / TUMBA"
        elif tiene_ensayos:
            producto_principal = "ENSAYOS (PROD.NUEVOS)"
        else:
            producto_principal = "OTRO"

        if num_variedades > 0:
            sorted_vars = sorted(variedades_counts.items(), key=lambda x: x[1], reverse=True)
            variedad_principal = sorted_vars[0][0]
            camas_var_principal = sorted_vars[0][1]
            es_monovarietal = (num_variedades == 1)
            variedad_resumen = (
                variedad_principal
                if es_monovarietal
                else ", ".join(f"{v} ({cnt})" for v, cnt in sorted_vars)
            )
        elif vacio == total_camas:
            variedad_principal = "VACIO / TUMBA"
            camas_var_principal = vacio
            es_monovarietal = True
            variedad_resumen = "VACIO / TUMBA"
        elif tiene_ensayos:
            variedad_principal = "ENSAYO"
            camas_var_principal = ensayos
            es_monovarietal = True
            variedad_resumen = "ENSAYO"
        else:
            variedad_principal = "SIN VARIEDAD"
            camas_var_principal = 0
            es_monovarietal = False
            variedad_resumen = "SIN VARIEDAD"

        pct_activa = round((activas / total_camas) * 100.0, 1)

        if vacio == total_camas:
            categoria = "100% VACIO / TUMBA"
            candidato_estrella = False
        elif activas > 0 and (activas <= 8 or pct_activa <= 35.0):
            categoria = "SIEMBRA ESCALONADA (Parcial <=35% / 5 camas)"
            candidato_estrella = False
        elif tiene_ensayos and ensayos <= 6 and num_cultivos == 1 and vacio == 0:
            categoria = "COMERCIAL CON ENSAYO (1-6 camas)"
            candidato_estrella = False
        elif tiene_ensayos:
            categoria = "ENSAYOS / PROD.NUEVOS"
            candidato_estrella = False
        elif num_cultivos > 1:
            categoria = "MIXTO (VARIOS CULTIVOS)"
            candidato_estrella = False
        elif vacio > 0 and activas > 0:
            categoria = "PARCIALMENTE ACTIVO (>35% activo)"
            candidato_estrella = False
        elif vacio == 0 and num_cultivos == 1 and not tiene_ensayos:
            categoria = "CULTIVO HOMOGÉNEO"
            candidato_estrella = producto_principal in ("GYPSOPHILA", "HYPERICUM", "VERONICA", "SOLIDAGO")
        else:
            categoria = "OTRO"
            candidato_estrella = False

        resumen[blq] = {
            "producto_principal": producto_principal,
            "variedad_principal": variedad_principal,
            "variedad_resumen": variedad_resumen,
            "variedades": variedades_counts,
            "variedades_lista": list(variedades_counts.keys()),
            "num_variedades": num_variedades,
            "es_monovarietal": es_monovarietal,
            "camas_variedad_principal": camas_var_principal,
            "categoria_agronomica": categoria,
            "total_camas": total_camas,
            "camas_activas": activas,
            "camas_vacio": vacio,
            "camas_siembra": siembra,
            "camas_poda": poda,
            "pct_activa": pct_activa,
            "tiene_ensayos": tiene_ensayos,
            "candidato_estrella": candidato_estrella,
            "edad_semanas_promedio": round(sum(edades) / len(edades), 1) if edades else None,
        }
    return resumen


def cargar_datos_satelitales(enriquecer_desde_erp=True):
    if not DATA_FILE.exists():
        return None
    with open(DATA_FILE, "r", encoding="utf-8") as f:
        data = json.load(f)

    if enriquecer_desde_erp:
        cultivos_map = _construir_mapa_cultivos_desde_erp(id_finca=1)
        if cultivos_map:
            actualizados = 0
            for p in data.get("poligonos", []):
                b_key = _normalizar_nombre_bloque_sat(p.get("bloque_nombre"))
                c_info = cultivos_map.get(b_key)
                if not c_info:
                    continue
                p["cultivo"] = c_info["producto_principal"]
                p["variedad"] = c_info["variedad_principal"]
                p["variedad_resumen"] = c_info["variedad_resumen"]
                p["variedades"] = c_info["variedades"]
                p["variedades_lista"] = c_info["variedades_lista"]
                p["num_variedades"] = c_info["num_variedades"]
                p["es_monovarietal"] = c_info["es_monovarietal"]
                p["camas_variedad_principal"] = c_info["camas_variedad_principal"]
                p["categoria_agronomica"] = c_info["categoria_agronomica"]
                p["camas_total"] = c_info["total_camas"]
                p["camas_activas"] = c_info["camas_activas"]
                p["camas_vacias"] = c_info["camas_vacio"]
                p["camas_siembra"] = c_info["camas_siembra"]
                p["camas_poda"] = c_info["camas_poda"]
                p["pct_activa"] = c_info["pct_activa"]
                p["tiene_ensayos"] = c_info["tiene_ensayos"]
                p["candidato_estrella"] = c_info["candidato_estrella"]
                p["edad_semanas_erp"] = c_info["edad_semanas_promedio"]
                actualizados += 1
            meta = data.setdefault("metadata", {})
            meta["archivo_cultivos_fuente"] = "ERP en vivo (mrt_estado_cultivo_actual)"
            meta["actualizado_semana_en"] = datetime.now().isoformat()
            meta["bloques_sincronizados_erp"] = actualizados

    return data


def _calcular_nube_local_scl(scl_href, crop_bounds_utm, farm_geom, target_crs="EPSG:32717"):
    import numpy as np
    import rasterio
    from rasterio.enums import Resampling
    from rasterio.features import geometry_mask
    from rasterio.vrt import WarpedVRT
    from rasterio.windows import from_bounds

    cloud_classes = {3, 8, 9, 10}
    try:
        with rasterio.open(scl_href) as src:
            with WarpedVRT(src, crs=target_crs, resampling=Resampling.nearest) as vrt:
                win = from_bounds(*crop_bounds_utm, transform=vrt.transform).round_offsets().round_lengths()
                scl_data = vrt.read(1, window=win)
                win_transform = vrt.window_transform(win)

        out_mask = geometry_mask([farm_geom], out_shape=scl_data.shape, transform=win_transform, invert=False)
        farm_px = scl_data[~out_mask]
        if len(farm_px) == 0:
            return 100.0
        clouds_found = np.isin(farm_px, list(cloud_classes)).sum()
        return round(float((clouds_found / len(farm_px)) * 100.0), 1)
    except Exception:
        return None


def obtener_pasadas_satelitales_recientes():
    import geopandas as gpd
    import planetary_computer
    import pystac_client
    from shapely.ops import unary_union

    fechas_procesadas = set()
    mapa_nubes_existentes = {}
    if DATA_FILE.exists():
        with open(DATA_FILE, "r", encoding="utf-8") as f:
            d_proc = json.load(f)
            fechas_procesadas = set(d_proc.get("metadata", {}).get("fechas", []))
            for fi in d_proc.get("fechas_info", []):
                mapa_nubes_existentes[fi["fecha"]] = fi.get("cloud_cover_finca", None)

    cache_radar = {}
    if RADAR_CACHE_FILE.exists():
        try:
            with open(RADAR_CACHE_FILE, "r", encoding="utf-8") as f:
                cache_radar = json.load(f)
        except Exception:
            cache_radar = {}

    gdf = gpd.read_file(SHP_PATH)
    if gdf.crs is None or gdf.crs.to_string() != "EPSG:32717":
        gdf = gdf.to_crs("EPSG:32717")
    farm_geom = gdf.union_all() if hasattr(gdf, "union_all") else unary_union(gdf.geometry)
    minx, miny, maxx, maxy = gdf.total_bounds
    crop_bounds_utm = (minx - 100, miny - 100, maxx + 100, maxy + 100)

    gdf_wgs84 = gdf.to_crs(epsg=4326)
    bbox = list(gdf_wgs84.total_bounds)

    stac_url = "https://planetarycomputer.microsoft.com/api/stac/v1"
    catalog = pystac_client.Client.open(stac_url, modifier=planetary_computer.sign_inplace)

    end_date = datetime.now()
    start_date = end_date - timedelta(days=60)
    date_range = f"{start_date.strftime('%Y-%m-%d')}/{end_date.strftime('%Y-%m-%d')}"

    search = catalog.search(
        collections=["sentinel-2-l2a"],
        bbox=bbox,
        datetime=date_range,
        sortby=[{"field": "datetime", "direction": "desc"}],
        max_items=18,
    )

    items = list(search.items())
    pasadas = []
    cache_modificado = False

    for it in items:
        dt_str = it.datetime.strftime("%Y-%m-%d")
        cloud_reg = round(float(it.properties.get("eo:cloud_cover", 0.0)), 1)
        sat = it.properties.get("platform", "Sentinel-2")

        cloud_finca = mapa_nubes_existentes.get(dt_str)
        if cloud_finca is None and dt_str in cache_radar:
            cloud_finca = cache_radar[dt_str]

        if cloud_finca is None and "SCL" in it.assets:
            cloud_finca = _calcular_nube_local_scl(it.assets["SCL"].href, crop_bounds_utm, farm_geom)
            if cloud_finca is not None:
                cache_radar[dt_str] = cloud_finca
                cache_modificado = True

        if cloud_finca is None:
            cloud_finca = cloud_reg

        if cloud_finca <= 15.0:
            recomendacion = "🟢 APTA / DESCARGAR"
            color_rec = "success"
            icono = "fa-check"
        elif cloud_finca <= 35.0:
            recomendacion = "🟡 PARCIAL / PRECAUCIÓN"
            color_rec = "warning"
            icono = "fa-triangle-exclamation"
        else:
            recomendacion = "🔴 DESCARTAR (Mucha Nube)"
            color_rec = "danger"
            icono = "fa-circle-xmark"

        pasadas.append({
            "fecha": dt_str,
            "hora": it.datetime.strftime("%H:%M UTC"),
            "satelite": sat,
            "nubes_finca": cloud_finca,
            "nubes_region": cloud_reg,
            "recomendacion": recomendacion,
            "color_rec": color_rec,
            "icono_rec": icono,
            "ya_procesada": dt_str in fechas_procesadas,
            "scene_id": it.id,
        })

    if cache_modificado:
        RADAR_CACHE_FILE.parent.mkdir(parents=True, exist_ok=True)
        with open(RADAR_CACHE_FILE, "w", encoding="utf-8") as f:
            json.dump(cache_radar, f)

    return {
        "status": "success",
        "total_pasadas": len(pasadas),
        "rango_fechas": date_range,
        "pasadas": pasadas,
    }


def procesar_nueva_fecha_satelital(fecha):
    from app.modules.suelo_riego.satelital.descargar_satelite import procesar_fecha_satelital
    from app.modules.suelo_riego.satelital.evaluar_cobertura_rf import evaluar_cobertura

    ok = procesar_fecha_satelital(fecha, json_path=DATA_FILE)
    if not ok:
        return {
            "ok": False,
            "code": 404,
            "message": f"No se encontró una pasada válida de Sentinel-2 para la fecha {fecha} en Microsoft Planetary Computer.",
        }

    rf_msg = "Inferencia Random Forest completada exitosamente."
    try:
        evaluar_cobertura(fecha)
    except Exception as e_rf:
        rf_msg = f"Aviso Random Forest: {e_rf}"

    return {
        "ok": True,
        "code": 200,
        "message": f"¡Pasada satelital del {fecha} procesada e integrada exitosamente!",
        "fecha": fecha,
        "rf_info": rf_msg,
    }
