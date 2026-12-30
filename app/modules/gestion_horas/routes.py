import json
from flask import abort, jsonify, render_template, request, send_file, session
from sqlalchemy import func

from app.extensions import db
from app.modules.auth.routes import login_required
from app.modules.gestion_horas import gestion_horas_bp
from app.modules.gestion_horas.models import (
    GhActividad,
    GhArea,
    GhAsignacionPersonal,
    GhEjecucionActividad,
    GhPlanificacionActividad,
    GhPlanificacionDiaria,
    GhProducto,
    GhRendimiento,
    GhSemana,
    GhTrabajador,
    GhUnidadMedida,
)
from app.modules.gestion_horas.services import (
    DENSIDADES_DEFAULT,
    actualizar_ejecucion,
    actualizar_planificacion,
    asegurar_esquema_y_semillas,
    cambiar_estado_semana,
    cargar_modulos_catalogo,
    copiar_planificacion,
    eliminar_ejecucion,
    eliminar_planificacion,
    es_actividad_cosecha,
    generar_codigo,
    generar_excel_resumen,
    generar_semanas_anio,
    importar_personal_csv,
    importar_rendimientos_con_grupos,
    importar_rendimientos_csv,
    obtener_comparativa_dia,
    obtener_comparativa_semana,
    obtener_cosechas_erp_semana,
    obtener_horas_disponibles,
    obtener_semana_actual,
    obtener_semana_siguiente,
    obtener_semanas_disponibles,
    obtener_tallos_por_malla,
    obtener_unidad_abreviatura,
    parse_fecha,
    planificar_actividad,
    propagar_rendimiento,
    recalcular_todo_ejecuciones,
    registrar_ejecucion,
    sincronizar_productos_desde_erp,
    upsert_planificacion_diaria,
    verificar_alerta,
)
from app.shared.models import User
from app.shared.utils import get_local_now


def _get_user() -> User | None:
    uid = session.get('user_id')
    if not uid:
        return None
    u = db.session.get(User, uid)
    return u if (u and u.is_active) else None


def _es_admin(u: User | None = None) -> bool:
    u = u or _get_user()
    return bool(u and u.role == 'ADMIN')


def _puede_modulo(u: User | None = None) -> bool:
    u = u or _get_user()
    if not u:
        return False
    return (
        u.role in ('ADMIN', 'AGRONOMO')
        or u.has_permission('gestion_horas')
        or u.has_permission('gestion_horas_rendimientos')
    )


def _puede_rendimientos(u: User | None = None) -> bool:
    u = u or _get_user()
    if not u:
        return False
    return u.role in ('ADMIN', 'AGRONOMO') or u.has_permission('gestion_horas_rendimientos')


def _check_api_access(require_rendimientos: bool = False):
    u = _get_user()
    if not u:
        return jsonify({'error': 'No autenticado'}), 401
    if require_rendimientos:
        if not _puede_rendimientos(u):
            return jsonify({'error': 'Acceso denegado: no tienes permisos para modificar rendimientos'}), 403
    elif not _puede_modulo(u):
        return jsonify({'error': 'Acceso denegado al módulo Gestión de Horas'}), 403
    return None


def _render_vista(vista: str):
    u = _get_user()
    if not _puede_modulo(u):
        abort(403)
    if vista == 'rendimientos' and not _puede_rendimientos(u):
        abort(403)
    asegurar_esquema_y_semillas()
    modulos = cargar_modulos_catalogo()
    return render_template(
        'gestion_horas/index.html',
        vista_inicial=vista,
        es_admin=_es_admin(u),
        puede_rendimientos=_puede_rendimientos(u),
        modulos_json=json.dumps(modulos, ensure_ascii=False),
    )


# ==================== VISTAS HTML (ERP) ====================

@gestion_horas_bp.route('/')
@gestion_horas_bp.route('/dashboard')
@login_required
def index():
    return _render_vista('dashboard')


@gestion_horas_bp.route('/planificacion')
@login_required
def planificacion():
    return _render_vista('planificacion')


@gestion_horas_bp.route('/planificacion-siguiente')
@login_required
def planificacion_siguiente():
    return _render_vista('planificacion-siguiente')


@gestion_horas_bp.route('/planificacion-diaria')
@login_required
def planificacion_diaria():
    return _render_vista('planificacion-diaria')


@gestion_horas_bp.route('/ejecucion')
@login_required
def ejecucion():
    return _render_vista('ejecucion')


