from datetime import date, datetime

from flask import abort, jsonify, render_template, request, send_file, session

from app.extensions import db
from app.modules.auth.routes import login_required
from app.modules.luces import luces_bp
from app.modules.luces.models import (
    LucesCicloSegmento,
    LucesConfigAlturaVariedad,
    LucesConfigRegla,
    LucesRevisionNocturna,
)
from app.modules.luces.service import (
    asegurar_esquema_y_semillas,
    exportar_excel_luces,
    obtener_dashboard_luces,
    obtener_ronda_nocturna,
    parse_yyww,
    semana_actual_yyww,
    sembrar_en_luz_activos_arranque,
    sincronizar_y_obtener_tablero,
    sumar_semanas_yyww,
)
from app.shared.models import User
from app.shared.utils import get_local_now


def _get_user_activo():
    uid = session.get('user_id')
    if not uid:
        return None
    u = User.query.get(uid)
    return u if (u and u.is_active) else None


def _puede_luces() -> bool:
    """Acceso operativo a Ronda Nocturna e Ingresos/Salidas."""
    u = _get_user_activo()
    if not u:
        return False
    return (
        u.role in ('ADMIN', 'AGRONOMO')
        or u.has_permission('luces')
        or u.has_permission('luces_ronda')
        or u.has_permission('fenogramas')
    )


def _puede_luces_dashboard() -> bool:
    """Acceso al Dashboard Gerencial y Trazabilidad de Luces."""
    u = _get_user_activo()
    if not u:
        return False
    return u.role in ('ADMIN', 'AGRONOMO') or u.has_permission('luces') or u.has_permission('luces_dashboard')


def _puede_luces_config() -> bool:
    """Acceso a Parámetros y Estándares de Altura de Luces."""
    u = _get_user_activo()
    if not u:
        return False
    return u.role in ('ADMIN', 'AGRONOMO') or u.has_permission('luces') or u.has_permission('luces_config')


def _finca_activa() -> int:
    try:
        v = int(session.get('finca_id') or 1)
        return v if v > 0 else 1
    except Exception:
        return 1


def _usuario_actual_nombre() -> str:
    return session.get('full_name') or session.get('username') or 'Usuario'


def _render_luces_vista(vista: str):
    asegurar_esquema_y_semillas()
    sem_def = request.args.get('semana') or semana_actual_yyww()
    _, _, sem_clean = parse_yyww(sem_def)
    hoy_str = get_local_now().date().isoformat()
    semanas_opts = [sumar_semanas_yyww(semana_actual_yyww(), d) for d in range(-4, 5)]
    if sem_clean not in semanas_opts:
        semanas_opts.insert(0, sem_clean)
    return render_template(
        'luces/index.html',
        vista=vista,
        semana_actual=sem_clean,
        semanas_opts=semanas_opts,
        hoy_str=hoy_str,
    )


@luces_bp.route('/')
@login_required
def index():
    if not _puede_luces():
        abort(403)
    return _render_luces_vista('operacion')


@luces_bp.route('/dashboard')
@login_required
def dashboard_view():
    if not _puede_luces_dashboard():
        abort(403)
    return _render_luces_vista('dashboard')


@luces_bp.route('/config')
@login_required
def config_view():
    if not _puede_luces_config():
        abort(403)
    return _render_luces_vista('config')


@luces_bp.route('/api/tablero')
@login_required
def api_tablero():
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    sem = request.args.get('semana') or semana_actual_yyww()
    zona = request.args.get('zona') or 'TODAS'
    prod = request.args.get('producto') or 'TODOS'
    forzar = str(request.args.get('sync') or '').lower() in ('1', 'true', 'si')
    data = sincronizar_y_obtener_tablero(sem, id_finca=_finca_activa(), zona=zona, producto=prod, forzar_reconciliacion=forzar)
    return jsonify({'ok': True, **data})


