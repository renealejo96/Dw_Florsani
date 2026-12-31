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
_ULTIMA_MARCA_ESTADO_CULTIVO = None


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
    Retorna ({ 'PRODUCTO_MAESTRO': ['VARIEDAD 1', ...] }, lista_pares) desde PostgreSQL,
    asegurando sincronización ligera automática con el último Estado de Cultivo disponible.
    """
    asegurar_semilla_catalogos()
    sincronizar_catalogo_si_cambio_estado_cultivo()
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


def obtener_ultima_semana_estado_cultivo() -> tuple[str, int]:
    """Devuelve (ultima_semana, max_id) desde crop_state_records para detectar cargas nuevas."""
    try:
        row = db.session.execute(text("""
            SELECT COALESCE(MAX(week), '') AS max_week, COALESCE(MAX(id), 0) AS max_id
            FROM crop_state_records
            WHERE week IS NOT NULL AND TRIM(week) <> ''
        """)).mappings().first()
        if row:
            return str(row['max_week'] or '').strip(), int(row['max_id'] or 0)
    except Exception:
        db.session.rollback()
    return '', 0


def sincronizar_catalogo_si_cambio_estado_cultivo() -> dict:
    """
    Ejecuta sincronizar_catalogo_recepcion_con_erp() automáticamente solo si cambió
    la última semana o el último registro cargado en crop_state_records (o la primera vez).
    """
    global _ULTIMA_MARCA_ESTADO_CULTIVO
    marca = obtener_ultima_semana_estado_cultivo()
    if marca == ('', 0):
        return {'nuevas': 0, 'auto_promovidas': 0, 'semana_estado_cultivo': ''}
    if _ULTIMA_MARCA_ESTADO_CULTIVO == marca:
        return {'nuevas': 0, 'auto_promovidas': 0, 'semana_estado_cultivo': marca[0]}
    res = sincronizar_catalogo_recepcion_con_erp()
    _ULTIMA_MARCA_ESTADO_CULTIVO = marca
    return res


def sincronizar_catalogo_recepcion_con_erp() -> dict:
    """
    Sincroniza variedades oficiales nuevas del último Estado de Cultivo disponible:
      1) crop_state_records (última semana disponible, ej. 2026-52) -> fuente prioritaria
      2) mrt_estado_cultivo_actual (producto_actual / variedad_actual)
      3) cat_variedades_maestro (respaldo histórico canónico)
    Si una variedad provisional coincide exactamente con una variedad oficial nueva del plano,
    se promueve automáticamente a oficial (es_provisional = False).
    """
    asegurar_semilla_catalogos()
    valores_invalidos = {'', 'VACIO', 'ERRADICADO', 'SIN VARIEDAD', 'DISPONIBLE', '-', 'N/A', 'NONE', 'NULL'}
    semana_ec, _ = obtener_ultima_semana_estado_cultivo()

    consultas_fuente = []
    if semana_ec:
        consultas_fuente.append((
            'crop_state_records',
            """
            SELECT DISTINCT UPPER(TRIM(crop_master)) AS pm, UPPER(TRIM(variety)) AS v
            FROM crop_state_records
            WHERE week = :wk
              AND crop_master IS NOT NULL AND TRIM(crop_master) <> ''
              AND variety IS NOT NULL AND TRIM(variety) <> ''
            """,
            {'wk': semana_ec},
        ))
    consultas_fuente.extend([
        (
            'mrt_estado_cultivo_actual',
            """
            SELECT DISTINCT UPPER(TRIM(producto_actual)) AS pm, UPPER(TRIM(variedad_actual)) AS v
            FROM mrt_estado_cultivo_actual
            WHERE producto_actual IS NOT NULL AND TRIM(producto_actual) <> ''
              AND variedad_actual IS NOT NULL AND TRIM(variedad_actual) <> ''
            """,
            {},
        ),
        (
            'cat_variedades_maestro',
            """
            SELECT DISTINCT UPPER(TRIM(producto_maestro)) AS pm, UPPER(TRIM(variedad)) AS v
            FROM cat_variedades_maestro
            WHERE producto_maestro IS NOT NULL AND TRIM(producto_maestro) <> ''
              AND variedad IS NOT NULL AND TRIM(variedad) <> ''
            """,
            {},
        ),
    ])

    # Conservar TODOS los pares (pm, v) presentes en el último Estado de Cultivo (fuente autoritativa).
    # Además registramos `pms_autoritativos_ec[v]` con los PMs exactos de la última semana del Estado
    # de Cultivo para desactivar cualquier asignación vieja/obsoleta en otro PM (evitando duplicados).
    pares_erp = set()
    vars_vistas = set()
    pms_autoritativos_ec = {}
    for fuente, sql_q, params_q in consultas_fuente:
        vars_de_esta_fuente = set()
        try:
            for r in db.session.execute(text(sql_q), params_q).mappings().all():
                pm = (r['pm'] or '').strip().upper()
                v = (r['v'] or '').strip().upper()
                if pm in valores_invalidos or v in valores_invalidos:
                    continue
                if fuente == 'crop_state_records':
                    pms_autoritativos_ec.setdefault(v, set()).add(pm)
                if v not in vars_vistas:
                    pares_erp.add((pm, v))
                    vars_de_esta_fuente.add(v)
        except Exception:
            db.session.rollback()
        vars_vistas.update(vars_de_esta_fuente)
    if not pares_erp:
        return {
            'nuevas': 0,
            'auto_promovidas': 0,
            'reactivadas': 0,
            'reubicadas_pm': 0,
            'semana_estado_cultivo': semana_ec,
        }

    pms_exist = {pm.nombre.upper(): pm for pm in RecepcionProductoMaestro.query.all()}
    vars_exist = {
        (v.producto_maestro_id, v.nombre.upper()): v
        for v in RecepcionVariedadCatalogo.query.all()
    }
    alias_exist = {a.alias_nombre.upper() for a in RecepcionVariedadAlias.query.all()}

    nuevas = 0
    auto_promovidas = 0
    reactivadas = 0
    reubicadas_pm = 0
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
            db.session.flush()
            vars_exist[key] = v_obj
            nuevas += 1
        else:
            if not v_obj.activo:
                v_obj.activo = True
                v_obj.es_provisional = False
                reactivadas += 1
            elif v_obj.es_provisional:
                v_obj.es_provisional = False
                auto_promovidas += 1

    # Regla de autoridad: el último Estado de Cultivo es el que manda el Producto Maestro.
    # Si una variedad oficial existe en el Estado de Cultivo actual bajo PM(s) específicos,
    # desactivar cualquier fila vieja/duplicada en otro PM y redirigir sus alias a la fila vigente.
    if pms_autoritativos_ec:
        pm_id_a_nombre = {pm.id: pm.nombre.upper() for pm in pms_exist.values()}
        for v_cat in list(vars_exist.values()):
            if not v_cat.activo or v_cat.es_provisional:
                continue
            v_up = (v_cat.nombre or '').strip().upper()
            pms_validos = pms_autoritativos_ec.get(v_up)
            if not pms_validos:
                continue
            pm_actual_nom = pm_id_a_nombre.get(v_cat.producto_maestro_id, '')
            if pm_actual_nom and pm_actual_nom not in pms_validos:
                pm_dest_nom = sorted(pms_validos)[0]
                pm_dest_obj = pms_exist.get(pm_dest_nom)
                v_vigente = vars_exist.get((pm_dest_obj.id, v_up)) if pm_dest_obj else None
                if v_vigente and v_vigente.activo and v_vigente.id != v_cat.id:
                    aliases_viejos = RecepcionVariedadAlias.query.filter_by(variedad_oficial_id=v_cat.id).all()
                    for al in aliases_viejos:
                        al.variedad_oficial_id = v_vigente.id
                        al.producto_maestro_nombre = pm_dest_nom
                        al.variedad_oficial_nombre = v_vigente.nombre
                    v_cat.activo = False
                    reubicadas_pm += 1

    if nuevas or auto_promovidas or reactivadas or reubicadas_pm:
        db.session.commit()

    return {
        'nuevas': nuevas,
        'auto_promovidas': auto_promovidas,
        'reactivadas': reactivadas,
        'reubicadas_pm': reubicadas_pm,
        'semana_estado_cultivo': semana_ec,
    }


def _tokens_variedad(nombre: str) -> set[str]:
    limpio = ''.join(ch if ch.isalnum() else ' ' for ch in (nombre or '').upper())
    ignorar = {'KOLSTER', 'MAGICAL', 'COD', 'VAR', 'ENSAYO', 'DE', 'LA', 'EL'}
    return {t for t in limpio.split() if len(t) >= 3 and t not in ignorar}


def listar_provisionales_y_alias() -> dict:
    """Lista variedades provisionales activas con sugerencias inteligentes multi-PM,
    el catálogo oficial completo de todos los Productos Maestros y alias guardados."""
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
    todas_oficiales_flat = []
    for of in oficiales:
        pm_nom = of.producto_maestro.nombre if of.producto_maestro else ''
        item_of = {
            'id': of.id,
            'nombre': of.nombre,
            'producto_maestro': pm_nom,
        }
        oficiales_por_pm.setdefault(pm_nom, []).append(item_of)
        todas_oficiales_flat.append(item_of)

    oficiales_por_pm_ordenado = {pm: oficiales_por_pm[pm] for pm in sorted(oficiales_por_pm.keys())}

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

    mapa_nombre_a_objs = {}
    for item_of in todas_oficiales_flat:
        mapa_nombre_a_objs.setdefault(item_of['nombre'].upper(), []).append(item_of)
    todos_nombres_oficiales = list(mapa_nombre_a_objs.keys())

    provisionales_out = []
    for p in provs:
        pm_nom = p.producto_maestro.nombre if p.producto_maestro else ''
        cands_pm = oficiales_por_pm_ordenado.get(pm_nom, [])
        p_up = p.nombre.upper()
        p_tokens = _tokens_variedad(p_up)

        # Buscar sugerencias inteligentes en TODOS los Productos Maestros (incluyendo PROD.NUEVOS y HYPERICUM):
        # 1) Subcadena directa (ej. KOLSTER CANDY -> CANDY)
        # 2) Tokens compartidos (ej. CREAM REVIVAL -> GREEN REVIVAL en PROD.NUEVOS)
        # 3) Similitud difflib (ej. KOLSTER FIRE FAME -> FIRE FLAME)
        puntuados = []
        for c in todas_oficiales_flat:
            cn = c['nombre'].upper()
            score = 0.0
            if p_up == cn:
                score = 1.0
            elif p_up in cn or cn in p_up:
                score = 0.88
            else:
                c_tokens = _tokens_variedad(cn)
                comunes = p_tokens & c_tokens
                if comunes:
                    score = max(score, 0.72 + 0.15 * (len(comunes) / max(1, len(p_tokens | c_tokens))))
                ratio_full = difflib.SequenceMatcher(None, p_up, cn).ratio()
                # Comparar también sin prefijo KOLSTER / MAGICAL
                p_sin_pref = ' '.join(sorted(p_tokens)) if p_tokens else p_up
                c_sin_pref = ' '.join(sorted(c_tokens)) if c_tokens else cn
                ratio_clean = difflib.SequenceMatcher(None, p_sin_pref, c_sin_pref).ratio() if (p_sin_pref and c_sin_pref) else 0.0
                score = max(score, ratio_full, ratio_clean * 0.95)
            if score >= 0.50:
                bonus_mismo_pm = 0.03 if c['producto_maestro'] == pm_nom else 0.0
                puntuados.append((score + bonus_mismo_pm, c))

        puntuados.sort(key=lambda x: (-x[0], x[1]['nombre']))
        sugerencias = []
        vistos_ids = set()
        for _, c in puntuados:
            if c['id'] not in vistos_ids:
                vistos_ids.add(c['id'])
                sugerencias.append(c)
            if len(sugerencias) >= 6:
                break

        # Fallback difflib si no hubo coincidencias >= 0.50
        if not sugerencias:
            for m_nom in difflib.get_close_matches(p_up, todos_nombres_oficiales, n=5, cutoff=0.40):
                for obj in mapa_nombre_a_objs.get(m_nom, []):
                    if obj['id'] not in vistos_ids:
                        vistos_ids.add(obj['id'])
                        sugerencias.append(obj)

        provisionales_out.append({
            'id': p.id,
            'nombre': p.nombre,
            'producto_maestro': pm_nom,
            'producto_maestro_id': p.producto_maestro_id,
            'creado_en': p.creado_en.strftime('%Y-%m-%d %H:%M') if p.creado_en else '',
            'usos_evaluaciones': uso_map.get(p_up, 0),
            'sugerencias_oficiales': sugerencias[:6],
            'todas_oficiales_pm': cands_pm,
        })

    alias_out = [
        a.to_dict()
        for a in RecepcionVariedadAlias.query.order_by(RecepcionVariedadAlias.id.desc()).all()
    ]
    semana_ec, _ = obtener_ultima_semana_estado_cultivo()
    return {
        'provisionales': provisionales_out,
        'alias': alias_out,
        'oficiales_por_pm': oficiales_por_pm_ordenado,
        'semana_estado_cultivo': semana_ec,
    }