@gestion_horas_bp.route('/comparativa')
@login_required
def comparativa():
    return _render_vista('comparativa')


@gestion_horas_bp.route('/personal')
@login_required
def personal():
    return _render_vista('personal')


@gestion_horas_bp.route('/rendimientos')
@login_required
def rendimientos():
    return _render_vista('rendimientos')


# ==================== API: ADMIN / CATÁLOGOS / DASHBOARD ====================

@gestion_horas_bp.route('/api/admin/dashboard', methods=['GET'])
def api_dashboard():
    err = _check_api_access()
    if err:
        return err
    asegurar_esquema_y_semillas()
    areas = GhArea.query.filter_by(activo=True).order_by(GhArea.nombre.asc()).all()
    counts = dict(
        db.session.query(GhTrabajador.area_id, func.count(GhTrabajador.id))
        .filter(GhTrabajador.activo.is_(True))
        .group_by(GhTrabajador.area_id)
        .all()
    )
    personal_por_area = [
        {'area': a.nombre, 'codigo': a.codigo, 'cantidad': int(counts.get(a.id, 0))}
        for a in areas
    ]
    return jsonify({
        'totalAreas': len(areas),
        'totalProductos': GhProducto.query.filter_by(activo=True).count(),
        'totalActividades': GhActividad.query.filter_by(activo=True).count(),
        'totalTrabajadores': GhTrabajador.query.filter_by(activo=True).count(),
        'totalRendimientos': GhRendimiento.query.filter_by(activo=True).count(),
        'personalPorArea': personal_por_area,
    })


@gestion_horas_bp.route('/api/admin/areas', methods=['GET', 'POST'])
def api_areas():
    err = _check_api_access()
    if err:
        return err
    if request.method == 'GET':
        return jsonify([a.to_dict() for a in GhArea.query.filter_by(activo=True).order_by(GhArea.nombre.asc()).all()])
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    codigo = (data.get('codigo') or '').strip().upper() or f"PY_{generar_codigo(nombre)}"
    if not nombre:
        return jsonify({'error': 'El nombre del área es requerido'}), 400
    a = GhArea(codigo=codigo, nombre=nombre, descripcion=data.get('descripcion'), activo=True)
    db.session.add(a)
    db.session.commit()
    return jsonify(a.to_dict()), 201


@gestion_horas_bp.route('/api/admin/areas/<int:area_id>', methods=['PUT', 'DELETE'])
def api_area_detail(area_id: int):
    err = _check_api_access()
    if err:
        return err
    a = db.session.get(GhArea, area_id)
    if not a:
        return jsonify({'error': 'Área no encontrada'}), 404
    if request.method == 'DELETE':
        a.activo = False
        db.session.commit()
        return jsonify({'ok': True})
    data = request.get_json(silent=True) or {}
    if data.get('nombre'):
        a.nombre = data['nombre'].strip()
    if data.get('codigo'):
        a.codigo = data['codigo'].strip().upper()
    if 'descripcion' in data:
        a.descripcion = data['descripcion']
    db.session.commit()
    return jsonify(a.to_dict())


@gestion_horas_bp.route('/api/admin/productos', methods=['GET', 'POST'])
def api_productos():
    err = _check_api_access()
    if err:
        return err
    if request.method == 'GET':
        try:
            sincronizar_productos_desde_erp()
        except Exception:
            db.session.rollback()
        return jsonify([p.to_dict() for p in GhProducto.query.filter_by(activo=True).order_by(GhProducto.nombre.asc()).all()])
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    codigo = (data.get('codigo') or '').strip().upper() or generar_codigo(nombre)
    if not nombre:
        return jsonify({'error': 'Nombre de producto requerido'}), 400
    existente = GhProducto.query.filter_by(codigo=codigo).first()
    if existente:
        if not existente.activo:
            existente.activo = True
            existente.nombre = nombre
            if data.get('densidad') not in (None, ''):
                existente.densidad = float(data['densidad'])
            if data.get('tallosPorMalla') not in (None, ''):
                existente.tallos_por_malla = int(data['tallosPorMalla'])
            db.session.commit()
            return jsonify(existente.to_dict()), 200
        return jsonify({'error': f'El cultivo "{codigo}" ya existe en el catálogo'}), 400
    p = GhProducto(
        codigo=codigo,
        nombre=nombre,
        descripcion=data.get('descripcion'),
        densidad=float(data['densidad']) if data.get('densidad') not in (None, '') else DENSIDADES_DEFAULT.get(codigo),
        tallos_por_malla=int(data['tallosPorMalla']) if data.get('tallosPorMalla') not in (None, '') else 25,
        activo=True,
    )
    db.session.add(p)
    db.session.commit()
    return jsonify(p.to_dict()), 201


