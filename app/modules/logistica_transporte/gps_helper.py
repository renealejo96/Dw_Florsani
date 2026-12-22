import json
import math
import os


_POLIGONOS_CACHE = None


def _cargar_poligonos() -> list[dict]:
    global _POLIGONOS_CACHE
    if _POLIGONOS_CACHE is not None:
        return _POLIGONOS_CACHE

    ruta = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'suelo_riego',
        'satelital',
        'datos_procesados.json',
    )
    out = []
    try:
        with open(ruta, 'r', encoding='utf-8') as f:
            raw = json.load(f)
        for p in raw.get('poligonos') or []:
            blq = str(p.get('bloque_nombre') or p.get('bloque') or '').strip().upper()
            gj = p.get('geojson') or {}
            gtype = gj.get('type')
            coords = gj.get('coordinates') or []
            rings = []
            if gtype == 'Polygon' and coords:
                rings.append(coords[0])
            elif gtype == 'MultiPolygon':
                for poly in coords:
                    if poly:
                        rings.append(poly[0])
            if not blq or not rings:
                continue
            pts = [pt for ring in rings for pt in ring if len(pt) >= 2]
            if not pts:
                continue
            lons = [float(pt[0]) for pt in pts]
            lats = [float(pt[1]) for pt in pts]
            out.append({
                'bloque': blq,
                'rings': rings,
                'bbox': (min(lons), min(lats), max(lons), max(lats)),
                'centroid': (sum(lats) / len(lats), sum(lons) / len(lons)),
            })
    except Exception:
        out = []

    _POLIGONOS_CACHE = out
    return _POLIGONOS_CACHE


def _point_in_ring(lon: float, lat: float, ring: list) -> bool:
    inside = False
    n = len(ring)
    if n < 3:
        return False
    j = n - 1
    for i in range(n):
        xi, yi = float(ring[i][0]), float(ring[i][1])
        xj, yj = float(ring[j][0]), float(ring[j][1])
        if ((yi > lat) != (yj > lat)) and (lon < (xj - xi) * (lat - yi) / ((yj - yi) or 1e-12) + xi):
            inside = not inside
        j = i
    return inside


def _haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    r = 6371000.0
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2.0 * r * math.atan2(math.sqrt(a), math.sqrt(max(0.0, 1.0 - a)))


def _dist_min_a_poligono_m(lat: float, lon: float, poly: dict) -> float:
    for ring in poly['rings']:
        if _point_in_ring(lon, lat, ring):
            return 0.0
    best = _haversine_m(lat, lon, poly['centroid'][0], poly['centroid'][1])
    for ring in poly['rings']:
        for pt in ring:
            d = _haversine_m(lat, lon, float(pt[1]), float(pt[0]))
            if d < best:
                best = d
    return best


