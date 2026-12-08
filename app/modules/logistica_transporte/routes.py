import re
from datetime import date, datetime, time as dt_time
from io import BytesIO

from flask import abort, jsonify, redirect, render_template, request, send_file, session, url_for
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func, or_, text

from app.extensions import db
from app.modules.auth.routes import login_required
from app.modules.logistica_transporte import logistica_transporte_bp
from app.modules.logistica_transporte.models import (
    TIPOS_MATERIAL,
    TIPOS_MATERIAL_MAP,
    LogisticaCarretaCapacidad,
    LogisticaViaje,
)
from app.modules.suelo_riego.services.suelo_service import (
    obtener_semana_por_fecha,
    obtener_zonas,
    parse_fecha,
)
from app.shared.models import User
from app.shared.utils import get_local_now


def _puede_logistica() -> bool:
    uid = session.get('user_id')
    if not uid:
        return False
    u = User.query.get(uid)
    if not u or not u.is_active:
        return False
    return u.role == 'ADMIN' or u.has_permission('logistica_transporte')


def _finca_activa() -> int:
    fid = session.get('finca_id')
    try:
        v = int(fid or 1)
        return v if v > 0 else 1
    except Exception:
        return 1


def _parse_hora(raw_h: str | None) -> dt_time:
    if raw_h:
        s = str(raw_h).strip()
        for fmt in ('%H:%M', '%H:%M:%S'):
            try:
                return datetime.strptime(s, fmt).time()
            except ValueError:
                pass
    return get_local_now().time().replace(microsecond=0)


def _parse_materiales(raw_val) -> list[str]:
    """Acepta lista o cadena separada por comas y retorna códigos válidos únicos en orden oficial."""
    if isinstance(raw_val, (list, tuple, set)):
        tokens = [str(x).strip().upper() for x in raw_val]
    else:
        tokens = [t.strip().upper() for t in str(raw_val or '').split(',')]
    sel_set = {t for t in tokens if t in TIPOS_MATERIAL_MAP}
    return [m['codigo'] for m in TIPOS_MATERIAL if m['codigo'] in sel_set]


def _orden_carreta(c: str):
    # Orden natural ascendente desde 0 en adelante: 0, 1, 2, 3, 4, 5
    s = str(c).strip()
    return (0, int(s), s) if s.isdigit() else (1, 999, s)


def _orden_bloque(b: str):
    m = re.match(r'^(\d+)(.*)$', str(b or '').strip().upper())
    return (0, int(m.group(1)), m.group(2)) if m else (1, 0, str(b or '').strip().upper())


def _parse_bloques(raw_val) -> list[str]:
    if isinstance(raw_val, (list, tuple, set)):
        tokens = [str(x).strip().upper() for x in raw_val]
    else:
        tokens = [t.strip().upper() for t in str(raw_val or '').split(',')]
    vistos = []
    for t in tokens:
        t_clean = re.sub(r'^BLQ?\s*', '', t).strip()
        if t_clean and t_clean not in vistos:
            vistos.append(t_clean)
    return sorted(vistos, key=_orden_bloque)


def _bloques_por_zona() -> dict[str, list[str]]:
    """Devuelve mapa {ZONA: [bloques ordenados]} desde dim_bloques + mrt_estado_cultivo_actual."""
    mapa: dict[str, set[str]] = {}
    for q in (
        """
        SELECT DISTINCT TRIM(zona) AS zona, UPPER(TRIM(blq)) AS blq
        FROM dim_bloques
        WHERE zona IS NOT NULL AND TRIM(zona) <> ''
          AND blq IS NOT NULL AND TRIM(blq) <> ''
        """,
        """
        SELECT DISTINCT TRIM(zona) AS zona, UPPER(TRIM(blq)) AS blq
        FROM mrt_estado_cultivo_actual
        WHERE zona IS NOT NULL AND TRIM(zona) <> ''
          AND blq IS NOT NULL AND TRIM(blq) <> ''
        """,
    ):
        try:
            for r in db.session.execute(text(q)).mappings().all():
                z = str(r['zona'] or '').strip()
                b = str(r['blq'] or '').strip().upper()
                if z and b:
                    mapa.setdefault(z, set()).add(b)
        except Exception:
            db.session.rollback()
    return {z: sorted(blqs, key=_orden_bloque) for z, blqs in sorted(mapa.items())}


