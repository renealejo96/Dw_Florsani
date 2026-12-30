import os
import re
from datetime import date, datetime, time as dt_time, timedelta
from io import BytesIO

from flask import abort, jsonify, redirect, render_template, request, send_file, session, url_for
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func, or_, text

from app.extensions import db
from app.modules.auth.routes import login_required
from app.modules.logistica_transporte import logistica_transporte_bp
from app.modules.logistica_transporte.models import (
    LABORES_TRACTOR,
    LABORES_TRACTOR_MAP,
    MOTIVOS_TIEMPO_MUERTO,
    MOTIVOS_TIEMPO_MUERTO_MAP,
    TIPOS_MATERIAL,
    TIPOS_MATERIAL_MAP,
    LogisticaCarretaCapacidad,
    LogisticaTractorEvento,
    LogisticaTractorGpsPunto,
    LogisticaViaje,
)
from app.modules.logistica_transporte.gps_helper import (
    obtener_poligonos_geojson,
    validar_sello_gps,
)

TRACTOR_GPS_TOKEN = os.environ.get('TRACTOR_GPS_TOKEN', 'FLORSANI-GPS-2026')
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


def _puede_tractor() -> bool:
    """Permite operar la pantalla de registro de tractor (operario) o acceso total de logística."""
    uid = session.get('user_id')
    if not uid:
        return False
    u = User.query.get(uid)
    if not u or not u.is_active:
        return False
    return (
        u.role == 'ADMIN'
        or u.has_permission('logistica_transporte')
        or u.has_permission('control_tractor')
    )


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
    # Orden natural ascendente desde 0 en adelante: 0, 1, 2, 3, 4, 5, CAMION
    s = str(c).strip()
    return (0, int(s), s) if s.isdigit() else (1, 999, s)


def _nombre_unidad(c: str) -> str:
    s = str(c or '').strip()
    return 'Camión' if s.upper() == 'CAMION' else f'Carreta {s}'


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
    es_admin = (u_actual.role == 'ADMIN') if u_actual else False
    modo_operario = False
    if u_actual and not es_admin and not u_actual.has_permission('dashboard_gerencial'):
        perms_u = [p for p in (u_actual.permissions or []) if p]
        modo_operario = ((u_actual.role or '').upper() == 'TRACTORISTA') or (len(perms_u) <= 1)
    return render_template(
        'logistica_transporte/index.html',
        fecha_hoy=ahora.date().isoformat(),
        hora_actual=ahora.strftime('%H:%M'),
        semana_actual=sem_actual,
        usuario_actual_id=u_actual.id if u_actual else None,
        usuario_actual_nombre=(u_actual.full_name or u_actual.username) if u_actual else '',
        es_admin=es_admin,
        modo_operario=modo_operario,
        tipos_material=TIPOS_MATERIAL,
    )


