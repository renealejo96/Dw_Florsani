"""
Sincronización y gestión de catálogos dinámicos de Recepción de Planta
(Productos Maestros, Variedades, Parámetros de Calidad y Responsables)
integrado con data/cosechas/MAESTRO_PROS.csv y la BD PostgreSQL del ERP.
"""

import csv
from pathlib import Path
from sqlalchemy import text
from app.extensions import db
from app.shared.models import User
from app.modules.recepcion_planta.models import (
    RecepcionParametroCatalogo,
    RecepcionProductoMaestro,
    RecepcionVariedadCatalogo,
)

BASE_DIR = Path(__file__).resolve().parents[4]
COSECHAS_DIR = BASE_DIR / 'data' / 'cosechas'

PARAMETROS_INICIALES = [
    {
        'codigo': 'raiz_deficiente',
        'nombre': 'Raíz Deficiente',
        'nombre_corto': 'Raíz Def.',
        'descripcion': 'Presencia de raíz pobre, necrosada, corta o con falta de desarrollo activo.',
        'placeholder_obs': 'Ej: 20% raíz corta, puntas oxidadas...',
        'sugerencias': ['10% raíz débil', '25% raíz corta', 'Necrosis radicular'],
        'es_critico': False,
    },
    {
        'codigo': 'enraizamiento',
        'nombre': 'Enraizamiento',
        'nombre_corto': 'Enraizam.',
        'descripcion': 'Nivel de anclaje, formación de cepellón y cohesión de raíces con el sustrato.',
        'placeholder_obs': 'Ej: Cepellón flojo en 15% de plantas...',
        'sugerencias': ['15% cepellón suelto', 'Desprendimiento de sustrato', 'Raíz poco activa'],
        'es_critico': False,
    },
    {
        'codigo': 'agallas',
        'nombre': 'Agallas',
        'nombre_corto': 'Agallas',
        'descripcion': 'Inspección de tumores o agallas en corona, cuello o sistema radicular.',
        'placeholder_obs': 'Ej: 5% presencia de agallas en cuello...',
        'sugerencias': ['5% agallas en corona', 'Agallas radiculares leves', 'Síntomas severos'],
        'es_critico': True,
    },
    {
        'codigo': 'dano_follaje',
        'nombre': 'Daño en Follaje',
        'nombre_corto': 'Daño Follaje',
        'descripcion': 'Integridad física de hojas y tallos (maltrato mecánico, hojas rotas o aplastadas).',
        'placeholder_obs': 'Ej: 12% hojas quebradas por apilamiento...',
        'sugerencias': ['10% daño mecánico', 'Hojas basales maltratadas', 'Aplastamiento'],
        'es_critico': False,
    },
    {
        'codigo': 'sanidad',
        'nombre': 'Sanidad (Punto de Alimentación / Quemazón)',
        'nombre_corto': 'Sanidad',
        'descripcion': 'Evaluación fitosanitaria: punto de alimentación, quemazón foliar, Botrytis, plagas.',
        'placeholder_obs': 'Ej: 39% botrytis, 15% quemazón, punto de alimentación...',
        'sugerencias': ['39% botrytis', '15% quemazón', 'Punto de alimentación', 'Presencia de trips'],
        'es_critico': True,
    },
    {
        'codigo': 'plantas_con_hijos',
        'nombre': 'Plantas con Hijos',
        'nombre_corto': 'Con Hijos',
        'descripcion': 'Presencia de brotes laterales, hijuelos basales o bifurcaciones no deseadas.',
        'placeholder_obs': 'Ej: 18% plantas con brotes laterales...',
        'sugerencias': ['10% con hijuelos', '20% brotes laterales', 'Bifurcación apical'],
        'es_critico': False,
    },
    {
        'codigo': 'induccion_floral',
        'nombre': 'Inducción Floral',
        'nombre_corto': 'Ind. Floral',
        'descripcion': 'Presencia prematura de botón floral o diferenciación reproductiva en planta joven.',
        'placeholder_obs': 'Ej: 8% plantas inducidas / con botón...',
        'sugerencias': ['5% botón visible', '15% inducción prematura', 'Alta inducción floral'],
        'es_critico': False,
    },
    {
        'codigo': 'elongacion',
        'nombre': 'Elongación',
        'nombre_corto': 'Elongación',
        'descripcion': 'Estiramiento excesivo de entrenudos o altura fuera de la especificación técnica.',
        'placeholder_obs': 'Ej: 25% plantas elongadas (> estándar)...',
        'sugerencias': ['15% entrenudo largo', '30% plantas elongadas', 'Ahilamiento'],
        'es_critico': False,
    },
    {
        'codigo': 'empaque',
        'nombre': 'Empaque e Identificación desde Propa',
        'nombre_corto': 'Empaque / ID',
        'descripcion': 'Estado del contenedor y correcta identificación de variedades desde propagación (GRAVÍSIMO si está mal identificado).',
        'placeholder_obs': 'Ej: ¡GRAVE! Variedad mal identificada desde propa...',
        'sugerencias': [
            '¡GRAVÍSIMO! Mal identificado desde propa',
            'Mezcla de variedades en bandeja',
            'Etiqueta ilegible o faltante',
        ],
        'es_critico': True,
    },
    {
        'codigo': 'humedad',
        'nombre': 'Humedad (Secas vs. Capacidad de Campo)',
        'nombre_corto': 'Humedad',
        'descripcion': 'Condición hídrica al arribo: plantas secas, deshidratadas o en capacidad de campo.',
        'placeholder_obs': 'Ej: Sustrato seco en bordes (30%) / Capacidad de campo...',
        'sugerencias': ['Capacidad de campo', '25% celdas secas en bordes', 'Planta seca'],
        'es_critico': False,
    },
    {
        'codigo': 'uniformidad',
        'nombre': 'Uniformidad dentro de Bandeja o Gaveta',
        'nombre_corto': 'Uniformidad',
        'descripcion': 'Homogeneidad de porte y vigor entre inicio (5), medio (5) y final (5) de la bandeja o gaveta.',
        'placeholder_obs': 'Ej: Plantas pequeñas al final de la bandeja (20% desuniforme)...',
        'sugerencias': ['15% desuniformidad de porte', 'Bordes más pequeños', 'Tamaños mezclados'],
        'es_critico': False,
    },
]