@luces_bp.route('/api/ciclo/<int:ciclo_id>/ingresar', methods=['POST'])
@login_required
def api_ingresar_luz(ciclo_id):
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    c = LucesCicloSegmento.query.get_or_404(ciclo_id)
    data = request.get_json() or {}
    _, _, sem_corte = parse_yyww(data.get('semana_corte') or semana_actual_yyww())
    altura = data.get('altura_cm')
    alt_val = float(altura) if altura not in (None, '') else None
    obs = (data.get('observaciones') or '').strip()

    # Validar altura mínima si aplica (Hypericum) salvo que se fuerce explícitamente por agrónomo
    regla = LucesConfigRegla.query.filter_by(producto_maestro=c.producto_maestro, actividad=c.actividad, activo=True).first()
    if regla and regla.requiere_altura and not data.get('forzar'):
        if alt_val is None:
            return jsonify({'ok': False, 'error': f'Para {c.producto_maestro} es obligatorio ingresar la altura en cm antes de habilitar luz.'}), 400
        var_parts = [v.strip().upper() for v in str(c.variedad or '').split(',') if v.strip()]
        alt_var = LucesConfigAlturaVariedad.query.filter(
            LucesConfigAlturaVariedad.producto_maestro == c.producto_maestro,
            LucesConfigAlturaVariedad.variedad.in_(var_parts),
            LucesConfigAlturaVariedad.activo == True,
        ).first() if var_parts else None
        a_min = alt_var.altura_min_cm if alt_var else regla.altura_min_cm
        if a_min is not None and alt_val < a_min:
            return jsonify({
                'ok': False,
                'requiere_aplazar': True,
                'error': f'Altura {alt_val} cm menor al mínimo requerido ({a_min} cm) para {c.variedad or c.producto_maestro}. Usa "Aplazar (+1 sem)" para arrastrarlo a la siguiente semana.',
            }), 400

    c.estado = 'CON_LUZ'
    c.semana_ingreso_real = sem_corte
    c.fecha_ingreso_real = get_local_now().date()
    c.altura_ingreso_cm = alt_val
    if regla and regla.semanas_duracion_luz is not None:
        c.semana_salida_programada = sumar_semanas_yyww(sem_corte, regla.semanas_duracion_luz)
    if obs:
        c.observaciones = obs
    c.usuario_registro = _usuario_actual_nombre()
    db.session.commit()
    return jsonify({'ok': True, 'ciclo': c.to_dict()})


@luces_bp.route('/api/ciclo/<int:ciclo_id>/aplazar-ingreso', methods=['POST'])
@login_required
def api_aplazar_ingreso(ciclo_id):
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    c = LucesCicloSegmento.query.get_or_404(ciclo_id)
    data = request.get_json() or {}
    altura = data.get('altura_cm')
    if altura not in (None, ''):
        c.altura_ingreso_cm = float(altura)
    c.estado = 'RETRASADO_INGRESO'
    c.semanas_retraso_ingreso = int(c.semanas_retraso_ingreso or 0) + 1
    motivo = (data.get('observaciones') or 'No cumple altura / desarrollo para ingreso a luz').strip()
    c.observaciones = motivo
    c.usuario_registro = _usuario_actual_nombre()
    db.session.commit()
    return jsonify({'ok': True, 'ciclo': c.to_dict()})


@luces_bp.route('/api/ciclo/<int:ciclo_id>/extender-salida', methods=['POST'])
@login_required
def api_extender_salida(ciclo_id):
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    c = LucesCicloSegmento.query.get_or_404(ciclo_id)
    data = request.get_json() or {}
    c.estado = 'CON_LUZ'
    c.semanas_extension_salida = int(c.semanas_extension_salida or 0) + 1
    if c.semana_salida_programada:
        c.semana_salida_programada = sumar_semanas_yyww(c.semana_salida_programada, 1)
    obs = (data.get('observaciones') or 'Extendido +1 semana por longitud insuficiente').strip()
    c.observaciones = obs
    c.usuario_registro = _usuario_actual_nombre()
    db.session.commit()
    return jsonify({'ok': True, 'ciclo': c.to_dict()})