@gestion_horas_bp.route('/api/admin/productos/<int:prod_id>', methods=['PUT', 'DELETE'])
def api_producto_detail(prod_id: int):
    err = _check_api_access()
    if err:
        return err
    p = db.session.get(GhProducto, prod_id)
    if not p:
        return jsonify({'error': 'Producto no encontrado'}), 404
    if request.method == 'DELETE':
        p.activo = False
        db.session.commit()
        return jsonify({'ok': True})
    data = request.get_json(silent=True) or {}
    if data.get('nombre'):
        p.nombre = data['nombre'].strip()
    if data.get('codigo'):
        p.codigo = data['codigo'].strip().upper()
    if 'descripcion' in data:
        p.descripcion = data['descripcion']
    if 'densidad' in data and data['densidad'] not in (None, ''):
        p.densidad = float(data['densidad'])
    if 'tallosPorMalla' in data and data['tallosPorMalla'] not in (None, ''):
        p.tallos_por_malla = int(data['tallosPorMalla'])
    db.session.commit()
    return jsonify(p.to_dict())


@gestion_horas_bp.route('/api/admin/unidades', methods=['GET', 'POST'])
def api_unidades():
    err = _check_api_access()
    if err:
        return err
    if request.method == 'GET':
        return jsonify([u.to_dict() for u in GhUnidadMedida.query.order_by(GhUnidadMedida.nombre.asc()).all()])
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    codigo = (data.get('codigo') or '').strip().upper() or generar_codigo(nombre)
    u = GhUnidadMedida(
        codigo=codigo,
        nombre=nombre,
        descripcion=data.get('descripcion'),
        factor_a_horas=int(data.get('factorAHoras') or 1),
        tipo_conversion=data.get('tipoConversion'),
    )
    db.session.add(u)
    db.session.commit()
    return jsonify(u.to_dict()), 201


@gestion_horas_bp.route('/api/admin/actividades', methods=['GET', 'POST'])
def api_actividades():
    err = _check_api_access()
    if err:
        return err
    if request.method == 'GET':
        acts = GhActividad.query.filter_by(activo=True).order_by(GhActividad.labor_madre.asc(), GhActividad.nombre.asc()).all()
        return jsonify([a.to_dict() for a in acts])
    data = request.get_json(silent=True) or {}
    nombre = (data.get('nombre') or '').strip()
    if not nombre:
        return jsonify({'error': 'Nombre de actividad requerido'}), 400
    labor_madre = (data.get('laborMadre') or 'GENERAL').strip().upper()
    prod_id = data.get('productoId') or (data.get('producto') or {}).get('id')
    area_id = data.get('areaId') or (data.get('area') or {}).get('id')
    codigo = (data.get('codigo') or '').strip().upper() or f"{generar_codigo(labor_madre)}_{generar_codigo(nombre)}_{prod_id or 'GEN'}"
    act = GhActividad(
        codigo=codigo,
        nombre=nombre,
        labor_madre=labor_madre,
        descripcion=data.get('descripcion'),
        area_id=int(area_id) if area_id else None,
        producto_id=int(prod_id) if prod_id else None,
        requiere_bloque=bool(data.get('requiereBloque', True)),
        requiere_pases=bool(data.get('requierePases', False)),
        es_varios=bool(data.get('esVarios', False)),
        activo=True,
    )
    db.session.add(act)
    db.session.commit()
    return jsonify(act.to_dict()), 201


@gestion_horas_bp.route('/api/admin/actividades/<int:act_id>', methods=['PUT', 'DELETE'])
def api_actividad_detail(act_id: int):
    err = _check_api_access()
    if err:
        return err
    act = db.session.get(GhActividad, act_id)
    if not act:
        return jsonify({'error': 'Actividad no encontrada'}), 404
    if request.method == 'DELETE':
        act.activo = False
        db.session.commit()
        return jsonify({'ok': True})
    data = request.get_json(silent=True) or {}
    if data.get('nombre'):
        act.nombre = data['nombre'].strip()
    if data.get('laborMadre'):
        act.labor_madre = data['laborMadre'].strip().upper()
    if 'descripcion' in data:
        act.descripcion = data['descripcion']
    if 'productoId' in data:
        act.producto_id = int(data['productoId']) if data['productoId'] else None
    if 'areaId' in data:
        act.area_id = int(data['areaId']) if data['areaId'] else None
    db.session.commit()
    return jsonify(act.to_dict())


