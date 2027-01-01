"""
Blueprint Flask: Módulo de Recepción y Calidad de Planta (/recepcion-planta)
Migrado 1:1 desde el proyecto Django calidad_planta al ERP agrícola Dw_Florsani.
"""

import base64
import datetime
import json
import os
import re
import uuid
from pathlib import Path
from flask import (
    Blueprint,
    Response,
    current_app,
    jsonify,
    render_template,
    request,
    send_from_directory,
    session,
)
from sqlalchemy import func, text
from sqlalchemy.orm import selectinload
from werkzeug.utils import secure_filename

from app.extensions import db
from app.modules.auth.routes import (
    construir_menu_erp_usuario,
    login_required,
    permission_required,
    resolver_ruta_erp_con_menu,
)
from app.shared.audit import record_audit
from app.shared.models import User
from app.shared.utils import get_local_now

from app.modules.recepcion_planta.models import (
    RecepcionCalificacionParametro,
    RecepcionEvaluacionVariedad,
    RecepcionFotoEvidencia,
    RecepcionGuia,
    RecepcionParametroCatalogo,
    RecepcionPerfilUsuario,
    RecepcionProductoMaestro,
    RecepcionSemanaCerrada,
    RecepcionVariedadAlias,
    RecepcionVariedadCatalogo,
    calcular_semana_comercial,
    fecha_actual_local,
    slugify_text,
)
from app.modules.recepcion_planta.services.catalog_service import (
    asegurar_semilla_catalogos,
    cargar_maestro_pros,
    cargar_responsables,
    guardar_en_csv_maestro,
    listar_provisionales_y_alias,
    obtener_mapa_alias_dinamicos,
    obtener_parametros_activos,
    obtener_variedades_provisionales_nombres,
    sincronizar_catalogo_recepcion_con_erp,
)
from app.modules.recepcion_planta.services.excel_service import (
    generar_csv_recepciones,
    generar_excel_recepciones,
)
from app.modules.recepcion_planta.services.ocr_service import escanear_guia_manuscrita

recepcion_planta_bp = Blueprint('recepcion_planta', __name__)


# ==============================================================================
# UTILIDADES INTERNAS
# ==============================================================================
_TABLA_SEMANAS_CERRADAS_OK = False


