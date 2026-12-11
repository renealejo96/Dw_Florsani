"""
Motor puro de cálculos agronómicos de riego en milímetros por m² (mm = L/m²)
y utilidades de calendario ISO (soporta años de 52 y 53 semanas como 2026 -> 2653).
Portado directamente desde el repositorio oficial `calculo_riegos`.
"""
import datetime
import re
from app.shared.utils import get_local_today

# Parámetros técnicos oficiales de la finca PYGAN
AREA_CAMA_M2: float = 33.0          # m² por cama estándar
DESCARGA_CAMINOS_L: float = 60.0    # litros por pasada por cama estándar (riego caminos / ducha)
AFORO_GOTERO_LH: float = 2.31       # litros/hora por gotero
GOTEROS_POR_CAMA: int = 206         # goteros por cama estándar

# Factores directos de conversión a lámina en mm (L/m²)
CAUDAL_GOTEO_L_MIN_CAMA: float = (AFORO_GOTERO_LH * GOTEROS_POR_CAMA) / 60.0  # 7.931 L/min por cama
FACTOR_CAMINOS_MM_POR_VEZ: float = DESCARGA_CAMINOS_L / AREA_CAMA_M2          # ~1.818182 mm por pasada
FACTOR_GOTEO_MM_POR_MIN: float = CAUDAL_GOTEO_L_MIN_CAMA / AREA_CAMA_M2       # ~0.240333 mm por minuto

DIAS_SEMANA: list[str] = [
    'LUNES',
    'MARTES',
    'MIERCOLES',
    'JUEVES',
    'VIERNES',
    'SABADO',
    'DOMINGO',
]
MAPA_ORDEN_DIA: dict[str, int] = {d: i for i, d in enumerate(DIAS_SEMANA)}

TIPOS_RIEGO_VALIDOS = {
    'SOLO_AGUA': 'Solo Agua',
    'FERTIRRIEGO': 'Con Comida (Fertirriego)',
}


def normalizar_dia(dia: str) -> str:
    d = (dia or '').strip().upper()
    d = (
        d.replace('É', 'E')
        .replace('Á', 'A')
        .replace('Í', 'I')
        .replace('Ó', 'O')
        .replace('Ú', 'U')
    )
    return d if d in MAPA_ORDEN_DIA else 'LUNES'


def normalizar_tipo_riego(tipo: str | None) -> str:
    t = (tipo or 'SOLO_AGUA').strip().upper()
    if t in ('FERTIRRIEGO', 'CON_COMIDA', 'CON COMIDA', 'COMIDA', 'FERTILIZANTE'):
        return 'FERTIRRIEGO'
    return 'SOLO_AGUA'


def parsear_numero_campo(val, default: float = 0.0) -> float:
    """
    Casteador tolerante a errores humanos frecuentes en campo:
    - Letra O / o / º / ° -> 0  (ej. 'O' -> 0.0, '1O' -> 10.0)
    - Coma decimal -> punto     (ej. '8,5' -> 8.5, '8,' -> 8.0)
    - Punto colgante / doble    (ej. '8.' -> 8.0, '.5' -> 0.5, '8..5' -> 8.5)
    - Espacios o sufijos        (ej. '10 min' -> 10.0, '2 veces' -> 2.0)
    - Palabras vacías / guiones (ej. '', '-', 'no', 'nada' -> 0.0)
    Nunca lanza ValueError y siempre retorna un float >= 0.0.
    """
    if val is None or isinstance(val, bool):
        return max(0.0, float(default))
    if isinstance(val, (int, float)):
        if val != val:  # NaN
            return max(0.0, float(default))
        return max(0.0, float(val))

    s = str(val).strip()
    if not s:
        return max(0.0, float(default))

    # Reemplazar comas, grados y letras O/o usadas por 0
    s = s.replace(',', '.').replace('º', '0').replace('°', '0')
    # Si es únicamente O/o (o mezclado con dígitos/puntos, ej. '1O', 'O.5', '1o'), convertir a '0'
    s = re.sub(r'[Oo](?=[\d.\s]|$)|(?<=[\d.])([Oo])', '0', s)
    # Colapsar múltiples puntos consecutivos ('8..5' -> '8.5')
    s = re.sub(r'\.{2,}', '.', s)
    # Extraer primer número válido (incluyendo signo negativo para caparlo en 0)
    m = re.search(r'-?(?:\d+(?:\.\d*)?|\.\d+)', s)
    if not m:
        return max(0.0, float(default))
    token = m.group(0)
    if token.endswith('.'):
        token = token[:-1]
    if not token or token in ('.', '-', '-.'):
        return max(0.0, float(default))
    try:
        return max(0.0, float(token))
    except Exception:
        return max(0.0, float(default))