def asegurar_semilla_catalogos():
    """
    Inicializa de forma idempotente (solo si las tablas están vacías):
    1. Los 11 parámetros de calidad iniciales.
    2. Los Productos Maestros y Variedades desde data/cosechas/MAESTRO_PROS.csv
       (y como respaldo desde cat_variedades_maestro del ERP).
    """
    changed = False

    if RecepcionParametroCatalogo.query.count() == 0:
        for idx, p in enumerate(PARAMETROS_INICIALES, start=1):
            db.session.add(RecepcionParametroCatalogo(
                codigo=p['codigo'],
                nombre=p['nombre'],
                nombre_corto=p['nombre_corto'],
                descripcion=p['descripcion'],
                placeholder_obs=p['placeholder_obs'],
                sugerencias_csv=', '.join(p['sugerencias']),
                es_critico=p['es_critico'],
                orden=idx,
                activo=True,
            ))
        changed = True

    if RecepcionProductoMaestro.query.count() == 0:
        pares = []
        ruta_maestro = COSECHAS_DIR / 'MAESTRO_PROS.csv'
        if ruta_maestro.exists():
            with open(ruta_maestro, mode='r', encoding='utf-8-sig') as f:
                reader = csv.DictReader(f, delimiter=';')
                for row in reader:
                    variedad = (row.get('variedad') or '').strip().upper()
                    prod_maestro = (row.get('prod_maestro') or '').strip().upper()
                    if variedad and prod_maestro and prod_maestro != 'VACIO':
                        pares.append((prod_maestro, variedad))

        if not pares:
            try:
                rows = db.session.execute(
                    text('SELECT producto_maestro, variedad FROM cat_variedades_maestro ORDER BY producto_maestro, variedad')
                ).fetchall()
                for r in rows:
                    pm = (r[0] or '').strip().upper()
                    v = (r[1] or '').strip().upper()
                    if v and pm and pm != 'VACIO':
                        pares.append((pm, v))
            except Exception:
                db.session.rollback()

        if pares:
            mapa_pm = {}
            vistos_var = set()
            for prod_maestro, variedad in pares:
                if prod_maestro not in mapa_pm:
                    pm_obj = RecepcionProductoMaestro(nombre=prod_maestro, activo=True)
                    db.session.add(pm_obj)
                    db.session.flush()
                    mapa_pm[prod_maestro] = pm_obj
                clave = (prod_maestro, variedad)
                if clave not in vistos_var:
                    vistos_var.add(clave)
                    db.session.add(RecepcionVariedadCatalogo(
                        producto_maestro_id=mapa_pm[prod_maestro].id,
                        nombre=variedad,
                        activo=True,
                    ))
            changed = True

    if changed:
        db.session.commit()