@gestion_horas_bp.route('/api/admin/rendimientos', methods=['GET', 'POST'])
def api_rendimientos():
    if request.method == 'GET':
        err = _check_api_access()
        if err:
            return err
        rends = GhRendimiento.query.filter_by(activo=True).order_by(GhRendimiento.grupo.asc(), GhRendimiento.id.asc()).all()
        return jsonify([r.to_dict() for r in rends])

    err = _check_api_access(require_rendimientos=True)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    prod_id = data.get('productoId') or (data.get('producto') or {}).get('id')
    act_id = data.get('actividadId') or (data.get('actividad') or {}).get('id')
    unid_id = data.get('unidadId') or (data.get('unidad') or {}).get('id')
    import unicodedata as _ud
    raw_grupo = (data.get('grupo') or '').strip()
    grupo = ''.join(c for c in _ud.normalize('NFD', raw_grupo) if _ud.category(c) != 'Mn').upper()
    grupo = ' '.join(grupo.split())
    valor = float(data.get('rendimiento') or 0.0)

    # Permitir crear actividad al vuelo si viene nombreLabor sin actividadId
    if not act_id and data.get('nombreLabor'):
        labor_nom = data['nombreLabor'].strip()
        prod_obj = db.session.get(GhProducto, int(prod_id)) if prod_id else None
        cod_act = f"{generar_codigo(grupo or 'GENERAL')}_{generar_codigo(prod_obj.codigo if prod_obj else 'GEN')}_{generar_codigo(labor_nom)}"
        act_obj = GhActividad.query.filter_by(codigo=cod_act).first()
        if not act_obj:
            act_obj = GhActividad(
                codigo=cod_act,
                nombre=labor_nom,
                labor_madre=grupo or 'GENERAL',
                producto_id=int(prod_id) if prod_id else None,
                activo=True,
            )
            db.session.add(act_obj)
            db.session.flush()
        act_id = act_obj.id

    if not prod_id or not act_id or valor <= 0:
        return jsonify({'error': 'Producto, actividad y rendimiento (> 0) son requeridos'}), 400

    dup = GhRendimiento.query.filter_by(producto_id=int(prod_id), actividad_id=int(act_id), activo=True).first()
    if dup:
        return jsonify({'error': 'Ya existe un rendimiento activo para ese producto y actividad'}), 400

    if not unid_id:
        u_def = GhUnidadMedida.query.filter_by(codigo='CAMAS_HORA').first()
        unid_id = u_def.id if u_def else None

    act_obj = db.session.get(GhActividad, int(act_id))
    if act_obj:
        if grupo:
            act_obj.labor_madre = grupo
        act_obj.producto_id = int(prod_id)

    rend = GhRendimiento(
        grupo=grupo or (act_obj.labor_madre if act_obj else 'GENERAL'),
        producto_id=int(prod_id),
        actividad_id=int(act_id),
        unidad_id=int(unid_id) if unid_id else None,
        rendimiento=valor,
        notas=data.get('notas') or data.get('notes'),
        activo=True,
    )
    db.session.add(rend)
    db.session.commit()
    propagar_rendimiento(rend)
    return jsonify(rend.to_dict()), 201


@gestion_horas_bp.route('/api/admin/rendimientos/<int:rend_id>', methods=['PUT', 'DELETE'])
def api_rendimiento_detail(rend_id: int):
    err = _check_api_access(require_rendimientos=True)
    if err:
        return err
    rend = db.session.get(GhRendimiento, rend_id)
    if not rend:
        return jsonify({'error': 'Rendimiento no encontrado'}), 404
    if request.method == 'DELETE':
        rend.activo = False
        db.session.commit()
        return jsonify({'ok': True})
    data = request.get_json(silent=True) or {}
    if 'rendimiento' in data and data['rendimiento'] not in (None, ''):
        rend.rendimiento = float(data['rendimiento'])
    if 'grupo' in data and data['grupo']:
        rend.grupo = data['grupo'].strip().upper()
    if 'notas' in data or 'notes' in data:
        rend.notas = data.get('notas', data.get('notes'))
    if data.get('unidadId'):
        rend.unidad_id = int(data['unidadId'])
    if data.get('productoId'):
        rend.producto_id = int(data['productoId'])
    if data.get('actividadId'):
        rend.actividad_id = int(data['actividadId'])
    if rend.actividad and rend.grupo:
        rend.actividad.labor_madre = rend.grupo
    db.session.commit()
    propagar_rendimiento(rend)
    return jsonify(rend.to_dict())