@logistica_transporte_bp.route('/bitacora')
@login_required
def bitacora():
    if not _puede_logistica():
        return redirect(url_for('dashboard'))
    ahora = get_local_now()
    sem_actual, _, _, _ = obtener_semana_por_fecha(ahora.date())
    vista_req = (request.args.get('vista') or 'dashboard').strip().lower()
    vista_inicial = 'bitacora' if vista_req == 'bitacora' else 'dashboard'
    return render_template(
        'logistica_transporte/bitacora.html',
        fecha_hoy=ahora.date().isoformat(),
        semana_actual=sem_actual,
        tipos_material=TIPOS_MATERIAL,
        vista_inicial=vista_inicial,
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
    todos_bloques = sorted({b for blqs in bloques_por_zona.values() for b in blqs}, key=_orden_bloque)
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
        'todos_bloques': todos_bloques,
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
        return jsonify({'ok': False, 'error': f'No existe configuración de volumen para {_nombre_unidad(carreta)} ({capacidad}).'}), 400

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


@logistica_transporte_bp.route('/api/dashboard-series')
@login_required
def api_dashboard_series():
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    ahora = get_local_now()
    hoy = ahora.date()
    sem_actual, _, _, _ = obtener_semana_por_fecha(hoy)
    mat_codigos = [m['codigo'] for m in TIPOS_MATERIAL]

    # 1. KPIs en tiempo real: Hoy y Semana actual (movidos desde Registradora)
    viajes_hoy = LogisticaViaje.query.filter(LogisticaViaje.fecha == hoy).all()
    viajes_sem = LogisticaViaje.query.filter(LogisticaViaje.semana == sem_actual).all()
    m3_hoy = round(sum(float(v.volumen_m3 or 0) for v in viajes_hoy), 2)
    m3_sem = round(sum(float(v.volumen_m3 or 0) for v in viajes_sem), 2)

    por_mat_hoy = {}
    for v in viajes_hoy:
        cods = _parse_materiales(v.tipo_material) or [v.tipo_material]
        share = float(v.volumen_m3 or 0) / max(1, len(cods))
        for mk in cods:
            info = TIPOS_MATERIAL_MAP.get(mk, {})
            por_mat_hoy.setdefault(mk, {
                'codigo': mk,
                'label': info.get('label', mk),
                'icono': info.get('icono', '📦'),
                'viajes': 0,
                'm3': 0.0,
            })
            por_mat_hoy[mk]['viajes'] += 1
            por_mat_hoy[mk]['m3'] = round(por_mat_hoy[mk]['m3'] + share, 2)

    # 2. Datos filtrados para gráficas (corte semanal + corte diario para zoom)
    rows = (
        _aplicar_filtros_viajes(request.args)
        .with_entities(
            LogisticaViaje.fecha,
            LogisticaViaje.semana,
            LogisticaViaje.anio,
            LogisticaViaje.semana_num,
            LogisticaViaje.tipo_material,
            LogisticaViaje.carreta,
            LogisticaViaje.volumen_m3,
        )
        .order_by(LogisticaViaje.fecha.asc())
        .all()
    )

    sem_acc = {}
    dia_acc = {}
    por_mat_flt = {}
    por_car_flt = {}
    total_m3_flt = 0.0
    fechas_vistas = []

    for f_dt, sem_s, anio_i, sem_n, tm_raw, car_s, vol_raw in rows:
        if not f_dt:
            continue
        fechas_vistas.append(f_dt)
        v_f = float(vol_raw or 0)
        total_m3_flt += v_f

        if not sem_s or not anio_i or not sem_n:
            sem_s, anio_i, sem_n, _ = obtener_semana_por_fecha(f_dt)

        cods = _parse_materiales(tm_raw)
        if not cods and tm_raw:
            cods = [str(tm_raw).strip().upper()]
        share = v_f / max(1, len(cods)) if cods else 0.0

        # Acumulador semanal
        if sem_s not in sem_acc:
            lunes = f_dt - timedelta(days=f_dt.weekday())
            domingo = lunes + timedelta(days=6)
            sem_acc[sem_s] = {
                'semana': sem_s,
                'label': f'Sem {sem_s}',
                'anio': int(anio_i or f_dt.isocalendar()[0]),
                'semana_num': int(sem_n or f_dt.isocalendar()[1]),
                'fecha_inicio': lunes.isoformat(),
                'fecha_fin': domingo.isoformat(),
                'total_m3': 0.0,
                'viajes': 0,
                'por_material': {c: 0.0 for c in mat_codigos},
            }
        sa = sem_acc[sem_s]
        sa['total_m3'] += v_f
        sa['viajes'] += 1

        # Acumulador diario
        f_iso = f_dt.isoformat()
        if f_iso not in dia_acc:
            dia_acc[f_iso] = {
                'fecha': f_iso,
                'semana': sem_s,
                'label': f"{f_dt.strftime('%d/%m/%y')} (S{sem_s})",
                'label_corto': f_dt.strftime('%d/%m'),
                'total_m3': 0.0,
                'viajes': 0,
                'por_material': {c: 0.0 for c in mat_codigos},
            }
        da = dia_acc[f_iso]
        da['total_m3'] += v_f
        da['viajes'] += 1

        for mk in cods:
            sa['por_material'][mk] = sa['por_material'].get(mk, 0.0) + share
            da['por_material'][mk] = da['por_material'].get(mk, 0.0) + share
            info = TIPOS_MATERIAL_MAP.get(mk, {})
            por_mat_flt.setdefault(mk, {
                'codigo': mk,
                'label': info.get('label', mk),
                'icono': info.get('icono', '📦'),
                'viajes': 0,
                'm3': 0.0,
            })
            por_mat_flt[mk]['viajes'] += 1
            por_mat_flt[mk]['m3'] = round(por_mat_flt[mk]['m3'] + share, 2)

        por_car_flt.setdefault(car_s, {'carreta': car_s, 'viajes': 0, 'm3': 0.0})
        por_car_flt[car_s]['viajes'] += 1
        por_car_flt[car_s]['m3'] = round(por_car_flt[car_s]['m3'] + v_f, 2)

    serie_semanal = []
    for item in sorted(sem_acc.values(), key=lambda x: (x['anio'], x['semana_num'], x['semana'])):
        item['total_m3'] = round(item['total_m3'], 2)
        item['por_material'] = {k: round(val, 2) for k, val in item['por_material'].items()}
        serie_semanal.append(item)

    # Rellenar días calendario con 0 cuando el rango sea manejable (<= 185 días)
    # para que al hacer zoom a nivel diario se vean claramente todos los días de la semana.
    serie_diaria = []
    if fechas_vistas:
        f_min = min(fechas_vistas)
        f_max = max(fechas_vistas)
        lunes_ini = f_min - timedelta(days=f_min.weekday())
        domingo_fin = f_max - timedelta(days=f_max.weekday()) + timedelta(days=6)
        techo_fin = min(domingo_fin, max(hoy, f_max))
        if (techo_fin - lunes_ini).days <= 185:
            cur = lunes_ini
            while cur <= techo_fin:
                c_iso = cur.isoformat()
                if c_iso in dia_acc:
                    d_item = dia_acc[c_iso]
                    d_item['total_m3'] = round(d_item['total_m3'], 2)
                    d_item['por_material'] = {k: round(val, 2) for k, val in d_item['por_material'].items()}
                    serie_diaria.append(d_item)
                else:
                    s_c, _, _, _ = obtener_semana_por_fecha(cur)
                    serie_diaria.append({
                        'fecha': c_iso,
                        'semana': s_c,
                        'label': f"{cur.strftime('%d/%m/%y')} (S{s_c})",
                        'label_corto': cur.strftime('%d/%m'),
                        'total_m3': 0.0,
                        'viajes': 0,
                        'por_material': {c: 0.0 for c in mat_codigos},
                    })
                cur += timedelta(days=1)
        else:
            for c_iso in sorted(dia_acc.keys()):
                d_item = dia_acc[c_iso]
                d_item['total_m3'] = round(d_item['total_m3'], 2)
                d_item['por_material'] = {k: round(val, 2) for k, val in d_item['por_material'].items()}
                serie_diaria.append(d_item)

    # 3. Métricas de Control de Tractor Externo con los mismos filtros activos del Dashboard
    tractor_dash = {
        'total_eventos': 0,
        'dias_activos': 0,
        'horas_productivo': 0.0,
        'horas_muerto': 0.0,
        'horas_jornada_base': 0.0,
        'horas_no_justificado': 0.0,
        'pct_eficiencia': 0.0,
        'pct_muerto': 0.0,
        'costo_productivo': 0.0,
        'costo_muerto': 0.0,
        'por_labor': [],
        'por_muerto': [],
        'por_bloque': [],
    }
    try:
        _asegurar_tabla_tractor()
        qt = LogisticaTractorEvento.query.filter_by(id_finca=_finca_activa())
        sem_f = (request.args.get('semana') or '').strip()
        if sem_f and sem_f.upper() != 'TODAS':
            qt = qt.filter(LogisticaTractorEvento.semana == sem_f)
        f_des = parse_fecha(request.args.get('fecha_desde'))
        if f_des:
            qt = qt.filter(LogisticaTractorEvento.fecha >= f_des)
        f_has = parse_fecha(request.args.get('fecha_hasta'))
        if f_has:
            qt = qt.filter(LogisticaTractorEvento.fecha <= f_has)
        z_f = (request.args.get('zona') or '').strip()
        if z_f and z_f.upper() != 'TODAS':
            qt = qt.filter(LogisticaTractorEvento.zona == z_f)

        t_rows = qt.filter(LogisticaTractorEvento.hora_fin.isnot(None)).all()
        if t_rows:
            dias_set = {r.fecha for r in t_rows if r.fecha}
            dias_act = max(1, len(dias_set))
            min_prod = 0.0
            min_muerto = 0.0
            c_prod = 0.0
            c_muerto = 0.0
            acc_lab = {}
            acc_mue = {}
            acc_blq = {}
            for r in t_rows:
                d_min = float(r.duracion_min or 0.0)
                d_h = d_min / 60.0
                c_est = d_h * float(r.costo_hora) if r.costo_hora else 0.0
                if r.categoria == 'LABOR_PRODUCTIVA':
                    min_prod += d_min
                    c_prod += c_est
                    meta = LABORES_TRACTOR_MAP.get(r.labor, {'label': r.labor, 'icono': '🚜', 'color': '#0284c7'})
                    lbl = f"{meta['icono']} {meta['label']}"
                    acc_lab[lbl] = acc_lab.get(lbl, 0.0) + d_min
                    if r.bloque:
                        acc_blq[r.bloque] = acc_blq.get(r.bloque, 0.0) + d_min
                else:
                    min_muerto += d_min
                    c_muerto += c_est
                    meta = MOTIVOS_TIEMPO_MUERTO_MAP.get(r.labor, {'label': r.labor, 'icono': '⏸️', 'color': '#d97706'})
                    lbl = f"{meta['icono']} {meta['label']}"
                    acc_mue[lbl] = acc_mue.get(lbl, 0.0) + d_min

            jornada_base_min = dias_act * 8.0 * 60.0
            min_no_just = max(0.0, jornada_base_min - (min_prod + min_muerto))
            tractor_dash = {
                'total_eventos': len(t_rows),
                'dias_activos': dias_act,
                'horas_productivo': round(min_prod / 60.0, 2),
                'horas_muerto': round(min_muerto / 60.0, 2),
                'horas_jornada_base': round(jornada_base_min / 60.0, 2),
                'horas_no_justificado': round(min_no_just / 60.0, 2),
                'pct_eficiencia': round((min_prod / jornada_base_min) * 100.0, 1) if jornada_base_min > 0 else 0.0,
                'pct_muerto': round((min_muerto / jornada_base_min) * 100.0, 1) if jornada_base_min > 0 else 0.0,
                'costo_productivo': round(c_prod, 2),
                'costo_muerto': round(c_muerto, 2),
                'por_labor': [
                    {'label': k, 'minutos': round(v, 1), 'horas': round(v / 60.0, 2)}
                    for k, v in sorted(acc_lab.items(), key=lambda kv: -kv[1])
                ],
                'por_muerto': [
                    {'label': k, 'minutos': round(v, 1), 'horas': round(v / 60.0, 2)}
                    for k, v in sorted(acc_mue.items(), key=lambda kv: -kv[1])
                ],
                'por_bloque': [
                    {'bloque': k, 'minutos': round(v, 1), 'horas': round(v / 60.0, 2)}
                    for k, v in sorted(acc_blq.items(), key=lambda kv: -kv[1])[:12]
                ],
            }
    except Exception:
        db.session.rollback()

    return jsonify({
        'ok': True,
        'fecha_hoy': hoy.isoformat(),
        'semana_actual': sem_actual,
        'hoy': {
            'viajes': len(viajes_hoy),
            'm3': m3_hoy,
            'por_material': list(por_mat_hoy.values()),
        },
        'semana_actual_resumen': {
            'semana': sem_actual,
            'viajes': len(viajes_sem),
            'm3': m3_sem,
        },
        'filtro': {
            'total_viajes': len(rows),
            'total_m3': round(total_m3_flt, 2),
            'por_material': list(por_mat_flt.values()),
            'por_carreta': sorted(por_car_flt.values(), key=lambda x: _orden_carreta(x['carreta'])),
        },
        'materiales': TIPOS_MATERIAL,
        'serie_semanal': serie_semanal,
        'serie_diaria': serie_diaria,
        'tractor': tractor_dash,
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
            return jsonify({'ok': False, 'error': f'Combinación inválida: {_nombre_unidad(car_new)} ({cap_new}).'}), 400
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
            d['id'], d['semana'], d['fecha'], d['hora'], _nombre_unidad(d['carreta']), d['capacidad'],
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


# ==============================================================================
# CONTROL DE TRACTOR EXTERNO: HORAS POR BLOQUE, TIEMPOS MUERTOS Y SELLO GPS
# ==============================================================================
_TRACTOR_SCHEMA_OK = False


def _asegurar_tabla_tractor():
    global _TRACTOR_SCHEMA_OK
    if _TRACTOR_SCHEMA_OK:
        return
    try:
        db.create_all()
        _TRACTOR_SCHEMA_OK = True
    except Exception:
        db.session.rollback()


def _calc_duracion_min(h_ini: dt_time, h_fin: dt_time | None) -> float:
    if not h_ini or not h_fin:
        return 0.0
    m1 = h_ini.hour * 60 + h_ini.minute + (h_ini.second / 60.0)
    m2 = h_fin.hour * 60 + h_fin.minute + (h_fin.second / 60.0)
    if m2 < m1:
        m2 += 24 * 60
    return round(max(0.0, m2 - m1), 1)


@logistica_transporte_bp.route('/tractor')
@login_required
def tractor_control():
    if not _puede_tractor():
        abort(403)
    _asegurar_tabla_tractor()
    bloques_zona = _bloques_por_zona()
    zonas_ord = sorted(bloques_zona.keys())
    hoy_str = get_local_now().date().isoformat()
    usuario_nom = session.get('full_name') or session.get('username') or 'Tractorista'
    return render_template(
        'logistica_transporte/tractor.html',
        hoy_str=hoy_str,
        usuario_nom=usuario_nom,
        bloques_zona=bloques_zona,
        zonas=zonas_ord,
        labores=LABORES_TRACTOR,
        motivos_muerto=MOTIVOS_TIEMPO_MUERTO,
    )


@logistica_transporte_bp.route('/tractor/mapa')
@login_required
def tractor_mapa():
    if not _puede_logistica():
        abort(403)
    _asegurar_tabla_tractor()
    hoy_str = get_local_now().date().isoformat()
    return render_template(
        'logistica_transporte/tractor_mapa.html',
        hoy_str=hoy_str,
        gps_token=TRACTOR_GPS_TOKEN,
    )


@logistica_transporte_bp.route('/api/tractor/resumen')
@login_required
def api_tractor_resumen():
    if not _puede_tractor():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    _asegurar_tabla_tractor()
    f_raw = (request.args.get('fecha') or '').strip()
    f_obj = parse_fecha(f_raw) or get_local_now().date()
    try:
        jornada_h = float(request.args.get('jornada_horas') or 8.0)
    except Exception:
        jornada_h = 8.0

    rows = LogisticaTractorEvento.query.filter_by(
        id_finca=_finca_activa(),
        fecha=f_obj,
    ).order_by(LogisticaTractorEvento.hora_inicio.asc(), LogisticaTractorEvento.id.asc()).all()

    eventos = [r.to_dict() for r in rows]
    en_curso = next((e for e in eventos if e['en_curso']), None)

    min_prod = sum(e['duracion_min'] for e in eventos if e['categoria'] == 'LABOR_PRODUCTIVA' and not e['en_curso'])
    min_muerto = sum(e['duracion_min'] for e in eventos if e['categoria'] == 'TIEMPO_MUERTO' and not e['en_curso'])
    jornada_min = jornada_h * 60.0
    min_no_just = max(0.0, jornada_min - (min_prod + min_muerto))

    por_labor = {}
    por_muerto = {}
    costo_prod = 0.0
    costo_muerto = 0.0
    for e in eventos:
        if e['en_curso']:
            continue
        if e['categoria'] == 'LABOR_PRODUCTIVA':
            por_labor[e['labor_label']] = round(por_labor.get(e['labor_label'], 0.0) + e['duracion_min'], 1)
            costo_prod += float(e['costo_estimado'] or 0.0)
        else:
            por_muerto[e['labor_label']] = round(por_muerto.get(e['labor_label'], 0.0) + e['duracion_min'], 1)
            costo_muerto += float(e['costo_estimado'] or 0.0)

    return jsonify({
        'ok': True,
        'fecha': f_obj.isoformat(),
        'jornada_horas': jornada_h,
        'en_curso': en_curso,
        'eventos': eventos,
        'kpis': {
            'min_productivo': round(min_prod, 1),
            'horas_productivo': round(min_prod / 60.0, 2),
            'pct_productivo': round((min_prod / jornada_min) * 100, 1) if jornada_min > 0 else 0.0,
            'min_muerto': round(min_muerto, 1),
            'horas_muerto': round(min_muerto / 60.0, 2),
            'pct_muerto': round((min_muerto / jornada_min) * 100, 1) if jornada_min > 0 else 0.0,
            'min_no_justificado': round(min_no_just, 1),
            'horas_no_justificado': round(min_no_just / 60.0, 2),
            'pct_no_justificado': round((min_no_just / jornada_min) * 100, 1) if jornada_min > 0 else 0.0,
            'costo_productivo': round(costo_prod, 2),
            'costo_muerto': round(costo_muerto, 2),
            'por_labor': por_labor,
            'por_muerto': por_muerto,
        },
    })


def _resolver_gps_con_respaldo_traccar(lat_raw, lng_raw, acc_raw, f_obj, h_obj):
    """
    Si el navegador no envió GPS (ej. HTTP local en iPhone o permiso bloqueado),
    toma automáticamente el punto más cercano de Traccar Client (±5 min) como sello GPS.
    """
    if lat_raw not in (None, '') and lng_raw not in (None, ''):
        try:
            return float(lat_raw), float(lng_raw), (float(acc_raw) if acc_raw not in (None, '') else None)
        except Exception:
            pass
    try:
        dt_ref = datetime.combine(f_obj, h_obj)
        vent_ini = dt_ref - timedelta(minutes=5)
        vent_fin = dt_ref + timedelta(minutes=5)
        candidatos = LogisticaTractorGpsPunto.query.filter(
            LogisticaTractorGpsPunto.id_finca == _finca_activa(),
            LogisticaTractorGpsPunto.fecha == f_obj,
            LogisticaTractorGpsPunto.timestamp_local >= vent_ini,
            LogisticaTractorGpsPunto.timestamp_local <= vent_fin,
        ).all()
        if candidatos:
            mejor = min(candidatos, key=lambda p: abs((p.timestamp_local - dt_ref).total_seconds()))
            return float(mejor.lat), float(mejor.lng), (float(mejor.precision_m) if mejor.precision_m is not None else None)
    except Exception:
        pass
    return None, None, None


@logistica_transporte_bp.route('/api/tractor/iniciar', methods=['POST'])
@login_required
def api_tractor_iniciar():
    if not _puede_tractor():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    _asegurar_tabla_tractor()
    data = request.get_json() or {}
    f_obj = parse_fecha(data.get('fecha')) or get_local_now().date()
    sem_str, anio, sem_num, _ = obtener_semana_por_fecha(f_obj)
    cat = (data.get('categoria') or 'LABOR_PRODUCTIVA').strip().upper()
    if cat not in ('LABOR_PRODUCTIVA', 'TIEMPO_MUERTO'):
        cat = 'LABOR_PRODUCTIVA'
    labor = (data.get('labor') or ('RASTRA' if cat == 'LABOR_PRODUCTIVA' else 'CAMBIO_APERO')).strip().upper()
    blq = (data.get('bloque') or '').strip().upper() or None
    zona = (data.get('zona') or '').strip() or None
    if cat == 'LABOR_PRODUCTIVA' and not blq:
        return jsonify({'ok': False, 'error': 'Selecciona el bloque para iniciar una labor productiva.'}), 400

    # Si ya había un evento abierto hoy, cerrarlo automáticamente a esta hora para encadenar la jornada sin traslapes
    h_ini = _parse_hora(data.get('hora_inicio'))
    abiertos = LogisticaTractorEvento.query.filter_by(id_finca=_finca_activa(), fecha=f_obj, hora_fin=None).all()
    for ab in abiertos:
        ab.hora_fin = h_ini
        ab.duracion_min = _calc_duracion_min(ab.hora_inicio, h_ini)

    g_lat, g_lng, g_acc = _resolver_gps_con_respaldo_traccar(
        data.get('gps_lat'), data.get('gps_lng'), data.get('gps_acc'), f_obj, h_ini
    )
    gps_res = validar_sello_gps(g_lat, g_lng, bloque_objetivo=blq)
    costo_h = float(data['costo_hora']) if data.get('costo_hora') not in (None, '') else None

    ev = LogisticaTractorEvento(
        id_finca=_finca_activa(),
        fecha=f_obj,
        semana=sem_str,
        anio=anio,
        semana_num=sem_num,
        tractorista_nombre=(data.get('tractorista_nombre') or session.get('full_name') or session.get('username') or 'Tractor Externo').strip(),
        proveedor_tractor=(data.get('proveedor_tractor') or '').strip() or None,
        categoria=cat,
        labor=labor,
        zona=zona,
        bloque=blq,
        hora_inicio=h_ini,
        hora_fin=None,
        duracion_min=0.0,
        costo_hora=costo_h,
        gps_ini_lat=g_lat,
        gps_ini_lng=g_lng,
        gps_ini_acc_m=g_acc,
        gps_ini_bloque_detectado=gps_res['bloque_detectado'],
        gps_ini_dist_m=gps_res['dist_m'],
        gps_ini_estado=gps_res['estado'],
        observaciones=(data.get('observaciones') or '').strip() or None,
        registrado_por=session.get('username') or 'Sistema',
    )
    db.session.add(ev)
    db.session.commit()
    return jsonify({'ok': True, 'evento': ev.to_dict()})


@logistica_transporte_bp.route('/api/tractor/<int:ev_id>/finalizar', methods=['POST'])
@login_required
def api_tractor_finalizar(ev_id):
    if not _puede_tractor():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    ev = LogisticaTractorEvento.query.get_or_404(ev_id)
    data = request.get_json() or {}
    h_fin = _parse_hora(data.get('hora_fin'))
    g_lat, g_lng, g_acc = _resolver_gps_con_respaldo_traccar(
        data.get('gps_lat'), data.get('gps_lng'), data.get('gps_acc'), ev.fecha, h_fin
    )
    gps_res = validar_sello_gps(g_lat, g_lng, bloque_objetivo=ev.bloque)

    ev.hora_fin = h_fin
    ev.duracion_min = _calc_duracion_min(ev.hora_inicio, h_fin)
    ev.gps_fin_lat = g_lat
    ev.gps_fin_lng = g_lng
    ev.gps_fin_acc_m = g_acc
    ev.gps_fin_bloque_detectado = gps_res['bloque_detectado']
    ev.gps_fin_dist_m = gps_res['dist_m']
    ev.gps_fin_estado = gps_res['estado']
    if data.get('observaciones'):
        ev.observaciones = (data.get('observaciones') or '').strip()
    db.session.commit()
    return jsonify({'ok': True, 'evento': ev.to_dict()})


@logistica_transporte_bp.route('/api/tractor/registrar-manual', methods=['POST'])
@login_required
def api_tractor_registrar_manual():
    if not _puede_tractor():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    _asegurar_tabla_tractor()
    data = request.get_json() or {}
    f_obj = parse_fecha(data.get('fecha')) or get_local_now().date()
    sem_str, anio, sem_num, _ = obtener_semana_por_fecha(f_obj)
    cat = (data.get('categoria') or 'LABOR_PRODUCTIVA').strip().upper()
    labor = (data.get('labor') or 'RASTRA').strip().upper()
    blq = (data.get('bloque') or '').strip().upper() or None
    zona = (data.get('zona') or '').strip() or None
    if cat == 'LABOR_PRODUCTIVA' and not blq:
        return jsonify({'ok': False, 'error': 'Selecciona el bloque para registrar la labor.'}), 400
    if not data.get('hora_inicio') or not data.get('hora_fin'):
        return jsonify({'ok': False, 'error': 'Debes ingresar hora de inicio y hora de salida.'}), 400

    h_ini = _parse_hora(data.get('hora_inicio'))
    h_fin = _parse_hora(data.get('hora_fin'))
    dur_min = _calc_duracion_min(h_ini, h_fin)
    if dur_min < 0:
        return jsonify({'ok': False, 'error': 'La hora de salida debe ser mayor o igual a la hora de inicio.'}), 400
    if dur_min == 0:
        dur_min = 1.0

    gps_res = validar_sello_gps(data.get('gps_lat'), data.get('gps_lng'), bloque_objetivo=blq)
    costo_h = float(data['costo_hora']) if data.get('costo_hora') not in (None, '') else None

    ev = LogisticaTractorEvento(
        id_finca=_finca_activa(),
        fecha=f_obj,
        semana=sem_str,
        anio=anio,
        semana_num=sem_num,
        tractorista_nombre=(data.get('tractorista_nombre') or session.get('full_name') or session.get('username') or 'Tractor Externo').strip(),
        proveedor_tractor=(data.get('proveedor_tractor') or '').strip() or None,
        categoria=cat,
        labor=labor,
        zona=zona,
        bloque=blq,
        hora_inicio=h_ini,
        hora_fin=h_fin,
        duracion_min=dur_min,
        costo_hora=costo_h,
        gps_ini_lat=float(data['gps_lat']) if data.get('gps_lat') not in (None, '') else None,
        gps_ini_lng=float(data['gps_lng']) if data.get('gps_lng') not in (None, '') else None,
        gps_ini_acc_m=float(data['gps_acc']) if data.get('gps_acc') not in (None, '') else None,
        gps_ini_bloque_detectado=gps_res['bloque_detectado'],
        gps_ini_dist_m=gps_res['dist_m'],
        gps_ini_estado=gps_res['estado'],
        observaciones=(data.get('observaciones') or '').strip() or None,
        registrado_por=session.get('username') or 'Sistema',
    )
    db.session.add(ev)
    db.session.commit()
    return jsonify({'ok': True, 'evento': ev.to_dict()})


@logistica_transporte_bp.route('/api/tractor/<int:ev_id>', methods=['DELETE'])
@login_required
def api_tractor_eliminar(ev_id):
    if not _puede_tractor():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    ev = LogisticaTractorEvento.query.get_or_404(ev_id)
    db.session.delete(ev)
    db.session.commit()
    return jsonify({'ok': True})


@logistica_transporte_bp.route('/tractor/exportar.xlsx')
@login_required
def tractor_exportar_excel():
    if not _puede_tractor():
        abort(403)
    _asegurar_tabla_tractor()
    f_raw = (request.args.get('fecha') or '').strip()
    f_obj = parse_fecha(f_raw)
    q = LogisticaTractorEvento.query.filter_by(id_finca=_finca_activa())
    if f_obj:
        q = q.filter(LogisticaTractorEvento.fecha == f_obj)
    rows = q.order_by(LogisticaTractorEvento.fecha.desc(), LogisticaTractorEvento.hora_inicio.asc()).limit(5000).all()

    wb = Workbook()
    ws = wb.active
    ws.title = 'Control_Tractor'
    headers = [
        'Fecha', 'Semana', 'Tractorista', 'Categoría', 'Labor / Motivo', 'Zona', 'Bloque',
        'Hora Inicio', 'Hora Fin', 'Duración (min)', 'Duración (h)', 'Costo/h', 'Costo Est.',
        'GPS Inicio', 'Blq GPS Ini', 'Dist Ini (m)', 'GPS Fin', 'Blq GPS Fin', 'Observaciones',
    ]
    fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    font = Font(color='FFFFFF', bold=True)
    for ci, h in enumerate(headers, 1):
        c = ws.cell(1, ci, h)
        c.fill = fill
        c.font = font
        c.alignment = Alignment(horizontal='center')

    for ri, r in enumerate(rows, 2):
        d = r.to_dict()
        vals = [
            d['fecha'], d['semana'], d['tractorista_nombre'], d['categoria'], d['labor_label'],
            d['zona'], d['bloque'], d['hora_inicio'], d['hora_fin'] or 'EN CURSO',
            d['duracion_min'], d['duracion_horas'], d['costo_hora'] or '', d['costo_estimado'] or '',
            d['gps_ini_estado'], d['gps_ini_bloque'], d['gps_ini_dist_m'] if d['gps_ini_dist_m'] is not None else '',
            d['gps_fin_estado'], d['gps_fin_bloque'], d['observaciones'],
        ]
        for ci, v in enumerate(vals, 1):
            ws.cell(ri, ci, v)

    for col in ws.columns:
        ml = max((len(str(c.value or '')) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(ml + 3, 28)

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    suf = f_obj.isoformat() if f_obj else get_local_now().strftime('%Y%m%d')
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=f"control_tractor_{suf}.xlsx",
    )


# ==============================================================================
# TELEMETRÍA GPS CONTINUA (TRACCAR CLIENT ANDROID / iPHONE) & MAPA PYGAN
# ==============================================================================
@logistica_transporte_bp.route('/api/tractor/gps-ping', methods=['GET', 'POST'])
def api_tractor_gps_ping():
    """
    Receptor OsmAnd estándar para Traccar Client (gratis en Android y iPhone).
    URL a configurar en la app:
      https://TU-DOMINIO/logistica-transporte/api/tractor/gps-ping?token=FLORSANI-GPS-2026
    """
    _asegurar_tabla_tractor()
    payload = {}
    json_body = request.get_json(silent=True)
    if isinstance(json_body, dict):
        payload.update(json_body)
    payload.update(request.form.to_dict(flat=True))
    payload.update(request.args.to_dict(flat=True))

    token = str(payload.get('token') or request.headers.get('X-GPS-Token') or '').strip()
    if TRACTOR_GPS_TOKEN and token != TRACTOR_GPS_TOKEN:
        return jsonify({'ok': False, 'error': 'Token GPS inválido'}), 401

    # Soporte para Traccar Client v9+ (JSON con {"location": {"coords": {...}, "battery": {...}}, "device_id": "..."})
    loc_obj = payload.get('location') if isinstance(payload.get('location'), dict) else {}
    coords_obj = loc_obj.get('coords') if isinstance(loc_obj.get('coords'), dict) else {}
    batt_obj = loc_obj.get('battery') if isinstance(loc_obj.get('battery'), dict) else {}

    lat_raw = coords_obj.get('latitude') if coords_obj.get('latitude') is not None else (payload.get('lat') or payload.get('latitude'))
    lon_raw = coords_obj.get('longitude') if coords_obj.get('longitude') is not None else (payload.get('lon') or payload.get('lng') or payload.get('longitude'))
    if lat_raw in (None, '') or lon_raw in (None, ''):
        return jsonify({'ok': False, 'error': 'Faltan coordenadas lat/lon'}), 400
    try:
        lat = float(lat_raw)
        lng = float(lon_raw)
    except Exception:
        return jsonify({'ok': False, 'error': 'Coordenadas inválidas'}), 400

    # Velocidad: Traccar v9+ envía coords.speed en m/s; OsmAnd clásico envía speed en nudos (1 kn = 1.852 km/h)
    vel_kmh = None
    if payload.get('speed_kmh') not in (None, ''):
        try:
            vel_kmh = max(0.0, float(payload['speed_kmh']))
        except Exception:
            vel_kmh = None
    elif coords_obj.get('speed') not in (None, ''):
        try:
            v_ms = float(coords_obj['speed'])
            vel_kmh = max(0.0, v_ms * 3.6) if v_ms >= 0 else 0.0
        except Exception:
            vel_kmh = 0.0
    elif payload.get('speed') not in (None, ''):
        try:
            vel_kmh = max(0.0, float(payload['speed']) * 1.852)
        except Exception:
            vel_kmh = None

    batt = None
    if batt_obj.get('level') not in (None, ''):
        try:
            lv = float(batt_obj['level'])
            batt = round(lv * 100.0, 0) if 0.0 <= lv <= 1.0 else round(lv, 0)
        except Exception:
            pass
    if batt is None:
        for k in ('batt', 'battery', 'bateria'):
            if payload.get(k) not in (None, ''):
                try:
                    lv = float(payload[k])
                    batt = round(lv * 100.0, 0) if 0.0 < lv <= 1.0 else round(lv, 0)
                    break
                except Exception:
                    pass

    acc = None
    if coords_obj.get('accuracy') not in (None, ''):
        try:
            acc = float(coords_obj['accuracy'])
        except Exception:
            pass
    if acc is None:
        for k in ('accuracy', 'acc', 'hdop'):
            if payload.get(k) not in (None, ''):
                try:
                    acc = float(payload[k])
                    break
                except Exception:
                    pass

    ahora_local = get_local_now()
    ts_local = ahora_local
    ts_raw = loc_obj.get('timestamp') or payload.get('timestamp')
    if ts_raw not in (None, ''):
        try:
            if isinstance(ts_raw, str) and ('T' in ts_raw or '-' in ts_raw):
                dt_iso = datetime.fromisoformat(ts_raw.replace('Z', '+00:00'))
                if dt_iso.tzinfo is not None:
                    ts_local = dt_iso.replace(tzinfo=None) - timedelta(hours=5)
                else:
                    ts_local = dt_iso
            else:
                ts_num = float(ts_raw)
                if ts_num > 1e12:
                    ts_num = ts_num / 1000.0
                ts_local = datetime.utcfromtimestamp(ts_num) - timedelta(hours=5)
        except Exception:
            ts_local = ahora_local

    dev_id = str(payload.get('device_id') or payload.get('id') or payload.get('deviceid') or 'tractor-1').strip()[:60]
    gps_res = validar_sello_gps(lat, lng, bloque_objetivo=None)

    pt = LogisticaTractorGpsPunto(
        id_finca=1,
        fecha=ts_local.date(),
        timestamp_local=ts_local,
        device_id=dev_id,
        lat=lat,
        lng=lng,
        velocidad_kmh=round(vel_kmh, 2) if vel_kmh is not None else 0.0,
        bateria=batt,
        precision_m=acc,
        bloque_detectado=gps_res.get('bloque_detectado'),
    )
    db.session.add(pt)
    db.session.commit()
    return jsonify({'ok': True, 'id': pt.id, 'bloque_detectado': pt.bloque_detectado})


@logistica_transporte_bp.route('/api/tractor/mapa-datos')
@login_required
def api_tractor_mapa_datos():
    if not _puede_logistica():
        return jsonify({'ok': False, 'error': 'Sin permiso'}), 403
    _asegurar_tabla_tractor()
    f_obj = parse_fecha(request.args.get('fecha')) or get_local_now().date()
    geo = obtener_poligonos_geojson()

    # 1. Eventos del día (bloques trabajados + sellos GPS)
    evs = LogisticaTractorEvento.query.filter_by(
        id_finca=_finca_activa(),
        fecha=f_obj,
    ).order_by(LogisticaTractorEvento.hora_inicio.asc(), LogisticaTractorEvento.id.asc()).all()

    bloques_trab = {}
    sellos = []
    for e in evs:
        d = e.to_dict()
        if e.categoria == 'LABOR_PRODUCTIVA' and e.bloque:
            blq = e.bloque.strip().upper()
            info = bloques_trab.setdefault(blq, {
                'bloque': blq,
                'zona': e.zona or '',
                'minutos': 0.0,
                'costo': 0.0,
                'labores': set(),
                'eventos': 0,
                'detalle': [],
            })
            info['minutos'] = round(info['minutos'] + float(d['duracion_min'] or 0.0), 1)
            info['costo'] = round(info['costo'] + float(d['costo_estimado'] or 0.0), 2)
            info['labores'].add(f"{d['labor_icono']} {d['labor_label']}")
            info['eventos'] += 1
            info['detalle'].append({
                'labor': f"{d['labor_icono']} {d['labor_label']}",
                'tractorista': d['tractorista_nombre'],
                'hora_inicio': d['hora_inicio'],
                'hora_fin': d['hora_fin'] or 'EN CURSO',
                'en_curso': d['en_curso'],
                'duracion_min': d['duracion_min'],
                'duracion_horas': d['duracion_horas'],
                'costo_estimado': d['costo_estimado'],
                'gps_ini_estado': d['gps_ini_estado'],
                'gps_fin_estado': d['gps_fin_estado'],
                'observaciones': d['observaciones'],
            })
        if e.gps_ini_lat is not None and e.gps_ini_lng is not None:
            sellos.append({
                'tipo': 'INICIO',
                'categoria': e.categoria,
                'labor': f"{d['labor_icono']} {d['labor_label']}",
                'bloque': e.bloque or '',
                'hora': d['hora_inicio'],
                'lat': float(e.gps_ini_lat),
                'lng': float(e.gps_ini_lng),
                'estado': d['gps_ini_estado'],
                'dist_m': d['gps_ini_dist_m'],
            })
        if e.gps_fin_lat is not None and e.gps_fin_lng is not None:
            sellos.append({
                'tipo': 'FIN',
                'categoria': e.categoria,
                'labor': f"{d['labor_icono']} {d['labor_label']}",
                'bloque': e.bloque or '',
                'hora': d['hora_fin'] or '',
                'lat': float(e.gps_fin_lat),
                'lng': float(e.gps_fin_lng),
                'estado': d['gps_fin_estado'],
                'dist_m': d['gps_fin_dist_m'],
            })

    bloques_trab_out = {
        k: {
            'bloque': v['bloque'],
            'zona': v['zona'],
            'minutos': v['minutos'],
            'horas': round(v['minutos'] / 60.0, 2),
            'costo': v['costo'],
            'labores': sorted(v['labores']),
            'eventos': v['eventos'],
            'detalle': v['detalle'],
        }
        for k, v in bloques_trab.items()
    }

    # 2. Puntos GPS continuos (Traccar Client) filtrando ruido de baja precisión (> 25m) y detectando paradas (>= 5 min)
    pts_raw = LogisticaTractorGpsPunto.query.filter_by(
        id_finca=_finca_activa(),
        fecha=f_obj,
    ).order_by(LogisticaTractorGpsPunto.timestamp_local.asc(), LogisticaTractorGpsPunto.id.asc()).limit(4000).all()

    pts = [p for p in pts_raw if p.precision_m is None or float(p.precision_m) <= 25.0]
    if not pts and pts_raw:
        pts = pts_raw

    ruta = [p.to_dict() for p in pts]
    paradas = []
    if len(pts) >= 2:
        grp_ini = None
        grp_pts = []
        for p in pts:
            vel = float(p.velocidad_kmh or 0.0)
            if vel < 1.5:
                if grp_ini is None:
                    grp_ini = p
                    grp_pts = [p]
                else:
                    grp_pts.append(p)
            else:
                if grp_ini is not None and len(grp_pts) >= 2:
                    dur_s = (grp_pts[-1].timestamp_local - grp_ini.timestamp_local).total_seconds()
                    if dur_s >= 300:
                        paradas.append({
                            'hora_inicio': grp_ini.timestamp_local.strftime('%H:%M'),
                            'hora_fin': grp_pts[-1].timestamp_local.strftime('%H:%M'),
                            'duracion_min': round(dur_s / 60.0, 1),
                            'lat': round(sum(x.lat for x in grp_pts) / len(grp_pts), 6),
                            'lng': round(sum(x.lng for x in grp_pts) / len(grp_pts), 6),
                            'bloque': grp_ini.bloque_detectado or 'Fuera de bloque',
                        })
                grp_ini = None
                grp_pts = []
        if grp_ini is not None and len(grp_pts) >= 2:
            dur_s = (grp_pts[-1].timestamp_local - grp_ini.timestamp_local).total_seconds()
            if dur_s >= 300:
                paradas.append({
                    'hora_inicio': grp_ini.timestamp_local.strftime('%H:%M'),
                    'hora_fin': grp_pts[-1].timestamp_local.strftime('%H:%M'),
                    'duracion_min': round(dur_s / 60.0, 1),
                    'lat': round(sum(x.lat for x in grp_pts) / len(grp_pts), 6),
                    'lng': round(sum(x.lng for x in grp_pts) / len(grp_pts), 6),
                    'bloque': grp_ini.bloque_detectado or 'Fuera de bloque',
                })

    # 3. Cuadro comparativo automático: Reportado (Control Tractor) vs Real GPS (Traccar Client)
    gps_por_blq = {}
    gps_min_traslado = 0.0
    gps_min_parado = 0.0
    for i in range(1, len(pts)):
        p_prev = pts[i - 1]
        p_cur = pts[i]
        dt_s = (p_cur.timestamp_local - p_prev.timestamp_local).total_seconds()
        # Ignorar saltos > 10 min (cortes, almuerzo o pantalla congelada)
        if dt_s <= 0 or dt_s > 600:
            continue
        dt_m = dt_s / 60.0
        vel_avg = (float(p_prev.velocidad_kmh or 0.0) + float(p_cur.velocidad_kmh or 0.0)) / 2.0
        blq_p = (p_cur.bloque_detectado or p_prev.bloque_detectado or '').strip().upper()
        if vel_avg < 1.0 and not blq_p:
            gps_min_parado += dt_m
        elif blq_p:
            gps_por_blq[blq_p] = gps_por_blq.get(blq_p, 0.0) + dt_m
        else:
            gps_min_traslado += dt_m

    rep_min_traslado = sum(
        float(e.duracion_min or 0.0)
        for e in evs
        if e.categoria == 'TIEMPO_MUERTO' and e.labor == 'TRASLADO' and e.hora_fin is not None
    )
    rep_min_otros_muertos = sum(
        float(e.duracion_min or 0.0)
        for e in evs
        if e.categoria == 'TIEMPO_MUERTO' and e.labor != 'TRASLADO' and e.hora_fin is not None
    )

    comparativo_gps = []
    todos_blqs = sorted(set(bloques_trab_out.keys()) | set(gps_por_blq.keys()))
    for blq in todos_blqs:
        rep_m = round(float((bloques_trab_out.get(blq) or {}).get('minutos') or 0.0), 1)
        gps_m = round(float(gps_por_blq.get(blq) or 0.0), 1)
        diff_m = round(gps_m - rep_m, 1)
        est = 'OK' if abs(diff_m) <= 10.0 else ('SOLO_GPS' if rep_m == 0 else ('SOLO_REPORTADO' if gps_m == 0 else 'DIFERENCIA'))
        comparativo_gps.append({
            'tipo': 'BLOQUE',
            'concepto': f'Bloque {blq}',
            'bloque': blq,
            'reportado_min': rep_m,
            'gps_min': gps_m,
            'diferencia_min': diff_m,
            'estado': est,
        })

    if rep_min_traslado > 0 or gps_min_traslado > 0:
        r_tr = round(rep_min_traslado, 1)
        g_tr = round(gps_min_traslado, 1)
        comparativo_gps.append({
            'tipo': 'TRASLADO',
            'concepto': '🛣️ Traslados / Fuera de bloque',
            'bloque': '',
            'reportado_min': r_tr,
            'gps_min': g_tr,
            'diferencia_min': round(g_tr - r_tr, 1),
            'estado': 'OK' if abs(g_tr - r_tr) <= 10.0 else 'DIFERENCIA',
        })

    paradas_tot_min = round(sum(p['duracion_min'] for p in paradas), 1)
    if rep_min_otros_muertos > 0 or paradas_tot_min > 0 or gps_min_parado > 0:
        r_mu = round(rep_min_otros_muertos, 1)
        g_mu = round(max(paradas_tot_min, gps_min_parado), 1)
        comparativo_gps.append({
            'tipo': 'PARADA',
            'concepto': '⏸️ Paradas / Tiempos muertos',
            'bloque': '',
            'reportado_min': r_mu,
            'gps_min': g_mu,
            'diferencia_min': round(g_mu - r_mu, 1),
            'estado': 'OK' if abs(g_mu - r_mu) <= 10.0 else 'DIFERENCIA',
        })

    resumen_gps = {
        'min_en_bloques': round(sum(gps_por_blq.values()), 1),
        'min_traslado': round(gps_min_traslado, 1),
        'min_paradas': round(max(paradas_tot_min, gps_min_parado), 1),
        'min_reportado_prod': round(sum(v['minutos'] for v in bloques_trab_out.values()), 1),
        'min_reportado_muerto': round(rep_min_traslado + rep_min_otros_muertos, 1),
    }

    base_url = request.host_url.rstrip('/')
    xf_proto = (request.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower()
    host_only = (request.host or '').split(':')[0].lower()
    is_local_host = host_only in ('localhost', '127.0.0.1') or host_only.startswith(('192.168.', '10.', '172.'))
    if (xf_proto == 'https' or not is_local_host) and base_url.startswith('http://'):
        base_url = 'https://' + base_url[len('http://'):]
    traccar_url = f"{base_url}/logistica-transporte/api/tractor/gps-ping?token={TRACTOR_GPS_TOKEN}"

    return jsonify({
        'ok': True,
        'fecha': f_obj.isoformat(),
        'centroide': geo['centroide'],
        'bbox': geo.get('bbox'),
        'poligonos': geo['poligonos'],
        'bloques_trabajados': bloques_trab_out,
        'sellos': sellos,
        'ruta': ruta,
        'paradas': paradas,
        'comparativo_gps': comparativo_gps,
        'resumen_gps': resumen_gps,
        'traccar_url': traccar_url,
    })