def obtener_parametros_activos():
    asegurar_semilla_catalogos()
    params = (
        RecepcionParametroCatalogo.query
        .filter_by(activo=True)
        .order_by(RecepcionParametroCatalogo.orden.asc(), RecepcionParametroCatalogo.id.asc())
        .all()
    )
    return [p.to_dict() for p in params]


def cargar_maestro_pros():
    """
    Retorna ({ 'PRODUCTO_MAESTRO': ['VARIEDAD 1', ...] }, lista_pares) desde PostgreSQL.
    """
    asegurar_semilla_catalogos()
    productos = (
        RecepcionProductoMaestro.query
        .filter_by(activo=True)
        .order_by(RecepcionProductoMaestro.nombre.asc())
        .all()
    )
    dict_maestro = {}
    lista_pares = []
    for pm in productos:
        vars_activas = sorted(
            [v.nombre for v in pm.variedades if v.activo]
        )
        dict_maestro[pm.nombre] = vars_activas
        for vn in vars_activas:
            lista_pares.append({'variedad': vn, 'prod_maestro': pm.nombre})
    return dict_maestro, lista_pares


def guardar_en_csv_maestro(prod_maestro: str, variedad: str):
    """
    Mantiene sincronizado data/cosechas/MAESTRO_PROS.csv y cat_variedades_maestro
    cuando el Admin crea nuevos productos/variedades.
    """
    ruta = COSECHAS_DIR / 'MAESTRO_PROS.csv'
    if ruta.exists():
        try:
            with open(ruta, mode='r', encoding='utf-8-sig') as f:
                lineas = f.read()
            par_str = f"{variedad};{prod_maestro}"
            if par_str not in lineas:
                with open(ruta, mode='a', encoding='utf-8') as f:
                    if not lineas.endswith('\n'):
                        f.write('\n')
                    f.write(f"{par_str}\n")
        except OSError:
            pass

    try:
        db.session.execute(
            text("""
                INSERT INTO cat_variedades_maestro (variedad, producto_maestro)
                VALUES (:var, :prod)
                ON CONFLICT (variedad) DO UPDATE SET producto_maestro = EXCLUDED.producto_maestro
            """),
            {'var': variedad, 'prod': prod_maestro},
        )
    except Exception:
        pass


def cargar_responsables():
    asegurar_semilla_catalogos()
    usuarios = User.query.filter_by(is_active=True).order_by(User.id.asc()).all()
    nombres = []
    for u in usuarios:
        nombre = (u.full_name or u.username).strip()
        if nombre and nombre not in nombres:
            nombres.append(nombre)
    return nombres