@gestion_horas_bp.route('/api/admin/importar-rendimientos', methods=['POST'])
def api_importar_rendimientos():
    err = _check_api_access(require_rendimientos=True)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    try:
        res = importar_rendimientos_csv(data.get('rutaArchivo'))
        return jsonify(res)
    except Exception as ex:
        db.session.rollback()
        return jsonify({'error': str(ex)}), 400


@gestion_horas_bp.route('/api/admin/importar-rendimientos-grupos', methods=['POST'])
def api_importar_rendimientos_grupos():
    err = _check_api_access(require_rendimientos=True)
    if err:
        return err
    data = request.get_json(silent=True) or {}
    try:
        res = importar_rendimientos_con_grupos(data.get('rutaArchivo'))
        return jsonify(res)
    except Exception as ex:
        db.session.rollback()
        return jsonify({'error': str(ex)}), 400


# ==================== API: PLANIFICACIÓN & SEMANAS ====================

@gestion_horas_bp.route('/api/planificacion/semanas', methods=['GET'])
def api_semanas():
    err = _check_api_access()
    if err:
        return err
    sems = GhSemana.query.order_by(GhSemana.codigo_aass.desc()).all()
    return jsonify([s.to_dict() for s in sems])


@gestion_horas_bp.route('/api/planificacion/semanas/disponibles', methods=['GET'])
def api_semanas_disponibles():
    err = _check_api_access()
    if err:
        return err
    asegurar_esquema_y_semillas()
    return jsonify([s.to_dict() for s in obtener_semanas_disponibles()])


@gestion_horas_bp.route('/api/planificacion/semana-actual', methods=['GET'])
def api_semana_actual():
    err = _check_api_access()
    if err:
        return err
    asegurar_esquema_y_semillas()
    sem = obtener_semana_actual()
    if not sem:
        return jsonify({'error': 'No hay semana activa'}), 404
    return jsonify(sem.to_dict())


@gestion_horas_bp.route('/api/planificacion/semana-siguiente', methods=['GET'])
def api_semana_siguiente():
    err = _check_api_access()
    if err:
        return err
    asegurar_esquema_y_semillas()
    sem = obtener_semana_siguiente()
    if not sem:
        return jsonify({'error': 'No hay semana siguiente'}), 404
    return jsonify(sem.to_dict())


@gestion_horas_bp.route('/api/planificacion/semanas/generar', methods=['POST'])
def api_generar_semanas():
    err = _check_api_access()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    anio = int(data.get('anio') or get_local_now().year)
    cantidad = int(data.get('cantidad') or 52)
    creadas = generar_semanas_anio(anio, cantidad)
    return jsonify([s.to_dict() for s in creadas])


@gestion_horas_bp.route('/api/planificacion/semanas/<codigo_aass>/estado', methods=['PUT'])
def api_cambiar_estado_semana(codigo_aass: str):
    err = _check_api_access()
    if err:
        return err
    if not _es_admin():
        return jsonify({'error': 'Solo administradores pueden cambiar el estado de la semana'}), 403
    data = request.get_json(silent=True) or {}
    try:
        sem = cambiar_estado_semana(codigo_aass, data.get('estado', ''))
        return jsonify(sem.to_dict())
    except ValueError as ex:
        return jsonify({'error': str(ex)}), 400


@gestion_horas_bp.route('/api/planificacion/semanas/<codigo_origen>/copiar-a/<codigo_destino>', methods=['POST'])
def api_copiar_planificacion(codigo_origen: str, codigo_destino: str):
    err = _check_api_access()
    if err:
        return err
    u = _get_user()
    try:
        res = copiar_planificacion(codigo_origen, codigo_destino, user_id=u.id if u else None)
        return jsonify(res)
    except ValueError as ex:
        return jsonify({'error': str(ex)}), 400