@luces_bp.route('/api/ciclo/<int:ciclo_id>/sacar-luz', methods=['POST'])
@login_required
def api_sacar_luz(ciclo_id):
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    c = LucesCicloSegmento.query.get_or_404(ciclo_id)
    data = request.get_json() or {}
    _, _, sem_corte = parse_yyww(data.get('semana_corte') or semana_actual_yyww())
    altura = data.get('altura_cm')
    c.estado = 'CERRADO'
    c.semana_salida_real = sem_corte
    c.fecha_salida_real = get_local_now().date()
    if altura not in (None, ''):
        c.altura_salida_cm = float(altura)
    obs = (data.get('observaciones') or '').strip()
    if obs:
        c.observaciones = obs
    c.usuario_registro = _usuario_actual_nombre()
    db.session.commit()
    return jsonify({'ok': True, 'ciclo': c.to_dict()})


@luces_bp.route('/api/arranque-inicial', methods=['POST'])
@login_required
def api_arranque_inicial():
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    data = request.get_json() or {}
    sem = data.get('semana_corte') or semana_actual_yyww()
    res = sembrar_en_luz_activos_arranque(sem, id_finca=_finca_activa(), usuario=_usuario_actual_nombre())
    return jsonify({'ok': True, **res})


@luces_bp.route('/api/dashboard')
@login_required
def api_dashboard_luces():
    if not _puede_luces_dashboard():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    try:
        dias = int(request.args.get('dias') or 30)
    except Exception:
        dias = 30
    zona = request.args.get('zona') or 'TODAS'
    producto = request.args.get('producto') or 'TODOS'
    bloque = request.args.get('bloque') or ''
    data = obtener_dashboard_luces(
        dias=dias,
        zona=zona,
        producto=producto,
        bloque_traza=bloque,
        id_finca=_finca_activa(),
    )
    return jsonify({'ok': True, **data})


@luces_bp.route('/api/ronda')
@login_required
def api_ronda():
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    f_raw = (request.args.get('fecha') or '').strip()
    try:
        f_obj = date.fromisoformat(f_raw[:10]) if f_raw else get_local_now().date()
    except Exception:
        f_obj = get_local_now().date()
    zona = request.args.get('zona') or None
    bloque = request.args.get('bloque') or None
    todos = str(request.args.get('todos') or '').lower() in ('1', 'true', 'si')
    data = obtener_ronda_nocturna(f_obj, zona=zona, bloque=bloque, incluir_todos_bloques=todos, id_finca=_finca_activa())
    return jsonify({'ok': True, **data})


@luces_bp.route('/api/ronda/guardar-lote', methods=['POST'])
@login_required
def api_ronda_guardar_lote():
    if not _puede_luces():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    data = request.get_json() or {}
    f_raw = (data.get('fecha') or '').strip()
    try:
        f_obj = date.fromisoformat(f_raw[:10]) if f_raw else get_local_now().date()
    except Exception:
        f_obj = get_local_now().date()
    iy, iw, _ = f_obj.isocalendar()
    sem_yyww = f"{iy % 100:02d}{iw:02d}"
    items = data.get('items') or []
    fid = _finca_activa()
    resp = _usuario_actual_nombre()
    guardados = 0

    for it in items:
        blq = (it.get('bloque') or '').strip().upper()
        if not blq:
            continue
        est = (it.get('estado_luz') or 'ENCENDIDA_OK').strip().upper()
        if est not in ('ENCENDIDA_OK', 'LAMPARAS_MENOS', 'BLOQUE_APAGADO'):
            est = 'ENCENDIDA_OK'
        try:
            lamp = max(0, int(it.get('lamparas_menos') or 0))
        except Exception:
            lamp = 0
        if est != 'LAMPARAS_MENOS':
            lamp = 0

        seg_key = (it.get('segmento_key') or f"{blq}|{it.get('rango_camas') or ''}|{it.get('variedad') or ''}").strip()[:220]
        rec = LucesRevisionNocturna.query.filter_by(fecha=f_obj, bloque=blq, segmento_key=seg_key).first()
        if not rec:
            rec = LucesRevisionNocturna(
                id_finca=fid,
                fecha=f_obj,
                semana=sem_yyww,
                bloque=blq,
                segmento_key=seg_key,
                zona=(it.get('zona') or 'SIN ZONA').strip(),
            )
            db.session.add(rec)
        rec.zona = (it.get('zona') or rec.zona or 'SIN ZONA').strip()
        rec.rango_camas = (it.get('rango_camas') or '')[:60]
        rec.producto_maestro = (it.get('producto_maestro') or '')[:60]
        rec.variedad = (it.get('variedad') or '')[:100]
        rec.estado_luz = est
        rec.lamparas_menos = lamp
        rec.observaciones = (it.get('observaciones') or '').strip() or None
        rec.responsable = resp
        guardados += 1

    db.session.commit()
    return jsonify({'ok': True, 'guardados': guardados})