def validar_sello_gps(lat, lng, bloque_objetivo: str | None = None, tolerancia_m: float = 35.0) -> dict:
    """
    Cruza una coordenada puntual (lat, lng) contra los 250 polígonos de `Pygan.shp` (`datos_procesados.json`).
    Retorna:
      - estado: 'EN_BLOQUE' | 'FUERA_BLOQUE' | 'SIN_GPS'
      - bloque_detectado: str | None
      - dist_m: float | None (distancia al bloque objetivo o al más cercano)
    """
    if lat is None or lng is None or str(lat).strip() == '' or str(lng).strip() == '':
        return {'estado': 'SIN_GPS', 'bloque_detectado': None, 'dist_m': None}
    try:
        lat_f = float(lat)
        lng_f = float(lng)
    except Exception:
        return {'estado': 'SIN_GPS', 'bloque_detectado': None, 'dist_m': None}

    polys = _cargar_poligonos()
    if not polys:
        return {'estado': 'GPS_CAPTURADO', 'bloque_detectado': None, 'dist_m': None}

    # 1. Buscar en qué polígono cae (o cuál es el más cercano)
    blq_det = None
    best_dist = 1e9
    best_blq = None
    for p in polys:
        min_lo, min_la, max_lo, max_la = p['bbox']
        if min_lo <= lng_f <= max_lo and min_la <= lat_f <= max_la:
            for ring in p['rings']:
                if _point_in_ring(lng_f, lat_f, ring):
                    blq_det = p['bloque']
                    best_dist = 0.0
                    break
        if blq_det:
            break
        dc = _haversine_m(lat_f, lng_f, p['centroid'][0], p['centroid'][1])
        if dc < best_dist:
            best_dist = dc
            best_blq = p['bloque']

    if not blq_det and best_blq and best_dist <= 60.0:
        # Refinar distancia a vértices del candidato más cercano
        for p in polys:
            if p['bloque'] == best_blq:
                dm = _dist_min_a_poligono_m(lat_f, lng_f, p)
                if dm <= tolerancia_m:
                    blq_det = p['bloque']
                    best_dist = dm
                break

    blq_obj = (bloque_objetivo or '').strip().upper()
    if not blq_obj:
        return {
            'estado': 'GPS_CAPTURADO',
            'bloque_detectado': blq_det or (best_blq if best_dist <= 150 else None),
            'dist_m': round(best_dist, 1) if best_dist < 1e8 else None,
        }

    # 2. Comparar contra el polígono del bloque objetivo
    obj_polys = [p for p in polys if p['bloque'] == blq_obj or p['bloque'].startswith(blq_obj) or blq_obj.startswith(p['bloque'])]
    if obj_polys:
        dist_obj = min(_dist_min_a_poligono_m(lat_f, lng_f, p) for p in obj_polys)
        estado = 'EN_BLOQUE' if dist_obj <= tolerancia_m else 'FUERA_BLOQUE'
        return {
            'estado': estado,
            'bloque_detectado': blq_det or best_blq,
            'dist_m': round(dist_obj, 1),
        }

    return {
        'estado': 'GPS_CAPTURADO',
        'bloque_detectado': blq_det or best_blq,
        'dist_m': round(best_dist, 1) if best_dist < 1e8 else None,
    }


_GEOJSON_CACHE = None


def obtener_poligonos_geojson() -> dict:
    """Retorna los 250 polígonos de Pygan.shp listos para renderizar en Leaflet."""
    global _GEOJSON_CACHE
    if _GEOJSON_CACHE is not None:
        return _GEOJSON_CACHE

    ruta = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        'suelo_riego',
        'satelital',
        'datos_procesados.json',
    )
    poligonos = []
    centroide = [0.14224, -78.393675]
    bbox = [[0.139019, -78.405976], [0.146912, -78.385791]]
    try:
        with open(ruta, 'r', encoding='utf-8') as f:
            raw = json.load(f)
        meta = raw.get('metadata') or {}
        meta_c = meta.get('centroide')
        if isinstance(meta_c, dict) and meta_c.get('lat') is not None and meta_c.get('lon') is not None:
            centroide = [float(meta_c['lat']), float(meta_c['lon'])]
        elif isinstance(meta_c, (list, tuple)) and len(meta_c) >= 2:
            c0, c1 = float(meta_c[0]), float(meta_c[1])
            centroide = [c1, c0] if abs(c0) > 20 else [c0, c1]
        meta_b = meta.get('bbox_wgs84')
        if isinstance(meta_b, (list, tuple)) and len(meta_b) == 4:
            # bbox_wgs84 viene [min_lon, min_lat, max_lon, max_lat] -> Leaflet [[min_lat, min_lon], [max_lat, max_lon]]
            bbox = [[float(meta_b[1]), float(meta_b[0])], [float(meta_b[3]), float(meta_b[2])]]
        for p in raw.get('poligonos') or []:
            blq = str(p.get('bloque_nombre') or p.get('bloque') or '').strip().upper()
            gj = p.get('geojson')
            if not blq or not gj:
                continue
            poligonos.append({
                'bloque': blq,
                'area_ha': round(float(p.get('area_ha') or 0.0), 3),
                'geojson': gj,
            })
    except Exception:
        poligonos = []

    _GEOJSON_CACHE = {'centroide': centroide, 'bbox': bbox, 'poligonos': poligonos}
    return _GEOJSON_CACHE