@gestion_horas_bp.route('/api/planificacion/grupos', methods=['GET'])
def api_grupos():
    err = _check_api_access()
    if err:
        return err
    rows = (
        db.session.query(GhRendimiento.grupo)
        .filter(
            GhRendimiento.activo.is_(True),
            GhRendimiento.rendimiento > 0,
            GhRendimiento.grupo.isnot(None),
        )
        .distinct()
        .order_by(GhRendimiento.grupo.asc())
        .all()
    )
    grupos = [r[0] for r in rows if r[0]]
    return jsonify(grupos)


@gestion_horas_bp.route('/api/planificacion/grupos/<grupo>/rendimientos', methods=['GET'])
def api_rendimientos_por_grupo(grupo: str):
    err = _check_api_access()
    if err:
        return err
    rends = (
        GhRendimiento.query.filter(
            func.upper(GhRendimiento.grupo) == grupo.upper(),
            GhRendimiento.activo.is_(True),
            GhRendimiento.rendimiento > 0,
        )
        .order_by(GhRendimiento.id.asc())
        .all()
    )
    out = []
    for r in rends:
        u_cod = r.unidad.codigo if r.unidad else 'CAMAS_HORA'
        out.append({
            'id': r.id,
            'producto': r.producto.nombre if r.producto else 'General',
            'productoCodigo': r.producto.codigo if r.producto else 'GENERAL',
            'labor': r.actividad.nombre if r.actividad else '',
            'rendimiento': r.rendimiento,
            'actividadId': r.actividad_id,
            'productoId': r.producto_id,
            'tallosPorMalla': obtener_tallos_por_malla(r.producto),
            'unidad': r.unidad.nombre if r.unidad else 'Camas por hora',
            'unidadCodigo': u_cod,
            'unidadAbrev': obtener_unidad_abreviatura(u_cod),
        })
    return jsonify(out)


@gestion_horas_bp.route('/api/planificacion/cosecha/cultivos', methods=['GET'])
def api_cosecha_cultivos():
    err = _check_api_access()
    if err:
        return err
    rends = (
        GhRendimiento.query.filter(
            func.upper(GhRendimiento.grupo) == 'COSECHA',
            GhRendimiento.activo.is_(True),
            GhRendimiento.rendimiento > 0,
        )
        .all()
    )
    out = []
    for r in rends:
        if not r.producto:
            continue
        tpm = obtener_tallos_por_malla(r.producto)
        mh = float(r.rendimiento or 0.0)
        out.append({
            'id': r.producto.id,
            'codigo': r.producto.codigo,
            'nombre': r.producto.nombre,
            'tallosPorMalla': tpm,
            'mallasHora': mh,
            'tallosHora': round(mh * tpm, 2),
            'rendimientoId': r.id,
            'actividadId': r.actividad_id,
        })
    return jsonify(out)


@gestion_horas_bp.route('/api/planificacion/actividades/semana/<codigo_aass>', methods=['GET'])
def api_planificacion_semana(codigo_aass: str):
    err = _check_api_access()
    if err:
        return err
    sem = GhSemana.query.filter_by(codigo_aass=codigo_aass).first()
    if not sem:
        return jsonify([])
    items = (
        GhPlanificacionActividad.query.filter_by(semana_id=sem.id)
        .order_by(GhPlanificacionActividad.id.asc())
        .all()
    )
    return jsonify([p.to_dict() for p in items])


@gestion_horas_bp.route('/api/planificacion/actividades', methods=['POST'])
def api_crear_planificacion():
    err = _check_api_access()
    if err:
        return err
    u = _get_user()
    data = request.get_json(silent=True) or {}
    try:
        plan = planificar_actividad(data, user_id=u.id if u else None)
        return jsonify(plan.to_dict()), 201
    except ValueError as ex:
        return jsonify({'error': str(ex)}), 400


@gestion_horas_bp.route('/api/planificacion/actividades/<int:plan_id>', methods=['PUT', 'DELETE'])
def api_planificacion_detail(plan_id: int):
    err = _check_api_access()
    if err:
        return err
    if request.method == 'DELETE':
        ok = eliminar_planificacion(plan_id)
        return (jsonify({'ok': True}), 200) if ok else (jsonify({'error': 'No encontrado'}), 404)
    data = request.get_json(silent=True) or {}
    try:
        plan = actualizar_planificacion(plan_id, data)
        return jsonify(plan.to_dict())
    except ValueError as ex:
        return jsonify({'error': str(ex)}), 400


# ==================== API: PLANIFICACIÓN DIARIA ====================