def _catalogo_carretas() -> dict:
    rows = LogisticaCarretaCapacidad.query.filter_by(activo=True).all()
    por_carreta = {}
    for r in rows:
        d = r.to_dict()
        por_carreta.setdefault(d['carreta'], {})[d['capacidad']] = d

    carretas_ordenadas = []
    for c_key in sorted(por_carreta.keys(), key=_orden_carreta):
        caps = por_carreta[c_key]
        cap_max = caps.get('3/3') or next(iter(caps.values()))
        carretas_ordenadas.append({
            'carreta': c_key,
            'largo_m': cap_max['largo_m'],
            'ancho_m': cap_max['ancho_m'],
            'vol_max_m3': cap_max['volumen_m3'],
            'capacidades': caps,
        })
    return {
        'carretas': carretas_ordenadas,
        'matriz': [r.to_dict() for r in sorted(rows, key=lambda x: (_orden_carreta(x.carreta), {'3/3': 0, '2/3': 1, '1/3': 2}.get(x.capacidad, 9)))],
    }


def _listar_tractoristas() -> list[dict]:
    users = User.query.filter_by(is_active=True).order_by(User.full_name.asc()).all()
    out = []
    for u in users:
        tiene_log = u.has_permission('logistica_transporte')
        es_tract = (u.role or '').upper() in ('TRACTORISTA', 'OPERARIO') or tiene_log
        out.append({
            'id': u.id,
            'username': u.username,
            'full_name': u.full_name or u.username,
            'role': u.role,
            'prioridad': 0 if es_tract else 1,
        })
    out.sort(key=lambda x: (x['prioridad'], (x['full_name'] or '').upper()))
    return out


def _resolver_tractorista(tractorista_user_id=None) -> tuple[int | None, str]:
    uid_req = None
    if tractorista_user_id not in (None, ''):
        try:
            uid_req = int(tractorista_user_id)
        except Exception:
            uid_req = None
    uid_eff = uid_req or session.get('user_id')
    if uid_eff:
        u = User.query.get(uid_eff)
        if u:
            return u.id, (u.full_name or u.username).strip()
    return None, (session.get('full_name') or session.get('username') or 'Tractorista').strip()


# =============================================================================
# VISTAS HTML
# =============================================================================
@logistica_transporte_bp.route('/')
@login_required
def index():
    if not _puede_logistica():
        return redirect(url_for('dashboard'))
    ahora = get_local_now()
    sem_actual, _, _, _ = obtener_semana_por_fecha(ahora.date())
    u_actual = User.query.get(session.get('user_id'))
    return render_template(
        'logistica_transporte/index.html',
        fecha_hoy=ahora.date().isoformat(),
        hora_actual=ahora.strftime('%H:%M'),
        semana_actual=sem_actual,
        usuario_actual_id=u_actual.id if u_actual else None,
        usuario_actual_nombre=(u_actual.full_name or u_actual.username) if u_actual else '',
        es_admin=(u_actual.role == 'ADMIN') if u_actual else False,
        tipos_material=TIPOS_MATERIAL,
    )


@logistica_transporte_bp.route('/bitacora')
@login_required
def bitacora():
    if not _puede_logistica():
        return redirect(url_for('dashboard'))
    ahora = get_local_now()
    sem_actual, _, _, _ = obtener_semana_por_fecha(ahora.date())
    return render_template(
        'logistica_transporte/bitacora.html',
        fecha_hoy=ahora.date().isoformat(),
        semana_actual=sem_actual,
        tipos_material=TIPOS_MATERIAL,
    )


