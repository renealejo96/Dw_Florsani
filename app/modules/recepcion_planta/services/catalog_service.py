"""
Sincronización y gestión de catálogos dinámicos de Recepción de Planta
(Productos Maestros, Variedades, Parámetros de Calidad y Responsables)
integrado con data/cosechas/MAESTRO_PROS.csv y la BD PostgreSQL del ERP.
"""

import csv
import difflib
from pathlib import Path
from sqlalchemy import func, text
from app.extensions import db
from app.shared.models import User
from app.modules.recepcion_planta.models import (
    RecepcionEvaluacionVariedad,
    RecepcionParametroCatalogo,
    RecepcionProductoMaestro,
    RecepcionVariedadAlias,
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


_ESQUEMA_ALIAS_VERIFICADO = False


def asegurar_esquema_variedades_alias():
    """
    Migración automática e idempotente (ejecutada una sola vez por proceso)
    para garantizar que existan `es_provisional`, `creado_en` y la tabla
    `recepcion_variedad_alias` aunque el script SQL 11 no se haya corrido todavía.
    """
    global _ESQUEMA_ALIAS_VERIFICADO
    if _ESQUEMA_ALIAS_VERIFICADO:
        return
    try:
        db.session.execute(text("""
            ALTER TABLE recepcion_variedad_catalogo
                ADD COLUMN IF NOT EXISTS es_provisional BOOLEAN NOT NULL DEFAULT FALSE
        """))
        db.session.execute(text("""
            ALTER TABLE recepcion_variedad_catalogo
                ADD COLUMN IF NOT EXISTS creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        """))
        db.session.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_recepcion_variedad_provisional
                ON recepcion_variedad_catalogo (es_provisional)
                WHERE es_provisional = TRUE
        """))
        db.session.execute(text("""
            CREATE TABLE IF NOT EXISTS recepcion_variedad_alias (
                id SERIAL PRIMARY KEY,
                alias_nombre VARCHAR(140) NOT NULL,
                variedad_oficial_id INTEGER NOT NULL
                    REFERENCES recepcion_variedad_catalogo(id) ON DELETE CASCADE,
                producto_maestro_nombre VARCHAR(120) NOT NULL DEFAULT '',
                variedad_oficial_nombre VARCHAR(120) NOT NULL DEFAULT '',
                creado_por VARCHAR(120) NOT NULL DEFAULT '',
                creado_en TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                CONSTRAINT uq_recepcion_variedad_alias_nombre UNIQUE (alias_nombre)
            )
        """))
        db.session.execute(text("""
            CREATE INDEX IF NOT EXISTS idx_recepcion_alias_oficial
                ON recepcion_variedad_alias (variedad_oficial_id)
        """))
        db.session.commit()
        _ESQUEMA_ALIAS_VERIFICADO = True
    except Exception:
        db.session.rollback()


def asegurar_semilla_catalogos():
    """
    Inicializa de forma idempotente (solo si las tablas están vacías):
    1. Asegura esquema de variedades provisionales y alias.
    2. Los 11 parámetros de calidad iniciales.
    3. Los Productos Maestros y Variedades desde data/cosechas/MAESTRO_PROS.csv
       (y como respaldo desde cat_variedades_maestro del ERP).
    """
    asegurar_esquema_variedades_alias()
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


def obtener_variedades_provisionales_nombres() -> list[str]:
    """Devuelve lista ordenada de nombres de variedades activas marcadas como provisionales/ensayo."""
    try:
        rows = (
            RecepcionVariedadCatalogo.query
            .filter_by(activo=True, es_provisional=True)
            .order_by(RecepcionVariedadCatalogo.nombre.asc())
            .all()
        )
        return [r.nombre for r in rows]
    except Exception:
        db.session.rollback()
        return []


def obtener_mapa_alias_dinamicos() -> dict[str, dict]:
    """Devuelve mapa {ALIAS_UPPER: {'variedad': OFICIAL, 'producto_maestro': PM}} desde recepcion_variedad_alias."""
    out = {}
    try:
        rows = RecepcionVariedadAlias.query.all()
        for a in rows:
            key = (a.alias_nombre or '').strip().upper()
            v_of = (a.variedad_oficial_nombre or (a.variedad_oficial.nombre if a.variedad_oficial else '')).strip().upper()
            pm_of = (a.producto_maestro_nombre or '').strip().upper()
            if not pm_of and a.variedad_oficial and a.variedad_oficial.producto_maestro:
                pm_of = (a.variedad_oficial.producto_maestro.nombre or '').strip().upper()
            if key and v_of:
                out[key] = {'variedad': v_of, 'producto_maestro': pm_of}
    except Exception:
        db.session.rollback()
    return out


def sincronizar_catalogo_recepcion_con_erp() -> dict:
    """
    Sincroniza variedades oficiales nuevas del plano de cultivo (mrt_estado_cultivo_actual
    y cat_variedades_maestro) hacia recepcion_variedad_catalogo.
    Si una variedad provisional coincide exactamente con una variedad oficial nueva del plano,
    se promueve automáticamente a oficial (es_provisional = False).
    """
    asegurar_semilla_catalogos()
    pares_erp = set()
    for sql_q in (
        """
        SELECT DISTINCT UPPER(TRIM(producto_maestro)) AS pm, UPPER(TRIM(variedad)) AS v
        FROM mrt_estado_cultivo_actual
        WHERE producto_maestro IS NOT NULL AND TRIM(producto_maestro) <> ''
          AND variedad IS NOT NULL AND TRIM(variedad) <> ''
          AND UPPER(TRIM(producto_maestro)) NOT IN ('VACIO', 'ERRADICADO')
          AND UPPER(TRIM(variedad)) NOT IN ('VACIO', 'ERRADICADO', 'SIN VARIEDAD')
        """,
        """
        SELECT DISTINCT UPPER(TRIM(producto_maestro)) AS pm, UPPER(TRIM(variedad)) AS v
        FROM cat_variedades_maestro
        WHERE producto_maestro IS NOT NULL AND TRIM(producto_maestro) <> ''
          AND variedad IS NOT NULL AND TRIM(variedad) <> ''
          AND UPPER(TRIM(producto_maestro)) NOT IN ('VACIO', 'ERRADICADO')
        """,
    ):
        try:
            for r in db.session.execute(text(sql_q)).mappings().all():
                pm, v = (r['pm'] or '').strip(), (r['v'] or '').strip()
                if pm and v:
                    pares_erp.add((pm, v))
        except Exception:
            db.session.rollback()

    if not pares_erp:
        return {'nuevas': 0, 'auto_promovidas': 0}

    pms_exist = {pm.nombre.upper(): pm for pm in RecepcionProductoMaestro.query.all()}
    vars_exist = {
        (v.producto_maestro_id, v.nombre.upper()): v
        for v in RecepcionVariedadCatalogo.query.all()
    }
    alias_exist = {a.alias_nombre.upper() for a in RecepcionVariedadAlias.query.all()}

    nuevas = 0
    auto_promovidas = 0
    for pm_nom, var_nom in sorted(pares_erp):
        # Si ya fue mapeada como alias de otro nombre oficial, no la volvemos a duplicar
        if var_nom in alias_exist:
            continue
        pm_obj = pms_exist.get(pm_nom)
        if not pm_obj:
            pm_obj = RecepcionProductoMaestro(nombre=pm_nom, activo=True)
            db.session.add(pm_obj)
            db.session.flush()
            pms_exist[pm_nom] = pm_obj
        elif not pm_obj.activo:
            pm_obj.activo = True

        key = (pm_obj.id, var_nom)
        v_obj = vars_exist.get(key)
        if not v_obj:
            v_obj = RecepcionVariedadCatalogo(
                producto_maestro_id=pm_obj.id,
                nombre=var_nom,
                activo=True,
                es_provisional=False,
            )
            db.session.add(v_obj)
            vars_exist[key] = v_obj
            nuevas += 1
        elif v_obj.es_provisional and v_obj.activo:
            v_obj.es_provisional = False
            auto_promovidas += 1

    if nuevas or auto_promovidas:
        db.session.commit()

    return {'nuevas': nuevas, 'auto_promovidas': auto_promovidas}


def listar_provisionales_y_alias() -> dict:
    """Lista variedades provisionales activas con sugerencias inteligentes de fusión y alias guardados."""
    provs = (
        RecepcionVariedadCatalogo.query
        .filter_by(activo=True, es_provisional=True)
        .order_by(RecepcionVariedadCatalogo.id.desc())
        .all()
    )
    oficiales = (
        RecepcionVariedadCatalogo.query
        .filter_by(activo=True, es_provisional=False)
        .order_by(RecepcionVariedadCatalogo.nombre.asc())
        .all()
    )

    oficiales_por_pm = {}
    for of in oficiales:
        pm_nom = of.producto_maestro.nombre if of.producto_maestro else ''
        oficiales_por_pm.setdefault(pm_nom, []).append({
            'id': of.id,
            'nombre': of.nombre,
            'producto_maestro': pm_nom,
        })

    # Conteo de evaluaciones históricas por variedad
    uso_map = {}
    try:
        rows_uso = (
            db.session.query(
                func.upper(func.trim(RecepcionEvaluacionVariedad.variedad)),
                func.count(RecepcionEvaluacionVariedad.id),
            )
            .group_by(func.upper(func.trim(RecepcionEvaluacionVariedad.variedad)))
            .all()
        )
        for v_up, cnt in rows_uso:
            if v_up:
                uso_map[v_up] = int(cnt)
    except Exception:
        db.session.rollback()

    provisionales_out = []
    for p in provs:
        pm_nom = p.producto_maestro.nombre if p.producto_maestro else ''
        cands_pm = oficiales_por_pm.get(pm_nom, [])
        nombres_pm = [c['nombre'] for c in cands_pm]
        p_up = p.nombre.upper()

        # Priorizar subcadena directa (ej. KOLSTER LEMON -> KOLSTER LEMON GREEN) y luego difflib
        sugerencias = []
        vistos = set()
        for c in cands_pm:
            cn = c['nombre'].upper()
            if p_up in cn or cn in p_up:
                if cn not in vistos:
                    vistos.add(cn)
                    sugerencias.append(c)
        for m_nom in difflib.get_close_matches(p_up, nombres_pm, n=5, cutoff=0.45):
            if m_nom.upper() not in vistos:
                obj = next((c for c in cands_pm if c['nombre'] == m_nom), None)
                if obj:
                    vistos.add(m_nom.upper())
                    sugerencias.append(obj)

        provisionales_out.append({
            'id': p.id,
            'nombre': p.nombre,
            'producto_maestro': pm_nom,
            'producto_maestro_id': p.producto_maestro_id,
            'creado_en': p.creado_en.strftime('%Y-%m-%d %H:%M') if p.creado_en else '',
            'usos_evaluaciones': uso_map.get(p_up, 0),
            'sugerencias_oficiales': sugerencias[:5],
            'todas_oficiales_pm': cands_pm,
        })

    alias_out = [
        a.to_dict()
        for a in RecepcionVariedadAlias.query.order_by(RecepcionVariedadAlias.id.desc()).all()
    ]
    return {
        'provisionales': provisionales_out,
        'alias': alias_out,
    }