@gestion_horas_bp.route('/api/planificacion-diaria/semana/<codigo_aass>', methods=['GET'])
def api_plan_diaria_semana(codigo_aass: str):
    err = _check_api_access()
    if err:
        return err
    sem = GhSemana.query.filter_by(codigo_aass=codigo_aass).first()
    if not sem:
        return jsonify([])
    rows = (
        GhPlanificacionDiaria.query.join(GhPlanificacionActividad)
        .filter(GhPlanificacionActividad.semana_id == sem.id)
        .order_by(GhPlanificacionDiaria.fecha.asc(), GhPlanificacionDiaria.id.asc())
        .all()
    )
    return jsonify([r.to_dict() for r in rows])


@gestion_horas_bp.route('/api/planificacion-diaria', methods=['POST'])
def api_plan_diaria_create():
    err = _check_api_access()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    try:
        plan_id = int(data['planificacionId'])
        fecha_val = parse_fecha(data.get('fecha'))
        if not fecha_val:
            return jsonify({'error': 'Fecha inválida'}), 400
        horas = float(data.get('horasAsignadas') or 0.0)
        unids = float(data['unidadesAsignadas']) if data.get('unidadesAsignadas') not in (None, '') else None
        pd = upsert_planificacion_diaria(plan_id, fecha_val, horas, unids, data.get('observacion'))
        return jsonify(pd.to_dict()), 201
    except Exception as ex:
        db.session.rollback()
        return jsonify({'error': str(ex)}), 400


@gestion_horas_bp.route('/api/planificacion-diaria/<int:pd_id>', methods=['DELETE'])
def api_plan_diaria_delete(pd_id: int):
    err = _check_api_access()
    if err:
        return err
    pd = db.session.get(GhPlanificacionDiaria, pd_id)
    if not pd:
        return jsonify({'error': 'Asignación diaria no encontrada'}), 404
    db.session.delete(pd)
    db.session.commit()
    return jsonify({'ok': True})


@gestion_horas_bp.route('/api/planificacion-diaria/disponibles/<int:plan_id>', methods=['GET'])
def api_plan_diaria_disponibles(plan_id: int):
    err = _check_api_access()
    if err:
        return err
    return jsonify({'horasDisponibles': obtener_horas_disponibles(plan_id)})


# ==================== API: EJECUCIÓN & COSECHA LOCAL ====================

@gestion_horas_bp.route('/api/ejecucion', methods=['GET', 'POST'])
def api_ejecucion():
    err = _check_api_access()
    if err:
        return err
    if request.method == 'GET':
        rows = GhEjecucionActividad.query.order_by(GhEjecucionActividad.fecha.desc(), GhEjecucionActividad.id.desc()).limit(500).all()
        return jsonify([e.to_dict() for e in rows])
    data = request.get_json(silent=True) or {}
    try:
        ej = registrar_ejecucion(data)
        return jsonify(ej.to_dict()), 201
    except ValueError as ex:
        return jsonify({'error': str(ex)}), 400


@gestion_horas_bp.route('/api/ejecucion/semana/<codigo_aass>', methods=['GET'])
def api_ejecucion_semana(codigo_aass: str):
    err = _check_api_access()
    if err:
        return err
    sem = GhSemana.query.filter_by(codigo_aass=codigo_aass).first()
    if not sem:
        return jsonify([])
    rows = (
        GhEjecucionActividad.query.filter_by(semana_id=sem.id)
        .order_by(GhEjecucionActividad.fecha.desc(), GhEjecucionActividad.id.desc())
        .all()
    )
    return jsonify([e.to_dict() for e in rows])


@gestion_horas_bp.route('/api/ejecucion/<int:ej_id>', methods=['PUT', 'DELETE'])
def api_ejecucion_detail(ej_id: int):
    err = _check_api_access()
    if err:
        return err
    if request.method == 'DELETE':
        ok = eliminar_ejecucion(ej_id)
        return (jsonify({'ok': True}), 200) if ok else (jsonify({'error': 'No encontrado'}), 404)
    data = request.get_json(silent=True) or {}
    try:
        ej = actualizar_ejecucion(ej_id, data)
        return jsonify(ej.to_dict())
    except ValueError as ex:
        return jsonify({'error': str(ex)}), 400


@gestion_horas_bp.route('/api/ejecucion/recalcular-todo', methods=['POST'])
def api_recalcular_todo():
    err = _check_api_access()
    if err:
        return err
    n = recalcular_todo_ejecuciones()
    return jsonify({'ok': True, 'planificacionesRecalculadas': n})