# =============================================================================
# APIs REST
# =============================================================================
@logistica_transporte_bp.route('/api/catalogo')
@login_required
def api_catalogo():
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permisos para Logística y Transporte.'}), 403
    cat = _catalogo_carretas()
    bloques_por_zona = _bloques_por_zona()
    try:
        zonas = sorted(set(obtener_zonas()) | set(bloques_por_zona.keys()))
    except Exception:
        zonas = sorted(bloques_por_zona.keys())
    return jsonify({
        'ok': True,
        'carretas': cat['carretas'],
        'matriz': cat['matriz'],
        'materiales': TIPOS_MATERIAL,
        'tractoristas': _listar_tractoristas(),
        'zonas': zonas,
        'bloques_por_zona': bloques_por_zona,
    })


@logistica_transporte_bp.route('/api/resumen-hoy')
@login_required
def api_resumen_hoy():
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403
    ahora = get_local_now()
    hoy = ahora.date()
    sem_actual, _, _, _ = obtener_semana_por_fecha(hoy)

    viajes_hoy = (
        LogisticaViaje.query
        .filter(LogisticaViaje.fecha == hoy)
        .order_by(LogisticaViaje.id.desc())
        .all()
    )
    viajes_sem = (
        LogisticaViaje.query
        .filter(LogisticaViaje.semana == sem_actual)
        .all()
    )

    m3_hoy = round(sum(float(v.volumen_m3 or 0) for v in viajes_hoy), 2)
    m3_sem = round(sum(float(v.volumen_m3 or 0) for v in viajes_sem), 2)

    por_mat = {}
    por_car = {}
    for v in viajes_hoy:
        cods = _parse_materiales(v.tipo_material) or [v.tipo_material]
        share_m3 = float(v.volumen_m3 or 0) / max(1, len(cods))
        for mk in cods:
            por_mat.setdefault(mk, {'codigo': mk, 'label': TIPOS_MATERIAL_MAP.get(mk, {}).get('label', mk), 'icono': TIPOS_MATERIAL_MAP.get(mk, {}).get('icono', '📦'), 'viajes': 0, 'm3': 0.0})
            por_mat[mk]['viajes'] += 1
            por_mat[mk]['m3'] = round(por_mat[mk]['m3'] + share_m3, 2)

        ck = v.carreta
        por_car.setdefault(ck, {'carreta': ck, 'viajes': 0, 'm3': 0.0})
        por_car[ck]['viajes'] += 1
        por_car[ck]['m3'] = round(por_car[ck]['m3'] + float(v.volumen_m3 or 0), 2)

    return jsonify({
        'ok': True,
        'fecha_hoy': hoy.isoformat(),
        'semana_actual': sem_actual,
        'viajes_hoy': len(viajes_hoy),
        'm3_hoy': m3_hoy,
        'viajes_semana': len(viajes_sem),
        'm3_semana': m3_sem,
        'por_material_hoy': list(por_mat.values()),
        'por_carreta_hoy': sorted(por_car.values(), key=lambda x: _orden_carreta(x['carreta'])),
        'ultimos_viajes_hoy': [v.to_dict() for v in viajes_hoy[:8]],
    })