def calcular_riego_caminos_mm(veces: float) -> float:
    """Convierte el número de pasadas de riego de caminos (0, 1, 2, 3...) a mm (L/m²)."""
    return parsear_numero_campo(veces, 0.0) * FACTOR_CAMINOS_MM_POR_VEZ


def calcular_riego_goteo_mm(minutos: float) -> float:
    """Convierte los minutos de riego por goteo (0, 7, 10, 15...) a mm (L/m²)."""
    return parsear_numero_campo(minutos, 0.0) * FACTOR_GOTEO_MM_POR_MIN


def calcular_m3_desde_mm(lamina_mm: float, camas_activas: float) -> float:
    """
    Convierte una lámina en mm (= L/m²) a volumen total en metros cúbicos (m³)
    para un bloque según su número de camas estándar (1 cama = 33 m², 1 m³ = 1,000 L).
    Equivalencias exactas:
      - Caminos: veces × 60 L/cama × camas / 1000
      - Goteros: min × 7.931 L/min/cama × camas / 1000
    """
    mm = parsear_numero_campo(lamina_mm, 0.0)
    camas = parsear_numero_campo(camas_activas, 0.0)
    return (mm * camas * AREA_CAMA_M2) / 1000.0


def calcular_registro_diario_mm(
    veces_caminos: float = 0.0,
    min_goteo: float = 0.0,
    precipitacion_mm: float = 0.0,
    evaporacion_mm: float = 0.0,
) -> dict[str, float]:
    """
    Recibe los datos crudos que ingresa el operario / estación y devuelve todas las láminas en mm.
    """
    prec = parsear_numero_campo(precipitacion_mm, 0.0)
    evap = parsear_numero_campo(evaporacion_mm, 0.0)
    veces = parsear_numero_campo(veces_caminos, 0.0)
    mins = parsear_numero_campo(min_goteo, 0.0)
    cam_mm = calcular_riego_caminos_mm(veces)
    got_mm = calcular_riego_goteo_mm(mins)
    aporte_mm = prec + cam_mm + got_mm
    balance_mm = aporte_mm - evap
    return {
        'veces_caminos': round(veces, 3),
        'min_goteo': round(mins, 3),
        'precipitacion_mm': round(prec, 4),
        'riego_caminos_mm': round(cam_mm, 6),
        'riego_goteo_mm': round(got_mm, 6),
        'evaporacion_mm': round(evap, 4),
        'aporte_total_mm': round(aporte_mm, 6),
        'balance_mm': round(balance_mm, 6),
    }


def yyww_actual() -> int:
    """Retorna la semana ISO actual en formato YYWW (ej. 2649 o 2653) en hora Ecuador (UTC-5)."""
    hoy = get_local_today()
    iso_y, iso_w, _ = hoy.isocalendar()
    return (iso_y % 100) * 100 + iso_w


def dia_actual_es() -> str:
    """Retorna el día de la semana actual en español sin tilde (LUNES..DOMINGO) en hora Ecuador (UTC-5)."""
    return DIAS_SEMANA[get_local_today().weekday()]


def yyww_to_monday(yyww: int) -> datetime.date:
    """Convierte YYWW al lunes ISO correspondiente (soporta años de 52 y 53 semanas)."""
    yy = int(yyww) // 100
    ww = int(yyww) % 100
    year = 2000 + yy
    max_w = datetime.date(year, 12, 28).isocalendar()[1]
    ww = min(max(1, ww), max_w)
    return datetime.date.fromisocalendar(year, ww, 1)


def yyww_dia_to_fecha(yyww: int, dia: str) -> datetime.date:
    """Convierte (semana YYWW, dia LUNES..DOMINGO) a su fecha calendario exacta."""
    orden = MAPA_ORDEN_DIA.get(normalizar_dia(dia), 0)
    return yyww_to_monday(yyww) + datetime.timedelta(days=orden)


def fecha_to_yyww_dia(fecha_obj: datetime.date) -> tuple[int, str, int]:
    """Convierte una fecha a (semana_yyww, dia_es, orden_dia)."""
    iso_y, iso_w, iso_wd = fecha_obj.isocalendar()
    yyww = (iso_y % 100) * 100 + iso_w
    orden = iso_wd - 1
    return yyww, DIAS_SEMANA[orden], orden


def parametros_tecnicos() -> dict:
    return {
        'area_cama_m2': AREA_CAMA_M2,
        'descarga_caminos_l': DESCARGA_CAMINOS_L,
        'aforo_gotero_lh': AFORO_GOTERO_LH,
        'goteros_por_cama': GOTEROS_POR_CAMA,
        'caudal_goteo_l_min_cama': round(CAUDAL_GOTEO_L_MIN_CAMA, 4),
        'factor_caminos_mm_por_vez': round(FACTOR_CAMINOS_MM_POR_VEZ, 6),
        'factor_goteo_mm_por_min': round(FACTOR_GOTEO_MM_POR_MIN, 6),
    }