@gestion_horas_bp.route('/api/ejecucion/cosechas-erp', methods=['GET'])
def api_cosechas_erp():
    err = _check_api_access()
    if err:
        return err
    semana = (request.args.get('semana') or '').strip()
    if not semana:
        sem_act = obtener_semana_actual()
        semana = sem_act.codigo_aass if sem_act else ''
    if not semana:
        return jsonify({'semana': '', 'total_registros': 0, 'datos': []})
    try:
        return jsonify(obtener_cosechas_erp_semana(semana))
    except Exception as ex:
        return jsonify({'error': str(ex), 'datos': []}), 400


# ==================== API: COMPARATIVA, ALERTAS & EXCEL ====================

@gestion_horas_bp.route('/api/comparativa/semana/<codigo_aass>', methods=['GET'])
def api_comparativa_semana(codigo_aass: str):
    err = _check_api_access()
    if err:
        return err
    try:
        return jsonify(obtener_comparativa_semana(codigo_aass))
    except ValueError as ex:
        return jsonify({'error': str(ex)}), 404


@gestion_horas_bp.route('/api/comparativa/dia/<fecha_str>', methods=['GET'])
def api_comparativa_dia(fecha_str: str):
    err = _check_api_access()
    if err:
        return err
    f = parse_fecha(fecha_str)
    if not f:
        return jsonify({'error': 'Fecha inválida'}), 400
    return jsonify(obtener_comparativa_dia(f))


@gestion_horas_bp.route('/api/comparativa/alerta/<codigo_aass>', methods=['GET'])
def api_alerta_horas(codigo_aass: str):
    err = _check_api_access()
    if err:
        return err
    return jsonify(verificar_alerta(codigo_aass))


@gestion_horas_bp.route('/api/resumen/excel', methods=['GET'])
def api_resumen_excel():
    err = _check_api_access()
    if err:
        return err
    semana = (request.args.get('semana') or '').strip() or None
    try:
        buf, filename = generar_excel_resumen(semana)
        return send_file(
            buf,
            as_attachment=True,
            download_name=filename,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
    except Exception as ex:
        return jsonify({'error': str(ex)}), 400


# ==================== API: PERSONAL ====================

@gestion_horas_bp.route('/api/personal/trabajadores', methods=['GET', 'POST'])
def api_trabajadores():
    err = _check_api_access()
    if err:
        return err
    if request.method == 'GET':
        rows = GhTrabajador.query.order_by(GhTrabajador.activo.desc(), GhTrabajador.nombre.asc()).all()
        return jsonify([t.to_dict() for t in rows])
    data = request.get_json(silent=True) or {}
    cedula = (data.get('cedula') or '').strip()
    nombre = (data.get('nombre') or '').strip().upper()
    if not cedula or not nombre:
        return jsonify({'error': 'Cédula y nombre son requeridos'}), 400
    if GhTrabajador.query.filter_by(cedula=cedula).first():
        return jsonify({'error': f'Ya existe un trabajador con cédula {cedula}'}), 400
    area_id = data.get('areaId') or (data.get('area') or {}).get('id')
    t = GhTrabajador(
        cedula=cedula,
        nombre=nombre,
        cargo=(data.get('cargo') or '').strip().upper() or None,
        area_id=int(area_id) if area_id else None,
        activo=True,
    )
    db.session.add(t)
    db.session.commit()
    return jsonify(t.to_dict()), 201


@gestion_horas_bp.route('/api/personal/trabajadores/<int:trab_id>/toggle-activo', methods=['PUT'])
def api_toggle_trabajador(trab_id: int):
    err = _check_api_access()
    if err:
        return err
    t = db.session.get(GhTrabajador, trab_id)
    if not t:
        return jsonify({'error': 'Trabajador no encontrado'}), 404
    t.activo = not bool(t.activo)
    db.session.commit()
    return jsonify(t.to_dict())


@gestion_horas_bp.route('/api/personal/importar-csv', methods=['POST'])
def api_importar_personal():
    err = _check_api_access()
    if err:
        return err
    data = request.get_json(silent=True) or {}
    try:
        res = importar_personal_csv(data.get('rutaArchivo'))
        return jsonify(res)
    except Exception as ex:
        db.session.rollback()
        return jsonify({'error': str(ex)}), 400