@logistica_transporte_bp.route('/api/viajes/registrar', methods=['POST'])
@login_required
def api_registrar_viaje():
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permisos para registrar viajes.'}), 403

    data = request.get_json(silent=True) or {}
    carreta = str(data.get('carreta') if data.get('carreta') is not None else '').strip()
    capacidad = str(data.get('capacidad') or '').strip()
    materiales = _parse_materiales(data.get('tipos_material') or data.get('tipo_material'))

    if not carreta:
        return jsonify({'ok': False, 'error': 'Selecciona el número de carreta.'}), 400
    if capacidad not in ('1/3', '2/3', '3/3'):
        return jsonify({'ok': False, 'error': 'Selecciona la capacidad (1/3, 2/3 o 3/3).'}), 400
    if not materiales:
        return jsonify({'ok': False, 'error': 'Selecciona al menos un tipo de material / desecho.'}), 400

    dim = LogisticaCarretaCapacidad.query.filter_by(
        carreta=carreta, capacidad=capacidad, activo=True
    ).first()
    if not dim:
        return jsonify({'ok': False, 'error': f'No existe configuración de volumen para Carreta {carreta} ({capacidad}).'}), 400

    ahora = get_local_now()
    fecha_obj = parse_fecha(data.get('fecha')) or ahora.date()
    hora_obj = _parse_hora(data.get('hora'))
    sem_s, anio_i, sem_n, _ = obtener_semana_por_fecha(fecha_obj)

    # Tractorista siempre bloqueado al usuario con sesión activa (no manipulable desde la registradora)
    tract_id, tract_nombre = _resolver_tractorista(None)
    vol_calc = round(float(dim.alto_m) * float(dim.largo_m) * float(dim.ancho_m), 4)

    bloques_sel = _parse_bloques(data.get('bloques') or data.get('bloques_list'))
    viaje = LogisticaViaje(
        id_finca=_finca_activa(),
        fecha=fecha_obj,
        hora=hora_obj,
        semana=sem_s,
        anio=anio_i,
        semana_num=sem_n,
        carreta=dim.carreta,
        capacidad=dim.capacidad,
        alto_m=dim.alto_m,
        largo_m=dim.largo_m,
        ancho_m=dim.ancho_m,
        volumen_m3=vol_calc,
        tipo_material=','.join(materiales),
        tractorista_user_id=tract_id,
        tractorista_nombre=tract_nombre,
        zona_origen=(data.get('zona_origen') or '').strip() or None,
        bloques=','.join(bloques_sel)[:300],
        observaciones=(data.get('observaciones') or '').strip() or None,
        registrado_por=session.get('username') or 'usuario',
    )
    db.session.add(viaje)
    db.session.commit()
    return jsonify({'ok': True, 'viaje': viaje.to_dict()}), 201


def _aplicar_filtros_viajes(args):
    q = LogisticaViaje.query
    q_txt = (args.get('q') or '').strip()
    semana = (args.get('semana') or '').strip()
    carreta = (args.get('carreta') or '').strip()
    capacidad = (args.get('capacidad') or '').strip()
    tipo_material = (args.get('tipo_material') or '').strip().upper()
    tractorista_id = (args.get('tractorista_user_id') or '').strip()
    zona = (args.get('zona_origen') or '').strip()
    f_desde = parse_fecha(args.get('fecha_desde'))
    f_hasta = parse_fecha(args.get('fecha_hasta'))

    if semana and semana.upper() != 'TODAS':
        q = q.filter(LogisticaViaje.semana == semana)
    if carreta and carreta.upper() != 'TODAS':
        q = q.filter(LogisticaViaje.carreta == carreta)
    if capacidad and capacidad.upper() != 'TODAS':
        q = q.filter(LogisticaViaje.capacidad == capacidad)
    if tipo_material and tipo_material != 'TODOS':
        q = q.filter(LogisticaViaje.tipo_material.ilike(f'%{tipo_material}%'))
    if tractorista_id and tractorista_id.upper() != 'TODOS':
        try:
            q = q.filter(LogisticaViaje.tractorista_user_id == int(tractorista_id))
        except ValueError:
            pass
    if zona and zona.upper() != 'TODAS':
        q = q.filter(func.upper(LogisticaViaje.zona_origen) == zona.upper())
    if f_desde:
        q = q.filter(LogisticaViaje.fecha >= f_desde)
    if f_hasta:
        q = q.filter(LogisticaViaje.fecha <= f_hasta)
    if q_txt:
        like = f'%{q_txt}%'
        q = q.filter(or_(
            LogisticaViaje.tractorista_nombre.ilike(like),
            LogisticaViaje.carreta.ilike(like),
            LogisticaViaje.semana.ilike(like),
            LogisticaViaje.zona_origen.ilike(like),
            LogisticaViaje.bloques.ilike(like),
            LogisticaViaje.observaciones.ilike(like),
            LogisticaViaje.tipo_material.ilike(like),
        ))
    return q