@luces_bp.route('/api/config', methods=['GET'])
@login_required
def api_config_get():
    if not _puede_luces_config():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    asegurar_esquema_y_semillas()
    reglas = [r.to_dict() for r in LucesConfigRegla.query.order_by(LucesConfigRegla.producto_maestro, LucesConfigRegla.actividad).all()]
    alturas = [a.to_dict() for a in LucesConfigAlturaVariedad.query.order_by(LucesConfigAlturaVariedad.producto_maestro, LucesConfigAlturaVariedad.variedad).all()]
    return jsonify({'ok': True, 'reglas': reglas, 'alturas': alturas})


@luces_bp.route('/api/config/regla', methods=['POST'])
@login_required
def api_config_regla_save():
    if not _puede_luces_config():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    data = request.get_json() or {}
    rid = data.get('id')
    pm = (data.get('producto_maestro') or '').strip().upper()
    act = (data.get('actividad') or 'SIEMBRA').strip().upper()
    if not pm or act not in ('SIEMBRA', 'PODA'):
        return jsonify({'ok': False, 'error': 'Producto y actividad válidos son obligatorios.'}), 400
    r = LucesConfigRegla.query.get(int(rid)) if rid else LucesConfigRegla.query.filter_by(producto_maestro=pm, actividad=act).first()
    if not r:
        r = LucesConfigRegla(producto_maestro=pm, actividad=act)
        db.session.add(r)
    r.semana_ingreso = int(data.get('semana_ingreso') or 1)
    dur_raw = data.get('semanas_duracion_luz')
    r.semanas_duracion_luz = int(dur_raw) if dur_raw not in (None, '') else None
    r.requiere_altura = bool(data.get('requiere_altura'))
    r.altura_min_cm = float(data['altura_min_cm']) if data.get('altura_min_cm') not in (None, '') else None
    r.altura_max_cm = float(data['altura_max_cm']) if data.get('altura_max_cm') not in (None, '') else None
    r.salida_criterio_agronomo = bool(data.get('salida_criterio_agronomo'))
    r.activo = bool(data.get('activo', True))
    db.session.commit()
    return jsonify({'ok': True, 'regla': r.to_dict()})


@luces_bp.route('/api/config/altura', methods=['POST'])
@login_required
def api_config_altura_save():
    if not _puede_luces_config():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    data = request.get_json() or {}
    aid = data.get('id')
    pm = (data.get('producto_maestro') or 'HYPERICUM').strip().upper()
    var = (data.get('variedad') or '').strip().upper()
    if not var:
        return jsonify({'ok': False, 'error': 'Variedad requerida.'}), 400
    a = LucesConfigAlturaVariedad.query.get(int(aid)) if aid else LucesConfigAlturaVariedad.query.filter_by(producto_maestro=pm, variedad=var).first()
    if not a:
        a = LucesConfigAlturaVariedad(producto_maestro=pm, variedad=var)
        db.session.add(a)
    a.altura_min_cm = float(data.get('altura_min_cm') or 35.0)
    a.altura_max_cm = float(data.get('altura_max_cm') or 45.0)
    a.activo = True
    db.session.commit()
    return jsonify({'ok': True, 'altura': a.to_dict()})


@luces_bp.route('/exportar.xlsx')
@login_required
def exportar_xlsx():
    if not _puede_luces():
        abort(403)
    sem = request.args.get('semana') or semana_actual_yyww()
    buf, fname = exportar_excel_luces(sem, id_finca=_finca_activa())
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=fname,
    )