def _asegurar_tabla_semanas_cerradas():
    global _TABLA_SEMANAS_CERRADAS_OK
    if _TABLA_SEMANAS_CERRADAS_OK:
        return
    try:
        db.session.execute(
            text(
                """
                CREATE TABLE IF NOT EXISTS recepcion_semana_cerrada (
                    semana VARCHAR(10) PRIMARY KEY,
                    cerrado_por VARCHAR(120) NOT NULL DEFAULT '',
                    cerrado_en TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
        )
        db.session.commit()
        _TABLA_SEMANAS_CERRADAS_OK = True
    except Exception:
        db.session.rollback()


def _obtener_semanas_cerradas() -> list[str]:
    _asegurar_tabla_semanas_cerradas()
    try:
        return sorted(
            [str(r.semana).strip() for r in RecepcionSemanaCerrada.query.all() if r.semana]
        )
    except Exception:
        db.session.rollback()
        return []


def _esta_semana_cerrada(semana: str) -> bool:
    s = str(semana or '').strip()
    if not s:
        return False
    _asegurar_tabla_semanas_cerradas()
    try:
        return db.session.get(RecepcionSemanaCerrada, s) is not None
    except Exception:
        db.session.rollback()
        return False


def _get_media_root() -> Path:
    root = Path(current_app.config['UPLOAD_FOLDER']) / 'recepcion_evidencias'
    root.mkdir(parents=True, exist_ok=True)
    return root


def _save_evidence_bytes(rel_dir: str, filename: str, content: bytes) -> str:
    root = _get_media_root()
    target_dir = root / rel_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    safe_name = secure_filename(filename) or f'evidencia_{uuid.uuid4().hex[:8]}.jpg'
    target_path = target_dir / safe_name
    with open(target_path, 'wb') as f:
        f.write(content)
    return f'{rel_dir}/{safe_name}'.replace('\\', '/')


def _delete_evidence_file(rel_path: str):
    if not rel_path:
        return
    try:
        clean = rel_path.lstrip('/')
        if clean.startswith('recepcion-planta/media/'):
            clean = clean[len('recepcion-planta/media/'):]
        full_path = _get_media_root() / clean
        if full_path.exists() and full_path.is_file():
            full_path.unlink()
    except OSError:
        pass


def _get_current_user():
    uid = session.get('user_id')
    if not uid:
        return None
    return db.session.get(User, uid)


def obtener_nombre_responsable(user) -> str:
    if not user:
        return ''
    return (user.full_name or user.username or '').strip()


def obtener_rol_usuario(user) -> str:
    """
    Retorna el perfil operativo del módulo basado en los permisos granulares del ERP:
    - ADMIN: Administrador General (todo + pestaña Admin)
    - AMBOS: Usuario con acceso tanto a Recepción (Descargue) como a Revisión Calidad
    - DESCARGUE: Usuario con permiso exclusivo 'recepcion_planta' (Facturas + Conteo Físico + Reportes)
    - CALIDAD: Usuario con permiso exclusivo 'calidad_planta' (Revisión Calidad 1-2-3 + Reportes)
    """
    if not user:
        return 'CALIDAD'
    if user.role == 'ADMIN':
        return 'ADMIN'

    tiene_rec = user.has_permission('recepcion_planta')
    tiene_cal = user.has_permission('calidad_planta')
    if tiene_rec and tiene_cal:
        return 'AMBOS'
    if tiene_rec and not tiene_cal:
        return 'DESCARGUE'
    if tiene_cal and not tiene_rec:
        return 'CALIDAD'

    perfil = RecepcionPerfilUsuario.query.filter_by(user_id=user.id).first()
    if perfil and perfil.rol in ('ADMIN', 'DESCARGUE', 'CALIDAD'):
        return perfil.rol
    return 'CALIDAD'


def verificar_es_admin(user) -> bool:
    if not user:
        return False
    if user.role == 'ADMIN':
        return True
    return obtener_rol_usuario(user) == 'ADMIN'


def generar_siguiente_codigo_guia(fecha: datetime.date = None) -> str:
    if not fecha:
        fecha = fecha_actual_local()
    semana = calcular_semana_comercial(fecha)
    prefijo = f'REC-{semana}-'
    ultimo = (
        RecepcionGuia.query
        .filter(RecepcionGuia.codigo_guia.like(f'{prefijo}%'))
        .order_by(RecepcionGuia.id.desc())
        .first()
    )
    if ultimo:
        try:
            secuencia = int(ultimo.codigo_guia.split('-')[-1]) + 1
        except ValueError:
            secuencia = RecepcionGuia.query.count() + 1
    else:
        secuencia = 1
    return f'{prefijo}{secuencia:03d}'


def parsear_fecha(fecha_str: str) -> datetime.date:
    if fecha_str:
        try:
            return datetime.date.fromisoformat(fecha_str.strip())
        except ValueError:
            pass
    return fecha_actual_local()


def serializar_recepcion(guia: RecepcionGuia) -> dict:
    variedades_list = []
    for v in guia.variedades:
        params_list = [
            {
                'codigo': p.codigo_parametro,
                'nombre': p.nombre_parametro,
                'puntaje': p.puntaje,
                'observacion': p.observacion or '',
                'plantas_afectadas': p.plantas_afectadas,
                'porcentaje_afectacion': p.porcentaje_afectacion,
                'foto_url': p.foto_url,
            }
            for p in v.parametros
        ]
        try:
            lotes_parsed = json.loads(v.detalle_lotes_json or '[]')
        except ValueError:
            lotes_parsed = []

        variedades_list.append({
            'id': v.id,
            'variedad': v.variedad,
            'tipo_contenedor': v.tipo_contenedor,
            'plantas_factura': v.plantas_factura if v.plantas_factura is not None else v.plantas_recibidas,
            'plantas_recibidas': v.plantas_recibidas,
            'diferencia_plantas': v.plantas_recibidas - (v.plantas_factura if v.plantas_factura is not None else v.plantas_recibidas),
            'contenedores_factura': v.contenedores_factura if v.contenedores_factura is not None else v.contenedores_recibidos,
            'contenedores_recibidos': v.contenedores_recibidos,
            'diferencia_contenedores': v.contenedores_recibidos - (v.contenedores_factura if v.contenedores_factura is not None else v.contenedores_recibidos),
            'lotes': lotes_parsed,
            'plantas_por_contenedor': v.plantas_por_contenedor,
            'muestreo_diez_porciento_exacto': v.muestreo_diez_porciento_exacto,
            'contenedores_a_revisar': v.contenedores_a_revisar,
            'plantas_por_contenedor_muestreo': v.plantas_por_contenedor_muestreo,
            'plantas_inicio': v.plantas_inicio,
            'plantas_medio': v.plantas_medio,
            'plantas_final': v.plantas_final,
            'total_plantas_a_revisar': v.total_plantas_a_revisar,
            'suma_puntos': v.suma_puntos,
            'maximo_puntos': v.maximo_puntos,
            'calificacion_variedad': v.calificacion_variedad,
            'porcentaje_calidad': v.porcentaje_calidad,
            'estado_calidad': v.estado_calidad,
            'alerta_empaque': bool(v.alerta_empaque),
            'observacion_general_variedad': v.observacion_general_variedad or '',
            'parametros': params_list,
        })

    fecha_val = guia.fecha_recepcion
    if isinstance(fecha_val, datetime.datetime):
        fecha_val = fecha_val.date()

    fotos_list = [f.to_dict() for f in guia.fotos]

    return {
        'id': guia.id,
        'codigo_guia': guia.codigo_guia,
        'numero_factura': guia.numero_factura or '',
        'fecha_factura': guia.fecha_factura or '',
        'fecha_recepcion': fecha_val.strftime('%d/%m/%Y') if fecha_val else '',
        'fecha_iso': fecha_val.isoformat() if fecha_val else '',
        'semana': guia.semana or calcular_semana_comercial(fecha_val),
        'responsable': guia.responsable,
        'responsable_descargue': guia.responsable_descargue or '',
        'creado_en': guia.creado_en.strftime('%d/%m/%Y %H:%M') if guia.creado_en else '',
        'tiene_novedades_descargue': bool(guia.tiene_novedades_descargue),
        'observaciones_descargue': guia.observaciones_descargue or '',
        'producto_maestro': guia.producto_maestro,
        'estado_flujo': guia.estado_flujo,
        'observaciones_generales': guia.observaciones_generales or '',
        'total_variedades_evaluadas': guia.total_variedades_evaluadas,
        'total_plantas_recibidas': guia.total_plantas_recibidas,
        'total_contenedores_recibidos': guia.total_contenedores_recibidos,
        'total_contenedores_muestreados': guia.total_contenedores_muestreados,
        'total_plantas_muestreadas': guia.total_plantas_muestreadas,
        'calificacion_producto_maestro': guia.calificacion_producto_maestro,
        'calificacion_ponderada_maestro': guia.calificacion_ponderada_maestro,
        'porcentaje_calidad_maestro': guia.porcentaje_calidad_maestro,
        'estado_calidad_maestro': guia.estado_calidad_maestro,
        'alerta_empaque_critica': bool(guia.alerta_empaque_critica),
        'variedades': variedades_list,
        'fotos': fotos_list,
    }


# ==============================================================================
# VISTA PRINCIPAL Y SERVICIO DE MEDIA
# ==============================================================================
def _render_modulo_recepcion(vista_inicial: str = None):
    asegurar_semilla_catalogos()
    user = _get_current_user()

    maestro_dict, _ = cargar_maestro_pros()
    parametros_activos = obtener_parametros_activos()
    todos_parametros = [
        p.to_dict()
        for p in RecepcionParametroCatalogo.query
        .order_by(RecepcionParametroCatalogo.orden.asc(), RecepcionParametroCatalogo.id.asc())
        .all()
    ]

    fecha_hoy = fecha_actual_local()
    semana_actual = calcular_semana_comercial(fecha_hoy)

    recepciones_qs = (
        RecepcionGuia.query
        .options(
            selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
            selectinload(RecepcionGuia.fotos),
        )
        .order_by(RecepcionGuia.fecha_recepcion.desc(), RecepcionGuia.id.desc())
        .limit(200)
        .all()
    )
    recepciones_serializadas = [serializar_recepcion(r) for r in recepciones_qs]

    responsable_actual = obtener_nombre_responsable(user)
    rol_usuario = obtener_rol_usuario(user)
    es_admin = verificar_es_admin(user)

    # Determinar vista inicial respetando el submódulo clickeado en el sidebar y los permisos
    if vista_inicial == 'calidad' and rol_usuario != 'DESCARGUE':
        vista_default = 'calidad'
    elif vista_inicial == 'facturas' and rol_usuario != 'CALIDAD':
        vista_default = 'facturas'
    elif rol_usuario == 'CALIDAD':
        vista_default = 'calidad'
    else:
        vista_default = 'facturas'

    perfiles_map = {p.user_id: p.rol for p in RecepcionPerfilUsuario.query.all()}
    usuarios_lista = []
    for u in User.query.filter_by(is_active=True).order_by(User.id.asc()).all():
        if u.role == 'ADMIN':
            r_codigo = 'ADMIN'
        elif u.has_permission('recepcion_planta') and not u.has_permission('calidad_planta'):
            r_codigo = 'DESCARGUE'
        elif u.has_permission('calidad_planta') and not u.has_permission('recepcion_planta'):
            r_codigo = 'CALIDAD'
        else:
            r_codigo = perfiles_map.get(u.id, 'CALIDAD')
        r_display = RecepcionPerfilUsuario.ROL_CHOICES.get(r_codigo, r_codigo)
        usuarios_lista.append({
            'id': u.id,
            'username': u.username,
            'nombre_completo': u.full_name or u.username,
            'es_admin': bool(u.role == 'ADMIN' or r_codigo == 'ADMIN'),
            'rol': r_codigo,
            'rol_display': r_display,
        })

    puede_volver_erp = bool(
        user and (
            user.role in ('ADMIN', 'AGRONOMO')
            or any(p not in ('recepcion_planta', 'calidad_planta') for p in (user.permissions or []))
        )
    )
    menu_erp_grupos = construir_menu_erp_usuario(user) if puede_volver_erp else []
    url_volver_erp = (
        resolver_ruta_erp_con_menu(user, excluir_perms={'recepcion_planta', 'calidad_planta'})
        if puede_volver_erp else ''
    )

    puede_recepcion = bool(user and (user.role == 'ADMIN' or user.has_permission('recepcion_planta')))
    puede_calidad = bool(user and (user.role == 'ADMIN' or user.has_permission('calidad_planta')))

    return render_template(
        'recepcion_planta/index.html',
        productos_maestros=list(maestro_dict.keys()),
        maestro_variedades_json=json.dumps(maestro_dict, ensure_ascii=False),
        variedades_provisionales_json=json.dumps(obtener_variedades_provisionales_nombres(), ensure_ascii=False),
        responsable_actual=responsable_actual,
        rol_usuario=rol_usuario,
        vista_inicial=vista_default,
        es_admin=es_admin,
        puede_recepcion=puede_recepcion,
        puede_calidad=puede_calidad,
        puede_volver_erp=puede_volver_erp,
        menu_erp_grupos=menu_erp_grupos,
        url_volver_erp=url_volver_erp,
        usuarios_json=json.dumps(usuarios_lista, ensure_ascii=False),
        parametros=parametros_activos,
        parametros_json=json.dumps(parametros_activos, ensure_ascii=False),
        todos_parametros_json=json.dumps(todos_parametros, ensure_ascii=False),
        fecha_hoy_iso=fecha_hoy.isoformat(),
        semana_actual=semana_actual,
        siguiente_guia=generar_siguiente_codigo_guia(fecha_hoy),
        recepciones=recepciones_qs,
        recepciones_json=json.dumps(recepciones_serializadas, ensure_ascii=False),
        semanas_cerradas_json=json.dumps(_obtener_semanas_cerradas(), ensure_ascii=False),
        total_guias=RecepcionGuia.query.count(),
    )


@recepcion_planta_bp.route('/', strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def index():
    return _render_modulo_recepcion(vista_inicial=None)


@recepcion_planta_bp.route('/recepcion', strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def recepcion():
    return _render_modulo_recepcion(vista_inicial='facturas')


@recepcion_planta_bp.route('/calidad', strict_slashes=False)
@login_required
@permission_required('calidad_planta')
def calidad():
    return _render_modulo_recepcion(vista_inicial='calidad')


@recepcion_planta_bp.route('/media/<path:filename>')
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def servir_media(filename):
    return send_from_directory(str(_get_media_root()), filename)


# ==============================================================================
# API CATÁLOGO Y RECEPCIONES
# ==============================================================================
@recepcion_planta_bp.route('/api/catalogo/', methods=['GET'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_catalogo():
    maestro_dict, _ = cargar_maestro_pros()
    producto_filtro = (request.args.get('producto_maestro') or '').strip()

    if producto_filtro:
        variedades = maestro_dict.get(producto_filtro, [])
        return jsonify({
            'producto_maestro': producto_filtro,
            'total_variedades': len(variedades),
            'variedades': variedades,
        })

    return jsonify({
        'productos_maestros': maestro_dict,
        'variedades_provisionales': obtener_variedades_provisionales_nombres(),
        'responsables': cargar_responsables(),
        'parametros': obtener_parametros_activos(),
    })


@recepcion_planta_bp.route('/api/variedades/crear-provisional/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_crear_variedad_provisional():
    """Crea una variedad de ensayo/provisional directo desde el escaneo IA sin bloquear la recepción."""
    asegurar_semilla_catalogos()
    data = request.get_json(silent=True) or {}
    nombre_pm = (data.get('producto_maestro') or '').strip().upper()
    nombre_var = (data.get('variedad') or '').strip().upper()

    if not nombre_pm:
        return jsonify({'ok': False, 'error': 'Selecciona el Producto Maestro para la variedad provisional.'}), 400
    if not nombre_var or len(nombre_var) < 2:
        return jsonify({'ok': False, 'error': 'Escribe un nombre válido para la variedad provisional.'}), 400

    # Si ese nombre ya existe como ALIAS oficial, devolver directo la variedad oficial
    alias_map = obtener_mapa_alias_dinamicos()
    if nombre_var in alias_map:
        hit = alias_map[nombre_var]
        maestro_dict, _ = cargar_maestro_pros()
        return jsonify({
            'ok': True,
            'ya_mapeada_por_alias': True,
            'variedad': hit['variedad'],
            'producto_maestro': hit['producto_maestro'] or nombre_pm,
            'es_provisional': False,
            'mensaje': f"'{nombre_var}' ya está mapeada como alias de '{hit['variedad']}' ({hit['producto_maestro']}).",
            'maestro_variedades': maestro_dict,
            'variedades_provisionales': obtener_variedades_provisionales_nombres(),
        })

    pm_obj = RecepcionProductoMaestro.query.filter_by(nombre=nombre_pm).first()
    if not pm_obj:
        pm_obj = RecepcionProductoMaestro(nombre=nombre_pm, activo=True)
        db.session.add(pm_obj)
        db.session.flush()
    else:
        pm_obj.activo = True

    v_obj = RecepcionVariedadCatalogo.query.filter_by(
        producto_maestro_id=pm_obj.id,
        nombre=nombre_var,
    ).first()
    if not v_obj:
        v_obj = RecepcionVariedadCatalogo(
            producto_maestro_id=pm_obj.id,
            nombre=nombre_var,
            activo=True,
            es_provisional=True,
        )
        db.session.add(v_obj)
        es_prov_final = True
        msg = f"🧪 Variedad provisional '{nombre_var}' creada en {nombre_pm} (pendiente de oficializar con el plano)."
    else:
        v_obj.activo = True
        es_prov_final = bool(v_obj.es_provisional)
        msg = (
            f"🧪 Variedad provisional '{nombre_var}' ya estaba activa en {nombre_pm}."
            if es_prov_final
            else f"✅ '{nombre_var}' ya existe como variedad oficial en {nombre_pm}."
        )

    db.session.commit()
    maestro_dict, _ = cargar_maestro_pros()
    return jsonify({
        'ok': True,
        'ya_mapeada_por_alias': False,
        'variedad': v_obj.nombre,
        'producto_maestro': pm_obj.nombre,
        'es_provisional': es_prov_final,
        'mensaje': msg,
        'maestro_variedades': maestro_dict,
        'variedades_provisionales': obtener_variedades_provisionales_nombres(),
    })


@recepcion_planta_bp.route('/api/admin/provisionales/', methods=['GET'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_admin_listar_provisionales():
    if not verificar_es_admin(_get_current_user()):
        return jsonify({'ok': False, 'error': 'Solo el Administrador puede gestionar variedades provisionales y alias.'}), 403
    # Sincronizar siempre con el último Estado de Cultivo disponible (crop_state_records / mrt / cat_variedades_maestro)
    # para que en el selector aparezcan de inmediato todas las variedades nuevas (HYPERICUM, PROD.NUEVOS, etc.).
    sync_info = sincronizar_catalogo_recepcion_con_erp()
    data = listar_provisionales_y_alias()
    maestro_dict, _ = cargar_maestro_pros()
    return jsonify({
        'ok': True,
        'provisionales': data['provisionales'],
        'alias': data['alias'],
        'oficiales_por_pm': data.get('oficiales_por_pm') or {},
        'semana_estado_cultivo': data.get('semana_estado_cultivo') or sync_info.get('semana_estado_cultivo') or '',
        'sincronizacion': sync_info,
        'maestro_variedades': maestro_dict,
        'variedades_provisionales': obtener_variedades_provisionales_nombres(),
    })


def _migrar_evaluaciones_variedad_a_pm(nombre_origen: str, nombre_destino: str, pm_destino: str):
    """
    Migra todas las evaluaciones históricas de `nombre_origen` hacia `nombre_destino` y `pm_destino`.
    Si la guía padre pertenece a otro Producto Maestro, mueve la evaluación a la guía hermana del PM destino
    (consolidando lotes si ya existía esa variedad ahí), recalcula consolidados y elimina guías que queden vacías.
    Retorna (migradas, guias_movidas_pm, ids_actualizados, ids_eliminados).
    """
    nom_orig_up = (nombre_origen or '').strip().upper()
    nom_dest_clean = (nombre_destino or '').strip().upper()
    pm_dest_up = (pm_destino or '').strip().upper()

    evals_afectadas = (
        RecepcionEvaluacionVariedad.query
        .filter(func.upper(func.trim(RecepcionEvaluacionVariedad.variedad)) == nom_orig_up)
        .all()
    )
    migradas = 0
    guias_movidas_pm = 0
    guias_a_recalcular = set()
    guias_posibles_vacias = set()

    for ev in evals_afectadas:
        g_orig = db.session.get(RecepcionGuia, ev.recepcion_id)
        ev.variedad = nom_dest_clean
        migradas += 1

        if g_orig:
            guias_a_recalcular.add(g_orig.id)
            pm_g_orig = (g_orig.producto_maestro or '').strip().upper()
            if pm_dest_up and pm_g_orig != pm_dest_up:
                q_dest = RecepcionGuia.query.filter(
                    RecepcionGuia.id != g_orig.id,
                    func.upper(func.trim(RecepcionGuia.producto_maestro)) == pm_dest_up,
                    RecepcionGuia.semana == g_orig.semana,
                )
                if (g_orig.numero_factura or '').strip():
                    q_dest = q_dest.filter(
                        func.upper(func.trim(RecepcionGuia.numero_factura)) == g_orig.numero_factura.strip().upper()
                    )
                else:
                    q_dest = q_dest.filter(RecepcionGuia.fecha_recepcion == g_orig.fecha_recepcion)
                g_dest = q_dest.first()

                vars_en_orig = RecepcionEvaluacionVariedad.query.filter_by(recepcion_id=g_orig.id).count()
                if g_dest:
                    ev_exist_dest = (
                        RecepcionEvaluacionVariedad.query
                        .filter(
                            RecepcionEvaluacionVariedad.recepcion_id == g_dest.id,
                            func.upper(func.trim(RecepcionEvaluacionVariedad.variedad)) == nom_dest_clean,
                        )
                        .first()
                    )
                    if ev_exist_dest and ev_exist_dest.id != ev.id:
                        try:
                            lotes_a = json.loads(ev_exist_dest.detalle_lotes_json or '[]')
                        except ValueError:
                            lotes_a = []
                        try:
                            lotes_b = json.loads(ev.detalle_lotes_json or '[]')
                        except ValueError:
                            lotes_b = []
                        ev_exist_dest.detalle_lotes_json = json.dumps(lotes_a + lotes_b, ensure_ascii=False)
                        ev_exist_dest.plantas_factura = int(ev_exist_dest.plantas_factura or 0) + int(ev.plantas_factura or 0)
                        ev_exist_dest.plantas_recibidas = int(ev_exist_dest.plantas_recibidas or 0) + int(ev.plantas_recibidas or 0)
                        ev_exist_dest.contenedores_factura = int(ev_exist_dest.contenedores_factura or 0) + int(ev.contenedores_factura or 0)
                        ev_exist_dest.contenedores_recibidos = int(ev_exist_dest.contenedores_recibidos or 0) + int(ev.contenedores_recibidos or 0)
                        ev_exist_dest.calcular_muestreo()
                        db.session.delete(ev)
                    else:
                        ev.recepcion_id = g_dest.id
                    guias_a_recalcular.add(g_dest.id)
                    guias_posibles_vacias.add(g_orig.id)
                    guias_movidas_pm += 1
                elif vars_en_orig <= 1:
                    g_orig.producto_maestro = pm_dest_up
                    guias_movidas_pm += 1
                else:
                    cod_base = f"{g_orig.codigo_guia}-{pm_dest_up[:3]}"
                    cod_nuevo = cod_base
                    suf_i = 1
                    while RecepcionGuia.query.filter_by(codigo_guia=cod_nuevo).first():
                        suf_i += 1
                        cod_nuevo = f"{cod_base}-{suf_i:02d}"
                    g_dest = RecepcionGuia(
                        codigo_guia=cod_nuevo,
                        numero_factura=g_orig.numero_factura,
                        fecha_factura=g_orig.fecha_factura,
                        fecha_recepcion=g_orig.fecha_recepcion,
                        semana=g_orig.semana,
                        usuario_id=g_orig.usuario_id,
                        responsable=g_orig.responsable,
                        responsable_descargue=g_orig.responsable_descargue,
                        producto_maestro=pm_dest_up,
                        modulo_destino=g_orig.modulo_destino,
                        tiene_novedades_descargue=g_orig.tiene_novedades_descargue,
                        observaciones_descargue=g_orig.observaciones_descargue,
                        observaciones_generales=g_orig.observaciones_generales,
                        estado_flujo=g_orig.estado_flujo,
                    )
                    db.session.add(g_dest)
                    db.session.flush()
                    ev.recepcion_id = g_dest.id
                    guias_a_recalcular.add(g_dest.id)
                    guias_movidas_pm += 1

    fotos_afectadas = (
        RecepcionFotoEvidencia.query
        .filter(func.upper(func.trim(RecepcionFotoEvidencia.variedad)) == nom_orig_up)
        .all()
    )
    for ft in fotos_afectadas:
        ft.variedad = nom_dest_clean

    db.session.flush()
    ids_actualizados = []
    ids_eliminados = []
    for gid in list(guias_a_recalcular):
        g_obj = db.session.get(RecepcionGuia, gid)
        if not g_obj:
            continue
        db.session.refresh(g_obj)
        if gid in guias_posibles_vacias and not g_obj.variedades:
            db.session.delete(g_obj)
            ids_eliminados.append(gid)
        elif g_obj.variedades:
            g_obj.recalcular_consolidado()
            ids_actualizados.append(gid)

    return migradas, guias_movidas_pm, ids_actualizados, ids_eliminados


@recepcion_planta_bp.route('/api/admin/provisionales/editar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_admin_editar_provisional():
    """Permite al Admin (o al personal de Recepción mientras la variedad siga siendo provisional/ensayo)
    corregir el nombre y/o reasignar el Producto Maestro de una variedad provisional
    (ej. H-20-14-7 -> H20-14-7 o pasar códigos nuevos de HYPERICUM a PROD.NUEVOS),
    moviendo automáticamente sus evaluaciones históricas y eliminando tarjetas vacías resultantes."""
    user = _get_current_user()
    es_admin = verificar_es_admin(user)
    if not es_admin and not user.has_permission('recepcion_planta'):
        return jsonify({'ok': False, 'error': 'Solo Recepción o el Administrador puede editar variedades provisionales.'}), 403

    data = request.get_json(silent=True) or {}
    prov_id = data.get('provisional_id')
    prov_nombre = (data.get('provisional_nombre') or '').strip().upper()
    prov = db.session.get(RecepcionVariedadCatalogo, int(prov_id)) if prov_id else None
    if not prov and prov_nombre:
        prov = (
            RecepcionVariedadCatalogo.query
            .filter(
                func.upper(func.trim(RecepcionVariedadCatalogo.nombre)) == prov_nombre,
                RecepcionVariedadCatalogo.activo == True,
            )
            .order_by(RecepcionVariedadCatalogo.es_provisional.desc(), RecepcionVariedadCatalogo.id.desc())
            .first()
        )
    if not prov:
        return jsonify({'ok': False, 'error': 'Variedad provisional no encontrada.'}), 404
    if not es_admin and not prov.es_provisional:
        return jsonify({'ok': False, 'error': 'Solo el Administrador puede editar una variedad ya oficializada.'}), 403

    pm_orig_nom = (prov.producto_maestro.nombre if prov.producto_maestro else '').strip().upper()
    nom_orig = (prov.nombre or '').strip().upper()

    nuevo_nombre = (data.get('nuevo_nombre') or nom_orig).strip().upper()
    nuevo_pm_nom = (data.get('nuevo_producto_maestro') or pm_orig_nom).strip().upper()

    if not nuevo_nombre or len(nuevo_nombre) < 2:
        return jsonify({'ok': False, 'error': 'Escribe un nombre válido para la variedad.'}), 400
    if not nuevo_pm_nom:
        return jsonify({'ok': False, 'error': 'Selecciona el Producto Maestro destino.'}), 400

    pm_dest_obj = RecepcionProductoMaestro.query.filter(
        func.upper(RecepcionProductoMaestro.nombre) == nuevo_pm_nom
    ).first()
    if not pm_dest_obj:
        pm_dest_obj = RecepcionProductoMaestro(nombre=nuevo_pm_nom, activo=True)
        db.session.add(pm_dest_obj)
        db.session.flush()
    else:
        pm_dest_obj.activo = True

    existente_dest = (
        RecepcionVariedadCatalogo.query
        .filter(
            RecepcionVariedadCatalogo.producto_maestro_id == pm_dest_obj.id,
            func.upper(RecepcionVariedadCatalogo.nombre) == nuevo_nombre,
            RecepcionVariedadCatalogo.id != prov.id,
        )
        .first()
    )
    if existente_dest:
        existente_dest.activo = True
        prov.activo = False
        prov.es_provisional = False
    else:
        prov.nombre = nuevo_nombre
        prov.producto_maestro_id = pm_dest_obj.id
        prov.activo = True

    migradas, guias_movidas_pm, ids_act, ids_elim = _migrar_evaluaciones_variedad_a_pm(
        nom_orig, nuevo_nombre, nuevo_pm_nom
    )

    db.session.commit()

    recs_act = []
    if ids_act:
        guias_ref = (
            RecepcionGuia.query
            .options(
                selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
                selectinload(RecepcionGuia.fotos),
            )
            .filter(RecepcionGuia.id.in_(ids_act))
            .all()
        )
        recs_act = [serializar_recepcion(g) for g in guias_ref]

    res_data = listar_provisionales_y_alias()
    maestro_dict, _ = cargar_maestro_pros()

    detalle_mov = f" · {guias_movidas_pm} guía(s) reubicada(s) a {nuevo_pm_nom}" if guias_movidas_pm > 0 else ""
    detalle_elim = f" · {len(ids_elim)} tarjeta(s) vacía(s) eliminada(s)" if ids_elim else ""
    return jsonify({
        'ok': True,
        'evaluaciones_migradas': migradas,
        'guias_movidas_pm': guias_movidas_pm,
        'ids_eliminados': ids_elim,
        'recepciones_actualizadas': recs_act,
        'mensaje': (
            f"✏️ Actualizado: '{nom_orig}' ({pm_orig_nom}) → '{nuevo_nombre}' ({nuevo_pm_nom}). "
            f"{migradas} registro(s) actualizado(s){detalle_mov}{detalle_elim}."
        ),
        'provisionales': res_data['provisionales'],
        'alias': res_data['alias'],
        'oficiales_por_pm': res_data.get('oficiales_por_pm') or {},
        'semana_estado_cultivo': res_data.get('semana_estado_cultivo') or '',
        'maestro_variedades': maestro_dict,
        'variedades_provisionales': obtener_variedades_provisionales_nombres(),
    })


@recepcion_planta_bp.route('/api/admin/provisionales/oficializar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_admin_oficializar_provisional():
    """Promueve una variedad provisional a oficial o la fusiona con una variedad oficial del plano,
    migrando todo el histórico de evaluaciones y guardando un alias permanente para la IA."""
    user = _get_current_user()
    if not verificar_es_admin(user):
        return jsonify({'ok': False, 'error': 'Solo el Administrador puede oficializar o fusionar variedades.'}), 403

    data = request.get_json(silent=True) or {}
    prov_id = data.get('provisional_id')
    accion = (data.get('accion') or 'fusionar').strip().lower()

    prov = RecepcionVariedadCatalogo.query.get(prov_id)
    if not prov:
        return jsonify({'ok': False, 'error': 'Variedad provisional no encontrada.'}), 404

    pm_prov_nom = prov.producto_maestro.nombre if prov.producto_maestro else ''
    nombre_prov = prov.nombre.strip().upper()
    resp_nom = obtener_nombre_responsable(user)

    if accion == 'promover':
        prov.es_provisional = False
        prov.activo = True
        if pm_prov_nom:
            guardar_en_csv_maestro(pm_prov_nom, prov.nombre)
        db.session.commit()
        res_data = listar_provisionales_y_alias()
        maestro_dict, _ = cargar_maestro_pros()
        return jsonify({
            'ok': True,
            'mensaje': f"✅ '{prov.nombre}' fue oficializada en {pm_prov_nom}.",
            'provisionales': res_data['provisionales'],
            'alias': res_data['alias'],
            'oficiales_por_pm': res_data.get('oficiales_por_pm') or {},
            'semana_estado_cultivo': res_data.get('semana_estado_cultivo') or '',
            'maestro_variedades': maestro_dict,
            'variedades_provisionales': obtener_variedades_provisionales_nombres(),
        })

    # Acción: FUSIONAR (ej. KOLSTER LEMON -> KOLSTER LEMON GREEN)
    oficial_id = data.get('variedad_oficial_id')
    oficial_nombre = (data.get('variedad_oficial_nombre') or '').strip().upper()
    oficial = None
    if oficial_id:
        oficial = RecepcionVariedadCatalogo.query.get(int(oficial_id))
    elif oficial_nombre:
        oficial = (
            RecepcionVariedadCatalogo.query
            .filter(
                RecepcionVariedadCatalogo.producto_maestro_id == prov.producto_maestro_id,
                func.upper(RecepcionVariedadCatalogo.nombre) == oficial_nombre,
            )
            .first()
        )
        if not oficial:
            oficial = RecepcionVariedadCatalogo(
                producto_maestro_id=prov.producto_maestro_id,
                nombre=oficial_nombre,
                activo=True,
                es_provisional=False,
            )
            db.session.add(oficial)
            db.session.flush()
            if pm_prov_nom:
                guardar_en_csv_maestro(pm_prov_nom, oficial.nombre)

    if not oficial or oficial.id == prov.id:
        return jsonify({'ok': False, 'error': 'Selecciona una variedad oficial destino distinta a la provisional.'}), 400

    oficial.activo = True
    oficial.es_provisional = False
    pm_of_nom = oficial.producto_maestro.nombre if oficial.producto_maestro else pm_prov_nom

    # 1. Migrar TODO el histórico de evaluaciones donde decía el nombre provisional
    #    (incluyendo reubicación de Producto Maestro si difiere del original).
    migradas, guias_movidas_pm, ids_act, ids_elim = _migrar_evaluaciones_variedad_a_pm(
        nombre_prov, oficial.nombre, pm_of_nom
    )

    # 2. Guardar o actualizar el Alias permanente para futuras lecturas IA
    alias_obj = RecepcionVariedadAlias.query.filter(
        func.upper(RecepcionVariedadAlias.alias_nombre) == nombre_prov
    ).first()
    if not alias_obj:
        alias_obj = RecepcionVariedadAlias(
            alias_nombre=nombre_prov,
            variedad_oficial_id=oficial.id,
            producto_maestro_nombre=pm_of_nom,
            variedad_oficial_nombre=oficial.nombre,
            creado_por=resp_nom,
        )
        db.session.add(alias_obj)
    else:
        alias_obj.variedad_oficial_id = oficial.id
        alias_obj.producto_maestro_nombre = pm_of_nom
        alias_obj.variedad_oficial_nombre = oficial.nombre
        alias_obj.creado_por = resp_nom

    # 3. Desactivar la provisional para eliminar duplicados en los desplegables
    prov.activo = False
    prov.es_provisional = False

    db.session.commit()

    recs_act = []
    if ids_act:
        guias_ref = (
            RecepcionGuia.query
            .options(
                selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
                selectinload(RecepcionGuia.fotos),
            )
            .filter(RecepcionGuia.id.in_(ids_act))
            .all()
        )
        recs_act = [serializar_recepcion(g) for g in guias_ref]

    res_data = listar_provisionales_y_alias()
    maestro_dict, _ = cargar_maestro_pros()

    extra_pm = f" ({guias_movidas_pm} guía(s) reubicada(s) a {pm_of_nom})" if guias_movidas_pm > 0 else ""
    return jsonify({
        'ok': True,
        'evaluaciones_migradas': migradas,
        'guias_movidas_pm': guias_movidas_pm,
        'ids_eliminados': ids_elim,
        'recepciones_actualizadas': recs_act,
        'mensaje': (
            f"🔗 Fusionado: '{nombre_prov}' → '{oficial.nombre}' ({pm_of_nom}). "
            f"{migradas} registro(s) histórico(s) migrado(s){extra_pm} y alias guardado para futuros escaneos IA."
        ),
        'provisionales': res_data['provisionales'],
        'alias': res_data['alias'],
        'oficiales_por_pm': res_data.get('oficiales_por_pm') or {},
        'semana_estado_cultivo': res_data.get('semana_estado_cultivo') or '',
        'maestro_variedades': maestro_dict,
        'variedades_provisionales': obtener_variedades_provisionales_nombres(),
    })


@recepcion_planta_bp.route('/api/admin/alias/<int:alias_id>/eliminar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_admin_eliminar_alias(alias_id):
    if not verificar_es_admin(_get_current_user()):
        return jsonify({'ok': False, 'error': 'Solo el Administrador puede eliminar alias.'}), 403
    alias_obj = RecepcionVariedadAlias.query.get(alias_id)
    if not alias_obj:
        return jsonify({'ok': False, 'error': 'Alias no encontrado.'}), 404
    nom = alias_obj.alias_nombre
    db.session.delete(alias_obj)
    db.session.commit()
    res_data = listar_provisionales_y_alias()
    return jsonify({
        'ok': True,
        'mensaje': f"Alias '{nom}' eliminado.",
        'provisionales': res_data['provisionales'],
        'alias': res_data['alias'],
        'oficiales_por_pm': res_data.get('oficiales_por_pm') or {},
        'semana_estado_cultivo': res_data.get('semana_estado_cultivo') or '',
    })


@recepcion_planta_bp.route('/api/recepciones/guardar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_guardar_recepcion():
    asegurar_semilla_catalogos()
    payload = request.get_json(silent=True)
    if not isinstance(payload, dict):
        return jsonify({'ok': False, 'error': 'Formato JSON inválido.'}), 400

    user = _get_current_user()
    responsable_usuario = obtener_nombre_responsable(user)
    responsable = (payload.get('responsable') or responsable_usuario or '').strip()
    producto_maestro_fallback = (payload.get('producto_maestro') or '').strip().upper()
    fecha_obj = parsear_fecha(payload.get('fecha_recepcion') or '')
    semana_explicit = (payload.get('semana') or '').strip()
    semana_calc = semana_explicit if (semana_explicit.isdigit() and len(semana_explicit) == 4) else calcular_semana_comercial(fecha_obj)
    codigo_guia_base = (payload.get('codigo_guia') or '').strip() or generar_siguiente_codigo_guia(fecha_obj)
    numero_factura = (payload.get('numero_factura') or '').strip()
    fecha_factura = (payload.get('fecha_factura') or '').strip()
    observaciones_generales = (payload.get('observaciones_generales') or '').strip()
    responsable_descargue = (payload.get('responsable_descargue') or '').strip()
    tiene_novedades_descargue = bool(payload.get('tiene_novedades_descargue', False))
    observaciones_descargue = (payload.get('observaciones_descargue') or '').strip()
    estado_flujo = (payload.get('estado_flujo') or 'COMPLETADA').upper()
    if estado_flujo not in ('EN_CONTEO', 'VALIDADO_DESCARGUE', 'COMPLETADA', 'CERRADA'):
        estado_flujo = 'COMPLETADA'
    modo_edicion_admin = bool(payload.get('modo_edicion_admin', False))
    semana_actual_hoy = calcular_semana_comercial(fecha_actual_local())
    es_admin_req = verificar_es_admin(user)

    # Bloqueo de semana cerrada por el Administrador: impide nuevos escaneos/cargas en esa semana
    if _esta_semana_cerrada(semana_calc) and not (es_admin_req and modo_edicion_admin):
        return jsonify({
            'ok': False,
            'bloqueada': True,
            'error': (
                f"🔒 La Semana {semana_calc} ya fue cerrada por el Administrador. "
                "No se permiten nuevos escaneos ni modificaciones en esta semana."
            ),
        }), 403

    # Separación estricta de permisos por módulo (Recepción vs Calidad)
    # - EN_CONTEO: exclusivo de Recepción/Descargue o Admin.
    # - VALIDADO_DESCARGUE: Recepción/Descargue crea y edita conteos; Calidad PUEDE guardar avance
    #   parcial ("Guardar Avance") sobre una guía existente SIN poder modificar los conteos del descargador.
    puede_editar_conteo_fisico = es_admin_req or user.has_permission('recepcion_planta')
    if not es_admin_req:
        if estado_flujo in ('COMPLETADA', 'CERRADA') and not user.has_permission('calidad_planta'):
            return jsonify({'ok': False, 'error': 'Tu perfil no tiene permiso para calificar o cerrar calidad de planta.'}), 403
        if estado_flujo == 'EN_CONTEO' and not user.has_permission('recepcion_planta'):
            return jsonify({'ok': False, 'error': 'Solo el descargador (Recepción) o Administrador puede modificar el conteo del furgón.'}), 403
        if estado_flujo == 'VALIDADO_DESCARGUE' and not (user.has_permission('recepcion_planta') or user.has_permission('calidad_planta')):
            return jsonify({'ok': False, 'error': 'Tu perfil no tiene permiso para guardar esta recepción.'}), 403
        if estado_flujo == 'VALIDADO_DESCARGUE' and not user.has_permission('recepcion_planta') and not (payload.get('recepcion_id') or payload.get('recepcion_ids_por_pm')):
            return jsonify({'ok': False, 'error': 'Solo el descargador (Recepción) o Administrador puede registrar un nuevo conteo de furgón.'}), 403

    recepcion_id = payload.get('recepcion_id')
    recepcion_ids_por_pm = payload.get('recepcion_ids_por_pm') or {}
    preservar_variedades_previas = bool(payload.get('preservar_variedades_previas', False))
    origen_guardado = (payload.get('origen_guardado') or '').strip().upper()
    es_edicion_guia_o_descargue = origen_guardado in ('EDICION_BORRADOR', 'DESCARGUE') or (
        not origen_guardado and estado_flujo == 'EN_CONTEO'
    )
    es_guardado_calidad = origen_guardado in ('CALIDAD_AVANCE', 'CALIDAD_COMPLETAR') or (
        estado_flujo in ('COMPLETADA', 'CERRADA') and not es_edicion_guia_o_descargue
    )
    variedades_data = payload.get('variedades') or []

    if not responsable:
        return jsonify({'ok': False, 'error': 'No se identificó el Asegurador / Responsable.'}), 400
    if not variedades_data:
        return jsonify({'ok': False, 'error': 'Debe agregar al menos una variedad recibida.'}), 400

    maestro_dict, _ = cargar_maestro_pros()
    mapa_var_a_pm = {}
    for pm_k, lista_v in maestro_dict.items():
        for v_nom in lista_v:
            mapa_var_a_pm[v_nom.upper()] = pm_k.upper()

    grupos_por_pm = {}
    for item in variedades_data:
        nombre_var = (item.get('variedad') or '').strip().upper()
        if not nombre_var:
            continue
        pm_item = (
            (item.get('producto_maestro') or '').strip().upper()
            or mapa_var_a_pm.get(nombre_var, '')
            or producto_maestro_fallback
            or 'GENERAL'
        )
        grupos_por_pm.setdefault(pm_item, []).append(item)

    if not grupos_por_pm:
        return jsonify({'ok': False, 'error': 'Debe confirmar al menos una variedad válida.'}), 400

    parametros_activos = obtener_parametros_activos()
    mapa_nombres_param = {p['codigo']: p['nombre'] for p in parametros_activos}

    guias_guardadas = []
    nuevos_ids_por_pm = dict(recepcion_ids_por_pm)
    orden_estado_flujo = {'EN_CONTEO': 1, 'VALIDADO_DESCARGUE': 2, 'COMPLETADA': 3, 'CERRADA': 4}

    # Respaldar calificaciones existentes en BD de TODAS las guías involucradas antes de modificar nada.
    # Esto permite preservar calificaciones de Calidad al editar una guía/descargue e incluso al renombrar
    # una variedad (aunque cambie de Producto Maestro).
    ids_guias_previas = set()
    if recepcion_id:
        try:
            ids_guias_previas.add(int(recepcion_id))
        except (ValueError, TypeError):
            pass
    for v_id in (recepcion_ids_por_pm or {}).values():
        if v_id:
            try:
                ids_guias_previas.add(int(v_id))
            except (ValueError, TypeError):
                pass

    calificaciones_previas_por_guia = {}
    calificaciones_previas_global = {}
    if ids_guias_previas:
        guias_prev_objs = (
            RecepcionGuia.query
            .options(selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros))
            .filter(RecepcionGuia.id.in_(list(ids_guias_previas)))
            .all()
        )
        for g_prev in guias_prev_objs:
            mapa_g = {}
            for v_prev in g_prev.variedades:
                v_key = (v_prev.variedad or '').strip().upper()
                if not v_key:
                    continue
                params_snap = {}
                tiene_calif_real = False
                for p_prev in v_prev.parametros:
                    pt_prev = int(p_prev.puntaje or 0)
                    obs_prev = (p_prev.observacion or '').strip()
                    pl_af_prev = int(p_prev.plantas_afectadas or 0)
                    foto_prev = (p_prev.foto_path or '').strip()
                    if pt_prev > 0 or pl_af_prev > 0 or bool(obs_prev) or bool(foto_prev):
                        tiene_calif_real = True
                    params_snap[p_prev.codigo_parametro] = {
                        'puntaje': pt_prev,
                        'observacion': obs_prev,
                        'plantas_afectadas': pl_af_prev,
                        'porcentaje_afectacion': float(p_prev.porcentaje_afectacion or 0.0),
                        'foto_path': foto_prev,
                    }
                snap = {
                    'tiene_calificacion': tiene_calif_real,
                    'observacion_general': (v_prev.observacion_general_variedad or '').strip(),
                    'parametros': params_snap,
                }
                mapa_g[v_key] = snap
                if tiene_calif_real or v_key not in calificaciones_previas_global:
                    calificaciones_previas_global[v_key] = snap
            calificaciones_previas_por_guia[g_prev.id] = mapa_g

    try:
        total_grupos = len(grupos_por_pm)
        now_dt = get_local_now()

        for pm_actual, lista_items_pm in grupos_por_pm.items():
            dif_pl_pm = False
            dif_cont_pm = False
            for it in lista_items_pm:
                lotes_it = it.get('lotes') or []
                if lotes_it:
                    pl_rec_it = sum(int(l.get('plantas') or 0) for l in lotes_it)
                    cont_rec_it = sum(int(l.get('contenedores') or 0) for l in lotes_it)
                else:
                    pl_rec_it = int(it.get('plantas_recibidas') or it.get('plantas') or 0)
                    cont_rec_it = int(it.get('contenedores_recibidos') or it.get('contenedores') or 0)
                pl_fac_it = int(it.get('plantas_factura') or pl_rec_it)
                cont_fac_it = int(it.get('contenedores_factura') or cont_rec_it)
                if pl_rec_it != pl_fac_it:
                    dif_pl_pm = True
                if cont_rec_it != cont_fac_it:
                    dif_cont_pm = True

            tiene_discrepancia_pm = dif_pl_pm or dif_cont_pm
            variedades_nombres_pm = [it.get('variedad', '').lower() for it in lista_items_pm if it.get('variedad')]
            obs_lower = observaciones_descargue.lower() if observaciones_descargue else ''
            obs_menciona_pm = (pm_actual.lower() in obs_lower) or any(
                v_nom in obs_lower for v_nom in variedades_nombres_pm if len(v_nom) > 3
            )

            if total_grupos == 1:
                nov_descargue_pm = tiene_novedades_descargue or tiene_discrepancia_pm
                obs_descargue_pm = observaciones_descargue
            else:
                if tiene_discrepancia_pm or obs_menciona_pm:
                    nov_descargue_pm = True
                    obs_descargue_pm = observaciones_descargue
                else:
                    nov_descargue_pm = False
                    obs_descargue_pm = ''

            guia = None
            id_existente = nuevos_ids_por_pm.get(pm_actual) or (recepcion_id if total_grupos == 1 else None)
            if id_existente:
                guia = db.session.get(RecepcionGuia, int(id_existente))

            if guia:
                # Blindaje de integridad: una guía CERRADA (factura finalizada) o de semana anterior
                # no puede modificarse desde la vista normal de Calidad; requiere entrar explícitamente
                # en modo corrección desde 'Reportes y Resumen' con permiso del módulo (o como Admin).
                es_semana_pasada = bool(guia.semana and semana_actual_hoy and str(guia.semana) < str(semana_actual_hoy))
                esta_cerrada = (guia.estado_flujo == 'CERRADA')
                tiene_perm_modulo = es_admin_req or (
                    user.has_permission('calidad_planta') if estado_flujo in ('COMPLETADA', 'CERRADA')
                    else (user.has_permission('recepcion_planta') or (estado_flujo == 'VALIDADO_DESCARGUE' and user.has_permission('calidad_planta')))
                )
                if (esta_cerrada or es_semana_pasada) and not (tiene_perm_modulo and modo_edicion_admin):
                    db.session.rollback()
                    return jsonify({
                        'ok': False,
                        'bloqueada': True,
                        'error': (
                            f"La factura/guía {guia.codigo_guia} (Sem {guia.semana}) ya está finalizada o pertenece a una semana anterior. "
                            "Para corregirla, entra desde la pestaña 'Reportes y Resumen'."
                        ),
                    }), 403

                estado_previo_bd = (guia.estado_flujo or 'VALIDADO_DESCARGUE').upper()
                estado_efectivo_guia = estado_flujo
                # Blindaje: editar una guía/descargue NUNCA debe retroceder un estado más avanzado en BD
                # (ej. de VALIDADO_DESCARGUE o COMPLETADA a EN_CONTEO) ni sobrescribir calificaciones de Calidad.
                if es_edicion_guia_o_descargue and orden_estado_flujo.get(estado_previo_bd, 0) > orden_estado_flujo.get(estado_flujo, 0):
                    estado_efectivo_guia = estado_previo_bd
                elif origen_guardado == 'CALIDAD_AVANCE' and orden_estado_flujo.get(estado_previo_bd, 0) > orden_estado_flujo.get(estado_flujo, 0):
                    estado_efectivo_guia = estado_previo_bd

                # Blindaje de concurrencia:
                # - En CALIDAD_AVANCE: si la variedad fue renombrada/eliminada en BD por Recepción/Admin, avisar (409).
                # - En CALIDAD_COMPLETAR: si la lista de variedades en BD cambió (se renombró o agregó una variedad)
                #   mientras Calidad calificaba, avisar (409) para no sobrescribir ni borrar cambios de Recepción.
                if origen_guardado in ('CALIDAD_AVANCE', 'CALIDAD_COMPLETAR'):
                    vars_existentes_bd = {(v_ex.variedad or '').strip().upper() for v_ex in guia.variedades}
                    vars_enviadas_cal = {
                        (it.get('variedad') or '').strip().upper()
                        for it in lista_items_pm
                        if (it.get('variedad') or '').strip()
                    }
                    faltantes_en_bd = sorted(vn for vn in vars_enviadas_cal if vn not in vars_existentes_bd)
                    nuevas_en_bd = (
                        sorted(vn for vn in vars_existentes_bd if vn not in vars_enviadas_cal)
                        if origen_guardado == 'CALIDAD_COMPLETAR'
                        else []
                    )
                    if faltantes_en_bd or nuevas_en_bd:
                        db.session.rollback()
                        detalle_cambios = []
                        if faltantes_en_bd:
                            detalle_cambios.append(f"cambiaron/renombraron: {', '.join(faltantes_en_bd)}")
                        if nuevas_en_bd:
                            detalle_cambios.append(f"nuevas en guía: {', '.join(nuevas_en_bd)}")
                        return jsonify({
                            'ok': False,
                            'conflicto_edicion': True,
                            'error': (
                                f"La guía fue modificada por Recepción/Admin mientras calificabas "
                                f"({' ; '.join(detalle_cambios)}). "
                                "Actualiza la vista para ver los cambios sin perder tus calificaciones guardadas."
                            ),
                        }), 409

                guia.fecha_recepcion = fecha_obj
                guia.semana = semana_calc
                if not es_edicion_guia_o_descargue or not guia.responsable:
                    guia.responsable = responsable
                guia.producto_maestro = pm_actual
                if numero_factura:
                    guia.numero_factura = numero_factura[:140]
                if fecha_factura:
                    guia.fecha_factura = fecha_factura[:120]
                if observaciones_generales or not es_edicion_guia_o_descargue:
                    guia.observaciones_generales = observaciones_generales
                if responsable_descargue and not guia.responsable_descargue:
                    guia.responsable_descargue = responsable_descargue
                guia.tiene_novedades_descargue = nov_descargue_pm
                guia.observaciones_descargue = obs_descargue_pm
                guia.estado_flujo = estado_efectivo_guia
                if user:
                    guia.usuario_id = user.id

                # Respaldar conteos físicos del descargador para que Calidad NUNCA pueda alterarlos al guardar avance o calificar
                conteos_previos_por_var = {}
                for v_prev in list(guia.variedades):
                    conteos_previos_por_var[(v_prev.variedad or '').strip().upper()] = {
                        'tipo_contenedor': v_prev.tipo_contenedor,
                        'plantas_factura': v_prev.plantas_factura,
                        'contenedores_factura': v_prev.contenedores_factura,
                        'plantas_recibidas': v_prev.plantas_recibidas,
                        'contenedores_recibidos': v_prev.contenedores_recibidos,
                        'detalle_lotes_json': v_prev.detalle_lotes_json,
                    }

                preservar_en_esta_guia = preservar_variedades_previas or (origen_guardado == 'CALIDAD_AVANCE')
                if preservar_en_esta_guia:
                    nombres_entrantes = {
                        (it.get('variedad') or '').strip().upper()
                        for it in lista_items_pm
                        if (it.get('variedad') or '').strip()
                    }
                    for v_old in list(guia.variedades):
                        if (v_old.variedad or '').strip().upper() in nombres_entrantes:
                            db.session.delete(v_old)
                else:
                    for v_old in list(guia.variedades):
                        db.session.delete(v_old)
                db.session.flush()
            else:
                estado_efectivo_guia = estado_flujo
                conteos_previos_por_var = {}
                sufijo_pm = f'-{pm_actual[:3]}' if total_grupos > 1 else ''
                cod_candidato = f'{codigo_guia_base}{sufijo_pm}'
                if RecepcionGuia.query.filter_by(codigo_guia=cod_candidato).first():
                    cod_candidato = f'{cod_candidato}-{RecepcionGuia.query.count() + 1:02d}'
                guia = RecepcionGuia(
                    codigo_guia=cod_candidato,
                    numero_factura=numero_factura[:140],
                    fecha_factura=fecha_factura[:120],
                    fecha_recepcion=fecha_obj,
                    semana=semana_calc,
                    usuario_id=user.id if user else None,
                    responsable=responsable,
                    responsable_descargue=responsable_descargue or responsable,
                    producto_maestro=pm_actual,
                    observaciones_generales=observaciones_generales,
                    tiene_novedades_descargue=nov_descargue_pm,
                    observaciones_descargue=obs_descargue_pm,
                    estado_flujo=estado_efectivo_guia,
                )
                db.session.add(guia)
                db.session.flush()

            calif_prev_guia = calificaciones_previas_por_guia.get(guia.id) or {}
            hubo_variedad_sin_calificar_en_edicion = False

            # Consolidar items que vengan con la MISMA variedad (ej. G5 escrita 2 veces en la misma factura
            # por 2 proveedores distintos): sumar sus lotes, plantas y contenedores en lugar de duplicar o perder uno.
            items_consolidados_pm = []
            mapa_var_consol = {}
            for raw_item in lista_items_pm:
                nombre_var = (raw_item.get('variedad') or '').strip().upper()
                if not nombre_var:
                    continue
                lotes_raw = raw_item.get('lotes') or []
                if not lotes_raw:
                    pl_tmp = int(raw_item.get('plantas_recibidas') or raw_item.get('plantas') or 0)
                    ct_tmp = int(raw_item.get('contenedores_recibidos') or raw_item.get('contenedores') or 0)
                    tc_tmp = (raw_item.get('tipo_contenedor') or 'BANDEJA').upper()
                    lotes_raw = [{
                        'guia_camion': numero_factura or codigo_guia_base,
                        'fecha_factura': fecha_factura,
                        'tipo_contenedor': tc_tmp if tc_tmp in ('BANDEJA', 'GAVETA') else 'BANDEJA',
                        'plantas': pl_tmp,
                        'contenedores': ct_tmp,
                    }]
                pl_fac_raw = int(raw_item.get('plantas_factura') or raw_item.get('plantas_guia') or sum(int(l.get('plantas') or 0) for l in lotes_raw) or 0)
                ct_fac_raw = int(raw_item.get('contenedores_factura') or raw_item.get('contenedores_guia') or sum(int(l.get('contenedores') or 0) for l in lotes_raw) or 0)

                if nombre_var in mapa_var_consol:
                    target = mapa_var_consol[nombre_var]
                    target['lotes'].extend(lotes_raw)
                    target['plantas_factura'] = int(target.get('plantas_factura') or 0) + pl_fac_raw
                    target['contenedores_factura'] = int(target.get('contenedores_factura') or 0) + ct_fac_raw
                    obs_extra = (raw_item.get('observacion_general') or '').strip()
                    if obs_extra and obs_extra not in (target.get('observacion_general') or ''):
                        target['observacion_general'] = ' | '.join(filter(None, [target.get('observacion_general', ''), obs_extra]))
                    if not target.get('parametros') and raw_item.get('parametros'):
                        target['parametros'] = raw_item.get('parametros')
                    if not target.get('variedad_original') and raw_item.get('variedad_original'):
                        target['variedad_original'] = raw_item.get('variedad_original')
                else:
                    copia = dict(raw_item)
                    copia['variedad'] = nombre_var
                    copia['variedad_original'] = (raw_item.get('variedad_original') or '').strip().upper()
                    copia['lotes'] = list(lotes_raw)
                    copia['plantas_factura'] = pl_fac_raw
                    copia['contenedores_factura'] = ct_fac_raw
                    mapa_var_consol[nombre_var] = copia
                    items_consolidados_pm.append(copia)

            for item in items_consolidados_pm:
                nombre_var = item['variedad']
                lotes = item.get('lotes') or []
                if lotes:
                    plantas_recibidas = sum(int(l.get('plantas') or 0) for l in lotes)
                    contenedores_recibidos = sum(int(l.get('contenedores') or 0) for l in lotes)
                    tipos_lotes = {
                        (l.get('tipo_contenedor') or 'BANDEJA').upper()
                        for l in lotes
                        if int(l.get('contenedores') or 0) > 0 or int(l.get('plantas') or 0) > 0
                    }
                    if len(tipos_lotes) > 1:
                        tipo_contenedor = 'MIXTO'
                    elif len(tipos_lotes) == 1:
                        tipo_contenedor = next(iter(tipos_lotes))
                    else:
                        tipo_contenedor = (item.get('tipo_contenedor') or 'BANDEJA').upper()
                else:
                    plantas_recibidas = int(item.get('plantas_recibidas') or 0)
                    contenedores_recibidos = int(item.get('contenedores_recibidos') or 0)
                    tipo_contenedor = (item.get('tipo_contenedor') or 'BANDEJA').upper()

                if tipo_contenedor not in ('BANDEJA', 'GAVETA', 'MIXTO'):
                    tipo_contenedor = 'BANDEJA'

                plantas_factura = int(item.get('plantas_factura') or item.get('plantas_guia') or plantas_recibidas or 0)
                contenedores_factura = int(item.get('contenedores_factura') or item.get('contenedores_guia') or contenedores_recibidos or 0)
                detalle_lotes_str = json.dumps(lotes, ensure_ascii=False)

                # Si quien guarda es Calidad (sin permiso de Recepción/Descargue ni Admin), blindar conteos originales del descargador
                if not puede_editar_conteo_fisico and nombre_var in conteos_previos_por_var:
                    orig_c = conteos_previos_por_var[nombre_var]
                    tipo_contenedor = orig_c['tipo_contenedor']
                    plantas_factura = orig_c['plantas_factura']
                    contenedores_factura = orig_c['contenedores_factura']
                    plantas_recibidas = orig_c['plantas_recibidas']
                    contenedores_recibidos = orig_c['contenedores_recibidos']
                    detalle_lotes_str = orig_c['detalle_lotes_json']

                # Permitir guardar con 0 recibidas si la variedad SÍ viene en factura (registra faltante 100% y permite editar conteo luego)
                tiene_en_factura = (plantas_factura > 0 or contenedores_factura > 0)
                if plantas_recibidas <= 0 and contenedores_recibidos <= 0 and not tiene_en_factura:
                    continue

                var_orig_key = (item.get('variedad_original') or '').strip().upper()
                calif_prev = (
                    calif_prev_guia.get(nombre_var)
                    or (calif_prev_guia.get(var_orig_key) if var_orig_key else None)
                    or calificaciones_previas_global.get(nombre_var)
                    or (calificaciones_previas_global.get(var_orig_key) if var_orig_key else None)
                )

                parametros_ingresados = item.get('parametros') or {}
                entrante_tiene_calif = any(
                    (
                        (isinstance(dp, dict) and (
                            dp.get('marcado') is True
                            or (int(dp.get('puntaje') or 0) in (1, 2, 3) and dp.get('marcado') is not False)
                            or int(dp.get('plantas_afectadas') or 0) > 0
                            or bool((dp.get('observacion') or '').strip())
                            or bool((dp.get('foto_url') or '').strip())
                            or bool(dp.get('foto_base64'))
                        ))
                    )
                    for dp in parametros_ingresados.values()
                )

                # Rescatar calificaciones previas de BD cuando se edita la guía/descargue (para NUNCA borrar
                # el trabajo concurrente de Calidad) o cuando un cliente legacy envía parámetros vacíos.
                usar_calif_previa_bd = bool(
                    calif_prev
                    and calif_prev.get('tiene_calificacion')
                    and (
                        es_edicion_guia_o_descargue
                        or (not es_guardado_calidad and not entrante_tiene_calif)
                    )
                )

                obs_gen_var = (item.get('observacion_general') or '').strip()
                if not obs_gen_var and usar_calif_previa_bd:
                    obs_gen_var = calif_prev.get('observacion_general') or ''

                eval_var = RecepcionEvaluacionVariedad(
                    recepcion_id=guia.id,
                    variedad=nombre_var,
                    tipo_contenedor=tipo_contenedor,
                    plantas_factura=plantas_factura,
                    plantas_recibidas=plantas_recibidas,
                    contenedores_factura=contenedores_factura,
                    contenedores_recibidos=contenedores_recibidos,
                    detalle_lotes_json=detalle_lotes_str,
                    observacion_general_variedad=obs_gen_var,
                )
                eval_var.calcular_muestreo()
                db.session.add(eval_var)
                db.session.flush()

                suma_puntos = 0
                alerta_empaque = False
                params_incompletos_sin_puntaje = []
                params_faltantes_completar = []

                for param_def in parametros_activos:
                    cod = param_def['codigo']
                    if usar_calif_previa_bd:
                        p_prev_snap = (calif_prev.get('parametros') or {}).get(cod) or {}
                        puntaje = int(p_prev_snap.get('puntaje') or 0)
                        obs = (p_prev_snap.get('observacion') or '').strip()
                        plantas_afectadas = max(0, int(p_prev_snap.get('plantas_afectadas') or 0))
                        porcentaje_afectacion = float(p_prev_snap.get('porcentaje_afectacion') or 0.0)
                        if eval_var.total_plantas_a_revisar > 0 and plantas_afectadas > 0:
                            porcentaje_afectacion = round((plantas_afectadas / eval_var.total_plantas_a_revisar) * 100.0, 2)
                        foto_path_rel = (p_prev_snap.get('foto_path') or '').strip()
                        if puntaje > 0:
                            puntaje = max(1, min(3, puntaje))
                            suma_puntos += puntaje
                        else:
                            if plantas_recibidas > 0:
                                hubo_variedad_sin_calificar_en_edicion = True
                    else:
                        datos_p = parametros_ingresados.get(cod) or {}
                        try:
                            puntaje_raw = int(datos_p.get('puntaje')) if datos_p.get('puntaje') not in (None, '') else 0
                        except (ValueError, TypeError):
                            puntaje_raw = 0
                        obs = (datos_p.get('observacion') or '').strip()

                        try:
                            plantas_afectadas = max(0, int(datos_p.get('plantas_afectadas') or 0))
                        except (ValueError, TypeError):
                            plantas_afectadas = 0

                        try:
                            porcentaje_afectacion = max(0.0, float(datos_p.get('porcentaje_afectacion') or 0.0))
                        except (ValueError, TypeError):
                            porcentaje_afectacion = 0.0

                        if eval_var.total_plantas_a_revisar > 0 and plantas_afectadas > 0:
                            porcentaje_afectacion = round((plantas_afectadas / eval_var.total_plantas_a_revisar) * 100.0, 2)

                        foto_path_rel = ''
                        foto_b64 = datos_p.get('foto_base64')
                        if foto_b64 and isinstance(foto_b64, str) and ';base64,' in foto_b64:
                            try:
                                formato, imgstr = foto_b64.split(';base64,', 1)
                                ext = formato.split('/')[-1].lower() if '/' in formato else 'jpg'
                                if ext not in ('jpg', 'jpeg', 'png', 'webp'):
                                    ext = 'jpg'
                                rel_dir = f"parametros/{now_dt.strftime('%Y/%m')}"
                                nombre_archivo = f"evid_{cod}_{eval_var.id}_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:4]}.{ext}"
                                foto_path_rel = _save_evidence_bytes(rel_dir, nombre_archivo, base64.b64decode(imgstr))
                            except Exception:
                                foto_path_rel = ''
                        else:
                            existing_url = (datos_p.get('foto_url') or '').strip()
                            if existing_url.startswith('/recepcion-planta/media/'):
                                foto_path_rel = existing_url[len('/recepcion-planta/media/'):]

                        # Validación estricta de calificación 1/2/3:
                        # - NUNCA inventar ni autorrellenar con 3 un ítem sin marcar.
                        # - Si tiene plantas afectadas / observación / foto sin elegir 1, 2 o 3 -> rechazar con aviso.
                        tiene_actividad_param = (plantas_afectadas > 0 or bool(obs) or bool(foto_path_rel))
                        if 'marcado' in datos_p:
                            puntaje_explicito = (datos_p.get('marcado') is True) and (puntaje_raw in (1, 2, 3))
                        else:
                            # Compatibilidad con payloads antiguos que no mandaban 'marcado'
                            puntaje_explicito = (
                                (puntaje_raw in (1, 2, 3)) if estado_efectivo_guia in ('COMPLETADA', 'CERRADA')
                                else (puntaje_raw in (1, 2))
                            )

                        if es_guardado_calidad and tiene_actividad_param and not puntaje_explicito:
                            params_incompletos_sin_puntaje.append(mapa_nombres_param.get(cod, cod))

                        if (
                            es_guardado_calidad
                            and estado_efectivo_guia in ('COMPLETADA', 'CERRADA')
                            and plantas_recibidas > 0
                            and not puntaje_explicito
                        ):
                            params_faltantes_completar.append(mapa_nombres_param.get(cod, cod))

                        if puntaje_explicito:
                            puntaje = max(1, min(3, puntaje_raw))
                            suma_puntos += puntaje
                        else:
                            puntaje = 0
                            if es_edicion_guia_o_descargue and plantas_recibidas > 0:
                                hubo_variedad_sin_calificar_en_edicion = True

                    if cod == 'empaque' and puntaje == 1:
                        alerta_empaque = True

                    cal_p = RecepcionCalificacionParametro(
                        evaluacion_variedad_id=eval_var.id,
                        codigo_parametro=cod,
                        nombre_parametro=mapa_nombres_param.get(cod, cod),
                        puntaje=puntaje,
                        observacion=obs,
                        plantas_afectadas=plantas_afectadas,
                        porcentaje_afectacion=porcentaje_afectacion,
                        foto_path=foto_path_rel,
                    )
                    db.session.add(cal_p)

                if params_incompletos_sin_puntaje:
                    db.session.rollback()
                    return jsonify({
                        'ok': False,
                        'falta_puntaje': True,
                        'variedad': nombre_var,
                        'parametros_faltantes': params_incompletos_sin_puntaje,
                        'error': (
                            f"En \"{nombre_var}\" registraste plantas afectadas, observación o foto sin elegir calificación (1, 2 o 3) en: "
                            f"{', '.join(params_incompletos_sin_puntaje)}."
                        ),
                    }), 400

                if params_faltantes_completar:
                    db.session.rollback()
                    muestra_falt = ', '.join(params_faltantes_completar[:5])
                    suf_falt = '...' if len(params_faltantes_completar) > 5 else ''
                    return jsonify({
                        'ok': False,
                        'faltan_parametros': True,
                        'variedad': nombre_var,
                        'parametros_faltantes': params_faltantes_completar,
                        'error': (
                            f"Faltan {len(params_faltantes_completar)} parámetro(s) sin calificar (1, 2 o 3) en \"{nombre_var}\": "
                            f"{muestra_falt}{suf_falt}. Califica todos antes de finalizar el producto."
                        ),
                    }), 400

                total_params = max(1, len(parametros_activos))
                calificacion_var = round(suma_puntos / total_params, 2)
                porcentaje_var = round((suma_puntos / (total_params * 3.0)) * 100.0, 1)

                if calificacion_var >= 2.60:
                    estado_var = 'MUY_BUENO'
                elif calificacion_var >= 1.85:
                    estado_var = 'REGULAR'
                else:
                    estado_var = 'MUY_MALO'

                eval_var.suma_puntos = suma_puntos
                eval_var.maximo_puntos = total_params * 3
                eval_var.calificacion_variedad = calificacion_var
                eval_var.porcentaje_calidad = porcentaje_var
                eval_var.estado_calidad = estado_var
                eval_var.alerta_empaque = alerta_empaque

            db.session.flush()
            db.session.refresh(guia)
            if not guia.variedades:
                db.session.delete(guia)
                continue

            # Si una guía estaba COMPLETADA y al editar la guía se agregó una variedad nueva sin calificaciones,
            # reabrirla a VALIDADO_DESCARGUE (conservando intactas las calificaciones de las demás variedades).
            if es_edicion_guia_o_descargue and guia.estado_flujo == 'COMPLETADA' and hubo_variedad_sin_calificar_en_edicion:
                guia.estado_flujo = 'VALIDADO_DESCARGUE'

            guia.recalcular_consolidado()
            nuevos_ids_por_pm[pm_actual] = guia.id
            guias_guardadas.append(guia)

        # Limpiar guías huérfanas de Productos Maestros que quedaron sin variedades al editar la guía/factura
        # (ej. al pasar las únicas 2 variedades de HYPERICUM a PROD.NUEVOS en una misma factura).
        ids_eliminados_huerfanos = []
        if es_edicion_guia_o_descargue and not preservar_variedades_previas and recepcion_ids_por_pm:
            ids_guardados_set = {g.id for g in guias_guardadas}
            for pm_prev_k, id_prev_val in list(recepcion_ids_por_pm.items()):
                pm_prev_up = str(pm_prev_k or '').strip().upper()
                if pm_prev_up in grupos_por_pm or not id_prev_val:
                    continue
                try:
                    id_h = int(id_prev_val)
                except (ValueError, TypeError):
                    continue
                if id_h in ids_guardados_set:
                    continue
                g_h = db.session.get(RecepcionGuia, id_h)
                if g_h and (g_h.estado_flujo != 'CERRADA' or es_admin_req):
                    db.session.delete(g_h)
                    ids_eliminados_huerfanos.append(id_h)
                    nuevos_ids_por_pm.pop(pm_prev_k, None)

        if not guias_guardadas:
            db.session.rollback()
            return jsonify({
                'ok': False,
                'error': 'Debe existir al menos una variedad con cantidad facturada o recibida mayor a 0.',
            }), 400

        db.session.commit()
    except Exception as ex:
        db.session.rollback()
        return jsonify({'ok': False, 'error': f'Error guardando recepción: {ex}'}), 500

    # Refrescar relaciones para serialización limpia
    guias_refrescadas = (
        RecepcionGuia.query
        .options(
            selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
            selectinload(RecepcionGuia.fotos),
        )
        .filter(RecepcionGuia.id.in_([g.id for g in guias_guardadas]))
        .all()
    )
    mapa_ref = {g.id: g for g in guias_refrescadas}
    guias_ordenadas = [mapa_ref[g.id] for g in guias_guardadas if g.id in mapa_ref]
    guia_principal = guias_ordenadas[0]

    record_audit(
        'RECEPCION_PLANTA',
        'SAVE_GUIA',
        'RecepcionGuia',
        guia_principal.id,
        user=session.get('username', 'sistema'),
        details={'ids': [g.id for g in guias_ordenadas], 'estado_flujo': guia_principal.estado_flujo},
    )

    resumen_pms = ', '.join(f'{g.producto_maestro} ({g.porcentaje_calidad_maestro:.1f}%)' for g in guias_ordenadas)
    if estado_flujo == 'VALIDADO_DESCARGUE':
        msg = f'Descargue validado y enviado a Calidad ({resumen_pms}).'
    elif estado_flujo == 'EN_CONTEO':
        msg = f'Conteo guardado en Descargue ({resumen_pms}).'
    else:
        msg = f'Recepción guardada: {resumen_pms}.'

    return jsonify({
        'ok': True,
        'mensaje': msg,
        'recepcion_id': guia_principal.id,
        'recepcion_ids_por_pm': nuevos_ids_por_pm,
        'ids_guardados': [g.id for g in guias_ordenadas],
        'ids_eliminados': ids_eliminados_huerfanos,
        'estado_flujo': guia_principal.estado_flujo,
        'recepcion': serializar_recepcion(guia_principal),
        'recepciones': [serializar_recepcion(g) for g in guias_ordenadas],
        'siguiente_guia': generar_siguiente_codigo_guia(fecha_obj),
    })


@recepcion_planta_bp.route('/api/recepciones/<int:pk>/', methods=['GET'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_detalle_recepcion(pk):
    guia = (
        RecepcionGuia.query
        .options(
            selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
            selectinload(RecepcionGuia.fotos),
        )
        .filter_by(id=pk)
        .first_or_404()
    )
    return jsonify({'ok': True, 'recepcion': serializar_recepcion(guia)})


@recepcion_planta_bp.route('/api/recepciones/<int:pk>/eliminar/', methods=['DELETE', 'POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_eliminar_recepcion(pk):
    user = _get_current_user()
    es_admin = verificar_es_admin(user)
    if not es_admin and not user.has_permission('recepcion_planta'):
        return jsonify({'ok': False, 'error': 'Solo Recepción o el Administrador puede eliminar guías.'}), 403
    guia = RecepcionGuia.query.filter_by(id=pk).first_or_404()
    if not es_admin and guia.estado_flujo not in ('EN_CONTEO', 'VALIDADO_DESCARGUE'):
        return jsonify({
            'ok': False,
            'error': 'Esta guía ya fue auditada por Calidad. Solo el Administrador puede eliminarla.',
        }), 403
    codigo = guia.codigo_guia
    for f in guia.fotos:
        _delete_evidence_file(f.imagen_path)
    for v in guia.variedades:
        for p in v.parametros:
            _delete_evidence_file(p.foto_path)
    db.session.delete(guia)
    db.session.commit()
    record_audit('RECEPCION_PLANTA', 'DELETE_GUIA', 'RecepcionGuia', pk, user=session.get('username', 'sistema'), details={'codigo': codigo})
    return jsonify({'ok': True, 'mensaje': f'Guía {codigo} eliminada.'})


@recepcion_planta_bp.route('/api/facturas/eliminar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_eliminar_factura_lote():
    """
    Permite eliminar una factura completa (todos sus Productos Maestros / guías asociadas):
    - Admin: en cualquier estado.
    - Personal de Recepción / Descargue: mientras la factura aún NO haya sido auditada/cerrada
      por Calidad (estados 'EN_CONTEO' o 'VALIDADO_DESCARGUE').
    """
    user = _get_current_user()
    es_admin = verificar_es_admin(user)
    if not es_admin and not user.has_permission('recepcion_planta'):
        return jsonify({'ok': False, 'error': 'Solo Recepción o el Administrador puede eliminar guías.'}), 403

    data = request.get_json(silent=True) or {}
    ids_raw = data.get('ids') or []
    ids = [int(x) for x in ids_raw if str(x).isdigit()]
    numero_factura = (data.get('numero_factura') or '').strip()

    if not ids:
        return jsonify({'ok': False, 'error': 'No se indicaron registros de factura para eliminar.'}), 400

    guias = RecepcionGuia.query.filter(RecepcionGuia.id.in_(ids)).all()
    if not guias:
        return jsonify({'ok': False, 'error': 'La factura ya no existe en la base de datos.'}), 404

    if not es_admin:
        ya_auditadas = [g.codigo_guia for g in guias if g.estado_flujo not in ('EN_CONTEO', 'VALIDADO_DESCARGUE')]
        if ya_auditadas:
            return jsonify({
                'ok': False,
                'error': 'Esta factura ya fue auditada por Calidad. Solo el Administrador puede eliminarla.',
            }), 403

    codigos = []
    for guia in guias:
        codigos.append(guia.codigo_guia)
        for f in guia.fotos:
            _delete_evidence_file(f.imagen_path)
        for v in guia.variedades:
            for p in v.parametros:
                _delete_evidence_file(p.foto_path)
        db.session.delete(guia)
    db.session.commit()

    record_audit(
        'RECEPCION_PLANTA',
        'DELETE_FACTURA',
        'RecepcionGuia',
        ids[0],
        user=session.get('username', 'admin'),
        details={'numero_factura': numero_factura, 'ids': ids, 'codigos': codigos},
    )
    return jsonify({
        'ok': True,
        'ids_eliminados': ids,
        'mensaje': f"Factura #{numero_factura or codigos[0]} eliminada ({len(codigos)} registro(s)).",
    })


@recepcion_planta_bp.route('/api/facturas/finalizar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('calidad_planta')
def api_finalizar_calificacion_factura():
    """
    Finaliza y cierra definitivamente la calificación:
    - alcance='PRODUCTO': cierra un Producto Maestro (y su fecha de envío) — permitido a Calidad y Admin.
    - alcance='SEMANA': cierra toda la semana completa — restringido SOLO al Administrador.
    """
    data = request.get_json(silent=True) or {}
    ids = [int(x) for x in (data.get('ids') or []) if str(x).isdigit()]
    numero_factura = (data.get('numero_factura') or '').strip()
    alcance = (data.get('alcance') or 'PRODUCTO').strip().upper()
    producto_maestro_req = (data.get('producto_maestro') or '').strip().upper()
    fecha_envio_req = (data.get('fecha_envio') or '').strip()

    if alcance == 'SEMANA':
        if not verificar_es_admin(_get_current_user()):
            return jsonify({
                'ok': False,
                'error': '🔒 Solo el Administrador puede finalizar y cerrar la calificación de la semana completa.',
            }), 403
        semana_req = (data.get('semana') or '').strip()
        if not semana_req and ids:
            g0 = db.session.get(RecepcionGuia, ids[0])
            semana_req = g0.semana if g0 else ''
        if not semana_req:
            return jsonify({'ok': False, 'error': 'Indica la semana a cerrar.'}), 400

        guias = (
            RecepcionGuia.query
            .options(
                selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
                selectinload(RecepcionGuia.fotos),
            )
            .filter(RecepcionGuia.semana == semana_req)
            .all()
        )
        pendientes = [
            g.producto_maestro
            for g in guias
            if g.estado_flujo in ('EN_CONTEO', 'VALIDADO_DESCARGUE')
        ]
        if pendientes:
            return jsonify({
                'ok': False,
                'error': f"Aún hay productos sin terminar en Semana {semana_req}: {', '.join(sorted(set(pendientes)))}.",
            }), 400

        for g in guias:
            if g.estado_flujo == 'COMPLETADA':
                g.estado_flujo = 'CERRADA'

        _asegurar_tabla_semanas_cerradas()
        if not db.session.get(RecepcionSemanaCerrada, semana_req):
            db.session.add(
                RecepcionSemanaCerrada(
                    semana=semana_req,
                    cerrado_por=obtener_nombre_responsable(_get_current_user()),
                )
            )
        db.session.commit()

        record_audit(
            'RECEPCION_PLANTA',
            'FINALIZAR_SEMANA',
            'RecepcionSemanaCerrada',
            guias[0].id if guias else 0,
            user=session.get('username', 'admin'),
            details={'semana': semana_req, 'total_guias': len(guias)},
        )
        return jsonify({
            'ok': True,
            'mensaje': f"🔒 Semana {semana_req} cerrada definitivamente por Administración. Ya no se permiten más escaneos para esta semana.",
            'recepciones': [serializar_recepcion(g) for g in guias],
            'semanas_cerradas': _obtener_semanas_cerradas(),
        })

    if not ids:
        return jsonify({'ok': False, 'error': 'No se indicaron registros para finalizar.'}), 400

    guias = (
        RecepcionGuia.query
        .options(
            selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
            selectinload(RecepcionGuia.fotos),
        )
        .filter(RecepcionGuia.id.in_(ids))
        .all()
    )
    if not guias:
        return jsonify({'ok': False, 'error': 'No se encontraron registros para finalizar.'}), 404

    pendientes = [g.producto_maestro for g in guias if g.estado_flujo not in ('COMPLETADA', 'CERRADA')]
    if pendientes:
        return jsonify({
            'ok': False,
            'error': f"Aún faltan productos por guardar antes de cerrar: {', '.join(pendientes)}.",
        }), 400

    for g in guias:
        g.estado_flujo = 'CERRADA'
    db.session.commit()

    record_audit(
        'RECEPCION_PLANTA',
        'FINALIZAR_PRODUCTO',
        'RecepcionGuia',
        guias[0].id,
        user=session.get('username', 'sistema'),
        details={
            'alcance': 'PRODUCTO',
            'producto_maestro': producto_maestro_req or guias[0].producto_maestro,
            'fecha_envio': fecha_envio_req,
            'numero_factura': numero_factura,
            'ids': ids,
        },
    )
    pm_lbl = producto_maestro_req or guias[0].producto_maestro
    f_lbl = f" ({fecha_envio_req})" if fecha_envio_req else ""
    msg_ok = f"🔒 Calificación de {pm_lbl}{f_lbl} finalizada y cerrada."

    return jsonify({
        'ok': True,
        'mensaje': msg_ok,
        'recepciones': [serializar_recepcion(g) for g in guias],
        'semanas_cerradas': _obtener_semanas_cerradas(),
    })


@recepcion_planta_bp.route('/api/facturas/no-califico/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('calidad_planta')
def api_marcar_no_califico():
    """
    Marca (o revierte) un envío/guía de complemento como 'NO_CALIFICO' cuando un producto
    ya fue auditado en un envío previo y al día siguiente solo llega el complemento.
    No cuenta como pendiente ni altera el % de calidad semanal.
    """
    data = request.get_json(silent=True) or {}
    ids = [int(x) for x in (data.get('ids') or []) if str(x).isdigit()]
    accion = (data.get('accion') or 'MARCAR').strip().upper()
    motivo = (data.get('motivo') or 'Envío de complemento — no requirió calificación de calidad').strip()
    if not ids:
        return jsonify({'ok': False, 'error': 'No se indicaron registros para actualizar.'}), 400

    guias = (
        RecepcionGuia.query
        .options(
            selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
            selectinload(RecepcionGuia.fotos),
        )
        .filter(RecepcionGuia.id.in_(ids))
        .all()
    )
    if not guias:
        return jsonify({'ok': False, 'error': 'No se encontraron las guías seleccionadas.'}), 404

    user_cur = _get_current_user()
    es_adm = verificar_es_admin(user_cur)
    _asegurar_tabla_semanas_cerradas()
    sems_cerradas = set(_obtener_semanas_cerradas())
    for g in guias:
        if g.semana in sems_cerradas and not es_adm:
            return jsonify({'ok': False, 'error': f'La Semana {g.semana} ya fue cerrada por Administración.'}), 403
        if g.estado_flujo == 'CERRADA' and not es_adm:
            return jsonify({'ok': False, 'error': f'El producto {g.producto_maestro} ya está cerrado.'}), 403

    resp_nom = obtener_nombre_responsable(user_cur)
    if accion == 'REVERTIR':
        for g in guias:
            if g.estado_flujo == 'NO_CALIFICO':
                g.estado_flujo = 'VALIDADO_DESCARGUE'
        msg = f"↩️ {guias[0].producto_maestro} devuelto a pendiente de calificación."
        audit_act = 'REVERTIR_NO_CALIFICO'
    else:
        for g in guias:
            g.estado_flujo = 'NO_CALIFICO'
            nota_comp = f"[NO CALIFICÓ · {resp_nom}]: {motivo}"
            if nota_comp not in (g.observaciones_generales or ''):
                g.observaciones_generales = (f"{g.observaciones_generales}\n{nota_comp}".strip() if g.observaciones_generales else nota_comp)
        msg = f"⏭️ {guias[0].producto_maestro} marcado como 'No calificó' (envío de complemento)."
        audit_act = 'MARCAR_NO_CALIFICO'

    db.session.commit()
    record_audit(
        'RECEPCION_PLANTA',
        audit_act,
        'RecepcionGuia',
        guias[0].id,
        user=session.get('username', 'calidad'),
        details={'ids': ids, 'producto': guias[0].producto_maestro, 'accion': accion},
    )
    return jsonify({
        'ok': True,
        'mensaje': msg,
        'recepciones': [serializar_recepcion(g) for g in guias],
    })


@recepcion_planta_bp.route('/api/semanas/reabrir/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_reabrir_semana_admin():
    """Permite al Administrador reabrir una semana cerrada para permitir nuevos escaneos."""
    if not verificar_es_admin(_get_current_user()):
        return jsonify({'ok': False, 'error': 'Solo el Administrador puede reabrir una semana cerrada.'}), 403
    data = request.get_json(silent=True) or {}
    semana_req = (data.get('semana') or '').strip()
    if not semana_req:
        return jsonify({'ok': False, 'error': 'Indica la semana a reabrir.'}), 400
    _asegurar_tabla_semanas_cerradas()
    row = db.session.get(RecepcionSemanaCerrada, semana_req)
    if row:
        db.session.delete(row)
        db.session.commit()
    record_audit(
        'RECEPCION_PLANTA',
        'REABRIR_SEMANA',
        'RecepcionSemanaCerrada',
        0,
        user=session.get('username', 'admin'),
        details={'semana': semana_req},
    )
    return jsonify({
        'ok': True,
        'mensaje': f"🔓 Semana {semana_req} reabierta. Ya se permiten nuevos escaneos en esta semana.",
        'semanas_cerradas': _obtener_semanas_cerradas(),
    })


@recepcion_planta_bp.route('/api/facturas/reabrir/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_reabrir_factura_admin():
    """
    Permite al Administrador reabrir una factura CERRADA para volverla editable.
    """
    if not verificar_es_admin(_get_current_user()):
        return jsonify({'ok': False, 'error': 'Solo el Administrador puede reabrir una factura cerrada.'}), 403

    data = request.get_json(silent=True) or {}
    ids = [int(x) for x in (data.get('ids') or []) if str(x).isdigit()]
    numero_factura = (data.get('numero_factura') or '').strip()
    if not ids:
        return jsonify({'ok': False, 'error': 'No se indicaron registros para reabrir.'}), 400

    guias = (
        RecepcionGuia.query
        .options(
            selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
            selectinload(RecepcionGuia.fotos),
        )
        .filter(RecepcionGuia.id.in_(ids))
        .all()
    )
    for g in guias:
        if g.estado_flujo == 'CERRADA':
            g.estado_flujo = 'COMPLETADA'
    db.session.commit()

    record_audit(
        'RECEPCION_PLANTA',
        'REABRIR_FACTURA',
        'RecepcionGuia',
        guias[0].id if guias else None,
        user=session.get('username', 'admin'),
        details={'numero_factura': numero_factura, 'ids': ids},
    )
    return jsonify({
        'ok': True,
        'mensaje': f"🔓 Factura #{numero_factura} reabierta para edición.",
        'recepciones': [serializar_recepcion(g) for g in guias],
    })


# ==============================================================================
# ENDPOINTS EXCLUSIVOS DEL ADMINISTRADOR (USUARIOS, PARÁMETROS Y PRODUCTOS)
# ==============================================================================
@recepcion_planta_bp.route('/api/admin/usuarios/crear/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_admin_crear_usuario():
    user = _get_current_user()
    if not verificar_es_admin(user):
        return jsonify({'ok': False, 'error': 'Permiso denegado. Solo el Administrador puede gestionar usuarios.'}), 403

    data = request.get_json(silent=True) or {}
    username = slugify_text((data.get('username') or '').strip()).replace('-', '')
    nombre_completo = (data.get('nombre_completo') or '').strip()
    password = (data.get('password') or '1234').strip()
    rol = (data.get('rol') or '').strip().upper()
    es_admin = bool(data.get('es_admin', False))
    if rol not in ('ADMIN', 'DESCARGUE', 'CALIDAD'):
        rol = 'ADMIN' if es_admin else 'CALIDAD'
    es_admin = (rol == 'ADMIN')

    if not username or not nombre_completo:
        return jsonify({'ok': False, 'error': 'Ingrese usuario y nombre completo del responsable.'}), 400

    if User.query.filter(db.func.lower(User.username) == username.lower()).first():
        return jsonify({'ok': False, 'error': f"El usuario '{username}' ya existe."}), 400

    erp_role = 'ADMIN' if es_admin else 'USUARIO'
    if rol == 'ADMIN':
        perms_iniciales = ['recepcion_planta', 'calidad_planta']
    elif rol == 'DESCARGUE':
        perms_iniciales = ['recepcion_planta']
    else:
        perms_iniciales = ['calidad_planta']

    nuevo = User(
        username=username,
        full_name=nombre_completo,
        role=erp_role,
        finca_id=1,
        fincas_permitidas_json='[1]',
        permissions=perms_iniciales,
        is_active=True,
    )
    nuevo.set_password(password)
    db.session.add(nuevo)
    db.session.flush()

    db.session.add(RecepcionPerfilUsuario(user_id=nuevo.id, rol=rol))
    db.session.commit()

    rol_display = RecepcionPerfilUsuario.ROL_CHOICES.get(rol, rol)
    record_audit('RECEPCION_PLANTA', 'CREATE_USER', 'User', nuevo.id, user=session.get('username', 'admin'), details={'username': username, 'rol': rol})
    return jsonify({
        'ok': True,
        'mensaje': f"Usuario '{username}' ({nombre_completo}) creado con rol '{rol_display}'.",
        'usuario': {
            'id': nuevo.id,
            'username': nuevo.username,
            'nombre_completo': nuevo.full_name,
            'es_admin': es_admin,
            'rol': rol,
            'rol_display': rol_display,
        },
    })


@recepcion_planta_bp.route('/api/admin/usuarios/<int:pk>/cambiar-rol/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_admin_cambiar_rol_usuario(pk):
    current = _get_current_user()
    if not verificar_es_admin(current):
        return jsonify({'ok': False, 'error': 'Permiso denegado.'}), 403

    data = request.get_json(silent=True) or {}
    u = db.session.get(User, pk)
    if not u:
        return jsonify({'ok': False, 'error': 'Usuario no encontrado.'}), 404

    rol = (data.get('rol') or '').strip().upper()
    if rol not in ('ADMIN', 'DESCARGUE', 'CALIDAD'):
        return jsonify({'ok': False, 'error': 'Rol no válido.'}), 400

    perfil = RecepcionPerfilUsuario.query.filter_by(user_id=u.id).first()
    if not perfil:
        perfil = RecepcionPerfilUsuario(user_id=u.id, rol=rol)
        db.session.add(perfil)
    else:
        perfil.rol = rol

    # Sincronizar permisos ERP según el sub-rol elegido
    perms = [p for p in (u.permissions or []) if p not in ('recepcion_planta', 'calidad_planta')]
    if rol == 'ADMIN':
        perms.extend(['recepcion_planta', 'calidad_planta'])
    elif rol == 'DESCARGUE':
        perms.append('recepcion_planta')
    else:
        perms.append('calidad_planta')
    u.permissions = perms

    db.session.commit()
    rol_display = RecepcionPerfilUsuario.ROL_CHOICES.get(rol, rol)
    return jsonify({
        'ok': True,
        'mensaje': f"Rol de @{u.username} actualizado a '{rol_display}'.",
        'rol': rol,
        'rol_display': rol_display,
    })


@recepcion_planta_bp.route('/api/admin/usuarios/<int:pk>/eliminar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_admin_eliminar_usuario(pk):
    current = _get_current_user()
    if not verificar_es_admin(current):
        return jsonify({'ok': False, 'error': 'Permiso denegado.'}), 403

    u = db.session.get(User, pk)
    if not u:
        return jsonify({'ok': False, 'error': 'Usuario no encontrado.'}), 404
    if u.username == 'admin' or (current and u.id == current.id):
        return jsonify({'ok': False, 'error': 'No puedes eliminar tu propio usuario Administrador.'}), 400

    db.session.delete(u)
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': 'Usuario eliminado.'})


@recepcion_planta_bp.route('/api/admin/parametros/crear/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_admin_crear_parametro():
    if not verificar_es_admin(_get_current_user()):
        return jsonify({'ok': False, 'error': 'Permiso denegado. Solo el Administrador puede crear parámetros.'}), 403

    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    descripcion = (data.get('descripcion') or '').strip()
    sugerencias_csv = (data.get('sugerencias_csv') or '').strip()
    es_critico = bool(data.get('es_critico', False))

    if not nombre:
        return jsonify({'ok': False, 'error': 'Ingrese el nombre del nuevo parámetro de calidad.'}), 400

    orden_sig = RecepcionParametroCatalogo.query.count() + 1
    nuevo_p = RecepcionParametroCatalogo(
        codigo=RecepcionParametroCatalogo.generar_codigo_unico(nombre),
        nombre=nombre,
        nombre_corto=nombre[:22],
        descripcion=descripcion or 'Parámetro de control de calidad en recepción.',
        sugerencias_csv=sugerencias_csv,
        es_critico=es_critico,
        orden=orden_sig,
        activo=True,
    )
    db.session.add(nuevo_p)
    db.session.commit()

    return jsonify({
        'ok': True,
        'mensaje': f"Parámetro '{nuevo_p.nombre}' agregado correctamente.",
        'parametro': nuevo_p.to_dict(),
        'parametros_activos': obtener_parametros_activos(),
    })


@recepcion_planta_bp.route('/api/admin/parametros/<int:pk>/toggle/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_admin_toggle_parametro(pk):
    if not verificar_es_admin(_get_current_user()):
        return jsonify({'ok': False, 'error': 'Permiso denegado.'}), 403

    p = db.session.get(RecepcionParametroCatalogo, pk)
    if not p:
        return jsonify({'ok': False, 'error': 'Parámetro no encontrado.'}), 404
    p.activo = not p.activo
    db.session.commit()

    return jsonify({
        'ok': True,
        'activo': p.activo,
        'parametros_activos': obtener_parametros_activos(),
    })


@recepcion_planta_bp.route('/api/admin/productos/crear/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_admin_crear_producto_variedad():
    if not verificar_es_admin(_get_current_user()):
        return jsonify({'ok': False, 'error': 'Permiso denegado. Solo el Administrador puede gestionar productos y variedades.'}), 403

    data = request.get_json(silent=True) or {}
    nombre_pm = (data.get('producto_maestro') or '').strip().upper()
    variedades_raw = (data.get('variedades') or '').strip().upper()

    if not nombre_pm:
        return jsonify({'ok': False, 'error': 'Ingrese el nombre del Producto Maestro.'}), 400

    pm_obj = RecepcionProductoMaestro.query.filter_by(nombre=nombre_pm).first()
    if not pm_obj:
        pm_obj = RecepcionProductoMaestro(nombre=nombre_pm, activo=True)
        db.session.add(pm_obj)
        db.session.flush()
    else:
        pm_obj.activo = True

    variedades_creadas = []
    if variedades_raw:
        partes = [v.strip() for v in variedades_raw.replace(';', ',').split(',') if v.strip()]
        for nombre_v in partes:
            v_obj = RecepcionVariedadCatalogo.query.filter_by(
                producto_maestro_id=pm_obj.id,
                nombre=nombre_v,
            ).first()
            if not v_obj:
                v_obj = RecepcionVariedadCatalogo(
                    producto_maestro_id=pm_obj.id,
                    nombre=nombre_v,
                    activo=True,
                )
                db.session.add(v_obj)
            else:
                v_obj.activo = True
            guardar_en_csv_maestro(nombre_pm, nombre_v)
            variedades_creadas.append(nombre_v)

    db.session.commit()
    maestro_dict, _ = cargar_maestro_pros()

    return jsonify({
        'ok': True,
        'mensaje': f"Producto Maestro '{nombre_pm}' actualizado con {len(variedades_creadas)} variedad(es).",
        'maestro_variedades': maestro_dict,
    })


@recepcion_planta_bp.route('/api/admin/limpiar-pruebas/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_admin_limpiar_recepciones_prueba():
    if not verificar_es_admin(_get_current_user()):
        return jsonify({
            'ok': False,
            'error': 'Permiso denegado. Solo el Administrador puede limpiar datos de prueba.',
        }), 403

    guias = RecepcionGuia.query.all()
    total_borradas = len(guias)
    for f in RecepcionFotoEvidencia.query.all():
        _delete_evidence_file(f.imagen_path)
    for p in RecepcionCalificacionParametro.query.all():
        _delete_evidence_file(p.foto_path)
    for g in guias:
        db.session.delete(g)
    db.session.commit()

    siguiente = generar_siguiente_codigo_guia(fecha_actual_local())
    return jsonify({
        'ok': True,
        'mensaje': (
            f'Se eliminaron {total_borradas} recepción(es) y fotos de prueba. '
            'Tus usuarios, parámetros y productos quedaron intactos.'
        ),
        'siguiente_guia': siguiente,
    })


# ==============================================================================
# FOTOS DE EVIDENCIA Y ESCANEO DE GUÍAS FÍSICAS (OCR GEMINI VISION)
# ==============================================================================
@recepcion_planta_bp.route('/api/recepciones/<int:pk>/fotos/subir/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_subir_foto_evidencia(pk):
    guia = RecepcionGuia.query.filter_by(id=pk).first_or_404()
    archivos = request.files.getlist('fotos')
    if not archivos and 'foto' in request.files:
        archivos = [request.files['foto']]
    archivos = [a for a in archivos if a and a.filename]

    if not archivos:
        return jsonify({'ok': False, 'error': 'Selecciona o toma al menos una foto.'}), 400

    variedad = (request.form.get('variedad') or '').strip().upper()
    tipo_foto = (request.form.get('tipo_foto') or 'CALIDAD').strip().upper()
    if tipo_foto not in ('CALIDAD', 'GUIA_FISICA'):
        tipo_foto = 'CALIDAD'
    comentario = (request.form.get('comentario') or '').strip()[:240]

    now_dt = get_local_now()
    rel_dir = f"guias/{now_dt.strftime('%Y/%m')}"
    creadas = []

    for arch in archivos:
        ext = os.path.splitext(arch.filename or '')[1].lower() or '.jpg'
        if ext not in ('.jpg', '.jpeg', '.png', '.webp', '.gif'):
            ext = '.jpg'
        fname = f"guia_{guia.id}_{tipo_foto.lower()}_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:5]}{ext}"
        rel_path = _save_evidence_bytes(rel_dir, fname, arch.read())
        f_obj = RecepcionFotoEvidencia(
            recepcion_id=guia.id,
            variedad=variedad,
            tipo_foto=tipo_foto,
            imagen_path=rel_path,
            comentario=comentario,
        )
        db.session.add(f_obj)
        db.session.flush()
        creadas.append(f_obj.to_dict())

    db.session.commit()
    db.session.refresh(guia)
    return jsonify({
        'ok': True,
        'mensaje': f'{len(creadas)} foto(s) guardada(s) correctamente.',
        'fotos_nuevas': creadas,
        'recepcion': serializar_recepcion(guia),
    })


@recepcion_planta_bp.route('/api/fotos/subir-parametro/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_subir_foto_parametro():
    """Sube 1 sola foto comprimida de parámetro (evita 413 Request Entity Too Large en guardados masivos)."""
    now_dt = get_local_now()
    cod = re.sub(r'[^a-zA-Z0-9_-]', '', str(request.form.get('codigo') or ''))[:32]
    contenido = None
    ext = 'jpg'

    archivo = request.files.get('foto')
    if archivo and archivo.filename:
        contenido = archivo.read()
        ext_f = os.path.splitext(archivo.filename)[1].lstrip('.').lower()
        if ext_f in ('jpg', 'jpeg', 'png', 'webp'):
            ext = ext_f
    else:
        payload = request.get_json(silent=True) or {}
        cod = re.sub(r'[^a-zA-Z0-9_-]', '', str(payload.get('codigo') or cod or 'param'))[:32]
        foto_b64 = payload.get('foto_base64') or ''
        if foto_b64 and isinstance(foto_b64, str) and ';base64,' in foto_b64:
            formato, imgstr = foto_b64.split(';base64,', 1)
            ext_b = formato.split('/')[-1].lower() if '/' in formato else 'jpg'
            if ext_b in ('jpg', 'jpeg', 'png', 'webp'):
                ext = ext_b
            try:
                contenido = base64.b64decode(imgstr)
            except Exception:
                return jsonify({'ok': False, 'error': 'Imagen base64 inválida.'}), 400

    if not contenido:
        return jsonify({'ok': False, 'error': 'No se recibió ninguna imagen.'}), 400

    rel_dir = f"parametros/{now_dt.strftime('%Y/%m')}"
    nombre_archivo = f"evid_{cod or 'param'}_{now_dt.strftime('%Y%m%d_%H%M%S')}_{uuid.uuid4().hex[:6]}.{ext}"
    foto_path_rel = _save_evidence_bytes(rel_dir, nombre_archivo, contenido)
    return jsonify({
        'ok': True,
        'foto_path': foto_path_rel,
        'foto_url': f'/recepcion-planta/media/{foto_path_rel}',
    })


@recepcion_planta_bp.route('/api/fotos/<int:foto_id>/eliminar/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def api_eliminar_foto_evidencia(foto_id):
    f = RecepcionFotoEvidencia.query.filter_by(id=foto_id).first_or_404()
    recepcion_id = f.recepcion_id
    _delete_evidence_file(f.imagen_path)
    db.session.delete(f)
    db.session.commit()

    guia = (
        RecepcionGuia.query
        .options(
            selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
            selectinload(RecepcionGuia.fotos),
        )
        .filter_by(id=recepcion_id)
        .first()
    )
    return jsonify({
        'ok': True,
        'mensaje': 'Foto eliminada.',
        'recepcion': serializar_recepcion(guia) if guia else None,
    })


@recepcion_planta_bp.route('/api/guias/escanear/', methods=['POST'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta')
def api_escanear_guia_manuscrita():
    archivo = request.files.get('imagen')
    if not archivo:
        return jsonify({'ok': False, 'error': 'Sube o toma una foto de la guía física.'}), 400

    pm_contexto = (request.form.get('producto_maestro') or '').strip().upper()
    payload, status = escanear_guia_manuscrita(archivo, pm_contexto=pm_contexto)
    return jsonify(payload), status


# ==============================================================================
# EXPORTACIONES CSV Y EXCEL (.XLSX)
# ==============================================================================
@recepcion_planta_bp.route('/exportar/csv/', methods=['GET'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def exportar_csv():
    data_bytes, filename = generar_csv_recepciones()
    return Response(
        data_bytes,
        mimetype='text/csv; charset=utf-8',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@recepcion_planta_bp.route('/exportar/excel/', methods=['GET'], strict_slashes=False)
@recepcion_planta_bp.route('/exportar/excel/<int:pk>/', methods=['GET'], strict_slashes=False)
@login_required
@permission_required('recepcion_planta', 'calidad_planta')
def exportar_excel(pk=None):
    ids_param = (request.args.get('ids') or '').strip()
    semana_param = (request.args.get('semana') or '').strip()
    data_bytes, filename = generar_excel_recepciones(pk=pk, ids_param=ids_param, semana_param=semana_param)
    return Response(
        data_bytes,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{filename}"'},
    )


@recepcion_planta_bp.route('/api/resumen-gerencial')
@login_required
def api_resumen_gerencial():
    """
    Resumen ejecutivo de Calidad de Planta para el Dashboard Gerencial:
    KPIs + Dona de distribución por volumen + Pareto 80/20 de defectos +
    Radar de parámetros (semana/período seleccionado vs semana anterior).
    """
    semana_req = (request.args.get('semana') or 'TODAS').strip().upper()

    guias = (
        RecepcionGuia.query
        .filter(RecepcionGuia.estado_flujo.in_(['COMPLETADA', 'CERRADA']))
        .order_by(RecepcionGuia.semana.desc(), RecepcionGuia.id.desc())
        .all()
    )

    semanas_disp = sorted({(g.semana or '').strip() for g in guias if g.semana}, reverse=True)
    semana_sel = semana_req if (semana_req != 'TODAS' and semana_req in semanas_disp) else 'TODAS'

    def _pct_variedad(v):
        params = list(v.parametros or [])
        if params:
            suma = 0
            for p in params:
                pts = int(p.puntaje or 3)
                suma += pts if 1 <= pts <= 3 else 3
            return (suma / (len(params) * 3.0)) * 100.0
        if v.porcentaje_calidad is not None:
            return float(v.porcentaje_calidad)
        return 100.0

    # Acumular radar por semana para comparativo con semana anterior
    param_por_sem = {}
    for g in guias:
        sk = (g.semana or '').strip()
        if not sk:
            continue
        if sk not in param_por_sem:
            param_por_sem[sk] = {}
        for v in (g.variedades or []):
            for p in (v.parametros or []):
                pn = (p.nombre_parametro or 'Parámetro').strip()
                pts = int(p.puntaje or 3)
                pts = pts if 1 <= pts <= 3 else 3
                if pn not in param_por_sem[sk]:
                    param_por_sem[sk][pn] = {'sum': 0, 'cnt': 0}
                param_por_sem[sk][pn]['sum'] += pts
                param_por_sem[sk][pn]['cnt'] += 1

    guias_filt = [g for g in guias if semana_sel == 'TODAS' or (g.semana or '').strip() == semana_sel]

    total_plantas = 0
    total_muestreadas = 0
    suma_pond = 0.0
    plantas_calif = 0
    suma_simple = 0.0
    cnt_simple = 0
    pms_set = set()
    vars_set = set()
    dist_vol = {'optimo': 0, 'regular': 0, 'grave': 0}
    def_map = {}
    param_actual = {}

    for g in guias_filt:
        pm = (g.producto_maestro or 'GENERAL').strip().upper()
        pms_set.add(pm)
        total_plantas += int(g.total_plantas_recibidas or 0)
        total_muestreadas += int(g.total_plantas_muestreadas or 0)

        for v in (g.variedades or []):
            vn = (v.variedad or 'SIN VARIEDAD').strip()
            vars_set.add(f'{pm}::{vn}')
            v_pl = int(v.plantas_recibidas or 0)
            v_pct = _pct_variedad(v)
            if v_pl > 0:
                suma_pond += (v_pct * v_pl)
                plantas_calif += v_pl
            suma_simple += v_pct
            cnt_simple += 1

            peso = v_pl if v_pl > 0 else 1
            if v_pct >= 86.6:
                dist_vol['optimo'] += peso
            elif v_pct >= 61.6:
                dist_vol['regular'] += peso
            else:
                dist_vol['grave'] += peso

            for p in (v.parametros or []):
                pn = (p.nombre_parametro or 'Parámetro').strip()
                pts = int(p.puntaje or 3)
                pts = pts if 1 <= pts <= 3 else 3
                pl_af = int(p.plantas_afectadas or 0)

                if pn not in param_actual:
                    param_actual[pn] = {'sum': 0, 'cnt': 0}
                param_actual[pn]['sum'] += pts
                param_actual[pn]['cnt'] += 1

                if pts < 3 or pl_af > 0:
                    if pn not in def_map:
                        def_map[pn] = {'nombre': pn, 'plantas_afectadas': 0, 'incidencias': 0}
                    def_map[pn]['plantas_afectadas'] += pl_af
                    def_map[pn]['incidencias'] += 1

    calidad_global = round(
        (suma_pond / plantas_calif) if plantas_calif > 0 else ((suma_simple / cnt_simple) if cnt_simple > 0 else 0.0),
        1,
    )
    pct_muestreo = round((total_muestreadas / total_plantas) * 100.0, 1) if total_plantas > 0 else 0.0

    pareto = sorted(
        def_map.values(),
        key=lambda x: (-x['plantas_afectadas'], -x['incidencias'], x['nombre']),
    )

    # Radar: semana anterior para comparativo
    sems_asc = sorted(param_por_sem.keys())
    sem_prev = ''
    if semana_sel != 'TODAS' and semana_sel in sems_asc:
        idx = sems_asc.index(semana_sel)
        if idx > 0:
            sem_prev = sems_asc[idx - 1]
    elif len(sems_asc) >= 2:
        sem_prev = sems_asc[-2]

    param_nombres = sorted(param_actual.keys())
    radar_actual = [
        round((param_actual[n]['sum'] / (param_actual[n]['cnt'] * 3.0)) * 100.0, 1)
        for n in param_nombres
    ]
    radar_prev = []
    if sem_prev and sem_prev in param_por_sem:
        mp = param_por_sem[sem_prev]
        radar_prev = [
            round((mp[n]['sum'] / (mp[n]['cnt'] * 3.0)) * 100.0, 1) if (n in mp and mp[n]['cnt'] > 0) else None
            for n in param_nombres
        ]

    return jsonify({
        'ok': True,
        'semana_seleccionada': semana_sel,
        'semanas_disponibles': semanas_disp,
        'kpis': {
            'calidad_global': calidad_global,
            'total_plantas': total_plantas,
            'total_muestreadas': total_muestreadas,
            'pct_muestreo': pct_muestreo,
            'total_productos': len(pms_set),
            'total_variedades': len(vars_set),
            'total_guias': len(guias_filt),
        },
        'distribucion_volumen': dist_vol,
        'pareto': pareto,
        'radar': {
            'labels': param_nombres,
            'actual': radar_actual,
            'actual_label': f'Sem {semana_sel}' if semana_sel != 'TODAS' else 'Todas las Semanas',
            'anterior': radar_prev,
            'anterior_label': f'Sem Anterior ({sem_prev})' if sem_prev else '',
        },
    })