@logistica_transporte_bp.route('/api/viajes/listar')
@login_required
def api_listar_viajes():
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    q = _aplicar_filtros_viajes(request.args)
    total = q.count()
    page = max(1, request.args.get('page', type=int, default=1))
    per_page = max(10, min(request.args.get('per_page', type=int, default=50), 200))

    # Totales agregados del filtro activo
    all_filtered = q.with_entities(
        LogisticaViaje.tipo_material,
        LogisticaViaje.carreta,
        LogisticaViaje.volumen_m3,
    ).all()
    total_m3 = round(sum(float(r[2] or 0) for r in all_filtered), 2)
    por_mat = {}
    por_car = {}
    for tm, car, vol in all_filtered:
        v_f = float(vol or 0)
        cods = _parse_materiales(tm) or [tm]
        share_m3 = v_f / max(1, len(cods))
        for mk in cods:
            por_mat.setdefault(mk, {'codigo': mk, 'label': TIPOS_MATERIAL_MAP.get(mk, {}).get('label', mk), 'icono': TIPOS_MATERIAL_MAP.get(mk, {}).get('icono', '📦'), 'viajes': 0, 'm3': 0.0})
            por_mat[mk]['viajes'] += 1
            por_mat[mk]['m3'] = round(por_mat[mk]['m3'] + share_m3, 2)

        por_car.setdefault(car, {'carreta': car, 'viajes': 0, 'm3': 0.0})
        por_car[car]['viajes'] += 1
        por_car[car]['m3'] = round(por_car[car]['m3'] + v_f, 2)

    rows = (
        q.order_by(LogisticaViaje.fecha.desc(), LogisticaViaje.hora.desc(), LogisticaViaje.id.desc())
        .offset((page - 1) * per_page)
        .limit(per_page)
        .all()
    )

    semanas_disp = [
        r[0]
        for r in db.session.execute(
            text("SELECT DISTINCT semana FROM logistica_viaje WHERE semana IS NOT NULL ORDER BY 1 DESC")
        ).all()
    ]

    return jsonify({
        'ok': True,
        'total': total,
        'total_m3': total_m3,
        'page': page,
        'per_page': per_page,
        'pages': max(1, (total + per_page - 1) // per_page),
        'por_material': list(por_mat.values()),
        'por_carreta': sorted(por_car.values(), key=lambda x: _orden_carreta(x['carreta'])),
        'semanas': semanas_disp,
        'items': [r.to_dict() for r in rows],
    })


@logistica_transporte_bp.route('/api/viajes/<int:viaje_id>/editar', methods=['POST'])
@login_required
def api_editar_viaje(viaje_id):
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    viaje = LogisticaViaje.query.get(viaje_id)
    if not viaje:
        return jsonify({'ok': False, 'error': 'Viaje no encontrado.'}), 404

    data = request.get_json(silent=True) or {}

    if data.get('fecha'):
        f_new = parse_fecha(data.get('fecha'))
        if f_new:
            viaje.fecha = f_new
            sem_s, anio_i, sem_n, _ = obtener_semana_por_fecha(f_new)
            viaje.semana = sem_s
            viaje.anio = anio_i
            viaje.semana_num = sem_n
    if data.get('hora'):
        viaje.hora = _parse_hora(data.get('hora'))

    car_new = str(data.get('carreta') if data.get('carreta') not in (None, '') else viaje.carreta).strip()
    cap_new = str(data.get('capacidad') or viaje.capacidad).strip()
    if car_new != viaje.carreta or cap_new != viaje.capacidad:
        dim = LogisticaCarretaCapacidad.query.filter_by(carreta=car_new, capacidad=cap_new, activo=True).first()
        if not dim:
            return jsonify({'ok': False, 'error': f'Combinación inválida: Carreta {car_new} ({cap_new}).'}), 400
        viaje.carreta = dim.carreta
        viaje.capacidad = dim.capacidad
        viaje.alto_m = dim.alto_m
        viaje.largo_m = dim.largo_m
        viaje.ancho_m = dim.ancho_m
        viaje.volumen_m3 = round(float(dim.alto_m) * float(dim.largo_m) * float(dim.ancho_m), 4)

    if data.get('tipos_material') or data.get('tipo_material'):
        mats_new = _parse_materiales(data.get('tipos_material') or data.get('tipo_material'))
        if not mats_new:
            return jsonify({'ok': False, 'error': 'Selecciona al menos un tipo de material válido.'}), 400
        viaje.tipo_material = ','.join(mats_new)

    if data.get('tractorista_user_id') not in (None, ''):
        tid, tnom = _resolver_tractorista(data.get('tractorista_user_id'))
        viaje.tractorista_user_id = tid
        viaje.tractorista_nombre = tnom

    if 'zona_origen' in data:
        viaje.zona_origen = (data.get('zona_origen') or '').strip() or None
    if 'bloques' in data or 'bloques_list' in data:
        blqs_new = _parse_bloques(data.get('bloques') if 'bloques' in data else data.get('bloques_list'))
        viaje.bloques = ','.join(blqs_new)[:300]
    if 'observaciones' in data:
        viaje.observaciones = (data.get('observaciones') or '').strip() or None

    db.session.commit()
    return jsonify({'ok': True, 'viaje': viaje.to_dict()})


@logistica_transporte_bp.route('/api/viajes/<int:viaje_id>/eliminar', methods=['POST'])
@login_required
def api_eliminar_viaje(viaje_id):
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    viaje = LogisticaViaje.query.get(viaje_id)
    if not viaje:
        return jsonify({'ok': False, 'error': 'Viaje no encontrado.'}), 404
    db.session.delete(viaje)
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': f'Viaje #{viaje_id} eliminado correctamente.'})


@logistica_transporte_bp.route('/exportar/bitacora.xlsx')
@login_required
def exportar_bitacora_excel():
    if not _puede_logistica():
        abort(403)
    rows = (
        _aplicar_filtros_viajes(request.args)
        .order_by(LogisticaViaje.fecha.desc(), LogisticaViaje.hora.desc(), LogisticaViaje.id.desc())
        .limit(15000)
        .all()
    )

    wb = Workbook()
    ws = wb.active
    ws.title = 'Viajes_Carretas'
    headers = [
        'ID', 'Semana', 'Fecha', 'Hora', 'Carreta', 'Capacidad',
        'Alto (m)', 'Largo (m)', 'Ancho (m)', 'Volumen (m³)',
        'Tipo de Material', 'Tractorista', 'Zona Origen', 'Bloques', 'Observaciones', 'Registrado Por',
    ]
    fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    font = Font(color='FFFFFF', bold=True)
    for col, h in enumerate(headers, 1):
        c = ws.cell(row=1, column=col, value=h)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(horizontal='center')

    for r_i, v in enumerate(rows, 2):
        d = v.to_dict()
        vals = [
            d['id'], d['semana'], d['fecha'], d['hora'], f"Carreta {d['carreta']}", d['capacidad'],
            d['alto_m'], d['largo_m'], d['ancho_m'], d['volumen_m3'],
            d['tipo_material_label'], d['tractorista_nombre'], d['zona_origen'], d['bloques'],
            d['observaciones'], d['registrado_por'],
        ]
        for c_i, val in enumerate(vals, 1):
            ws.cell(row=r_i, column=c_i, value=val)

    for col in ws.columns:
        max_len = max((len(str(c.value or '')) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 3, 30)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f"bitacora_viajes_carretas_{get_local_now().strftime('%Y%m%d')}.xlsx",
    )
