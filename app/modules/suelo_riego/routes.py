import io
import os
from collections import defaultdict
from datetime import date, timedelta

from flask import (
    abort,
    current_app,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    send_file,
    send_from_directory,
    session,
    url_for,
)

from sqlalchemy import func, or_, text
from app.extensions import db
from app.modules.auth.routes import login_required, permission_required
from app.modules.estacion_meteorologica.services.weather_service import (
    obtener_lluvia_manual_por_fechas,
    obtener_precipitacion_semanal,
)
from app.modules.estacion_meteorologica.models import ClimaLluviaManual
from app.shared.models import User
from app.shared.utils import get_local_today
from app.modules.suelo_riego import suelo_riego_bp
from app.modules.suelo_riego.models import (
    SueloHojaEvidencia,
    SueloIdealConductividad,
    SueloIdealTensiometro,
    SueloLecturaConductividad,
    SueloLecturaTensiometro,
)
from app.modules.suelo_riego.services.suelo_service import (
    calcular_promedio_tres_puntos,
    enriquecer_lectura_con_ideal,
    evaluar_estado_tensiometro,
    generar_excel_conductividades,
    generar_excel_tensiometros,
    generar_plantilla_csv_conductividades,
    generar_plantilla_csv_ideales,
    guardar_foto_evidencia,
    importar_csv_conductividades,
    importar_csv_ideales,
    importar_excel_historico_conductividades,
    importar_excel_historico_tensiometros,
    normalizar_codigo_bloque,
    normalizar_tipo_gotero,
    normalizar_tipo_muestra,
    obtener_camas_por_bloque,
    obtener_catalogo_bloques,
    obtener_mapa_clima_diario,
    obtener_productos_maestros,
    obtener_semana_por_fecha,
    obtener_zonas,
    parse_fecha,
    parse_float,
    parse_int,
    buscar_ideal_aplicable,
)


def _user_has_perm(perm):
    uid = session.get('user_id')
    if not uid:
        return False
    user = db.session.get(User, uid)
    if not user or not user.is_active:
        return False
    if user.role == 'ADMIN':
        return True
    return user.has_permission(perm)


def _finca_activa():
    try:
        fid = int(session.get('finca_id') or 1)
    except (ValueError, TypeError):
        fid = 1
    return fid if fid > 0 else 1


def _es_modo_operario_sr() -> bool:
    """Devuelve True si el usuario es un operario enfocado en un solo módulo de llenado
    (no ADMIN, sin dashboard gerencial y con <= 1 permiso explícito en Suelo & Riego).
    Admin y Agrónomos multi-módulo ven el encabezado completo con todas las pestañas."""
    uid = session.get('user_id')
    if not uid:
        return False
    user = db.session.get(User, uid)
    if not user or not user.is_active:
        return False
    if user.role == 'ADMIN':
        return False
    if user.has_permission('dashboard_gerencial'):
        return False
    permisos_sr = [
        p for p in ('conductividades', 'tensiometros', 'riegos', 'analisis_satelital')
        if user.has_permission(p)
    ]
    return len(permisos_sr) <= 1


def _render_modulo(vista_inicial='conductividades'):
    hoy = get_local_today()
    semana_actual, _, _, _ = obtener_semana_por_fecha(hoy)
    es_admin = (session.get('role') == 'ADMIN')
    modo_operario = _es_modo_operario_sr()
    return render_template(
        'suelo_riego/index.html',
        vista_inicial=vista_inicial,
        fecha_hoy=hoy.isoformat(),
        semana_actual=semana_actual,
        puede_conductividades=_user_has_perm('conductividades'),
        puede_tensiometros=_user_has_perm('tensiometros'),
        puede_riegos=_puede_riegos(),
        puede_satelital=_puede_analisis_satelital(),
        es_admin=es_admin,
        modo_operario=modo_operario,
        responsable_sesion=(session.get('full_name') or session.get('username') or 'Técnico'),
        finca_activa=_finca_activa(),
        finca_nombre=session.get('finca_nombre') or 'Pyganflor',
    )


@suelo_riego_bp.route('/')
@login_required
def index():
    if _user_has_perm('conductividades'):
        return redirect(url_for('suelo_riego.conductividades'))
    if _user_has_perm('tensiometros'):
        return redirect(url_for('suelo_riego.tensiometros'))
    return redirect(url_for('dashboard'))


@suelo_riego_bp.route('/conductividades')
@login_required
@permission_required('conductividades')
def conductividades():
    return _render_modulo('conductividades')


@suelo_riego_bp.route('/tensiometros')
@login_required
@permission_required('tensiometros')
def tensiometros():
    return _render_modulo('tensiometros')


@suelo_riego_bp.route('/dashboard')
@login_required
def dashboard():
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return redirect(url_for('dashboard'))
    return _render_modulo('dashboard')


@suelo_riego_bp.route('/media/<path:filename>')
@login_required
def media(filename):
    base_dir = os.path.abspath(os.path.join(current_app.root_path, '..', 'uploads', 'suelo_riego'))
    return send_from_directory(base_dir, filename)


# =============================================================================
# API: CATÁLOGO (BLOQUES, ZONAS, PRODUCTOS, EDADES EN VIVO, SEMANAS, IDEALES)
# =============================================================================
@suelo_riego_bp.route('/api/catalogo')
@login_required
def api_catalogo():
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos para Suelo & Riego.'}), 403

    fecha_param = parse_fecha(request.args.get('fecha')) or get_local_today()
    finca_param = parse_int(request.args.get('id_finca'))
    if finca_param is None:
        finca_param = 0 if session.get('role') == 'ADMIN' else _finca_activa()

    semana_actual, anio_actual, sem_num, sem_abs = obtener_semana_por_fecha(fecha_param)
    bloques = obtener_catalogo_bloques(finca_id=finca_param, fecha_ref=fecha_param)
    productos = obtener_productos_maestros()
    zonas = obtener_zonas(finca_id=finca_param)

    sems_cond = [
        r[0]
        for r in db.session.query(SueloLecturaConductividad.semana).distinct().all()
        if r[0]
    ]
    sems_tens = [
        r[0]
        for r in db.session.query(SueloLecturaTensiometro.semana).distinct().all()
        if r[0]
    ]
    sems_drench = []
    try:
        rows_sd = db.session.execute(
            text("SELECT DISTINCT semana FROM drench_items WHERE completado = TRUE AND semana IS NOT NULL")
        ).fetchall()
        for r in rows_sd:
            raw_s = str(r[0] or '').strip().replace('-', '').replace('_', '')
            if len(raw_s) == 6 and raw_s.isdigit():
                sems_drench.append(raw_s[2:])
            elif len(raw_s) == 4 and raw_s.isdigit():
                sems_drench.append(raw_s)
    except Exception:
        pass
    semanas = sorted(set(sems_cond + sems_tens + sems_drench + [semana_actual]), reverse=True)
    semanas_tens = sorted(set(sems_tens + sems_drench + [semana_actual]), reverse=True)

    import re as _re

    def _nat_blq(s):
        m = _re.match(r'^(\d+)(.*)$', str(s or ''))
        return (0, int(m.group(1)), m.group(2)) if m else (1, 0, str(s or ''))

    bloques_tens = sorted(
        {
            r[0]
            for r in db.session.query(SueloLecturaTensiometro.codigo_bloque)
            .filter(SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
            .distinct()
            .all()
            if r[0]
        },
        key=_nat_blq,
    )
    profs_tens = [15, 20, 40, 60]

    prods_cond = sorted(
        {
            r[0]
            for r in db.session.query(SueloLecturaConductividad.producto_maestro).distinct().all()
            if r[0]
        }
    )
    prods_tens = sorted(
        {
            r[0]
            for r in db.session.query(SueloLecturaTensiometro.producto_maestro)
            .filter(SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
            .distinct()
            .all()
            if r[0]
        }
    )
    fechas_tens = [
        r[0].isoformat()
        for r in db.session.query(SueloLecturaTensiometro.fecha)
        .filter(SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
        .distinct()
        .order_by(SueloLecturaTensiometro.fecha.desc())
        .limit(120)
        .all()
        if r[0]
    ]

    # Relaciones reales (producto_maestro, codigo_bloque, zona) para filtros en cascada sin combinaciones vacías
    rel_tens = [
        {'pm': r[0] or '', 'bloque': r[1] or '', 'zona': r[2] or ''}
        for r in db.session.query(
            SueloLecturaTensiometro.producto_maestro,
            SueloLecturaTensiometro.codigo_bloque,
            SueloLecturaTensiometro.zona,
        )
        .filter(SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
        .distinct()
        .all()
    ]
    rel_cond = [
        {'pm': r[0] or '', 'bloque': r[1] or '', 'zona': r[2] or ''}
        for r in db.session.query(
            SueloLecturaConductividad.producto_maestro,
            SueloLecturaConductividad.codigo_bloque,
            SueloLecturaConductividad.zona,
        )
        .distinct()
        .all()
    ]

    ideales = [
        i.to_dict()
        for i in SueloIdealConductividad.query.filter_by(activo=True)
        .order_by(
            SueloIdealConductividad.producto_maestro,
            SueloIdealConductividad.variedad.asc().nullsfirst(),
            SueloIdealConductividad.edad_min,
        )
        .all()
    ]
    ideales_tensiometro = [
        t.to_dict()
        for t in SueloIdealTensiometro.query.filter_by(activo=True)
        .filter(SueloIdealTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
        .order_by(SueloIdealTensiometro.profundidad_cm.asc())
        .all()
    ]

    return jsonify({
        'ok': True,
        'semana_actual': semana_actual,
        'anio_actual': anio_actual,
        'semana_num': sem_num,
        'semana_abs': sem_abs,
        'semanas': semanas,
        'semanas_tensiometro': semanas_tens,
        'bloques_tensiometro': bloques_tens,
        'profundidades_tensiometro': profs_tens,
        'fechas_tensiometro': fechas_tens,
        'relaciones_tensiometro': rel_tens,
        'relaciones_conductividad': rel_cond,
        'bloques': bloques,
        'productos_maestros': productos,
        'productos_conductividad': prods_cond,
        'productos_tensiometro': prods_tens,
        'zonas': zonas,
        'ideales': ideales,
        'ideales_tensiometro': ideales_tensiometro,
    })


@suelo_riego_bp.route('/api/semana-por-fecha')
@login_required
def api_semana_por_fecha():
    f = parse_fecha(request.args.get('fecha')) or get_local_today()
    sem, anio, snum, sem_abs = obtener_semana_por_fecha(f)
    return jsonify({'ok': True, 'semana': sem, 'anio': anio, 'semana_num': snum, 'semana_abs': sem_abs})


@suelo_riego_bp.route('/api/bloque-camas')
@login_required
def api_bloque_camas():
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403
    blq = (request.args.get('bloque') or '').strip()
    fecha_param = parse_fecha(request.args.get('fecha')) or get_local_today()
    finca_param = 0 if session.get('role') == 'ADMIN' else _finca_activa()
    camas = obtener_camas_por_bloque(blq, finca_id=finca_param, fecha_ref=fecha_param)
    return jsonify({'ok': True, 'bloque': normalizar_codigo_bloque(blq), 'camas': camas})


# =============================================================================
# API: CONDUCTIVIDADES (CRUD + FILTRO SEMANAL)
# =============================================================================
@suelo_riego_bp.route('/api/conductividades')
@login_required
def api_listar_conductividades():
    if not _user_has_perm('conductividades'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Conductividades.'}), 403

    q = SueloLecturaConductividad.query
    semana = (request.args.get('semana') or '').strip()
    if semana and semana != 'TODAS':
        q = q.filter(SueloLecturaConductividad.semana == semana)

    pm = (request.args.get('producto_maestro') or '').strip().upper()
    if pm and pm != 'TODOS':
        q = q.filter(SueloLecturaConductividad.producto_maestro == pm)

    tm = (request.args.get('tipo_muestra') or '').strip().upper()
    if tm and tm != 'TODOS':
        q = q.filter(SueloLecturaConductividad.tipo_muestra == tm)

    zona = (request.args.get('zona') or '').strip()
    if zona and zona != 'TODAS':
        q = q.filter(SueloLecturaConductividad.zona == zona)

    emin = parse_int(request.args.get('edad_min'))
    emax = parse_int(request.args.get('edad_max'))
    if emin is not None:
        q = q.filter(SueloLecturaConductividad.edad_semanas >= emin)
    if emax is not None:
        q = q.filter(SueloLecturaConductividad.edad_semanas <= emax)

    rows = q.order_by(
        SueloLecturaConductividad.fecha.desc(),
        SueloLecturaConductividad.id.desc(),
    ).limit(500).all()

    ideales = SueloIdealConductividad.query.filter_by(activo=True).all()
    items = [enriquecer_lectura_con_ideal(r.to_dict(), ideales) for r in rows]
    return jsonify({'ok': True, 'items': items, 'total': len(items)})


def _validar_y_normalizar_cama(bloque, punto_raw, tipo_muestra, fecha_obj, cache=None):
    """Valida que si se indicó una Cama en Sonda/Goteros, exista físicamente en el bloque."""
    s = str(punto_raw or '').strip()
    if not s:
        return True, None, None
    if tipo_muestra == 'PRUEBA_BALDE' and (s.upper().startswith('CUARTO ') or s.upper().startswith('TECNICO ') or s.upper().startswith('TÉCNICO ')):
        return True, s, None

    import re as _re
    m = _re.fullmatch(r'(?:CAMA\s*)?(\d+)', s, flags=_re.IGNORECASE)
    if not m:
        return False, None, f'La cama "{s}" no es válida para el Bloque {bloque}. Escribe o elige una cama existente.'
    num_cama = int(m.group(1))
    if cache is None:
        cache = {}
    if bloque not in cache:
        camas = obtener_camas_por_bloque(bloque, finca_id=0, fecha_ref=fecha_obj)
        cache[bloque] = {int(c['num_cama']) for c in camas if c.get('num_cama') is not None}
    validas = cache[bloque]
    if validas and num_cama not in validas:
        return False, None, f'La cama {num_cama} no existe en el Bloque {bloque} (camas válidas: {min(validas)} a {max(validas)}).'
    if num_cama <= 0:
        return False, None, f'La cama {num_cama} no es válida en el Bloque {bloque}.'
    return True, f'Cama {num_cama}', None


@suelo_riego_bp.route('/api/conductividades/guardar', methods=['POST'])
@login_required
def api_guardar_conductividad():
    if not _user_has_perm('conductividades'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Conductividades.'}), 403

    if request.content_type and 'multipart/form-data' in request.content_type:
        data = request.form.to_dict()
        foto_file = request.files.get('foto')
    else:
        data = request.get_json(silent=True) or {}
        foto_file = None

    rec_id = parse_int(data.get('id'))
    fecha_obj = parse_fecha(data.get('fecha')) or get_local_today()
    sem_calc, anio_calc, sem_num_calc, _ = obtener_semana_por_fecha(fecha_obj)

    bloque = normalizar_codigo_bloque(data.get('codigo_bloque'))
    zona = str(data.get('zona') or '').strip().upper()
    pm = str(data.get('producto_maestro') or '').strip().upper()
    variedad = str(data.get('variedad') or '').strip().upper()
    edad = parse_int(data.get('edad_semanas'))
    tipo_muestra = normalizar_tipo_muestra(data.get('tipo_muestra'))
    punto = str(data.get('punto_muestreo') or '').strip() or None

    ce = parse_float(data.get('ce'))
    ce_inicio = parse_float(data.get('ce_inicio'))
    ce_medio = parse_float(data.get('ce_medio'))
    ce_final = parse_float(data.get('ce_final'))

    ph = parse_float(data.get('ph'))
    ph_inicio = parse_float(data.get('ph_inicio'))
    ph_medio = parse_float(data.get('ph_medio'))
    ph_final = parse_float(data.get('ph_final'))

    nho2 = parse_float(data.get('nho2'))
    nho3 = parse_float(data.get('nho3'))
    aforo = parse_float(data.get('aforo'))
    aforo_inicio = parse_float(data.get('aforo_inicio'))
    aforo_medio = parse_float(data.get('aforo_medio'))
    aforo_final = parse_float(data.get('aforo_final'))
    tipo_gotero = normalizar_tipo_gotero(data.get('tipo_gotero'))
    tiempo_riego_min = parse_int(data.get('tiempo_riego_min')) if tipo_muestra in ('GOTEROS', 'PRUEBA_BALDE') else None
    obs = str(data.get('observaciones') or '').strip() or None

    if tipo_muestra == 'GOTEROS':
        ce_prom = calcular_promedio_tres_puntos(ce_inicio, ce_medio, ce_final)
        if ce_prom is not None:
            ce = ce_prom
        ph_prom = calcular_promedio_tres_puntos(ph_inicio, ph_medio, ph_final)
        if ph_prom is not None:
            ph = ph_prom
        aforo_prom = calcular_promedio_tres_puntos(aforo_inicio, aforo_medio, aforo_final)
        if aforo_prom is not None:
            aforo = aforo_prom
    else:
        ce_inicio = ce_medio = ce_final = None
        ph_inicio = ph_medio = ph_final = None
        aforo = aforo_inicio = aforo_medio = aforo_final = None
        tipo_gotero = None

    if not bloque:
        return jsonify({'ok': False, 'error': 'Debes seleccionar o escribir un Bloque.'}), 400
    cat_validos = {str(b['codigo_bloque']).strip().upper() for b in obtener_catalogo_bloques(finca_id=0, fecha_ref=fecha_obj)}
    if cat_validos and bloque not in cat_validos:
        return jsonify({'ok': False, 'error': f'El bloque "{bloque}" no existe en el plano de la finca. Elige un bloque válido.'}), 400
    cama_ok, punto_norm, cama_err = _validar_y_normalizar_cama(bloque, punto, tipo_muestra, fecha_obj)
    if not cama_ok:
        return jsonify({'ok': False, 'error': cama_err}), 400
    punto = punto_norm
    if not pm:
        return jsonify({'ok': False, 'error': 'Debes indicar el Producto Maestro.'}), 400
    if ce is None and ph is None and nho2 is None and nho3 is None and aforo is None:
        return jsonify({'ok': False, 'error': 'Ingresa al menos un parámetro (CE, pH, NHO2, NHO3 o Aforo).'}), 400
    for ph_v in (ph, ph_inicio, ph_medio, ph_final):
        if ph_v is not None and not (0.0 <= ph_v <= 14.0):
            return jsonify({'ok': False, 'error': 'El pH debe estar entre 0.0 y 14.0.'}), 400
    for af_v in (aforo, aforo_inicio, aforo_medio, aforo_final):
        if af_v is not None and af_v < 0:
            return jsonify({'ok': False, 'error': 'El Aforo no puede ser negativo.'}), 400

    if rec_id:
        reg = SueloLecturaConductividad.query.get(rec_id)
        if not reg:
            return jsonify({'ok': False, 'error': 'Registro no encontrado.'}), 404
    else:
        reg = SueloLecturaConductividad(
            id_finca=_finca_activa(),
            responsable=session.get('full_name') or session.get('username') or 'Técnico',
            user_id=session.get('user_id'),
            origen='CAMPO',
        )
        db.session.add(reg)

    reg.fecha = fecha_obj
    reg.semana = sem_calc
    reg.anio = anio_calc
    reg.semana_num = sem_num_calc
    reg.codigo_bloque = bloque
    reg.zona = zona
    reg.producto_maestro = pm
    reg.variedad = variedad
    reg.edad_semanas = edad
    reg.tipo_muestra = tipo_muestra
    reg.punto_muestreo = punto
    reg.ce = ce
    reg.ce_inicio = ce_inicio
    reg.ce_medio = ce_medio
    reg.ce_final = ce_final
    reg.ph = ph
    reg.ph_inicio = ph_inicio
    reg.ph_medio = ph_medio
    reg.ph_final = ph_final
    reg.nho2 = nho2
    reg.nho3 = nho3
    reg.aforo = aforo
    reg.aforo_inicio = aforo_inicio
    reg.aforo_medio = aforo_medio
    reg.aforo_final = aforo_final
    reg.tipo_gotero = tipo_gotero
    reg.tiempo_riego_min = tiempo_riego_min
    reg.observaciones = obs

    foto_b64 = data.get('foto_base64')
    if foto_file or foto_b64:
        nueva_foto = guardar_foto_evidencia(
            file_storage=foto_file,
            foto_base64=foto_b64,
            subcarpeta='conductividades',
            prefijo=f'cond_{bloque}',
        )
        if nueva_foto:
            reg.foto_path = nueva_foto
    elif str(data.get('eliminar_foto') or '').lower() in ('1', 'true', 'yes'):
        reg.foto_path = None

    db.session.commit()
    ideales = SueloIdealConductividad.query.filter_by(activo=True).all()
    item = enriquecer_lectura_con_ideal(reg.to_dict(), ideales)
    return jsonify({'ok': True, 'item': item, 'mensaje': f'Lectura guardada (Bloque {bloque} · Sem {sem_calc}).'})


@suelo_riego_bp.route('/api/conductividades/guardar-lote', methods=['POST'])
@login_required
def api_guardar_conductividades_lote():
    """Guardado masivo en tabla PC para Sonda, Goteros (3 puntos + aforo + tipo) y Prueba de Balde."""
    if not _user_has_perm('conductividades'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Conductividades.'}), 403

    data = request.get_json(silent=True) or {}
    filas = data.get('filas') or []
    if not isinstance(filas, list) or not filas:
        return jsonify({'ok': False, 'error': 'No hay filas para guardar.'}), 400

    fecha_obj = parse_fecha(data.get('fecha')) or get_local_today()
    sem_calc, anio_calc, sem_num_calc, _ = obtener_semana_por_fecha(fecha_obj)
    tipo_muestra = normalizar_tipo_muestra(data.get('tipo_muestra') or 'SONDA')
    responsable = session.get('full_name') or session.get('username') or 'Técnico'
    finca_id = _finca_activa()

    # Catálogo vivo para autocompletar Zona / Producto / Variedad / Edad si el usuario solo escribió el Bloque
    cat_list = obtener_catalogo_bloques(finca_id=0, fecha_ref=fecha_obj)
    cat_map = {str(b['codigo_bloque']).strip().upper(): b for b in cat_list}

    # Foto opcional de la hoja física (se guarda 1 sola vez y se enlaza a todas las filas + suelo_hoja_evidencia)
    foto_path_lote = None
    foto_b64 = data.get('foto_base64')
    if foto_b64:
        foto_path_lote = guardar_foto_evidencia(
            foto_base64=foto_b64,
            subcarpeta='hojas_sonda' if tipo_muestra == 'SONDA' else 'conductividades',
            prefijo=f'hoja_{tipo_muestra.lower()}_{sem_calc}',
        )

    nuevos = []
    errores = []
    bloques_guardados = []
    zonas_set = set()
    camas_validas_cache = {}

    for idx, row in enumerate(filas, start=1):
        if not isinstance(row, dict):
            continue
        blq_raw = str(row.get('codigo_bloque') or '').strip()
        ce = parse_float(row.get('ce'))
        ce_inicio = parse_float(row.get('ce_inicio'))
        ce_medio = parse_float(row.get('ce_medio'))
        ce_final = parse_float(row.get('ce_final'))

        ph = parse_float(row.get('ph'))
        ph_inicio = parse_float(row.get('ph_inicio'))
        ph_medio = parse_float(row.get('ph_medio'))
        ph_final = parse_float(row.get('ph_final'))

        nho2 = parse_float(row.get('nho2'))
        nho3 = parse_float(row.get('nho3'))
        aforo = parse_float(row.get('aforo'))
        aforo_inicio = parse_float(row.get('aforo_inicio'))
        aforo_medio = parse_float(row.get('aforo_medio'))
        aforo_final = parse_float(row.get('aforo_final'))
        tipo_gotero = normalizar_tipo_gotero(row.get('tipo_gotero'))
        tiempo_riego_min = parse_int(row.get('tiempo_riego_min')) if tipo_muestra in ('GOTEROS', 'PRUEBA_BALDE') else None

        if tipo_muestra == 'GOTEROS':
            ce_p = calcular_promedio_tres_puntos(ce_inicio, ce_medio, ce_final)
            if ce_p is not None:
                ce = ce_p
            ph_p = calcular_promedio_tres_puntos(ph_inicio, ph_medio, ph_final)
            if ph_p is not None:
                ph = ph_p
            aforo_p = calcular_promedio_tres_puntos(aforo_inicio, aforo_medio, aforo_final)
            if aforo_p is not None:
                aforo = aforo_p
        elif tipo_muestra == 'PRUEBA_BALDE':
            # En Prueba de Balde NO se miden nitritos ni nitratos
            nho2 = None
            nho3 = None
            ce_inicio = ce_medio = ce_final = None
            ph_inicio = ph_medio = ph_final = None
            aforo = aforo_inicio = aforo_medio = aforo_final = None
            tipo_gotero = None
        else:
            ce_inicio = ce_medio = ce_final = None
            ph_inicio = ph_medio = ph_final = None
            aforo = aforo_inicio = aforo_medio = aforo_final = None
            tipo_gotero = None

        # Saltar filas completamente en blanco
        if not blq_raw and ce is None and ph is None and nho2 is None and nho3 is None and aforo is None:
            continue

        bloque = normalizar_codigo_bloque(blq_raw)
        if not bloque:
            errores.append(f'Fila #{idx}: falta el código de Bloque.')
            continue
        if cat_map and bloque not in cat_map:
            errores.append(f'Fila #{idx}: el bloque "{bloque}" no existe en el plano de la finca.')
            continue
        if ce is None and ph is None and nho2 is None and nho3 is None and aforo is None:
            errores.append(f'Fila #{idx} (Blq {bloque}): ingresa al menos un valor medido.')
            continue
        for ph_v in (ph, ph_inicio, ph_medio, ph_final):
            if ph_v is not None and not (0.0 <= ph_v <= 14.0):
                errores.append(f'Fila #{idx} (Blq {bloque}): el pH ({ph_v}) debe estar entre 0 y 14.')
                break
        if any(af_v is not None and af_v < 0 for af_v in (aforo, aforo_inicio, aforo_medio, aforo_final)):
            errores.append(f'Fila #{idx} (Blq {bloque}): el Aforo no puede ser negativo.')
            continue

        info = cat_map.get(bloque) or {}
        zona = str(row.get('zona') or info.get('zona') or '').strip().upper()
        pm = str(row.get('producto_maestro') or info.get('producto_maestro') or '').strip().upper()
        variedad = str(row.get('variedad') or info.get('variedad_principal') or '').strip().upper()
        edad = parse_int(row.get('edad_semanas'))
        if edad is None and info.get('edad_semanas_sugerida') is not None:
            edad = int(info['edad_semanas_sugerida'])
        if not pm:
            pm = 'SIN CULTIVO'

        punto_raw = str(row.get('punto_muestreo') or '').strip()
        cama_ok, punto, cama_err = _validar_y_normalizar_cama(
            bloque, punto_raw, tipo_muestra, fecha_obj, cache=camas_validas_cache
        )
        if not cama_ok:
            errores.append(f'Fila #{idx}: {cama_err}')
            continue
        obs = str(row.get('observaciones') or '').strip() or None

        # En Prueba de Balde: evitar duplicación — si ya existe una fila para (finca, fecha, bloque, PRUEBA_BALDE, tiempo_riego_min), actualizarla (UPSERT)
        reg = None
        if tipo_muestra == 'PRUEBA_BALDE':
            reg = SueloLecturaConductividad.query.filter_by(
                id_finca=finca_id,
                fecha=fecha_obj,
                codigo_bloque=bloque,
                tipo_muestra='PRUEBA_BALDE',
                tiempo_riego_min=tiempo_riego_min,
            ).first()
        if reg is not None:
            reg.semana = sem_calc
            reg.anio = anio_calc
            reg.semana_num = sem_num_calc
            reg.zona = zona
            reg.producto_maestro = pm
            reg.variedad = variedad
            reg.edad_semanas = edad
            reg.punto_muestreo = punto
            reg.ce = ce
            reg.ph = ph
            reg.observaciones = obs
            reg.responsable = responsable
            reg.user_id = session.get('user_id')
        else:
            reg = SueloLecturaConductividad(
                id_finca=finca_id,
                fecha=fecha_obj,
                semana=sem_calc,
                anio=anio_calc,
                semana_num=sem_num_calc,
                codigo_bloque=bloque,
                zona=zona,
                producto_maestro=pm,
                variedad=variedad,
                edad_semanas=edad,
                tipo_muestra=tipo_muestra,
                punto_muestreo=punto,
                ce=ce,
                ce_inicio=ce_inicio,
                ce_medio=ce_medio,
                ce_final=ce_final,
                ph=ph,
                ph_inicio=ph_inicio,
                ph_medio=ph_medio,
                ph_final=ph_final,
                nho2=nho2,
                nho3=nho3,
                aforo=aforo,
                aforo_inicio=aforo_inicio,
                aforo_medio=aforo_medio,
                aforo_final=aforo_final,
                tipo_gotero=tipo_gotero,
                tiempo_riego_min=tiempo_riego_min,
                foto_path=foto_path_lote,
                observaciones=obs,
                responsable=responsable,
                user_id=session.get('user_id'),
                origen='CAMPO',
            )
            db.session.add(reg)
        nuevos.append(reg)
        bloques_guardados.append(bloque)
        if zona:
            zonas_set.add(zona)

    if errores:
        db.session.rollback()
        return jsonify({'ok': False, 'error': ' · '.join(errores[:5]), 'errores': errores}), 400
    if not nuevos:
        return jsonify({'ok': False, 'error': 'Escribe al menos una fila con Bloque y datos válidos.'}), 400

    # Si adjuntó foto de hoja física, registrarla también en la galería suelo_hoja_evidencia
    if foto_path_lote and tipo_muestra == 'SONDA':
        hoja = SueloHojaEvidencia(
            id_finca=finca_id,
            fecha=fecha_obj,
            semana=sem_calc,
            tipo_muestra=tipo_muestra,
            zona=', '.join(sorted(zonas_set))[:80],
            bloques_ref=(str(data.get('bloques_ref') or '').strip() or (', '.join(dict.fromkeys(bloques_guardados))))[:200],
            observaciones=f'Cargada junto con lote de {len(nuevos)} lecturas',
            foto_path=foto_path_lote,
            responsable=responsable,
            user_id=session.get('user_id'),
        )
        db.session.add(hoja)

    db.session.commit()
    return jsonify({
        'ok': True,
        'guardados': len(nuevos),
        'semana': sem_calc,
        'items': [r.to_dict() for r in nuevos],
        'mensaje': f'✅ {len(nuevos)} lectura(s) de {tipo_muestra.replace("_", " ")} guardadas en PostgreSQL (Sem {sem_calc}).',
    })


@suelo_riego_bp.route('/api/goteros-bloques-por-tecnico')
@login_required
def api_goteros_bloques_por_tecnico():
    """
    Para Prueba de Balde: agrupa por Técnico de Riego / Cuarto de Bombeo (C1..C5)
    los bloques que fueron cargados en GOTEROS en la semana seleccionada (y todos los bloques del técnico).
    """
    if not _user_has_perm('conductividades'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Conductividades.'}), 403

    fecha_param = parse_fecha(request.args.get('fecha')) or get_local_today()
    sem_param = (request.args.get('semana') or '').strip()
    fecha_got_raw = (request.args.get('fecha_goteros') or '').strip()
    if sem_param:
        sem_ref = sem_param
    else:
        sem_ref, _, _, _ = obtener_semana_por_fecha(fecha_param)

    finca_param = 0 if session.get('role') == 'ADMIN' else _finca_activa()

    # Fechas disponibles con GOTEROS en la semana seleccionada (deduplicando bloques por fecha)
    got_sem_all = (
        db.session.query(
            SueloLecturaConductividad.fecha,
            SueloLecturaConductividad.codigo_bloque,
            SueloLecturaConductividad.tiempo_riego_min,
        )
        .filter(
            SueloLecturaConductividad.tipo_muestra == 'GOTEROS',
            SueloLecturaConductividad.semana == sem_ref,
        )
        .all()
    )
    blqs_por_fecha_got = defaultdict(set)
    for f_g, b_g, _ in got_sem_all:
        if f_g and b_g:
            blqs_por_fecha_got[f_g].add(normalizar_codigo_bloque(b_g))
    fechas_got_ordenadas = sorted(blqs_por_fecha_got.keys(), reverse=True)
    fechas_goteros_list = [
        {'fecha': fg.isoformat(), 'bloques': len(blqs_por_fecha_got[fg])}
        for fg in fechas_got_ordenadas
    ]

    # Determinar fecha de Goteros activa: si el usuario escogió una fecha específica usarla;
    # si es 'TODAS' mostrar toda la semana; por defecto escoger la fecha de Goteros que coincida con fecha_param o la más reciente.
    fecha_got_activa = 'TODAS'
    fecha_got_obj = None
    if fecha_got_raw.upper() == 'TODAS':
        fecha_got_activa = 'TODAS'
    elif fecha_got_raw:
        fg_p = parse_fecha(fecha_got_raw)
        if fg_p and fg_p in blqs_por_fecha_got:
            fecha_got_obj = fg_p
            fecha_got_activa = fg_p.isoformat()
        elif fechas_got_ordenadas:
            fecha_got_obj = fechas_got_ordenadas[0]
            fecha_got_activa = fecha_got_obj.isoformat()
    elif fechas_got_ordenadas:
        if fecha_param in blqs_por_fecha_got:
            fecha_got_obj = fecha_param
        else:
            fecha_got_obj = fechas_got_ordenadas[0]
        fecha_got_activa = fecha_got_obj.isoformat()

    fecha_corte_cat = fecha_got_obj or fecha_param
    cat_list = obtener_catalogo_bloques(finca_id=finca_param, fecha_ref=fecha_corte_cat)
    cat_map = {}
    for b in cat_list:
        cod_norm = normalizar_codigo_bloque(b.get('codigo_bloque'))
        if cod_norm and cod_norm not in cat_map:
            cat_map[cod_norm] = b

    # Bloques cargados en GOTEROS (filtrados por la fecha de Goteros elegida, sin duplicar aunque tengan 2+ mediciones)
    bloques_goteros_sem = set()
    pases_por_blq_got = defaultdict(set)
    lecturas_por_blq_got = defaultdict(int)
    for f_g, b_g, t_min in got_sem_all:
        if fecha_got_obj is not None and f_g != fecha_got_obj:
            continue
        cod_n = normalizar_codigo_bloque(b_g)
        if not cod_n:
            continue
        bloques_goteros_sem.add(cod_n)
        lecturas_por_blq_got[cod_n] += 1
        if t_min in (7, 10):
            pases_por_blq_got[cod_n].add(int(t_min))

    # Bloques que ya tienen PRUEBA_BALDE (en la fecha de balde o en la semana)
    q_balde = db.session.query(
        SueloLecturaConductividad.codigo_bloque,
        SueloLecturaConductividad.tiempo_riego_min,
    ).filter(
        SueloLecturaConductividad.tipo_muestra == 'PRUEBA_BALDE',
        SueloLecturaConductividad.semana == sem_ref,
    )
    if fecha_got_obj is not None:
        q_balde_f = q_balde.filter(SueloLecturaConductividad.fecha == fecha_param).all()
        balde_rows = q_balde_f if q_balde_f else q_balde.all()
    else:
        balde_rows = q_balde.all()
    bloques_balde_sem = {normalizar_codigo_bloque(r[0]) for r in balde_rows if r[0]}
    pases_balde_por_blq = defaultdict(set)
    for b_r, t_r in balde_rows:
        if b_r and t_r in (7, 10):
            pases_balde_por_blq[normalizar_codigo_bloque(b_r)].add(int(t_r))

    # Semanas disponibles con datos de GOTEROS (para selector rápido)
    sems_got = [
        r[0]
        for r in db.session.query(SueloLecturaConductividad.semana)
        .filter(SueloLecturaConductividad.tipo_muestra == 'GOTEROS')
        .distinct()
        .all()
        if r[0]
    ]
    sems_got = sorted(set(sems_got + [sem_ref]), reverse=True)[:30]

    # Agrupar por técnico de riego / cuarto de bombeo
    import re as _re

    def _nat_blq(s):
        m = _re.match(r'^(\d+)(.*)$', str(s or ''))
        return (0, int(m.group(1)), m.group(2)) if m else (1, 0, str(s or ''))

    por_tec = {}
    for cod, info in cat_map.items():
        tec = str(info.get('tecnico_riego') or '').strip().upper() or 'SIN_TECNICO'
        entry = por_tec.setdefault(tec, {
            'tecnico': tec,
            'zonas': set(),
            'bloques_goteros': [],
            'todos_bloques': [],
            'bloques_con_balde': [],
        })
        if info.get('zona'):
            entry['zonas'].add(info['zona'])
        b_item = {
            'codigo_bloque': cod,
            'zona': info.get('zona') or '',
            'producto_maestro': info.get('producto_maestro') or '',
            'variedad': info.get('variedad_principal') or '',
            'edad_semanas': info.get('edad_semanas_sugerida'),
            'tiene_goteros': cod in bloques_goteros_sem,
            'lecturas_goteros': int(lecturas_por_blq_got.get(cod, 0)),
            'pases_goteros': sorted(pases_por_blq_got.get(cod, set())),
            'tiene_balde': cod in bloques_balde_sem,
            'pases_balde': sorted(pases_balde_por_blq.get(cod, set())),
        }
        entry['todos_bloques'].append(b_item)
        if cod in bloques_goteros_sem:
            entry['bloques_goteros'].append(b_item)
        if cod in bloques_balde_sem:
            entry['bloques_con_balde'].append(cod)

    tecnicos_out = []
    for tec in sorted(por_tec.keys()):
        e = por_tec[tec]
        e['zonas'] = sorted(e['zonas'])
        e['bloques_goteros'].sort(key=lambda x: _nat_blq(x['codigo_bloque']))
        e['todos_bloques'].sort(key=lambda x: _nat_blq(x['codigo_bloque']))
        e['bloques_con_balde'] = sorted(e['bloques_con_balde'], key=_nat_blq)
        e['total_goteros'] = len(e['bloques_goteros'])
        e['total_bloques'] = len(e['todos_bloques'])
        tecnicos_out.append(e)

    return jsonify({
        'ok': True,
        'semana': sem_ref,
        'semanas_goteros': sems_got,
        'fechas_goteros': fechas_goteros_list,
        'fecha_goteros_activa': fecha_got_activa,
        'total_bloques_goteros': len(bloques_goteros_sem),
        'tecnicos': tecnicos_out,
    })


@suelo_riego_bp.route('/api/conductividades/<int:rec_id>/eliminar', methods=['POST'])
@login_required
def api_eliminar_conductividad(rec_id):
    if not _user_has_perm('conductividades'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Conductividades.'}), 403
    reg = SueloLecturaConductividad.query.get(rec_id)
    if not reg:
        return jsonify({'ok': False, 'error': 'Registro no encontrado.'}), 404
    db.session.delete(reg)
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': 'Registro eliminado.'})


# =============================================================================
# API: HOJAS FÍSICAS DE REGISTRO (FOTOS DE HOJA DE CAMPO — SONDA)
# =============================================================================
@suelo_riego_bp.route('/api/hojas-evidencia')
@login_required
def api_listar_hojas_evidencia():
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    q = SueloHojaEvidencia.query
    tm = (request.args.get('tipo_muestra') or 'SONDA').strip().upper()
    if tm and tm != 'TODOS':
        q = q.filter(SueloHojaEvidencia.tipo_muestra == tm)
    semana = (request.args.get('semana') or '').strip()
    if semana and semana.upper() != 'TODAS':
        q = q.filter(SueloHojaEvidencia.semana == semana)
    zona = (request.args.get('zona') or '').strip()
    if zona and zona.upper() != 'TODAS':
        q = q.filter(func.upper(SueloHojaEvidencia.zona) == zona.upper())

    rows = q.order_by(SueloHojaEvidencia.fecha.desc(), SueloHojaEvidencia.id.desc()).limit(100).all()
    return jsonify({'ok': True, 'items': [r.to_dict() for r in rows], 'total': len(rows)})


@suelo_riego_bp.route('/api/hojas-evidencia/subir', methods=['POST'])
@login_required
def api_subir_hoja_evidencia():
    if not _user_has_perm('conductividades'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Conductividades.'}), 403

    if request.content_type and 'multipart/form-data' in request.content_type:
        data = request.form.to_dict()
        files = request.files.getlist('fotos') or ([request.files['foto']] if 'foto' in request.files else [])
        fotos_b64 = []
    else:
        data = request.get_json(silent=True) or {}
        files = []
        raw_b64 = data.get('fotos_base64')
        if isinstance(raw_b64, list):
            fotos_b64 = [x for x in raw_b64 if x]
        elif data.get('foto_base64'):
            fotos_b64 = [data.get('foto_base64')]
        else:
            fotos_b64 = []

    if not files and not fotos_b64:
        return jsonify({'ok': False, 'error': 'Selecciona o toma al menos una foto de la hoja física.'}), 400

    fecha_obj = parse_fecha(data.get('fecha')) or get_local_today()
    sem_calc, _, _, _ = obtener_semana_por_fecha(fecha_obj)
    tm = normalizar_tipo_muestra(data.get('tipo_muestra') or 'SONDA')
    zona = str(data.get('zona') or '').strip().upper()
    bloques_ref = str(data.get('bloques_ref') or '').strip()[:200]
    obs = str(data.get('observaciones') or '').strip() or None
    responsable = session.get('full_name') or session.get('username') or 'Técnico'

    creados = []
    for f_storage in files:
        if not getattr(f_storage, 'filename', ''):
            continue
        path_rel = guardar_foto_evidencia(
            file_storage=f_storage,
            subcarpeta='hojas_sonda',
            prefijo=f'hoja_{tm.lower()}_{sem_calc}',
        )
        if path_rel:
            reg = SueloHojaEvidencia(
                id_finca=_finca_activa(),
                fecha=fecha_obj,
                semana=sem_calc,
                tipo_muestra=tm,
                zona=zona,
                bloques_ref=bloques_ref,
                observaciones=obs,
                foto_path=path_rel,
                responsable=responsable,
                user_id=session.get('user_id'),
            )
            db.session.add(reg)
            creados.append(reg)

    for b64 in fotos_b64:
        path_rel = guardar_foto_evidencia(
            foto_base64=b64,
            subcarpeta='hojas_sonda',
            prefijo=f'hoja_{tm.lower()}_{sem_calc}',
        )
        if path_rel:
            reg = SueloHojaEvidencia(
                id_finca=_finca_activa(),
                fecha=fecha_obj,
                semana=sem_calc,
                tipo_muestra=tm,
                zona=zona,
                bloques_ref=bloques_ref,
                observaciones=obs,
                foto_path=path_rel,
                responsable=responsable,
                user_id=session.get('user_id'),
            )
            db.session.add(reg)
            creados.append(reg)

    if not creados:
        return jsonify({'ok': False, 'error': 'No se pudo procesar ninguna imagen válida.'}), 400

    db.session.commit()
    return jsonify({
        'ok': True,
        'items': [c.to_dict() for c in creados],
        'mensaje': f'{len(creados)} foto(s) de hoja física guardada(s) (Sem {sem_calc}).',
    })


@suelo_riego_bp.route('/api/hojas-evidencia/<int:hoja_id>/eliminar', methods=['POST'])
@login_required
def api_eliminar_hoja_evidencia(hoja_id):
    if not _user_has_perm('conductividades'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Conductividades.'}), 403
    reg = SueloHojaEvidencia.query.get(hoja_id)
    if not reg:
        return jsonify({'ok': False, 'error': 'Hoja de evidencia no encontrada.'}), 404
    db.session.delete(reg)
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': 'Foto de hoja física eliminada.'})


# =============================================================================
# API: TENSIOMETRÍA (BASE FUNCIONAL LISTA PARA EXTENDER MAÑANA)
# =============================================================================
@suelo_riego_bp.route('/api/tensiometros')
@login_required
def api_listar_tensiometros():
    if not _user_has_perm('tensiometros'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Tensiometría.'}), 403

    q = SueloLecturaTensiometro.query
    semana = (request.args.get('semana') or '').strip()
    if semana and semana != 'TODAS':
        q = q.filter(SueloLecturaTensiometro.semana == semana)

    pm = (request.args.get('producto_maestro') or '').strip().upper()
    if pm and pm != 'TODOS':
        q = q.filter(SueloLecturaTensiometro.producto_maestro == pm)

    zona = (request.args.get('zona') or '').strip()
    if zona and zona != 'TODAS':
        q = q.filter(SueloLecturaTensiometro.zona == zona)

    rows = q.order_by(
        SueloLecturaTensiometro.fecha.desc(),
        SueloLecturaTensiometro.id.desc(),
    ).limit(500).all()
    return jsonify({'ok': True, 'items': [r.to_dict() for r in rows], 'total': len(rows)})


@suelo_riego_bp.route('/api/tensiometros/guardar', methods=['POST'])
@login_required
def api_guardar_tensiometro():
    if not _user_has_perm('tensiometros'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Tensiometría.'}), 403

    if request.content_type and 'multipart/form-data' in request.content_type:
        data = request.form.to_dict()
        foto_file = request.files.get('foto')
    else:
        data = request.get_json(silent=True) or {}
        foto_file = None

    rec_id = parse_int(data.get('id'))
    fecha_obj = parse_fecha(data.get('fecha')) or get_local_today()
    sem_calc, anio_calc, sem_num_calc, _ = obtener_semana_por_fecha(fecha_obj)

    bloque = normalizar_codigo_bloque(data.get('codigo_bloque'))
    zona = str(data.get('zona') or '').strip().upper()
    pm = str(data.get('producto_maestro') or '').strip().upper()
    variedad = str(data.get('variedad') or '').strip().upper()
    edad = parse_int(data.get('edad_semanas'))
    ubic = str(data.get('ubicacion_punto') or '').strip() or None
    obs_general = str(data.get('observaciones') or '').strip() or None

    if not bloque or not pm:
        return jsonify({'ok': False, 'error': 'Debes indicar Bloque y Producto Maestro.'}), 400

    ideales_tens = SueloIdealTensiometro.query.filter_by(activo=True).all()
    finca_activa = _finca_activa()
    finca_st_map = {1: 'finca1', 3: 'finca2', 2: 'finca3'}
    clima_dia = obtener_mapa_clima_diario(finca_st_map.get(finca_activa or 1, 'finca1')).get(fecha_obj)

    # Modo multi-tensiómetro: 1 o más lecturas individuales (con su profundidad, tensión y foto) para el mismo bloque
    lecturas_raw = data.get('lecturas')
    if not rec_id and isinstance(lecturas_raw, list) and len(lecturas_raw) > 0:
        nuevos_regs = []
        resp_nombre = session.get('full_name') or session.get('username') or 'Técnico'
        uid_ses = session.get('user_id')

        for idx, it in enumerate(lecturas_raw, start=1):
            if not isinstance(it, dict):
                continue
            prof_i = parse_int(it.get('profundidad_cm')) or 15
            tension_i = parse_float(it.get('tension_kpa'))
            if tension_i is None:
                db.session.rollback()
                return jsonify({
                    'ok': False,
                    'error': f'Ingresa la lectura (kPa / cb) del Tensiómetro #{idx}.',
                }), 400

            ubic_i = str(it.get('ubicacion_punto') or '').strip() or ubic
            obs_i = str(it.get('observaciones') or '').strip()
            if obs_i and obs_general:
                obs_final = f'{obs_i} | {obs_general}'
            else:
                obs_final = obs_i or obs_general or None

            estado_h, _, _ = evaluar_estado_tensiometro(tension_i, prof_i, ideales_tens)
            reg_i = SueloLecturaTensiometro(
                id_finca=finca_activa,
                fecha=fecha_obj,
                semana=sem_calc,
                anio=anio_calc,
                semana_num=sem_num_calc,
                codigo_bloque=bloque,
                zona=zona,
                producto_maestro=pm,
                variedad=variedad,
                edad_semanas=edad,
                profundidad_cm=prof_i,
                ubicacion_punto=ubic_i,
                tension_kpa=tension_i,
                estado_humedad=estado_h,
                observaciones=obs_final,
                responsable=resp_nombre,
                user_id=uid_ses,
                origen='CAMPO',
            )
            if clima_dia:
                if clima_dia.get('dpv_kpa') is not None:
                    reg_i.dpv_kpa = clima_dia['dpv_kpa']
                if clima_dia.get('precipitacion_mm') is not None:
                    reg_i.precipitacion_mm = clima_dia['precipitacion_mm']

            foto_b64_i = it.get('foto_base64')
            if foto_b64_i:
                nueva_foto = guardar_foto_evidencia(
                    foto_base64=foto_b64_i,
                    subcarpeta='tensiometros',
                    prefijo=f'tens_{bloque}_p{prof_i}_n{idx}',
                )
                if nueva_foto:
                    reg_i.foto_path = nueva_foto

            db.session.add(reg_i)
            nuevos_regs.append(reg_i)

        if not nuevos_regs:
            return jsonify({'ok': False, 'error': 'Agrega al menos una lectura de tensiómetro.'}), 400

        db.session.commit()
        n_guard = len(nuevos_regs)
        msg_ok = (
            f'Lectura de tensiómetro guardada (Bloque {bloque}).'
            if n_guard == 1
            else f'{n_guard} lecturas de tensiómetro guardadas (Bloque {bloque}).'
        )
        return jsonify({
            'ok': True,
            'guardados': n_guard,
            'item': nuevos_regs[0].to_dict(),
            'items': [r.to_dict() for r in nuevos_regs],
            'mensaje': msg_ok,
        })

    prof = parse_int(data.get('profundidad_cm')) or 15
    tension = parse_float(data.get('tension_kpa'))
    obs = obs_general

    if tension is None:
        return jsonify({'ok': False, 'error': 'Ingresa la lectura del tensiómetro (kPa / cb).'}), 400

    estado_h, _, _ = evaluar_estado_tensiometro(tension, prof, ideales_tens)

    if rec_id:
        reg = SueloLecturaTensiometro.query.get(rec_id)
        if not reg:
            return jsonify({'ok': False, 'error': 'Registro no encontrado.'}), 404
    else:
        reg = SueloLecturaTensiometro(
            id_finca=finca_activa,
            responsable=session.get('full_name') or session.get('username') or 'Técnico',
            user_id=session.get('user_id'),
            origen='CAMPO',
        )
        db.session.add(reg)

    reg.fecha = fecha_obj
    reg.semana = sem_calc
    reg.anio = anio_calc
    reg.semana_num = sem_num_calc
    reg.codigo_bloque = bloque
    reg.zona = zona
    reg.producto_maestro = pm
    reg.variedad = variedad
    reg.edad_semanas = edad
    reg.profundidad_cm = prof
    reg.ubicacion_punto = ubic
    reg.tension_kpa = tension
    reg.estado_humedad = estado_h
    reg.observaciones = obs

    # Enriquecer con DPV promedio del día y precipitación desde Estación Meteorológica local
    clima_reg = obtener_mapa_clima_diario(finca_st_map.get(reg.id_finca or 1, 'finca1')).get(fecha_obj)
    if clima_reg:
        if clima_reg.get('dpv_kpa') is not None:
            reg.dpv_kpa = clima_reg['dpv_kpa']
        if clima_reg.get('precipitacion_mm') is not None:
            reg.precipitacion_mm = clima_reg['precipitacion_mm']

    foto_b64 = data.get('foto_base64')
    if foto_file or foto_b64:
        nueva_foto = guardar_foto_evidencia(
            file_storage=foto_file,
            foto_base64=foto_b64,
            subcarpeta='tensiometros',
            prefijo=f'tens_{bloque}',
        )
        if nueva_foto:
            reg.foto_path = nueva_foto

    db.session.commit()
    return jsonify({'ok': True, 'guardados': 1, 'item': reg.to_dict(), 'mensaje': f'Lectura de tensiómetro guardada (Bloque {bloque}).'})


@suelo_riego_bp.route('/api/tensiometros/<int:rec_id>/eliminar', methods=['POST'])
@login_required
def api_eliminar_tensiometro(rec_id):
    if not _user_has_perm('tensiometros'):
        return jsonify({'ok': False, 'error': 'Sin permiso de Tensiometría.'}), 403
    reg = SueloLecturaTensiometro.query.get(rec_id)
    if not reg:
        return jsonify({'ok': False, 'error': 'Registro no encontrado.'}), 404
    db.session.delete(reg)
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': 'Lectura eliminada.'})


# =============================================================================
# API: DASHBOARD UNIFICADO (CONDUCTIVIDADES | TENSIOMETRÍA)
# =============================================================================
@suelo_riego_bp.route('/api/dashboard')
@login_required
def api_dashboard():
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    modo = (request.args.get('modo') or 'CONDUCTIVIDADES').strip().upper()
    pm = (request.args.get('producto_maestro') or 'TODOS').strip().upper()
    pms_sel = [
        t.strip().upper()
        for t in pm.split(',')
        if t.strip() and t.strip().upper() != 'TODOS'
    ]
    param = (request.args.get('parametro') or ('tension_kpa' if modo == 'TENSIOMETROS' else 'ce')).strip().lower()
    tipo_muestra = (request.args.get('tipo_muestra') or 'TODOS').strip().upper()
    zona = (request.args.get('zona') or 'TODAS').strip()
    bloque_f = (request.args.get('codigo_bloque') or 'TODOS').strip().upper()
    edad_min = parse_int(request.args.get('edad_min'))
    edad_max = parse_int(request.args.get('edad_max'))
    ultimas = parse_int(request.args.get('ultimas_semanas')) or 16

    if modo == 'TENSIOMETROS':
        prof_raw = (request.args.get('profundidad_cm') or '').strip()
        profs_sel = [
            parse_int(t)
            for t in prof_raw.split(',')
            if parse_int(t) in (15, 20, 40, 60)
        ]
        sem_raw = (request.args.get('semana') or '').strip()
        sems_sel = [
            t.strip()
            for t in sem_raw.split(',')
            if t.strip() and t.strip().upper() != 'TODAS'
        ]
        gran_req = (request.args.get('granularidad') or 'DIA').strip().upper()
        if gran_req not in ('DIA', 'SEMANA'):
            gran_req = 'DIA'

        q = SueloLecturaTensiometro.query.filter(
            SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60])
        )
        if pms_sel:
            q = q.filter(SueloLecturaTensiometro.producto_maestro.in_(pms_sel))
        if bloque_f and bloque_f != 'TODOS':
            q = q.filter(func.upper(SueloLecturaTensiometro.codigo_bloque) == bloque_f)
        if profs_sel:
            q = q.filter(SueloLecturaTensiometro.profundidad_cm.in_(profs_sel))
        if sems_sel:
            q = q.filter(SueloLecturaTensiometro.semana.in_(sems_sel))
        if zona and zona != 'TODAS':
            q = q.filter(SueloLecturaTensiometro.zona == zona)
        if edad_min is not None:
            q = q.filter(SueloLecturaTensiometro.edad_semanas >= edad_min)
        if edad_max is not None:
            q = q.filter(SueloLecturaTensiometro.edad_semanas <= edad_max)

        rows = q.order_by(
            SueloLecturaTensiometro.fecha.asc(),
            SueloLecturaTensiometro.id.asc(),
        ).all()
        ideales_tens = SueloIdealTensiometro.query.filter_by(activo=True).order_by(SueloIdealTensiometro.profundidad_cm.asc()).all()

        # En Tensiometría la vista por defecto es DIARIA (el usuario puede cambiar a SEMANAL o hacer zoom libre)
        por_dia = (gran_req == 'DIA') or (len(sems_sel) == 1)

        # Recorte de ventana de semanas si no eligieron semanas específicas
        sems_todas = sorted({r.semana for r in rows if r.semana})
        sems_ventana = set(sems_todas[-ultimas:]) if (not sems_sel and ultimas > 0 and len(sems_todas) > ultimas) else set(sems_todas)

        por_bucket = defaultdict(list)
        por_semana_t = defaultdict(list)
        por_prof = defaultdict(lambda: defaultdict(list))
        por_edad = defaultdict(list)
        dpv_por_bucket = defaultdict(list)
        lluvia_hist_dia = defaultdict(dict)  # bucket -> {fecha: max_prec}
        vals = []
        dpv_vals = []
        bloques_set = set()
        en_rango_t = 0
        profs_vistas = set()

        for r in rows:
            if sems_ventana and r.semana not in sems_ventana:
                continue
            v = r.tension_kpa
            if v is None:
                continue
            vals.append(v)
            bloques_set.add(r.codigo_bloque)
            profs_vistas.add(int(r.profundidad_cm or 20))
            st_t, _, _ = evaluar_estado_tensiometro(v, r.profundidad_cm, ideales_tens)
            if st_t == 'OPTIMO':
                en_rango_t += 1

            b_key = r.fecha.isoformat() if por_dia else r.semana
            por_bucket[b_key].append(v)
            if r.semana:
                por_semana_t[str(r.semana).strip()].append(v)
            por_prof[f'{r.profundidad_cm} cm'][b_key].append(v)
            if r.edad_semanas is not None:
                por_edad[int(r.edad_semanas)].append(v)
            if r.dpv_kpa is not None:
                dpv_vals.append(float(r.dpv_kpa))
                dpv_por_bucket[b_key].append(float(r.dpv_kpa))
            if r.precipitacion_mm is not None and r.fecha is not None:
                prev_p = lluvia_hist_dia[b_key].get(r.fecha, 0.0)
                lluvia_hist_dia[b_key][r.fecha] = max(prev_p, float(r.precipitacion_mm))

        from app.modules.suelo_riego.riegos.service import (
            obtener_balance_ultimo_dia,
            obtener_buckets_con_riego,
            obtener_series_riego_para_tensiometria,
        )

        # Incluir también fechas/semanas recientes con riegos registrados (ej. HOY) aunque aún no haya
        # lecturas de tensiómetros ese día, para que las barras de goteo/caminos/lluvia aparezcan en vivo.
        buckets_set = set(por_bucket.keys())
        hoy_local = get_local_today()
        f_min_riego = None
        if por_dia:
            if buckets_set:
                f_min_riego = parse_fecha(min(buckets_set))
            elif not sems_sel:
                f_min_riego = hoy_local - timedelta(days=max(7, int(ultimas or 4) * 7))
        else:
            if buckets_set:
                try:
                    from app.modules.suelo_riego.riegos.calculos import yyww_dia_to_fecha
                    f_min_riego = yyww_dia_to_fecha(int(min(buckets_set)), 'LUNES')
                except Exception:
                    f_min_riego = None

        riego_buckets_extra = obtener_buckets_con_riego(
            por_dia=por_dia,
            pm=pm,
            bloque_f=bloque_f,
            zona=zona,
            fecha_min=f_min_riego,
            fecha_max=hoy_local if not sems_sel else None,
            semanas_permitidas=sems_sel if sems_sel else None,
        )
        buckets_set.update(riego_buckets_extra)
        buckets_sorted = sorted(buckets_set)

        # Precipitación: WeatherLink Postgres como prioridad + respaldo histórico (2025) de `precipitacion_mm`
        finca_st_map = {1: 'finca1', 3: 'finca2', 2: 'finca3'}
        st_key = finca_st_map.get(_finca_activa(), 'finca1')
        lluvia_vals = []
        lluvia_fuente = 'POSTGRES_LOCAL'
        if por_dia:
            from app.modules.suelo_riego.riegos.service import resolver_lluvia_por_fechas
            clima_diario = obtener_mapa_clima_diario(st_key)
            fechas_objs = [parse_fecha(d_str) for d_str in buckets_sorted]
            fechas_objs = [f for f in fechas_objs if f is not None]
            lluvia_resuelta = resolver_lluvia_por_fechas(
                fechas_objs,
                station_key=st_key,
                id_finca=_finca_activa(),
            )
            for d_str in buckets_sorted:
                d_obj = parse_fecha(d_str)
                c_day = clima_diario.get(d_obj) if d_obj else None
                if d_obj and d_obj in lluvia_resuelta:
                    ll_v = round(float(lluvia_resuelta[d_obj] or 0.0), 2)
                    lluvia_vals.append(ll_v if ll_v > 0 else round(sum(lluvia_hist_dia[d_str].values()), 2))
                else:
                    lluvia_vals.append(round(sum(lluvia_hist_dia[d_str].values()), 2))
                if not dpv_por_bucket[d_str] and c_day and c_day.get('dpv_kpa') is not None:
                    dpv_por_bucket[d_str].append(float(c_day['dpv_kpa']))
            lluvia_total = round(sum(lluvia_vals), 2)
        else:
            rain_info = obtener_precipitacion_semanal(buckets_sorted, id_finca=_finca_activa())
            lluvia_fuente = rain_info['fuente']
            for idx_s, s_k in enumerate(buckets_sorted):
                wl_mm = float(rain_info['valores_ordenados'][idx_s] or 0.0)
                hist_mm = round(sum(lluvia_hist_dia[s_k].values()), 2)
                lluvia_vals.append(round(wl_mm if wl_mm > 0 else hist_mm, 2))
            lluvia_total = round(sum(lluvia_vals), 2)

        # Cruce de Conductividad CE solo de SONDA (barra más gruesa en el gráfico combinado)
        q_ce = SueloLecturaConductividad.query.filter(
            SueloLecturaConductividad.ce.isnot(None),
            func.upper(func.trim(SueloLecturaConductividad.tipo_muestra)) == 'SONDA',
        )
        if pms_sel:
            q_ce = q_ce.filter(SueloLecturaConductividad.producto_maestro.in_(pms_sel))
        if bloque_f and bloque_f != 'TODOS':
            q_ce = q_ce.filter(func.upper(SueloLecturaConductividad.codigo_bloque) == bloque_f)
        if zona and zona != 'TODAS':
            q_ce = q_ce.filter(SueloLecturaConductividad.zona == zona)
        if edad_min is not None:
            q_ce = q_ce.filter(SueloLecturaConductividad.edad_semanas >= edad_min)
        if edad_max is not None:
            q_ce = q_ce.filter(SueloLecturaConductividad.edad_semanas <= edad_max)
        if sems_ventana:
            q_ce = q_ce.filter(SueloLecturaConductividad.semana.in_(list(sems_ventana)))

        ce_por_bucket = defaultdict(list)
        ce_all = []
        for rc in q_ce.all():
            if rc.ce is None:
                continue
            ce_all.append(float(rc.ce))
            ck = rc.fecha.isoformat() if por_dia else rc.semana
            ce_por_bucket[ck].append(float(rc.ce))

        ce_serie = [
            round(sum(ce_por_bucket[b]) / len(ce_por_bucket[b]), 2) if ce_por_bucket[b] else None
            for b in buckets_sorted
        ]
        dpv_serie = [
            round(sum(dpv_por_bucket[b]) / len(dpv_por_bucket[b]), 3) if dpv_por_bucket[b] else None
            for b in buckets_sorted
        ]

        # Cruce de Riegos en mm (Aporte Goteros y Aporte Riegos Caminos; diario o suma semanal)
        riego_series = obtener_series_riego_para_tensiometria(
            buckets_sorted,
            por_dia=por_dia,
            pm=pm,
            bloque_f=bloque_f,
            zona=zona,
        )
        if por_dia:
            if sems_sel and buckets_sorted:
                f_ult = str(buckets_sorted[-1])
                ll_u = round(float(lluvia_vals[-1] or 0.0), 2)
                got_u = round(float(riego_series['riego_goteo_mm'][-1] or 0.0), 2)
                cam_u = round(float(riego_series['riego_caminos_mm'][-1] or 0.0), 2)
                dr_u = round(float(riego_series['riego_drench_mm'][-1] or 0.0), 2)
                eto_u = round(float(riego_series['eto_mm'][-1] or 0.0), 2)
                ap_u = round(ll_u + got_u + cam_u + dr_u, 2)
                bal_u = round(ap_u - eto_u, 2)
                pct_u = round((ap_u / eto_u) * 100.0, 1) if eto_u > 0 else (100.0 if ap_u > 0 else 0.0)
                ultimo_dia_bal = {
                    'periodo_tipo': 'DIA',
                    'periodo_lbl': f'Último día del filtro: {f_ult}',
                    'fecha': f_ult,
                    'lluvia_mm': ll_u,
                    'goteros_mm': got_u,
                    'caminos_mm': cam_u,
                    'drench_mm': dr_u,
                    'riego_mm': round(got_u + cam_u + dr_u, 2),
                    'aporte_total_mm': ap_u,
                    'eto_mm': eto_u,
                    'balance_mm': bal_u,
                    'cumplimiento_pct': pct_u,
                }
            else:
                ultimo_dia_bal = obtener_balance_ultimo_dia(pm=pm, bloque_f=bloque_f, zona=zona)
                if ultimo_dia_bal:
                    ultimo_dia_bal['periodo_tipo'] = 'DIA'
                    ultimo_dia_bal['periodo_lbl'] = f"Último día: {ultimo_dia_bal['fecha']}"
        else:
            ultimo_dia_bal = None
            if buckets_sorted:
                sem_ult = str(buckets_sorted[-1])
                ll_u = round(float(lluvia_vals[-1] or 0.0), 2)
                got_u = round(float(riego_series['riego_goteo_mm'][-1] or 0.0), 2)
                cam_u = round(float(riego_series['riego_caminos_mm'][-1] or 0.0), 2)
                dr_u = round(float(riego_series['riego_drench_mm'][-1] or 0.0), 2)
                eto_u = round(float(riego_series['eto_mm'][-1] or 0.0), 2)
                ap_u = round(ll_u + got_u + cam_u + dr_u, 2)
                bal_u = round(ap_u - eto_u, 2)
                pct_u = round((ap_u / eto_u) * 100.0, 1) if eto_u > 0 else (100.0 if ap_u > 0 else 0.0)
                ultimo_dia_bal = {
                    'periodo_tipo': 'SEMANA',
                    'periodo_lbl': f'Semana {sem_ult} (acumulado)',
                    'semana': sem_ult,
                    'fecha': f'Sem {sem_ult}',
                    'lluvia_mm': ll_u,
                    'goteros_mm': got_u,
                    'caminos_mm': cam_u,
                    'drench_mm': dr_u,
                    'riego_mm': round(got_u + cam_u + dr_u, 2),
                    'aporte_total_mm': ap_u,
                    'eto_mm': eto_u,
                    'balance_mm': bal_u,
                    'cumplimiento_pct': pct_u,
                }

        # Rango ideal de referencia según profundidad(es) seleccionada(s)
        profs_eval = profs_sel if profs_sel else (list(profs_vistas) if profs_vistas else [15])
        rangos_eval = [evaluar_estado_tensiometro(0, p, ideales_tens)[1:] for p in profs_eval]
        tmin_ref = min(r[0] for r in rangos_eval)
        tmax_ref = max(r[1] for r in rangos_eval)

        edades_sorted = sorted(por_edad.keys())

        def _ord_prof(lbl):
            try:
                return int(lbl.split()[0])
            except Exception:
                return 99

        sems_t_sorted = sorted(por_semana_t.keys())
        ultima_sem_t = sems_t_sorted[-1] if sems_t_sorted else None
        vals_ult_sem_t = por_semana_t.get(ultima_sem_t, []) if ultima_sem_t else []
        prom_ult_sem_t = round(sum(vals_ult_sem_t) / len(vals_ult_sem_t), 2) if vals_ult_sem_t else None

        return jsonify({
            'ok': True,
            'modo': 'TENSIOMETROS',
            'parametro': 'tension_kpa',
            'granularity': 'DIA' if por_dia else 'SEMANA',
            'kpis': {
                'promedio': round(sum(vals) / len(vals), 2) if vals else None,
                'ultima_semana': ultima_sem_t,
                'promedio_ultima_semana': prom_ult_sem_t,
                'conteo_ultima_semana': len(vals_ult_sem_t),
                'minimo': round(min(vals), 2) if vals else None,
                'maximo': round(max(vals), 2) if vals else None,
                'total_lecturas': len(vals),
                'total_bloques': len(bloques_set),
                'pct_en_rango': round(100.0 * en_rango_t / len(vals), 1) if vals else None,
                'ideal_min': tmin_ref,
                'ideal_max': tmax_ref,
                'lluvia_total_mm': lluvia_total,
                'lluvia_fuente': lluvia_fuente,
                'riego_goteo_total_mm': riego_series['goteo_total_mm'],
                'riego_caminos_total_mm': riego_series['caminos_total_mm'],
                'riego_drench_total_mm': riego_series['drench_total_mm'],
                'riego_total_mm': riego_series['riego_total_periodo_mm'],
                'eto_total_mm': riego_series['eto_total_mm'],
                'ce_promedio': round(sum(ce_all) / len(ce_all), 2) if ce_all else None,
                'dpv_promedio': round(sum(dpv_vals) / len(dpv_vals), 3) if dpv_vals else None,
            },
            'serie_semanal': {
                'labels': buckets_sorted,
                'granularity': 'DIA' if por_dia else 'SEMANA',
                'promedio': [round(sum(por_bucket[b]) / len(por_bucket[b]), 2) if por_bucket[b] else None for b in buckets_sorted],
                'lluvia_mm': lluvia_vals,
                'lluvia_total_mm': lluvia_total,
                'lluvia_fuente': lluvia_fuente,
                'riego_goteo_mm': riego_series['riego_goteo_mm'],
                'riego_caminos_mm': riego_series['riego_caminos_mm'],
                'riego_drench_mm': riego_series['riego_drench_mm'],
                'riego_total_mm': riego_series['riego_total_mm'],
                'eto_mm': riego_series['eto_mm'],
                'conductividad_ce': ce_serie,
                'dpv_kpa': dpv_serie,
                'conteos': [len(por_bucket[b]) for b in buckets_sorted],
                'por_grupo': {
                    g: [round(sum(por_prof[g][b]) / len(por_prof[g][b]), 2) if por_prof[g][b] else None for b in buckets_sorted]
                    for g in sorted(por_prof.keys(), key=_ord_prof)
                },
            },
            'serie_por_edad': {
                'labels': [f'Sem {e}' for e in edades_sorted],
                'edades': edades_sorted,
                'promedio': [round(sum(por_edad[e]) / len(por_edad[e]), 2) for e in edades_sorted],
                'conteos': [len(por_edad[e]) for e in edades_sorted],
            },
            'ultimo_dia_balance': ultimo_dia_bal,
            'tabla_detalle': [r.to_dict() for r in rows[-60:][::-1]],
        })

    # MODO CONDUCTIVIDADES
    if param not in ('ce', 'ph', 'nho2', 'nho3'):
        param = 'ce'

    tms_sel = [
        t.strip().upper()
        for t in tipo_muestra.split(',')
        if t.strip() and t.strip().upper() != 'TODOS'
    ]

    sems_limit = None
    if ultimas > 0:
        sems_top = (
            db.session.query(SueloLecturaConductividad.semana)
            .group_by(SueloLecturaConductividad.semana)
            .order_by(func.max(SueloLecturaConductividad.anio).desc(), func.max(SueloLecturaConductividad.semana_num).desc())
            .limit(ultimas)
            .all()
        )
        sems_limit = [r[0] for r in sems_top if r[0]]

    q = SueloLecturaConductividad.query
    if sems_limit:
        q = q.filter(SueloLecturaConductividad.semana.in_(sems_limit))
    if pms_sel:
        q = q.filter(SueloLecturaConductividad.producto_maestro.in_(pms_sel))
    if tms_sel:
        q = q.filter(SueloLecturaConductividad.tipo_muestra.in_(tms_sel))
    if bloque_f and bloque_f != 'TODOS':
        q = q.filter(func.upper(func.trim(SueloLecturaConductividad.codigo_bloque)) == bloque_f)
    if zona and zona != 'TODAS':
        q = q.filter(func.upper(func.trim(SueloLecturaConductividad.zona)) == zona.strip().upper())
    if edad_min is not None:
        q = q.filter(SueloLecturaConductividad.edad_semanas >= edad_min)
    if edad_max is not None:
        q = q.filter(SueloLecturaConductividad.edad_semanas <= edad_max)

    rows = q.order_by(SueloLecturaConductividad.anio.asc(), SueloLecturaConductividad.semana_num.asc()).all()
    ideales = SueloIdealConductividad.query.filter_by(activo=True).all()

    por_semana = defaultdict(list)
    por_muestra = defaultdict(lambda: defaultdict(list))
    por_edad = defaultdict(list)
    vars_por_semana = defaultdict(set)
    vals = []
    bloques_set = set()
    en_rango = 0
    evaluables = 0

    for r in rows:
        v = getattr(r, param, None)
        if v is None:
            continue
        vals.append(v)
        bloques_set.add(r.codigo_bloque)
        por_semana[r.semana].append(v)
        por_muestra[r.tipo_muestra][r.semana].append(v)
        if r.variedad and str(r.variedad).strip():
            vars_por_semana[r.semana].add(str(r.variedad).strip().upper())
        if r.edad_semanas is not None:
            por_edad[int(r.edad_semanas)].append(v)

        id_row = buscar_ideal_aplicable(r.producto_maestro, r.tipo_muestra, r.edad_semanas, ideales, variedad=r.variedad)
        if id_row:
            rmin = getattr(id_row, f'{param}_min', None)
            rmax = getattr(id_row, f'{param}_max', None)
            if rmin is not None or rmax is not None:
                evaluables += 1
                ok_min = True if rmin is None else (v >= rmin)
                ok_max = True if rmax is None else (v <= rmax)
                if ok_min and ok_max:
                    en_rango += 1

    sems_sorted = sorted(por_semana.keys())
    if ultimas > 0 and len(sems_sorted) > ultimas:
        sems_sorted = sems_sorted[-ultimas:]

    # Calcular ideal de referencia para la gráfica: si todas las lecturas de la ventana
    # pertenecen a una sola variedad, usar esa variedad; caso contrario usar la regla General del PM.
    ideal_ref = None
    ideal_origen = None
    if len(pms_sel) == 1:
        edad_mid = None
        if edad_min is not None and edad_max is not None:
            edad_mid = (edad_min + edad_max) // 2
        elif edad_min is not None:
            edad_mid = edad_min
        elif edad_max is not None:
            edad_mid = edad_max
        vars_win = set()
        for s_k in sems_sorted:
            vars_win.update(vars_por_semana.get(s_k, set()))
        unica_var = next(iter(vars_win)) if len(vars_win) == 1 else None
        ideal_ref = buscar_ideal_aplicable(
            pms_sel[0],
            tms_sel[0] if len(tms_sel) == 1 else 'SONDA',
            edad_mid,
            ideales,
            variedad=unica_var,
        )
        if ideal_ref:
            ideal_origen = (
                f"{ideal_ref.producto_maestro} · {ideal_ref.variedad}"
                if getattr(ideal_ref, 'variedad', None)
                else f"General {ideal_ref.producto_maestro}"
            )

    ideal_min = getattr(ideal_ref, f'{param}_min', None) if ideal_ref else None
    ideal_max = getattr(ideal_ref, f'{param}_max', None) if ideal_ref else None

    ultima_sem = sems_sorted[-1] if sems_sorted else None
    vals_ultima_sem = por_semana.get(ultima_sem, []) if ultima_sem else []
    prom_ultima_sem = round(sum(vals_ultima_sem) / len(vals_ultima_sem), 2) if vals_ultima_sem else None

    rain_info = obtener_precipitacion_semanal(sems_sorted, id_finca=_finca_activa())
    edades_sorted = sorted(por_edad.keys())
    detalle = [enriquecer_lectura_con_ideal(r.to_dict(), ideales) for r in rows[-80:][::-1]]

    # Agregación Producto Maestro por Zona (Última Semana y Período)
    q_zp = SueloLecturaConductividad.query
    if sems_limit:
        q_zp = q_zp.filter(SueloLecturaConductividad.semana.in_(sems_limit))
    if pms_sel:
        q_zp = q_zp.filter(SueloLecturaConductividad.producto_maestro.in_(pms_sel))
    if tms_sel:
        q_zp = q_zp.filter(SueloLecturaConductividad.tipo_muestra.in_(tms_sel))
    if bloque_f and bloque_f != 'TODOS':
        q_zp = q_zp.filter(func.upper(func.trim(SueloLecturaConductividad.codigo_bloque)) == bloque_f)
    if zona and zona != 'TODAS':
        q_zp = q_zp.filter(func.upper(func.trim(SueloLecturaConductividad.zona)) == zona.strip().upper())
    if edad_min is not None:
        q_zp = q_zp.filter(SueloLecturaConductividad.edad_semanas >= edad_min)
    if edad_max is not None:
        q_zp = q_zp.filter(SueloLecturaConductividad.edad_semanas <= edad_max)

    rows_zp = q_zp.order_by(SueloLecturaConductividad.anio.asc(), SueloLecturaConductividad.semana_num.asc()).all()
    sems_zp_set = set()
    rows_zp_valid = []
    for r in rows_zp:
        v = getattr(r, param, None)
        if v is None:
            continue
        sems_zp_set.add(r.semana)
        rows_zp_valid.append((r, float(v)))

    sems_zp_sorted = sorted(sems_zp_set)
    if ultimas > 0 and len(sems_zp_sorted) > ultimas:
        sems_zp_sorted = sems_zp_sorted[-ultimas:]
    sems_zp_win = set(sems_zp_sorted)
    ultima_sem_zp = sems_zp_sorted[-1] if sems_zp_sorted else ultima_sem

    def _build_zona_pm(filtro_sems):
        zp_map = defaultdict(lambda: defaultdict(list))
        zp_bloques = defaultdict(lambda: defaultdict(set))
        pm_all_vals = defaultdict(list)
        pm_edades = defaultdict(list)
        pm_tipos = defaultdict(list)
        zona_all_vals = defaultdict(list)
        prods_set = set()
        for r, v in rows_zp_valid:
            if r.semana not in filtro_sems:
                continue
            z_lbl = (r.zona or 'SIN ZONA').strip().upper()
            pm_lbl = (r.producto_maestro or 'SIN PRODUCTO').strip().upper()
            zp_map[z_lbl][pm_lbl].append(v)
            if r.codigo_bloque:
                zp_bloques[z_lbl][pm_lbl].add(str(r.codigo_bloque))
            pm_all_vals[pm_lbl].append(v)
            zona_all_vals[z_lbl].append(v)
            if r.edad_semanas is not None:
                pm_edades[pm_lbl].append(int(r.edad_semanas))
            if r.tipo_muestra:
                pm_tipos[pm_lbl].append(r.tipo_muestra)
            prods_set.add(pm_lbl)
        zonas_ord = sorted(zp_map.keys())
        prods_ord = sorted(prods_set)

        filas_tabla = []
        for pm in prods_ord:
            edad_ref = int(round(sum(pm_edades[pm]) / len(pm_edades[pm]))) if pm_edades[pm] else None
            tm_ref = tms_sel[0] if len(tms_sel) == 1 else (pm_tipos[pm][0] if pm_tipos[pm] else 'SONDA')
            ideal_row = buscar_ideal_aplicable(pm, tm_ref, edad_ref, ideales)
            vmin = getattr(ideal_row, f'{param}_min', None) if ideal_row else None
            vmax = getattr(ideal_row, f'{param}_max', None) if ideal_row else None

            celdas = {}
            for z in zonas_ord:
                vals_z = zp_map[z].get(pm)
                if not vals_z:
                    celdas[z] = None
                    continue
                avg_z = round(sum(vals_z) / len(vals_z), 2)
                ev = _evaluar_semaforo_conductividad(avg_z, vmin, vmax, param=param)
                celdas[z] = {
                    'val': avg_z,
                    'n': len(vals_z),
                    'bloques': sorted(zp_bloques[z].get(pm, set())),
                    'semaforo': ev['estado'],
                    'etiqueta': ev['etiqueta'],
                }

            all_v = pm_all_vals[pm]
            avg_all = round(sum(all_v) / len(all_v), 2) if all_v else None
            ev_all = _evaluar_semaforo_conductividad(avg_all, vmin, vmax, param=param)
            filas_tabla.append({
                'producto_maestro': pm,
                'ideal_min': vmin,
                'ideal_max': vmax,
                'zonas': celdas,
                'promedio_general': {
                    'val': avg_all,
                    'n': len(all_v),
                    'semaforo': ev_all['estado'],
                    'etiqueta': ev_all['etiqueta'],
                },
            })

        prom_por_zona = {
            z: {
                'val': round(sum(zona_all_vals[z]) / len(zona_all_vals[z]), 2) if zona_all_vals[z] else None,
                'n': len(zona_all_vals[z]),
            }
            for z in zonas_ord
        }

        return {
            'zonas': zonas_ord,
            'productos': prods_ord,
            'filas': filas_tabla,
            'promedio_zona': prom_por_zona,
            'series': {
                pm: [
                    round(sum(zp_map[z][pm]) / len(zp_map[z][pm]), 2) if zp_map[z].get(pm) else None
                    for z in zonas_ord
                ]
                for pm in prods_ord
            },
            'conteos': {
                pm: [len(zp_map[z].get(pm, [])) for z in zonas_ord]
                for pm in prods_ord
            },
        }

    por_zona_producto = {
        'ultima_semana_lbl': ultima_sem_zp,
        'periodo': _build_zona_pm(sems_zp_win),
        'ultima_semana': _build_zona_pm({ultima_sem_zp} if ultima_sem_zp else set()),
    }

    return jsonify({
        'ok': True,
        'modo': 'CONDUCTIVIDADES',
        'parametro': param,
        'kpis': {
            'promedio': round(sum(vals) / len(vals), 2) if vals else None,
            'ultima_semana': ultima_sem,
            'promedio_ultima_semana': prom_ultima_sem,
            'conteo_ultima_semana': len(vals_ultima_sem),
            'minimo': round(min(vals), 2) if vals else None,
            'maximo': round(max(vals), 2) if vals else None,
            'total_lecturas': len(vals),
            'total_bloques': len(bloques_set),
            'pct_en_rango': round(100.0 * en_rango / evaluables, 1) if evaluables else None,
            'ideal_min': ideal_min,
            'ideal_max': ideal_max,
            'ideal_origen': ideal_origen,
            'lluvia_total_mm': rain_info['total_mm'],
            'lluvia_fuente': rain_info['fuente'],
        },
        'serie_semanal': {
            'labels': sems_sorted,
            'promedio': [round(sum(por_semana[s]) / len(por_semana[s]), 2) for s in sems_sorted],
            'lluvia_mm': rain_info['valores_ordenados'],
            'lluvia_total_mm': rain_info['total_mm'],
            'lluvia_fuente': rain_info['fuente'],
            'conteos': [len(por_semana[s]) for s in sems_sorted],
            'por_grupo': {
                tm_k: [
                    round(sum(por_muestra[tm_k][s]) / len(por_muestra[tm_k][s]), 2)
                    if por_muestra[tm_k][s]
                    else None
                    for s in sems_sorted
                ]
                for tm_k in ('SONDA', 'GOTEROS', 'PRUEBA_BALDE')
                if any(por_muestra[tm_k][s] for s in sems_sorted)
            },
        },
        'serie_por_edad': {
            'labels': [f'Edad {e}' for e in edades_sorted],
            'edades': edades_sorted,
            'promedio': [round(sum(por_edad[e]) / len(por_edad[e]), 2) for e in edades_sorted],
            'conteos': [len(por_edad[e]) for e in edades_sorted],
        },
        'por_zona_producto': por_zona_producto,
        'tabla_detalle': detalle,
    })


def _aplicar_filtro_num(q, col, op, val_raw, val2_raw=None, as_int=False):
    val = parse_int(val_raw) if as_int else parse_float(val_raw)
    val2 = parse_int(val2_raw) if as_int else parse_float(val2_raw)
    if val is None and val2 is None:
        return q
    op_n = str(op or 'gte').strip().lower()
    if op_n == 'between':
        if val is not None:
            q = q.filter(col >= val)
        if val2 is not None:
            q = q.filter(col <= val2)
        return q
    if val is None:
        return q
    if op_n in ('>', 'gt'):
        return q.filter(col > val)
    if op_n in ('>=', 'gte'):
        return q.filter(col >= val)
    if op_n in ('<', 'lt'):
        return q.filter(col < val)
    if op_n in ('<=', 'lte'):
        return q.filter(col <= val)
    if op_n in ('=', '==', 'eq'):
        return q.filter(col == val)
    return q.filter(col >= val)


def _construir_query_detalle_dashboard(args):
    """Construye la consulta filtrada estilo Excel para el Detalle del Dashboard (Conductividades o Tensiometría)."""
    modo = (args.get('modo') or 'CONDUCTIVIDADES').strip().upper()
    pm = (args.get('producto_maestro') or 'TODOS').strip().upper()
    tipo_muestra = (args.get('tipo_muestra') or 'TODOS').strip().upper()
    zona = (args.get('zona') or 'TODAS').strip()
    edad_min = parse_int(args.get('edad_min'))
    edad_max = parse_int(args.get('edad_max'))

    f_semana = (args.get('f_semana') or '').strip()
    f_bloque = (args.get('f_bloque') or '').strip()
    f_cultivo = (args.get('f_cultivo') or '').strip()
    f_muestra = (args.get('f_muestra') or '').strip().upper()
    f_prof_raw = (args.get('f_prof') or '').strip()
    f_estado = (args.get('f_estado') or '').strip().upper()

    sort_by = (args.get('sort_by') or 'fecha').strip().lower()
    sort_dir = (args.get('sort_dir') or 'desc').strip().lower()
    asc_order = sort_dir == 'asc'

    Model = SueloLecturaTensiometro if modo == 'TENSIOMETROS' else SueloLecturaConductividad
    q = Model.query

    # 1. Filtros globales del Dashboard
    bloque_g = (args.get('codigo_bloque') or 'TODOS').strip().upper()
    prof_g_raw = (args.get('profundidad_cm') or '').strip()
    profs_g = [parse_int(t) for t in prof_g_raw.split(',') if parse_int(t) is not None]
    semana_g_raw = (args.get('semana') or '').strip()
    sems_g = [t.strip() for t in semana_g_raw.split(',') if t.strip() and t.strip().upper() != 'TODAS']

    if pm and pm != 'TODOS':
        q = q.filter(Model.producto_maestro == pm)
    if bloque_g and bloque_g != 'TODOS':
        q = q.filter(func.upper(Model.codigo_bloque) == bloque_g)
    if sems_g:
        q = q.filter(Model.semana.in_(sems_g))
    if zona and zona != 'TODAS':
        q = q.filter(Model.zona == zona)
    if edad_min is not None:
        q = q.filter(Model.edad_semanas >= edad_min)
    if edad_max is not None:
        q = q.filter(Model.edad_semanas <= edad_max)
    if modo == 'TENSIOMETROS':
        q = q.filter(SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
        if profs_g:
            q = q.filter(SueloLecturaTensiometro.profundidad_cm.in_(profs_g))
    if modo != 'TENSIOMETROS' and tipo_muestra and tipo_muestra != 'TODOS':
        tms_g = [t.strip().upper() for t in tipo_muestra.split(',') if t.strip() and t.strip().upper() != 'TODOS']
        if tms_g:
            q = q.filter(SueloLecturaConductividad.tipo_muestra.in_(tms_g))

    # 2. Filtros tipo Excel por columna
    if f_semana and f_semana.upper() != 'TODAS':
        tokens = [t.strip() for t in f_semana.split(',') if t.strip()]
        conds = []
        for t in tokens:
            if '-' in t:
                partes = [p.strip() for p in t.split('-', 1)]
                if len(partes) == 2 and partes[0].isdigit() and partes[1].isdigit():
                    conds.append((Model.semana >= partes[0]) & (Model.semana <= partes[1]))
                    continue
            conds.append(Model.semana == t)
        if conds:
            q = q.filter(or_(*conds))

    if f_bloque and f_bloque.upper() != 'TODOS':
        tokens = [t.strip().upper() for t in f_bloque.split(',') if t.strip()]
        if tokens:
            q = q.filter(func.upper(Model.codigo_bloque).in_(tokens))

    if f_cultivo and f_cultivo.upper() != 'TODOS':
        tokens = [t.strip().upper() for t in f_cultivo.split(',') if t.strip()]
        if tokens:
            q = q.filter(
                or_(
                    func.upper(Model.producto_maestro).in_(tokens),
                    func.upper(Model.variedad).in_(tokens),
                )
            )

    q = _aplicar_filtro_num(q, Model.edad_semanas, args.get('f_edad_op'), args.get('f_edad_val'), args.get('f_edad_val2'), as_int=True)

    if modo == 'TENSIOMETROS':
        if f_prof_raw:
            profs_list = [parse_int(t) for t in f_prof_raw.split(',') if parse_int(t) is not None]
            if profs_list:
                q = q.filter(SueloLecturaTensiometro.profundidad_cm.in_(profs_list))
        if f_estado and f_estado != 'TODOS':
            est_list = [t.strip().upper() for t in f_estado.split(',') if t.strip() and t.strip().upper() != 'TODOS']
            if est_list:
                q = q.filter(SueloLecturaTensiometro.estado_humedad.in_(est_list))
        q = _aplicar_filtro_num(q, SueloLecturaTensiometro.tension_kpa, args.get('f_tension_op'), args.get('f_tension_val'), args.get('f_tension_val2'))

        sort_map = {
            'fecha': SueloLecturaTensiometro.fecha,
            'semana': SueloLecturaTensiometro.semana,
            'bloque': SueloLecturaTensiometro.codigo_bloque,
            'cultivo': SueloLecturaTensiometro.producto_maestro,
            'edad': SueloLecturaTensiometro.edad_semanas,
            'prof': SueloLecturaTensiometro.profundidad_cm,
            'tension': SueloLecturaTensiometro.tension_kpa,
            'estado': SueloLecturaTensiometro.estado_humedad,
        }
    else:
        if f_muestra and f_muestra != 'TODOS':
            m_list = [t.strip().upper() for t in f_muestra.split(',') if t.strip() and t.strip().upper() != 'TODOS']
            if m_list:
                q = q.filter(SueloLecturaConductividad.tipo_muestra.in_(m_list))
        q = _aplicar_filtro_num(q, SueloLecturaConductividad.ce, args.get('f_ce_op'), args.get('f_ce_val'), args.get('f_ce_val2'))
        q = _aplicar_filtro_num(q, SueloLecturaConductividad.ph, args.get('f_ph_op'), args.get('f_ph_val'), args.get('f_ph_val2'))
        q = _aplicar_filtro_num(q, SueloLecturaConductividad.nho2, args.get('f_nho2_op'), args.get('f_nho2_val'), args.get('f_nho2_val2'))
        q = _aplicar_filtro_num(q, SueloLecturaConductividad.nho3, args.get('f_nho3_op'), args.get('f_nho3_val'), args.get('f_nho3_val2'))

        sort_map = {
            'fecha': SueloLecturaConductividad.fecha,
            'semana': SueloLecturaConductividad.semana,
            'bloque': SueloLecturaConductividad.codigo_bloque,
            'cultivo': SueloLecturaConductividad.producto_maestro,
            'edad': SueloLecturaConductividad.edad_semanas,
            'muestra': SueloLecturaConductividad.tipo_muestra,
            'ce': SueloLecturaConductividad.ce,
            'ph': SueloLecturaConductividad.ph,
            'nho2': SueloLecturaConductividad.nho2,
            'nho3': SueloLecturaConductividad.nho3,
        }

    col_sort = sort_map.get(sort_by, Model.fecha)
    if asc_order:
        q = q.order_by(col_sort.asc().nullslast(), Model.id.asc())
    else:
        q = q.order_by(col_sort.desc().nullslast(), Model.id.desc())

    return modo, q


@suelo_riego_bp.route('/api/dashboard/detalle')
@login_required
def api_dashboard_detalle():
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    modo, q = _construir_query_detalle_dashboard(request.args)
    page = max(1, parse_int(request.args.get('page')) or 1)
    per_page = min(500, max(10, parse_int(request.args.get('per_page')) or 100))
    f_estado_ce = (request.args.get('f_estado_ce') or 'TODOS').strip().upper()

    # Opciones disponibles para los desplegables (Semana, Bloque, Cultivo/Variedad) según el filtro global
    Model = SueloLecturaTensiometro if modo == 'TENSIOMETROS' else SueloLecturaConductividad
    q_base = Model.query
    pm_g = (request.args.get('producto_maestro') or 'TODOS').strip().upper()
    bloque_g = (request.args.get('codigo_bloque') or 'TODOS').strip().upper()
    prof_g_raw = (request.args.get('profundidad_cm') or '').strip()
    profs_g = [parse_int(t) for t in prof_g_raw.split(',') if parse_int(t) is not None]
    semana_g_raw = (request.args.get('semana') or '').strip()
    sems_g = [t.strip() for t in semana_g_raw.split(',') if t.strip() and t.strip().upper() != 'TODAS']
    zona_g = (request.args.get('zona') or 'TODAS').strip()
    tm_g = (request.args.get('tipo_muestra') or 'TODOS').strip().upper()
    emin_g = parse_int(request.args.get('edad_min'))
    emax_g = parse_int(request.args.get('edad_max'))
    if pm_g and pm_g != 'TODOS':
        q_base = q_base.filter(Model.producto_maestro == pm_g)
    if bloque_g and bloque_g != 'TODOS':
        q_base = q_base.filter(func.upper(Model.codigo_bloque) == bloque_g)
    if sems_g:
        q_base = q_base.filter(Model.semana.in_(sems_g))
    if zona_g and zona_g != 'TODAS':
        q_base = q_base.filter(Model.zona == zona_g)
    if emin_g is not None:
        q_base = q_base.filter(Model.edad_semanas >= emin_g)
    if emax_g is not None:
        q_base = q_base.filter(Model.edad_semanas <= emax_g)
    if modo == 'TENSIOMETROS':
        q_base = q_base.filter(SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
        if profs_g:
            q_base = q_base.filter(SueloLecturaTensiometro.profundidad_cm.in_(profs_g))
    if modo != 'TENSIOMETROS' and tm_g and tm_g != 'TODOS':
        tms_base = [t.strip().upper() for t in tm_g.split(',') if t.strip() and t.strip().upper() != 'TODOS']
        if tms_base:
            q_base = q_base.filter(SueloLecturaConductividad.tipo_muestra.in_(tms_base))

    semanas_disp = sorted(
        {r[0] for r in q_base.with_entities(Model.semana).distinct().all() if r[0]},
        reverse=True,
    )
    bloques_raw = {r[0] for r in q_base.with_entities(Model.codigo_bloque).distinct().all() if r[0]}

    def _nat_blq(s):
        import re as _re
        m = _re.match(r'^(\d+)(.*)$', str(s or ''))
        return (0, int(m.group(1)), m.group(2)) if m else (1, 0, str(s or ''))

    bloques_disp = sorted(bloques_raw, key=_nat_blq)
    productos_disp = sorted(
        {r[0] for r in q_base.with_entities(Model.producto_maestro).distinct().all() if r[0]}
    )
    variedades_disp = sorted(
        {
            r[0]
            for r in q_base.with_entities(Model.variedad).distinct().all()
            if r[0] and r[0] not in productos_disp
        }
    )

    if modo == 'TENSIOMETROS':
        total = q.count()
        rows = q.offset((page - 1) * per_page).limit(per_page).all()
        items = [r.to_dict() for r in rows]
    else:
        ideales = SueloIdealConductividad.query.filter_by(activo=True).all()
        if f_estado_ce and f_estado_ce != 'TODOS':
            all_rows = q.all()
            filtrados = []
            for r in all_rows:
                d = enriquecer_lectura_con_ideal(r.to_dict(), ideales)
                if d.get('estado_ideal', {}).get('ce') == f_estado_ce:
                    filtrados.append(d)
            total = len(filtrados)
            ini = (page - 1) * per_page
            items = filtrados[ini:ini + per_page]
        else:
            total = q.count()
            rows = q.offset((page - 1) * per_page).limit(per_page).all()
            items = [enriquecer_lectura_con_ideal(r.to_dict(), ideales) for r in rows]

    total_pages = max(1, (total + per_page - 1) // per_page)
    return jsonify({
        'ok': True,
        'modo': modo,
        'items': items,
        'total_filtrado': total,
        'page': page,
        'per_page': per_page,
        'total_pages': total_pages,
        'opciones': {
            'semanas': semanas_disp,
            'bloques': bloques_disp,
            'productos': productos_disp,
            'variedades': variedades_disp,
        },
    })


@suelo_riego_bp.route('/exportar/dashboard-detalle.xlsx')
@login_required
def exportar_dashboard_detalle():
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return redirect(url_for('dashboard'))

    modo, q = _construir_query_detalle_dashboard(request.args)
    f_estado_ce = (request.args.get('f_estado_ce') or 'TODOS').strip().upper()

    if modo == 'TENSIOMETROS':
        rows = q.all()
        buf = generar_excel_tensiometros(rows)
        fname = 'dashboard_tensiometros_filtrado.xlsx'
    else:
        rows = q.all()
        ideales = SueloIdealConductividad.query.filter_by(activo=True).all()
        if f_estado_ce and f_estado_ce != 'TODOS':
            rows = [
                r for r in rows
                if enriquecer_lectura_con_ideal(r.to_dict(), ideales).get('estado_ideal', {}).get('ce') == f_estado_ce
            ]
        buf = generar_excel_conductividades(rows, ideales)
        fname = 'dashboard_conductividades_filtrado.xlsx'

    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=fname,
    )


# =============================================================================
# API: TABLA DE IDEALES POR PRODUCTO MAESTRO + IMPORTACIÓN CSV + EXPORTACIÓN
# =============================================================================
@suelo_riego_bp.route('/api/ideales')
@login_required
def api_listar_ideales():
    items = [
        i.to_dict()
        for i in SueloIdealConductividad.query.filter_by(activo=True)
        .order_by(
            SueloIdealConductividad.producto_maestro,
            SueloIdealConductividad.variedad.asc().nullsfirst(),
            SueloIdealConductividad.edad_min,
        )
        .all()
    ]
    return jsonify({'ok': True, 'items': items})


@suelo_riego_bp.route('/api/ideales/guardar', methods=['POST'])
@login_required
def api_guardar_ideal():
    if not (_user_has_perm('conductividades') or session.get('role') == 'ADMIN'):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    data = request.get_json(silent=True) or {}
    ideal_id = parse_int(data.get('id'))
    pm = str(data.get('producto_maestro') or '').strip().upper()
    if not pm:
        return jsonify({'ok': False, 'error': 'Debes seleccionar un Producto Maestro.'}), 400

    variedad = str(data.get('variedad') or '').strip().upper() or None
    tm = normalizar_tipo_muestra(data.get('tipo_muestra') or 'TODOS', permitir_todos=True)
    emin = parse_int(data.get('edad_min'))
    emax = parse_int(data.get('edad_max'))

    if ideal_id:
        obj = SueloIdealConductividad.query.get(ideal_id)
        if not obj:
            return jsonify({'ok': False, 'error': 'Ideal no encontrado.'}), 404
    else:
        obj = SueloIdealConductividad.query.filter_by(
            producto_maestro=pm,
            variedad=variedad,
            tipo_muestra=tm,
            edad_min=emin,
            edad_max=emax,
        ).first()
        if not obj:
            obj = SueloIdealConductividad()
            db.session.add(obj)

    obj.producto_maestro = pm
    obj.variedad = variedad
    obj.tipo_muestra = tm
    obj.edad_min = emin
    obj.edad_max = emax
    obj.ce_min = parse_float(data.get('ce_min'))
    obj.ce_max = parse_float(data.get('ce_max'))
    obj.ph_min = parse_float(data.get('ph_min'))
    obj.ph_max = parse_float(data.get('ph_max'))
    obj.nho2_min = parse_float(data.get('nho2_min'))
    obj.nho2_max = parse_float(data.get('nho2_max'))
    obj.nho3_min = parse_float(data.get('nho3_min'))
    obj.nho3_max = parse_float(data.get('nho3_max'))
    obj.observaciones = str(data.get('observaciones') or '').strip() or None
    obj.activo = True

    db.session.commit()
    return jsonify({'ok': True, 'item': obj.to_dict(), 'mensaje': f'Ideal guardado para {pm}.'})


@suelo_riego_bp.route('/api/ideales/<int:ideal_id>/eliminar', methods=['POST'])
@login_required
def api_eliminar_ideal(ideal_id):
    if not (_user_has_perm('conductividades') or session.get('role') == 'ADMIN'):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403
    obj = SueloIdealConductividad.query.get(ideal_id)
    if not obj:
        return jsonify({'ok': False, 'error': 'Ideal no encontrado.'}), 404
    db.session.delete(obj)
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': 'Ideal eliminado.'})


@suelo_riego_bp.route('/api/importar/conductividades-csv', methods=['POST'])
@login_required
def api_importar_conductividades_csv():
    if not (_user_has_perm('conductividades') or session.get('role') == 'ADMIN'):
        return jsonify({'ok': False, 'error': 'Sin permisos para importar.'}), 403
    f = request.files.get('archivo')
    if not f or not f.filename:
        return jsonify({'ok': False, 'error': 'Adjunta un archivo CSV.'}), 400
    if not f.filename.lower().endswith('.csv'):
        return jsonify({'ok': False, 'error': '⚠️ Formato inválido: este cargador solo acepta archivos .csv.'}), 400
    try:
        res = importar_csv_conductividades(
            f.read(),
            default_finca_id=_finca_activa(),
            responsable=session.get('full_name') or session.get('username') or 'Importación CSV',
            user_id=session.get('user_id'),
        )
        return jsonify({'ok': True, **res})
    except ValueError as ve:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(ve)}), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': f'Error procesando el CSV: {e}'}), 400


@suelo_riego_bp.route('/api/importar/ideales-csv', methods=['POST'])
@login_required
def api_importar_ideales_csv():
    if not (_user_has_perm('conductividades') or session.get('role') == 'ADMIN'):
        return jsonify({'ok': False, 'error': 'Sin permisos para importar ideales.'}), 403
    f = request.files.get('archivo')
    if not f or not f.filename:
        return jsonify({'ok': False, 'error': 'Adjunta un archivo CSV.'}), 400
    if not f.filename.lower().endswith('.csv'):
        return jsonify({'ok': False, 'error': '⚠️ Formato inválido: este cargador solo acepta archivos .csv.'}), 400
    try:
        res = importar_csv_ideales(f.read())
        return jsonify({'ok': True, **res})
    except ValueError as ve:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(ve)}), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': f'Error procesando el CSV de ideales: {e}'}), 400


@suelo_riego_bp.route('/api/importar/excel-historico', methods=['POST'])
@login_required
def api_importar_excel_historico():
    if not (_user_has_perm('conductividades') or session.get('role') == 'ADMIN'):
        return jsonify({'ok': False, 'error': 'Sin permisos para importar histórico Excel.'}), 403
    f = request.files.get('archivo')
    if not f or not f.filename:
        return jsonify({'ok': False, 'error': 'Adjunta un archivo Excel (.xlsx).'}), 400
    if not f.filename.lower().endswith('.xlsx'):
        return jsonify({'ok': False, 'error': '⚠️ Formato inválido: adjunta un archivo Excel (.xlsx).'}), 400
    try:
        res = importar_excel_historico_conductividades(
            f.read(),
            default_finca_id=_finca_activa(),
            responsable=session.get('full_name') or session.get('username') or 'Importación Histórica Excel',
            user_id=session.get('user_id'),
        )
        return jsonify({'ok': True, **res})
    except ValueError as ve:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(ve)}), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': f'No se pudo leer el archivo Excel: {e}'}), 400


@suelo_riego_bp.route('/api/tensiometros/revision-diaria')
@login_required
def api_tensiometros_revision_diaria():
    """
    Comparativo lado a lado de Tensiometría: PASE EJECUTADO (fecha_izq, por defecto ayer)
    vs PLANIFICACIÓN DÍA (fecha_der, por defecto hoy / última fecha con datos),
    con semáforo exacto por profundidad:
      - ROJO: >= max (pasado de ideal)
      - AMARILLO: [max - 2, max) (cerca del límite superior)
      - VERDE: [min, max - 2) (dentro de rango ideal)
      - AZUL: < min (saturado / por debajo del mínimo)
    """
    if not (_user_has_perm('tensiometros') or _user_has_perm('conductividades')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    fechas_db = [
        r[0]
        for r in db.session.query(SueloLecturaTensiometro.fecha)
        .filter(SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]))
        .distinct()
        .order_by(SueloLecturaTensiometro.fecha.desc())
        .limit(120)
        .all()
        if r[0]
    ]
    hoy_ec = get_local_today()
    f_der = parse_fecha(request.args.get('fecha_der')) or hoy_ec
    f_izq = parse_fecha(request.args.get('fecha_izq')) or (f_der - timedelta(days=1))

    zona_f = (request.args.get('zona') or 'TODAS').strip()
    pm_f = (request.args.get('producto_maestro') or 'TODOS').strip().upper()
    blq_f = (request.args.get('codigo_bloque') or 'TODOS').strip().upper()

    ideales_tens = SueloIdealTensiometro.query.filter_by(activo=True).all()
    ideales_map = {15: (8.0, 15.0), 20: (8.0, 15.0), 40: (15.0, 25.0), 60: (15.0, 25.0)}
    for it in ideales_tens:
        if it.profundidad_cm in ideales_map:
            ideales_map[int(it.profundidad_cm)] = (float(it.tension_min), float(it.tension_max))

    def _semaforo(val, prof):
        if val is None:
            return None
        vmin, vmax = ideales_map.get(int(prof), (8.0, 15.0))
        v = float(val)
        if v >= vmax:
            return 'ROJO'
        if v >= (vmax - 2.0):
            return 'AMARILLO'
        if v < vmin:
            return 'AZUL'
        return 'VERDE'

    q = SueloLecturaTensiometro.query.filter(
        SueloLecturaTensiometro.fecha.in_([f_izq, f_der]),
        SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60]),
    )
    if zona_f and zona_f != 'TODAS':
        q = q.filter(SueloLecturaTensiometro.zona == zona_f)
    pms_rev = [t.strip().upper() for t in pm_f.split(',') if t.strip() and t.strip().upper() != 'TODOS']
    if pms_rev:
        q = q.filter(SueloLecturaTensiometro.producto_maestro.in_(pms_rev))
    if blq_f and blq_f != 'TODOS':
        q = q.filter(func.upper(SueloLecturaTensiometro.codigo_bloque) == blq_f)

    rows = q.order_by(SueloLecturaTensiometro.id.asc()).all()

    bloques_data = {}
    rain_fallback = {f_izq: [], f_der: []}
    dpv_fallback = {f_izq: [], f_der: []}

    for r in rows:
        b = r.codigo_bloque
        if b not in bloques_data:
            bloques_data[b] = {
                'zona': r.zona or '',
                'codigo_bloque': b,
                'producto_maestro': r.producto_maestro or '',
                'edad_izq': None,
                'edad_der': None,
                'izq': {15: [], 20: [], 40: [], 60: []},
                'der': {15: [], 20: [], 40: [], 60: []},
            }
        entry = bloques_data[b]
        if not entry['zona'] and r.zona:
            entry['zona'] = r.zona
        if not entry['producto_maestro'] and r.producto_maestro:
            entry['producto_maestro'] = r.producto_maestro

        lado = 'izq' if r.fecha == f_izq else 'der'
        if r.edad_semanas is not None:
            entry[f'edad_{lado}'] = int(r.edad_semanas)
        p = int(r.profundidad_cm)
        if p in (15, 20, 40, 60) and r.tension_kpa is not None:
            entry[lado][p].append(float(r.tension_kpa))
        if r.precipitacion_mm is not None:
            rain_fallback[r.fecha].append(float(r.precipitacion_mm))
        if r.dpv_kpa is not None:
            dpv_fallback[r.fecha].append(float(r.dpv_kpa))

    import re as _re

    def _sort_row(item):
        m = _re.match(r'^(\d+)(.*)$', str(item['codigo_bloque'] or ''))
        b_ord = (0, int(m.group(1)), m.group(2)) if m else (1, 0, str(item['codigo_bloque'] or ''))
        return (item['zona'] or 'ZZZ', b_ord)

    filas = []
    profs_con_datos = set()
    for item in sorted(bloques_data.values(), key=_sort_row):
        izq_out = {}
        der_out = {}
        for p in (15, 20, 40, 60):
            vl = item['izq'][p]
            vr = item['der'][p]
            if vl:
                avg_l = round(sum(vl) / len(vl), 1)
                izq_out[str(p)] = {'val': avg_l, 'semaforo': _semaforo(avg_l, p)}
                profs_con_datos.add(p)
            else:
                izq_out[str(p)] = None
            if vr:
                avg_r = round(sum(vr) / len(vr), 1)
                der_out[str(p)] = {'val': avg_r, 'semaforo': _semaforo(avg_r, p)}
                profs_con_datos.add(p)
            else:
                der_out[str(p)] = None
        filas.append({
            'zona': item['zona'],
            'codigo_bloque': item['codigo_bloque'],
            'producto_maestro': item['producto_maestro'],
            'edad_izq': item['edad_izq'] if item['edad_izq'] is not None else item['edad_der'],
            'edad_der': item['edad_der'] if item['edad_der'] is not None else item['edad_izq'],
            'izq': izq_out,
            'der': der_out,
        })

    # Clima diario real (lluvia mm + DPV promedio del día)
    finca_st_map = {1: 'finca1', 3: 'finca2', 2: 'finca3'}
    clima_map = obtener_mapa_clima_diario(finca_st_map.get(_finca_activa(), 'finca1'))

    def _clima_para(f_obj):
        cm = clima_map.get(f_obj) or {}
        lluvia = cm.get('precipitacion_mm')
        if lluvia is None and rain_fallback[f_obj]:
            lluvia = round(max(rain_fallback[f_obj]), 2)
        dpv = cm.get('dpv_kpa')
        if dpv is None and dpv_fallback[f_obj]:
            dpv = round(sum(dpv_fallback[f_obj]) / len(dpv_fallback[f_obj]), 3)
        return {
            'lluvia_mm': round(float(lluvia), 2) if lluvia is not None else 0.0,
            'dpv_kpa': round(float(dpv), 3) if dpv is not None else None,
        }

    return jsonify({
        'ok': True,
        'fecha_izq': f_izq.isoformat(),
        'fecha_der': f_der.isoformat(),
        'fechas_disponibles': [f.isoformat() for f in fechas_db],
        'ideales': {str(k): {'min': v[0], 'max': v[1]} for k, v in ideales_map.items()},
        'profundidades_activas': sorted(profs_con_datos) if profs_con_datos else [20, 40, 60],
        'clima_izq': _clima_para(f_izq),
        'clima_der': _clima_para(f_der),
        'filas': filas,
    })


def _evaluar_semaforo_conductividad(val, vmin, vmax, param='ce'):
    """
    Evalúa un promedio de Conductividades contra su rango ideal [vmin, vmax]:
      - VERDE: dentro del rango ideal [vmin, vmax]
      - AMARILLO: fuera del rango ideal, pero cerca (dentro del margen de tolerancia)
      - ROJO: desfasado de la meta (fuera por más del margen de tolerancia)
      - SIN_IDEAL: no hay rango ideal configurado para este parámetro/cultivo
    """
    if val is None or (vmin is None and vmax is None):
        return {'estado': 'SIN_IDEAL', 'etiqueta': 'Sin ideal', 'desviacion': None}

    v = float(val)
    lo = float(vmin) if vmin is not None else None
    hi = float(vmax) if vmax is not None else None

    ok_min = True if lo is None else (v >= lo)
    ok_max = True if hi is None else (v <= hi)
    if ok_min and ok_max:
        return {'estado': 'VERDE', 'etiqueta': 'En rango ideal', 'desviacion': 0.0}

    # Calcular margen "fuera pero cerca" (amarillo) según parámetro y amplitud del rango
    span = abs(hi - lo) if (lo is not None and hi is not None) else 0.0
    if param == 'ce':
        margen = max(0.30, round(span * 0.25, 2))
    elif param == 'ph':
        margen = max(0.30, round(span * 0.25, 2))
    else:  # nho2 / nho3 (ppm)
        ref = hi if hi is not None else (lo if lo is not None else 100.0)
        margen = max(15.0, round(span * 0.25, 1) if span > 0 else round(abs(ref) * 0.15, 1))

    if lo is not None and v < lo:
        diff = round(v - lo, 2)  # negativo
        if (lo - v) <= margen:
            return {'estado': 'AMARILLO', 'etiqueta': f'Bajo cercano ({diff:+.2f})', 'desviacion': diff}
        return {'estado': 'ROJO', 'etiqueta': f'Bajo desfasado ({diff:+.2f})', 'desviacion': diff}

    diff = round(v - hi, 2)  # positivo
    if (v - hi) <= margen:
        return {'estado': 'AMARILLO', 'etiqueta': f'Alto cercano ({diff:+.2f})', 'desviacion': diff}
    return {'estado': 'ROJO', 'etiqueta': f'Alto desfasado ({diff:+.2f})', 'desviacion': diff}


@suelo_riego_bp.route('/api/conductividades/matriz-semanal')
@login_required
def api_conductividades_matriz_semanal():
    """
    Tabla semanal de Conductividades agrupada por Producto Maestro y Variedad,
    con columnas por día de la semana (Lunes, Martes, Miércoles, ...) mostrando
    el promedio del parámetro activo (CE, pH, NHO2, NHO3) y su semáforo vs ideales.
    """
    param = (request.args.get('parametro') or 'ce').strip().lower()
    if param not in ('ce', 'ph', 'nho2', 'nho3'):
        param = 'ce'

    pm_raw = (request.args.get('producto_maestro') or 'TODOS').strip()
    tm_raw = (request.args.get('tipo_muestra') or 'TODOS').strip()
    zona = (request.args.get('zona') or 'TODAS').strip()
    semana_req = (request.args.get('semana') or '').strip()
    edad_min = parse_int(request.args.get('edad_min'))
    edad_max = parse_int(request.args.get('edad_max'))

    pms_sel = [p.strip().upper() for p in pm_raw.split(',') if p.strip() and p.strip().upper() != 'TODOS']
    tms_sel = [t.strip().upper() for t in tm_raw.split(',') if t.strip() and t.strip().upper() != 'TODOS']

    col_param = getattr(SueloLecturaConductividad, param)
    q_base = SueloLecturaConductividad.query.filter(col_param.isnot(None))
    if pms_sel:
        q_base = q_base.filter(SueloLecturaConductividad.producto_maestro.in_(pms_sel))
    if tms_sel:
        q_base = q_base.filter(SueloLecturaConductividad.tipo_muestra.in_(tms_sel))
    if zona and zona != 'TODAS':
        q_base = q_base.filter(SueloLecturaConductividad.zona == zona)
    if edad_min is not None:
        q_base = q_base.filter(SueloLecturaConductividad.edad_semanas >= edad_min)
    if edad_max is not None:
        q_base = q_base.filter(SueloLecturaConductividad.edad_semanas <= edad_max)

    sems_rows = (
        q_base.with_entities(SueloLecturaConductividad.semana)
        .distinct()
        .order_by(SueloLecturaConductividad.semana.desc())
        .all()
    )
    semanas_disp = [s[0] for s in sems_rows if s[0]]

    if not semanas_disp:
        return jsonify({
            'ok': True,
            'parametro': param,
            'semana_activa': semana_req or '',
            'semanas_disponibles': [],
            'dias': [],
            'filas': [],
            'conteo_semaforo': {'VERDE': 0, 'AMARILLO': 0, 'ROJO': 0, 'SIN_IDEAL': 0},
        })

    semana_activa = semana_req if (semana_req and semana_req in semanas_disp) else semanas_disp[0]

    rows = (
        q_base.filter(SueloLecturaConductividad.semana == semana_activa)
        .order_by(
            SueloLecturaConductividad.producto_maestro.asc(),
            SueloLecturaConductividad.variedad.asc(),
            SueloLecturaConductividad.fecha.asc(),
        )
        .all()
    )
    ideales = SueloIdealConductividad.query.filter_by(activo=True).all()

    dias_nombres = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']
    dias_cortos = ['Lun', 'Mar', 'Mié', 'Jue', 'Vie', 'Sáb', 'Dom']

    # Derivar las 7 fechas calendario (Lunes..Domingo) de la semana YYWW
    fechas_sem = {}
    if len(semana_activa) == 4 and semana_activa.isdigit():
        try:
            iso_yr = 2000 + int(semana_activa[:2])
            iso_wk = int(semana_activa[2:])
            for wd in range(7):
                fechas_sem[wd] = date.fromisocalendar(iso_yr, iso_wk, wd + 1)
        except ValueError:
            fechas_sem = {}

    def _nuevo_bucket(pm_name, var_name=None):
        return {
            'producto_maestro': pm_name,
            'variedad': var_name,
            'por_dia': defaultdict(list),
            'todos_vals': [],
            'edades': [],
            'tipos': [],
            'bloques_por_dia': defaultdict(set),
        }

    grupos_pm = {}
    grupos_var = {}
    dias_con_datos = set()

    for r in rows:
        v = getattr(r, param, None)
        if v is None or not r.fecha:
            continue
        wd = r.fecha.weekday()  # 0=Lunes .. 6=Domingo
        dias_con_datos.add(wd)
        if wd not in fechas_sem:
            fechas_sem[wd] = r.fecha

        pm = (r.producto_maestro or 'SIN PRODUCTO').strip().upper()
        var = (r.variedad or '').strip() or 'GENERAL'
        vf = float(v)

        if pm not in grupos_pm:
            grupos_pm[pm] = _nuevo_bucket(pm, None)
        if (pm, var) not in grupos_var:
            grupos_var[(pm, var)] = _nuevo_bucket(pm, var)

        for bucket in (grupos_pm[pm], grupos_var[(pm, var)]):
            bucket['por_dia'][wd].append(vf)
            bucket['todos_vals'].append(vf)
            if r.edad_semanas is not None:
                bucket['edades'].append(int(r.edad_semanas))
            if r.tipo_muestra:
                bucket['tipos'].append(r.tipo_muestra)
            if r.codigo_bloque:
                bucket['bloques_por_dia'][wd].add(str(r.codigo_bloque))

    dias_out = []
    for wd in range(7):
        f_obj = fechas_sem.get(wd)
        dias_out.append({
            'idx': wd,
            'nombre': dias_nombres[wd],
            'corto': dias_cortos[wd],
            'fecha': f_obj.isoformat() if f_obj else '',
            'fecha_corta': f_obj.strftime('%d/%m') if f_obj else '',
            'tiene_datos': wd in dias_con_datos,
        })

    conteo_sem = {'VERDE': 0, 'AMARILLO': 0, 'ROJO': 0, 'SIN_IDEAL': 0}

    def _serializar_fila(g, contar_en_resumen=False):
        edad_ref = int(round(sum(g['edades']) / len(g['edades']))) if g['edades'] else None
        tm_ref = tms_sel[0] if len(tms_sel) == 1 else (g['tipos'][0] if g['tipos'] else 'SONDA')
        var_lookup = None if (not g['variedad'] or g['variedad'] == 'GENERAL') else g['variedad']
        ideal_row = buscar_ideal_aplicable(g['producto_maestro'], tm_ref, edad_ref, ideales, variedad=var_lookup)
        vmin = getattr(ideal_row, f'{param}_min', None) if ideal_row else None
        vmax = getattr(ideal_row, f'{param}_max', None) if ideal_row else None

        celdas_dia = {}
        for wd in range(7):
            vals_d = g['por_dia'].get(wd)
            if not vals_d:
                celdas_dia[str(wd)] = None
                continue
            avg_d = round(sum(vals_d) / len(vals_d), 2)
            ev = _evaluar_semaforo_conductividad(avg_d, vmin, vmax, param=param)
            if contar_en_resumen:
                conteo_sem[ev['estado']] = conteo_sem.get(ev['estado'], 0) + 1
            celdas_dia[str(wd)] = {
                'val': avg_d,
                'n': len(vals_d),
                'bloques': sorted(g['bloques_por_dia'].get(wd, set())),
                'semaforo': ev['estado'],
                'etiqueta': ev['etiqueta'],
            }

        prom_sem_row = round(sum(g['todos_vals']) / len(g['todos_vals']), 2) if g['todos_vals'] else None
        ev_sem = _evaluar_semaforo_conductividad(prom_sem_row, vmin, vmax, param=param)

        return {
            'producto_maestro': g['producto_maestro'],
            'variedad': g['variedad'],
            'edad_prom': edad_ref,
            'ideal_min': vmin,
            'ideal_max': vmax,
            'dias': celdas_dia,
            'promedio_semana': {
                'val': prom_sem_row,
                'n': len(g['todos_vals']),
                'semaforo': ev_sem['estado'],
                'etiqueta': ev_sem['etiqueta'],
            },
        }

    filas = []
    for pm_key in sorted(grupos_pm.keys()):
        fila_pm = _serializar_fila(grupos_pm[pm_key], contar_en_resumen=True)
        vars_hijas = [
            _serializar_fila(grupos_var[(pm_key, v_key)], contar_en_resumen=False)
            for (pm_k, v_key) in sorted(grupos_var.keys(), key=lambda kv: (kv[0], kv[1]))
            if pm_k == pm_key
        ]
        fila_pm['total_variedades'] = len(vars_hijas)
        fila_pm['variedades'] = vars_hijas
        filas.append(fila_pm)

    return jsonify({
        'ok': True,
        'parametro': param,
        'semana_activa': semana_activa,
        'semanas_disponibles': semanas_disp,
        'dias': dias_out,
        'filas': filas,
        'conteo_semaforo': conteo_sem,
    })


@suelo_riego_bp.route('/api/conductividades/goteros-vs-balde')
@login_required
def api_conductividades_goteros_vs_balde():
    """
    Comparativo por Técnico de Riego / Cuarto de Bombeo:
      - Barra: promedio real de GOTEROS (CE y pH)
      - Bigote (Meta variable por técnico): promedio de PRUEBA DE BALDE (CE y pH, promediando mediciones 7/10 min)
    """
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    alcance = (request.args.get('alcance') or 'semana').strip().lower()
    semana_req = (request.args.get('semana') or '').strip()
    ultimas = parse_int(request.args.get('ultimas_semanas')) or 16
    zona = (request.args.get('zona') or 'TODAS').strip()
    bloque_f = normalizar_codigo_bloque(request.args.get('codigo_bloque') or 'TODOS') or 'TODOS'
    pm_raw = (request.args.get('producto_maestro') or 'TODOS').strip()
    pase_raw = (request.args.get('pase') or 'TODOS').strip().upper()
    pase_min = parse_int(pase_raw) if pase_raw not in ('', 'TODOS', 'ALL') else None
    pms_sel = [p.strip().upper() for p in pm_raw.split(',') if p.strip() and p.strip().upper() != 'TODOS']

    # Mapa bloque -> técnico de riego desde el catálogo maestro
    cat_bloques = obtener_catalogo_bloques(finca_id=0)
    blq_to_tec = {}
    for b in cat_bloques:
        cod = normalizar_codigo_bloque(b.get('codigo_bloque'))
        tec = str(b.get('tecnico_riego') or '').strip().upper()
        if cod and tec:
            blq_to_tec[cod] = tec

    q_base = SueloLecturaConductividad.query.filter(
        SueloLecturaConductividad.tipo_muestra.in_(['GOTEROS', 'PRUEBA_BALDE'])
    )
    if bloque_f and bloque_f != 'TODOS':
        q_base = q_base.filter(func.upper(func.trim(SueloLecturaConductividad.codigo_bloque)) == bloque_f)
    if zona and zona != 'TODAS':
        q_base = q_base.filter(func.upper(func.trim(SueloLecturaConductividad.zona)) == zona.strip().upper())

    sems_got_rows = (
        SueloLecturaConductividad.query.with_entities(SueloLecturaConductividad.semana)
        .filter(SueloLecturaConductividad.tipo_muestra.in_(['GOTEROS', 'PRUEBA_BALDE']))
        .distinct()
        .order_by(SueloLecturaConductividad.semana.desc())
        .all()
    )
    semanas_disp = [r[0] for r in sems_got_rows if r[0]]
    if not semanas_disp:
        return jsonify({
            'ok': True,
            'alcance': alcance,
            'semana_activa': '',
            'semanas_disponibles': [],
            'tecnicos': [],
        })

    if alcance == 'periodo':
        sems_filtrar = semanas_disp[:ultimas] if ultimas > 0 else semanas_disp
        semana_activa = semanas_disp[0]
    else:
        semana_activa = semana_req if (semana_req and semana_req in semanas_disp) else semanas_disp[0]
        sems_filtrar = [semana_activa]

    rows = q_base.filter(SueloLecturaConductividad.semana.in_(sems_filtrar)).all()

    import re as _re

    def _resolver_tecnico(rec):
        cod = normalizar_codigo_bloque(rec.codigo_bloque)
        if cod in blq_to_tec:
            return blq_to_tec[cod]
        pt = str(rec.punto_muestreo or '').strip().upper()
        m = _re.search(r'CUARTO\s+([A-ZÁÉÍÓÚÑ0-9_\- ]+?)(?:\s*\(|$)', pt)
        if m:
            return m.group(1).strip()
        obs = str(rec.observaciones or '').strip().upper()
        m2 = _re.search(r'\[([A-ZÁÉÍÓÚÑ0-9_\- ]+)\]', obs)
        if m2:
            return m2.group(1).strip()
        return 'SIN_TECNICO'

    def _extraer_tiempo_pase(rec):
        if rec.tiempo_riego_min is not None:
            return int(rec.tiempo_riego_min)
        txt_ref = f'{rec.punto_muestreo or ""} {rec.observaciones or ""}'.upper()
        m_t = _re.search(r'(?:PASE\s*|\b)(10|7)\s*(?:MIN|M\b)', txt_ref)
        if m_t:
            return int(m_t.group(1))
        # Si en observaciones escribieron solo "7" o "10" o "pase 7" / "pase 10"
        m_p = _re.search(r'(?:^|\bPASE\s+|\s)(10|7)(?:\s|$)', txt_ref)
        return int(m_p.group(1)) if m_p else None

    # Pre-recolectar qué bloques fueron asociados específicamente al pase solicitado (7 min / 10 min)
    bloques_pase_por_tec = defaultdict(set)
    pases_disponibles = set()
    for r in rows:
        tm_r = (r.tipo_muestra or '').strip().upper()
        t_m = _extraer_tiempo_pase(r)
        if t_m is not None:
            pases_disponibles.add(t_m)
        if tm_r == 'PRUEBA_BALDE' and pase_min is not None and t_m == pase_min:
            tec_r = _resolver_tecnico(r)
            cod_r = normalizar_codigo_bloque(r.codigo_bloque)
            if cod_r:
                bloques_pase_por_tec[tec_r].add(cod_r)

    por_tec = {}
    for r in rows:
        tm = (r.tipo_muestra or '').strip().upper()
        tec = _resolver_tecnico(r)

        if tm == 'PRUEBA_BALDE':
            t_min = _extraer_tiempo_pase(r)
            if pase_min is not None and t_min != pase_min:
                continue
        elif tm == 'GOTEROS':
            if pms_sel and (r.producto_maestro or '').strip().upper() not in pms_sel:
                continue
            if pase_min is not None:
                t_g = _extraer_tiempo_pase(r)
                if t_g is not None:
                    # El registro de Gotero tiene tiempo de pase explícito (columna o obs): filtrar directo
                    if t_g != pase_min:
                        continue
                elif bloques_pase_por_tec.get(tec):
                    cod_g = normalizar_codigo_bloque(r.codigo_bloque)
                    if cod_g not in bloques_pase_por_tec[tec]:
                        continue
                else:
                    # Sin pase asignado y sin bloques en ese pase
                    continue

        bucket = por_tec.setdefault(tec, {
            'got_ce': [],
            'got_ph': [],
            'got_aforo': [],
            'got_bloques': set(),
            'balde_seen': set(),
            'balde_ce': [],
            'balde_ph': [],
            'balde_tiempos': defaultdict(lambda: {'ce': [], 'ph': []}),
        })

        if tm == 'GOTEROS':
            if r.ce is not None:
                bucket['got_ce'].append(float(r.ce))
            if r.ph is not None:
                bucket['got_ph'].append(float(r.ph))
            if r.aforo is not None:
                bucket['got_aforo'].append(float(r.aforo))
            if r.codigo_bloque:
                bucket['got_bloques'].add(str(r.codigo_bloque))
        elif tm == 'PRUEBA_BALDE':
            # Deduplicar por medición (fecha, tiempo, ce, ph) ya que una misma prueba se aplica a varios bloques del técnico
            t_min = _extraer_tiempo_pase(r)
            ce_r = round(float(r.ce), 3) if r.ce is not None else None
            ph_r = round(float(r.ph), 3) if r.ph is not None else None
            dedup_key = (r.fecha, t_min, ce_r, ph_r)
            if dedup_key not in bucket['balde_seen']:
                bucket['balde_seen'].add(dedup_key)
                if ce_r is not None:
                    bucket['balde_ce'].append(ce_r)
                if ph_r is not None:
                    bucket['balde_ph'].append(ph_r)
                t_lbl = f'{t_min} min' if t_min else 'General'
                if ce_r is not None:
                    bucket['balde_tiempos'][t_lbl]['ce'].append(ce_r)
                if ph_r is not None:
                    bucket['balde_tiempos'][t_lbl]['ph'].append(ph_r)

    tecnicos_out = []
    for tec in sorted(por_tec.keys()):
        b = por_tec[tec]
        if not b['got_ce'] and not b['got_ph'] and not b['balde_ce'] and not b['balde_ph']:
            continue
        g_ce = round(sum(b['got_ce']) / len(b['got_ce']), 2) if b['got_ce'] else None
        g_ph = round(sum(b['got_ph']) / len(b['got_ph']), 2) if b['got_ph'] else None
        g_af = round(sum(b['got_aforo']) / len(b['got_aforo']), 2) if b['got_aforo'] else None
        m_ce = round(sum(b['balde_ce']) / len(b['balde_ce']), 2) if b['balde_ce'] else None
        m_ph = round(sum(b['balde_ph']) / len(b['balde_ph']), 2) if b['balde_ph'] else None

        tiempos_res = {}
        for t_k, t_vals in sorted(b['balde_tiempos'].items()):
            tiempos_res[t_k] = {
                'ce': round(sum(t_vals['ce']) / len(t_vals['ce']), 2) if t_vals['ce'] else None,
                'ph': round(sum(t_vals['ph']) / len(t_vals['ph']), 2) if t_vals['ph'] else None,
                'n': max(len(t_vals['ce']), len(t_vals['ph'])),
            }

        tecnicos_out.append({
            'tecnico': tec,
            'gotero_ce': g_ce,
            'gotero_ph': g_ph,
            'gotero_aforo': g_af,
            'n_goteros': max(len(b['got_ce']), len(b['got_ph'])),
            'bloques_goteros': sorted(b['got_bloques']),
            'balde_ce': m_ce,
            'balde_ph': m_ph,
            'n_balde': len(b['balde_seen']),
            'tiempos_balde': tiempos_res,
            'diff_ce': round(g_ce - m_ce, 2) if (g_ce is not None and m_ce is not None) else None,
            'diff_ph': round(g_ph - m_ph, 2) if (g_ph is not None and m_ph is not None) else None,
        })

    return jsonify({
        'ok': True,
        'alcance': alcance,
        'pase': str(pase_min) if pase_min is not None else 'TODOS',
        'pases_disponibles': sorted(pases_disponibles),
        'semana_activa': semana_activa,
        'semanas_disponibles': semanas_disp[:30],
        'tecnicos': tecnicos_out,
    })


@suelo_riego_bp.route('/api/conductividades/aforos-goteros')
@login_required
def api_conductividades_aforos_goteros():
    """
    Análisis de Aforo Real vs Teórico (mL) en GOTEROS por Técnico / Cuarto de Bombeo
    y por Tipo de Manguera (Katifh 2.3 L/h -> 383 mL en 10m / 268 mL en 7m;
    Hidrogold y Drimed 1.1 L/h -> 183 mL en 10m / 128 mL en 7m).
    Semáforo balanceado:
      - VERDE:    |desvío| <= 10% de la meta teórica
      - AMARILLO: 10% < |desvío| <= 20%
      - ROJO:     |desvío| > 20%
    """
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    AFORO_METAS = {
        'KATIFH': {'7': 268.0, '10': 383.0, 'lh': 2.3, 'label': 'Katifh'},
        'HIDROGOLD': {'7': 128.0, '10': 183.0, 'lh': 1.1, 'label': 'Hidrogold'},
        'DRIMED': {'7': 128.0, '10': 183.0, 'lh': 1.1, 'label': 'Drimed'},
    }
    ORDEN_MANGUERAS = ['KATIFH', 'HIDROGOLD', 'DRIMED']

    def _eval_sem(real_ml: float, meta_ml: float | None):
        if meta_ml is None or meta_ml <= 0:
            return 'GRIS', None, None, 'Sin meta'
        diff = round(real_ml - meta_ml, 1)
        pct_cumpl = round((real_ml / meta_ml) * 100.0, 1)
        pct_desv = abs(real_ml - meta_ml) / meta_ml * 100.0
        if pct_desv <= 10.0:
            return 'VERDE', diff, pct_cumpl, 'Óptimo (±10%)'
        if pct_desv <= 20.0:
            return 'AMARILLO', diff, pct_cumpl, ('Bajo leve' if diff < 0 else 'Alto leve')
        return 'ROJO', diff, pct_cumpl, ('Taponamiento / Bajo' if diff < 0 else 'Exceso / Alta presión')

    alcance = (request.args.get('alcance') or 'semana').strip().lower()
    semana_req = (request.args.get('semana') or '').strip()
    ultimas = parse_int(request.args.get('ultimas_semanas')) or 16
    zona = (request.args.get('zona') or 'TODAS').strip()
    bloque_f = normalizar_codigo_bloque(request.args.get('codigo_bloque') or 'TODOS') or 'TODOS'
    pm_raw = (request.args.get('producto_maestro') or 'TODOS').strip()
    pase_raw = (request.args.get('pase') or 'TODOS').strip().upper()
    pase_min = parse_int(pase_raw) if pase_raw not in ('', 'TODOS', 'ALL') else None
    gotero_f = (request.args.get('tipo_gotero') or 'TODOS').strip().upper()
    pms_sel = [p.strip().upper() for p in pm_raw.split(',') if p.strip() and p.strip().upper() != 'TODOS']

    cat_bloques = obtener_catalogo_bloques(finca_id=0)
    blq_to_tec = {}
    for b in cat_bloques:
        cod = normalizar_codigo_bloque(b.get('codigo_bloque'))
        tec = str(b.get('tecnico_riego') or '').strip().upper()
        if cod and tec:
            blq_to_tec[cod] = tec

    q_base = SueloLecturaConductividad.query.filter(
        SueloLecturaConductividad.tipo_muestra == 'GOTEROS',
        SueloLecturaConductividad.aforo.isnot(None),
    )
    if zona and zona != 'TODAS':
        q_base = q_base.filter(SueloLecturaConductividad.zona == zona)

    sems_rows = (
        SueloLecturaConductividad.query.with_entities(SueloLecturaConductividad.semana)
        .filter(
            SueloLecturaConductividad.tipo_muestra == 'GOTEROS',
            SueloLecturaConductividad.aforo.isnot(None),
        )
        .distinct()
        .order_by(SueloLecturaConductividad.semana.desc())
        .all()
    )
    semanas_disp = [r[0] for r in sems_rows if r[0]]
    if not semanas_disp:
        return jsonify({
            'ok': True,
            'alcance': alcance,
            'pase': str(pase_min) if pase_min is not None else 'TODOS',
            'tipo_gotero': gotero_f,
            'semana_activa': '',
            'semanas_disponibles': [],
            'metas_referencia': AFORO_METAS,
            'por_tecnico': [],
            'por_manguera': [],
            'detalle_filas': [],
        })

    if alcance == 'periodo':
        sems_filtrar = semanas_disp[:ultimas] if ultimas > 0 else semanas_disp
        semana_activa = semanas_disp[0]
    else:
        semana_activa = semana_req if (semana_req and semana_req in semanas_disp) else semanas_disp[0]
        sems_filtrar = [semana_activa]

    rows = q_base.filter(SueloLecturaConductividad.semana.in_(sems_filtrar)).all()

    import re as _re

    def _res_tec(rec):
        cod = normalizar_codigo_bloque(rec.codigo_bloque)
        if cod in blq_to_tec:
            return blq_to_tec[cod]
        pt = str(rec.punto_muestreo or '').strip().upper()
        m = _re.search(r'CUARTO\s+([A-ZÁÉÍÓÚÑ0-9_\- ]+?)(?:\s*\(|$)', pt)
        if m:
            return m.group(1).strip()
        return (rec.zona or 'SIN_TECNICO').strip().upper()

    def _res_pase(rec):
        if rec.tiempo_riego_min in (7, 10):
            return int(rec.tiempo_riego_min), False
        txt_ref = f'{rec.punto_muestreo or ""} {rec.observaciones or ""}'.upper()
        m_t = _re.search(r'(?:PASE\s*|\b)(10|7)\s*(?:MIN|M\b)', txt_ref)
        if m_t:
            return int(m_t.group(1)), False
        m_p = _re.search(r'(?:^|\bPASE\s+|\s)(10|7)(?:\s|$)', txt_ref)
        if m_p:
            return int(m_p.group(1)), False
        # Sin pase explícito (registros anteriores al botón 7/10m): usar 10 min como referencia marcada
        return 10, True

    # Acumuladores
    # key_det: (tec, gotero, pase_eff)
    det_acc = {}
    # key_mang: (gotero, pase_eff)
    mang_acc = {}
    # key_tec_mang: (tec, gotero) -> para gráfico agrupado por Técnico × Manguera
    tec_mang_acc = {}
    pases_encontrados = set()

    for r in rows:
        if pms_sel and (r.producto_maestro or '').strip().upper() not in pms_sel:
            continue
        got_k = normalizar_tipo_gotero(r.tipo_gotero) or 'SIN_TIPO'
        if gotero_f not in ('', 'TODOS', 'ALL') and got_k != gotero_f:
            continue
        pase_eff, es_est = _res_pase(r)
        if not es_est:
            pases_encontrados.add(pase_eff)
        if pase_min is not None and pase_eff != pase_min:
            continue
        af_val = float(r.aforo)
        if af_val <= 0:
            continue

        tec = _res_tec(r)
        meta_ml = AFORO_METAS.get(got_k, {}).get(str(pase_eff))
        pct_i = (af_val / meta_ml * 100.0) if (meta_ml and meta_ml > 0) else None
        blq_s = str(r.codigo_bloque or '').strip().upper()

        # 1. Detalle (tec, gotero, pase)
        dk = (tec, got_k, pase_eff)
        dbk = det_acc.setdefault(dk, {'vals': [], 'bloques': set(), 'estimados': 0, 'total': 0})
        dbk['vals'].append(af_val)
        dbk['total'] += 1
        if es_est:
            dbk['estimados'] += 1
        if blq_s:
            dbk['bloques'].add(blq_s)

        # 2. Por Manguera × Pase
        mk = (got_k, pase_eff)
        mbk = mang_acc.setdefault(mk, {'vals': [], 'tecs': set(), 'bloques': set()})
        mbk['vals'].append(af_val)
        mbk['tecs'].add(tec)
        if blq_s:
            mbk['bloques'].add(blq_s)

        # 3. Por Técnico × Manguera
        tmk = (tec, got_k)
        tmbk = tec_mang_acc.setdefault(tmk, {'vals': [], 'metas': [], 'pcts': [], 'bloques': set(), 'pases': set()})
        tmbk['vals'].append(af_val)
        if meta_ml is not None:
            tmbk['metas'].append(meta_ml)
        if pct_i is not None:
            tmbk['pcts'].append(pct_i)
        if blq_s:
            tmbk['bloques'].add(blq_s)
        tmbk['pases'].add(pase_eff)

    # Construir por_tecnico
    tecs_sorted = sorted({k[0] for k in tec_mang_acc.keys()})
    por_tecnico = []
    for tec in tecs_sorted:
        mang_map = {}
        all_pcts = []
        n_tot = 0
        for g_k in ORDEN_MANGUERAS + sorted({k[1] for k in tec_mang_acc.keys() if k[0] == tec and k[1] not in ORDEN_MANGUERAS}):
            b = tec_mang_acc.get((tec, g_k))
            if not b:
                continue
            real_avg = round(sum(b['vals']) / len(b['vals']), 1)
            meta_avg = round(sum(b['metas']) / len(b['metas']), 1) if b['metas'] else None
            sem, diff_ml, pct_c, diag = _eval_sem(real_avg, meta_avg)
            if b['pcts']:
                pct_c = round(sum(b['pcts']) / len(b['pcts']), 1)
                all_pcts.extend(b['pcts'])
            n_tot += len(b['vals'])
            mang_map[g_k] = {
                'tipo_gotero': g_k,
                'label': AFORO_METAS.get(g_k, {}).get('label', g_k.title()),
                'real_ml': real_avg,
                'meta_ml': meta_avg,
                'diff_ml': diff_ml,
                'pct_cumpl': pct_c,
                'semaforo': sem,
                'diagnostico': diag,
                'n': len(b['vals']),
                'pases': sorted(b['pases']),
                'bloques': sorted(b['bloques']),
            }
        por_tecnico.append({
            'tecnico': tec,
            'n_muestras': n_tot,
            'pct_promedio': round(sum(all_pcts) / len(all_pcts), 1) if all_pcts else None,
            'por_manguera': mang_map,
        })

    # Construir por_manguera
    def _ord_mk(item):
        g_k, p_i = item[0]
        idx_g = ORDEN_MANGUERAS.index(g_k) if g_k in ORDEN_MANGUERAS else 99
        return (idx_g, p_i)

    por_manguera = []
    for (g_k, p_i), b in sorted(mang_acc.items(), key=_ord_mk):
        real_avg = round(sum(b['vals']) / len(b['vals']), 1)
        meta_ml = AFORO_METAS.get(g_k, {}).get(str(p_i))
        sem, diff_ml, pct_c, diag = _eval_sem(real_avg, meta_ml)
        por_manguera.append({
            'tipo_gotero': g_k,
            'label': AFORO_METAS.get(g_k, {}).get('label', g_k.title()),
            'lh': AFORO_METAS.get(g_k, {}).get('lh'),
            'pase_min': p_i,
            'etiqueta': f"{AFORO_METAS.get(g_k, {}).get('label', g_k.title())} ({p_i}m)",
            'real_ml': real_avg,
            'meta_ml': meta_ml,
            'diff_ml': diff_ml,
            'pct_cumpl': pct_c,
            'semaforo': sem,
            'diagnostico': diag,
            'n': len(b['vals']),
            'tecnicos_n': len(b['tecs']),
            'bloques': sorted(b['bloques']),
        })

    # Construir detalle_filas
    detalle_filas = []
    for (tec, g_k, p_i), b in sorted(det_acc.items(), key=lambda x: (x[0][0], ORDEN_MANGUERAS.index(x[0][1]) if x[0][1] in ORDEN_MANGUERAS else 99, x[0][2])):
        real_avg = round(sum(b['vals']) / len(b['vals']), 1)
        meta_ml = AFORO_METAS.get(g_k, {}).get(str(p_i))
        sem, diff_ml, pct_c, diag = _eval_sem(real_avg, meta_ml)
        detalle_filas.append({
            'tecnico': tec,
            'tipo_gotero': g_k,
            'label': AFORO_METAS.get(g_k, {}).get('label', g_k.title()),
            'pase_min': p_i,
            'pase_estimado': b['estimados'] == b['total'],
            'real_ml': real_avg,
            'meta_ml': meta_ml,
            'diff_ml': diff_ml,
            'pct_cumpl': pct_c,
            'semaforo': sem,
            'diagnostico': diag,
            'n': len(b['vals']),
            'bloques': sorted(b['bloques']),
        })

    return jsonify({
        'ok': True,
        'alcance': alcance,
        'pase': str(pase_min) if pase_min is not None else 'TODOS',
        'pases_disponibles': sorted(pases_encontrados),
        'tipo_gotero': gotero_f,
        'semana_activa': semana_activa,
        'semanas_disponibles': semanas_disp[:30],
        'metas_referencia': AFORO_METAS,
        'por_tecnico': por_tecnico,
        'por_manguera': por_manguera,
        'detalle_filas': detalle_filas,
    })


@suelo_riego_bp.route('/api/conductividades/matriz-zonas')
@login_required
def api_conductividades_matriz_zonas():
    """
    Tabla matriz semanal Producto Maestro (filas) × Zonas (columnas) con semáforo vs ideales.
    Navegable semana a semana (por defecto muestra la última semana con datos).
    """
    if not (_user_has_perm('conductividades') or _user_has_perm('tensiometros')):
        return jsonify({'ok': False, 'error': 'Sin permisos.'}), 403

    param = (request.args.get('parametro') or 'ce').strip().lower()
    if param not in ('ce', 'ph', 'nho2', 'nho3'):
        param = 'ce'

    tm_raw = (request.args.get('tipo_muestra') or 'TODOS').strip()
    zona = (request.args.get('zona') or 'TODAS').strip()
    semana_req = (request.args.get('semana') or '').strip()
    edad_min = parse_int(request.args.get('edad_min'))
    edad_max = parse_int(request.args.get('edad_max'))

    tms_sel = [t.strip().upper() for t in tm_raw.split(',') if t.strip() and t.strip().upper() != 'TODOS']

    col_param = getattr(SueloLecturaConductividad, param)
    q_base = SueloLecturaConductividad.query.filter(col_param.isnot(None))
    if tms_sel:
        q_base = q_base.filter(SueloLecturaConductividad.tipo_muestra.in_(tms_sel))
    if zona and zona != 'TODAS':
        q_base = q_base.filter(SueloLecturaConductividad.zona == zona)
    if edad_min is not None:
        q_base = q_base.filter(SueloLecturaConductividad.edad_semanas >= edad_min)
    if edad_max is not None:
        q_base = q_base.filter(SueloLecturaConductividad.edad_semanas <= edad_max)

    sems_rows = (
        q_base.with_entities(SueloLecturaConductividad.semana)
        .distinct()
        .order_by(SueloLecturaConductividad.semana.desc())
        .all()
    )
    semanas_disp = [s[0] for s in sems_rows if s[0]]
    if not semanas_disp:
        return jsonify({
            'ok': True,
            'parametro': param,
            'semana_activa': semana_req or '',
            'semanas_disponibles': [],
            'zonas': [],
            'filas': [],
            'promedio_zona': {},
        })

    semana_activa = semana_req if (semana_req and semana_req in semanas_disp) else semanas_disp[0]
    rows = q_base.filter(SueloLecturaConductividad.semana == semana_activa).all()
    ideales = SueloIdealConductividad.query.filter_by(activo=True).all()

    zp_map = defaultdict(lambda: defaultdict(list))
    zp_bloques = defaultdict(lambda: defaultdict(set))
    pm_all_vals = defaultdict(list)
    pm_edades = defaultdict(list)
    pm_tipos = defaultdict(list)
    zona_all_vals = defaultdict(list)
    prods_set = set()

    for r in rows:
        v = getattr(r, param, None)
        if v is None:
            continue
        vf = float(v)
        z_lbl = (r.zona or 'SIN ZONA').strip().upper()
        pm_lbl = (r.producto_maestro or 'SIN PRODUCTO').strip().upper()
        zp_map[z_lbl][pm_lbl].append(vf)
        if r.codigo_bloque:
            zp_bloques[z_lbl][pm_lbl].add(str(r.codigo_bloque))
        pm_all_vals[pm_lbl].append(vf)
        zona_all_vals[z_lbl].append(vf)
        if r.edad_semanas is not None:
            pm_edades[pm_lbl].append(int(r.edad_semanas))
        if r.tipo_muestra:
            pm_tipos[pm_lbl].append(r.tipo_muestra)
        prods_set.add(pm_lbl)

    zonas_ord = sorted(zp_map.keys())
    prods_ord = sorted(prods_set)

    filas_tabla = []
    for pm in prods_ord:
        edad_ref = int(round(sum(pm_edades[pm]) / len(pm_edades[pm]))) if pm_edades[pm] else None
        tm_ref = tms_sel[0] if len(tms_sel) == 1 else (pm_tipos[pm][0] if pm_tipos[pm] else 'SONDA')
        ideal_row = buscar_ideal_aplicable(pm, tm_ref, edad_ref, ideales)
        vmin = getattr(ideal_row, f'{param}_min', None) if ideal_row else None
        vmax = getattr(ideal_row, f'{param}_max', None) if ideal_row else None

        celdas = {}
        for z in zonas_ord:
            vals_z = zp_map[z].get(pm)
            if not vals_z:
                celdas[z] = None
                continue
            avg_z = round(sum(vals_z) / len(vals_z), 2)
            ev = _evaluar_semaforo_conductividad(avg_z, vmin, vmax, param=param)
            celdas[z] = {
                'val': avg_z,
                'n': len(vals_z),
                'bloques': sorted(zp_bloques[z].get(pm, set())),
                'semaforo': ev['estado'],
                'etiqueta': ev['etiqueta'],
            }

        all_v = pm_all_vals[pm]
        avg_all = round(sum(all_v) / len(all_v), 2) if all_v else None
        ev_all = _evaluar_semaforo_conductividad(avg_all, vmin, vmax, param=param)
        filas_tabla.append({
            'producto_maestro': pm,
            'ideal_min': vmin,
            'ideal_max': vmax,
            'zonas': celdas,
            'promedio_general': {
                'val': avg_all,
                'n': len(all_v),
                'semaforo': ev_all['estado'],
                'etiqueta': ev_all['etiqueta'],
            },
        })

    prom_por_zona = {
        z: {
            'val': round(sum(zona_all_vals[z]) / len(zona_all_vals[z]), 2) if zona_all_vals[z] else None,
            'n': len(zona_all_vals[z]),
        }
        for z in zonas_ord
    }

    return jsonify({
        'ok': True,
        'parametro': param,
        'semana_activa': semana_activa,
        'semanas_disponibles': semanas_disp[:40],
        'zonas': zonas_ord,
        'filas': filas_tabla,
        'promedio_zona': prom_por_zona,
    })


@suelo_riego_bp.route('/api/conductividades/resumen-productos')
@login_required
def api_conductividades_resumen_productos():
    """
    Resumen gerencial de Conductividades promedio por Producto Maestro (Última Semana + Período)
    con evaluación de semáforo vs ideales, más metadatos de filtros para el Dashboard Gerencial.
    """
    param = (request.args.get('parametro') or 'ce').strip().lower()
    if param not in ('ce', 'ph', 'nho2', 'nho3'):
        param = 'ce'
    tm_raw = (request.args.get('tipo_muestra') or 'SONDA').strip()
    zona = (request.args.get('zona') or 'TODAS').strip()
    semana_req = (request.args.get('semana') or '').strip()
    ultimas = parse_int(request.args.get('ultimas_semanas'))
    if ultimas is None:
        ultimas = 16

    tms_sel = [t.strip().upper() for t in tm_raw.split(',') if t.strip() and t.strip().upper() != 'TODOS']

    col_param = getattr(SueloLecturaConductividad, param)
    q = SueloLecturaConductividad.query.filter(col_param.isnot(None))
    if tms_sel:
        q = q.filter(SueloLecturaConductividad.tipo_muestra.in_(tms_sel))
    if zona and zona != 'TODAS':
        q = q.filter(SueloLecturaConductividad.zona == zona)
    if semana_req and semana_req.upper() != 'TODAS':
        q = q.filter(SueloLecturaConductividad.semana == semana_req)

    rows = q.order_by(SueloLecturaConductividad.anio.asc(), SueloLecturaConductividad.semana_num.asc()).all()
    ideales = SueloIdealConductividad.query.filter_by(activo=True).all()

    sems_all = sorted({r.semana for r in rows if r.semana})
    if semana_req and semana_req.upper() != 'TODAS':
        rows_win = rows
    elif ultimas > 0 and len(sems_all) > ultimas:
        sems_win = set(sems_all[-ultimas:])
        rows_win = [r for r in rows if r.semana in sems_win]
    else:
        rows_win = rows

    por_pm = {}
    for r in rows_win:
        v = getattr(r, param, None)
        if v is None:
            continue
        pm = (r.producto_maestro or 'SIN PRODUCTO').strip().upper()
        if pm not in por_pm:
            por_pm[pm] = {'vals': [], 'por_sem': defaultdict(list), 'bloques': set(), 'tipos': []}
        por_pm[pm]['vals'].append(float(v))
        if r.semana:
            por_pm[pm]['por_sem'][r.semana].append(float(v))
        if r.codigo_bloque:
            por_pm[pm]['bloques'].add(str(r.codigo_bloque))
        if r.tipo_muestra:
            por_pm[pm]['tipos'].append(r.tipo_muestra)

    items = []
    for pm, g in sorted(por_pm.items(), key=lambda kv: kv[0]):
        sems_pm = sorted(g['por_sem'].keys())
        ult_sem = sems_pm[-1] if sems_pm else ''
        vals_ult = g['por_sem'].get(ult_sem, []) if ult_sem else []
        prom_ult = round(sum(vals_ult) / len(vals_ult), 2) if vals_ult else None
        prom_per = round(sum(g['vals']) / len(g['vals']), 2) if g['vals'] else None

        tm_ref = tms_sel[0] if len(tms_sel) == 1 else (g['tipos'][0] if g['tipos'] else 'SONDA')
        ideal_row = buscar_ideal_aplicable(pm, tm_ref, None, ideales)
        vmin = getattr(ideal_row, f'{param}_min', None) if ideal_row else None
        vmax = getattr(ideal_row, f'{param}_max', None) if ideal_row else None

        ev_ult = _evaluar_semaforo_conductividad(prom_ult, vmin, vmax, param=param)
        items.append({
            'producto_maestro': pm,
            'ultima_semana': ult_sem,
            'promedio_ultima': prom_ult,
            'conteo_ultima': len(vals_ult),
            'promedio_periodo': prom_per,
            'total_lecturas': len(g['vals']),
            'bloques': len(g['bloques']),
            'ideal_min': vmin,
            'ideal_max': vmax,
            'semaforo': ev_ult['estado'],
            'etiqueta': ev_ult['etiqueta'],
        })

    # Metadatos de filtros disponibles para el Dashboard Gerencial
    prods_cond = sorted({
        (r[0] or '').strip().upper()
        for r in db.session.query(SueloLecturaConductividad.producto_maestro).distinct().all()
        if r[0]
    })
    prods_tens = sorted({
        (r[0] or '').strip().upper()
        for r in db.session.query(SueloLecturaTensiometro.producto_maestro).distinct().all()
        if r[0]
    })
    zonas_cond = {
        (r[0] or '').strip()
        for r in db.session.query(SueloLecturaConductividad.zona).distinct().all()
        if r[0]
    }
    zonas_tens = {
        (r[0] or '').strip()
        for r in db.session.query(SueloLecturaTensiometro.zona).distinct().all()
        if r[0]
    }
    bloques_tens = sorted({
        (r[0] or '').strip()
        for r in db.session.query(SueloLecturaTensiometro.codigo_bloque).distinct().all()
        if r[0]
    })
    sems_tens = sorted(
        {
            (r[0] or '').strip()
            for r in db.session.query(SueloLecturaTensiometro.semana).distinct().all()
            if r[0]
        },
        reverse=True,
    )

    return jsonify({
        'ok': True,
        'parametro': param,
        'ultima_semana_global': sems_all[-1] if sems_all else '',
        'items': items,
        'meta': {
            'productos_cond': prods_cond,
            'productos_tens': prods_tens,
            'zonas': sorted(zonas_cond | zonas_tens),
            'bloques_tens': bloques_tens,
            'semanas_tens': sems_tens,
        },
    })


@suelo_riego_bp.route('/api/importar/tensiometros-excel', methods=['POST'])
@login_required
def api_importar_tensiometros_excel():
    if not (_user_has_perm('tensiometros') or session.get('role') == 'ADMIN'):
        return jsonify({'ok': False, 'error': 'Sin permisos para importar histórico de tensiómetros.'}), 403
    f = request.files.get('archivo')
    if not f or not f.filename:
        return jsonify({'ok': False, 'error': 'Adjunta un archivo Excel (.xlsx).'}), 400
    if not f.filename.lower().endswith('.xlsx'):
        return jsonify({'ok': False, 'error': '⚠️ Formato inválido: adjunta un archivo Excel (.xlsx).'}), 400
    try:
        res = importar_excel_historico_tensiometros(
            f.read(),
            default_finca_id=_finca_activa(),
            responsable=session.get('full_name') or session.get('username') or 'Importación Histórica Excel',
            user_id=session.get('user_id'),
        )
        return jsonify({'ok': True, **res})
    except ValueError as ve:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(ve)}), 400
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': f'No se pudo leer el archivo Excel de tensiómetros: {e}'}), 400


@suelo_riego_bp.route('/plantilla/conductividades.csv')
@login_required
def descargar_plantilla_conductividades():
    raw = generar_plantilla_csv_conductividades()
    return send_file(
        io.BytesIO(raw),
        mimetype='text/csv; charset=utf-8',
        as_attachment=True,
        download_name='plantilla_historico_conductividades.csv',
    )


@suelo_riego_bp.route('/plantilla/ideales.csv')
@login_required
def descargar_plantilla_ideales():
    raw = generar_plantilla_csv_ideales()
    return send_file(
        io.BytesIO(raw),
        mimetype='text/csv; charset=utf-8',
        as_attachment=True,
        download_name='plantilla_ideales_conductividades.csv',
    )


@suelo_riego_bp.route('/exportar/conductividades.xlsx')
@login_required
def exportar_conductividades_excel():
    if not _user_has_perm('conductividades'):
        return redirect(url_for('dashboard'))
    q = SueloLecturaConductividad.query
    semana = (request.args.get('semana') or '').strip()
    if semana and semana != 'TODAS':
        q = q.filter(SueloLecturaConductividad.semana == semana)
    pm = (request.args.get('producto_maestro') or '').strip().upper()
    if pm and pm != 'TODOS':
        q = q.filter(SueloLecturaConductividad.producto_maestro == pm)
    tm = (request.args.get('tipo_muestra') or '').strip().upper()
    if tm and tm != 'TODOS':
        q = q.filter(SueloLecturaConductividad.tipo_muestra == tm)
    zona = (request.args.get('zona') or '').strip()
    if zona and zona != 'TODAS':
        q = q.filter(SueloLecturaConductividad.zona == zona)
    rows = q.order_by(SueloLecturaConductividad.fecha.desc(), SueloLecturaConductividad.id.desc()).all()
    ideales = SueloIdealConductividad.query.filter_by(activo=True).all()
    buf = generar_excel_conductividades(rows, ideales)
    fname = f"conductividades_{semana or 'historico'}.xlsx"
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=fname,
    )


@suelo_riego_bp.route('/exportar/tensiometros.xlsx')
@login_required
def exportar_tensiometros_excel():
    if not _user_has_perm('tensiometros'):
        return redirect(url_for('dashboard'))
    q = SueloLecturaTensiometro.query
    semana = (request.args.get('semana') or '').strip()
    if semana and semana != 'TODAS':
        q = q.filter(SueloLecturaTensiometro.semana == semana)
    pm = (request.args.get('producto_maestro') or '').strip().upper()
    if pm and pm != 'TODOS':
        q = q.filter(SueloLecturaTensiometro.producto_maestro == pm)
    zona = (request.args.get('zona') or '').strip()
    if zona and zona != 'TODAS':
        q = q.filter(SueloLecturaTensiometro.zona == zona)
    rows = q.order_by(SueloLecturaTensiometro.fecha.desc(), SueloLecturaTensiometro.id.desc()).all()
    buf = generar_excel_tensiometros(rows)
    fname = f"tensiometros_{semana or 'historico'}.xlsx"
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=fname,
    )


# =============================================================================
# ANÁLISIS SATELITAL (PyGan AgroSat · Sentinel-2 L2A + Random Forest)
# =============================================================================
def _puede_analisis_satelital():
    return (
        _user_has_perm('analisis_satelital')
        or _user_has_perm('conductividades')
        or _user_has_perm('tensiometros')
    )


@suelo_riego_bp.route('/analisis-satelital')
@login_required
def analisis_satelital():
    if not _puede_analisis_satelital():
        return redirect(url_for('dashboard'))
    return render_template(
        'suelo_riego/analisis_satelital.html',
        puede_conductividades=_user_has_perm('conductividades'),
        puede_tensiometros=_user_has_perm('tensiometros'),
    )


@suelo_riego_bp.route('/analisis-satelital/visor')
@login_required
def analisis_satelital_visor():
    if not _puede_analisis_satelital():
        abort(403)
    resp = make_response(render_template('suelo_riego/analisis_satelital_visor.html'))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
    return resp


@suelo_riego_bp.route('/api/satelital/datos')
@login_required
def api_satelital_datos():
    if not _puede_analisis_satelital():
        return jsonify({'status': 'error', 'message': 'Sin permisos para Análisis Satelital.'}), 403
    from app.modules.suelo_riego.satelital.satelital_service import cargar_datos_satelitales

    data = cargar_datos_satelitales()
    if data is None:
        return jsonify({'status': 'error', 'message': 'No se encontró datos_procesados.json.'}), 404
    resp = make_response(jsonify(data))
    resp.headers['Cache-Control'] = 'no-cache, no-store, must-revalidate, max-age=0'
    return resp


@suelo_riego_bp.route('/api/satelital/pasadas-recientes')
@login_required
def api_satelital_pasadas_recientes():
    if not _puede_analisis_satelital():
        return jsonify({'status': 'error', 'message': 'Sin permisos para Análisis Satelital.'}), 403
    from app.modules.suelo_riego.satelital.satelital_service import obtener_pasadas_satelitales_recientes

    try:
        return jsonify(obtener_pasadas_satelitales_recientes())
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@suelo_riego_bp.route('/api/satelital/procesar-fecha', methods=['POST'])
@login_required
def api_satelital_procesar_fecha():
    if not _puede_analisis_satelital():
        return jsonify({'status': 'error', 'message': 'Sin permisos para Análisis Satelital.'}), 403
    from datetime import datetime as _dt
    from app.modules.suelo_riego.satelital.satelital_service import procesar_nueva_fecha_satelital

    payload = request.get_json(silent=True) or {}
    fecha = payload.get('fecha')
    if not fecha:
        return jsonify({'status': 'error', 'message': "Parámetro 'fecha' requerido (formato YYYY-MM-DD)"}), 400
    try:
        _dt.strptime(fecha, '%Y-%m-%d')
    except ValueError:
        return jsonify({'status': 'error', 'message': 'Formato de fecha inválido. Debe ser YYYY-MM-DD'}), 400

    try:
        force = bool(payload.get('force', False))
        res = procesar_nueva_fecha_satelital(fecha, force=force)
        if not res.get('ok'):
            return jsonify({'status': 'error', 'message': res.get('message')}), res.get('code', 404)
        return jsonify({
            'status': 'success',
            'message': res['message'],
            'fecha': res['fecha'],
            'rf_info': res['rf_info'],
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@suelo_riego_bp.route('/api/satelital/capa-raster/<fecha>/<tipo>/meta')
@login_required
def api_satelital_capa_raster_meta(fecha, tipo):
    if not _puede_analisis_satelital():
        return jsonify({'status': 'error', 'message': 'Sin permisos para Análisis Satelital.'}), 403
    from datetime import datetime as _dt
    from app.modules.suelo_riego.satelital.satelital_service import generar_capa_raster_sentinel

    try:
        _dt.strptime(fecha, '%Y-%m-%d')
    except ValueError:
        return jsonify({'status': 'error', 'message': 'Formato de fecha inválido (YYYY-MM-DD).'}), 400

    force = request.args.get('force', '0') in ('1', 'true', 'True')
    try:
        res = generar_capa_raster_sentinel(fecha, tipo=tipo, force=force)
        if not res.get('ok'):
            return jsonify({'status': 'error', 'message': res.get('message')}), res.get('code', 404)
        return jsonify({
            'status': 'success',
            'fecha': res['fecha'],
            'tipo': res['tipo'],
            'bounds': res['bounds'],
            'scene_id': res.get('scene_id'),
            'satelite': res.get('satelite'),
            'width_px': res.get('width_px'),
            'height_px': res.get('height_px'),
            'resolucion_m': res.get('resolucion_m', 10),
            'cloud_pct_area': res.get('cloud_pct_area'),
            'cached': res.get('cached', False),
            'url_imagen': url_for('suelo_riego.api_satelital_capa_raster_png', fecha=fecha, tipo=res['tipo']),
        })
    except Exception as e:
        return jsonify({'status': 'error', 'message': str(e)}), 500


@suelo_riego_bp.route('/api/satelital/capa-raster/<fecha>/<tipo>.png')
@login_required
def api_satelital_capa_raster_png(fecha, tipo):
    if not _puede_analisis_satelital():
        abort(403)
    from datetime import datetime as _dt
    from app.modules.suelo_riego.satelital.satelital_service import generar_capa_raster_sentinel

    try:
        _dt.strptime(fecha, '%Y-%m-%d')
    except ValueError:
        abort(400)

    res = generar_capa_raster_sentinel(fecha, tipo=tipo, force=False)
    if not res.get('ok') or not res.get('png_path'):
        abort(res.get('code', 404))
    resp = make_response(send_file(res['png_path'], mimetype='image/png'))
    resp.headers['Cache-Control'] = 'public, max-age=86400'
    return resp


# =============================================================================
# REGISTRO Y CÁLCULO DE RIEGOS EN MM (L/m²) — POSTGRESQL NATIVO
# =============================================================================
def _puede_riegos():
    return (
        _user_has_perm('riegos')
        or _user_has_perm('tensiometros')
        or _user_has_perm('conductividades')
    )


@suelo_riego_bp.route('/riegos')
@login_required
def riegos():
    if not _puede_riegos():
        return redirect(url_for('dashboard'))
    from app.modules.suelo_riego.riegos.calculos import (
        DIAS_SEMANA,
        dia_actual_es,
        parametros_tecnicos,
        yyww_actual,
    )
    return render_template(
        'suelo_riego/riegos.html',
        dias=DIAS_SEMANA,
        semana_actual=yyww_actual(),
        dia_actual=dia_actual_es(),
        parametros=parametros_tecnicos(),
        puede_conductividades=_user_has_perm('conductividades'),
        puede_tensiometros=_user_has_perm('tensiometros'),
        puede_satelital=_puede_analisis_satelital(),
        modo_operario=_es_modo_operario_sr(),
    )


@suelo_riego_bp.route('/api/lluvia-manual')
@login_required
def api_listar_lluvia_manual():
    finca_id = _finca_activa()
    fecha_q = parse_fecha(request.args.get('fecha'))
    items = [
        r.to_dict()
        for r in ClimaLluviaManual.query.filter_by(id_finca=finca_id)
        .order_by(ClimaLluviaManual.fecha.desc())
        .limit(30)
        .all()
    ]
    actual = None
    if fecha_q:
        reg = ClimaLluviaManual.query.filter_by(id_finca=finca_id, fecha=fecha_q).first()
        actual = reg.to_dict() if reg else None
    return jsonify({'ok': True, 'items': items, 'actual': actual})


@suelo_riego_bp.route('/api/lluvia-manual/guardar', methods=['POST'])
@login_required
def api_guardar_lluvia_manual():
    if _es_modo_operario_sr() and session.get('role') != 'ADMIN':
        return jsonify({'ok': False, 'error': 'Solo Admin o Agrónomo puede registrar lluvia de pluviómetro manual.'}), 403
    data = request.get_json(silent=True) or {}
    fecha_obj = parse_fecha(data.get('fecha'))
    lluvia_mm = parse_float(data.get('lluvia_mm'))
    obs = str(data.get('observaciones') or '').strip() or None
    if not fecha_obj:
        return jsonify({'ok': False, 'error': 'Fecha inválida.'}), 400
    if lluvia_mm is None or lluvia_mm < 0 or lluvia_mm > 500:
        return jsonify({'ok': False, 'error': 'Ingresa un valor válido de lluvia en mm (0 a 500).'}), 400

    finca_id = _finca_activa()
    sem_calc, _, _, _ = obtener_semana_por_fecha(fecha_obj)
    resp_name = session.get('full_name') or session.get('username') or 'Admin'

    reg = ClimaLluviaManual.query.filter_by(id_finca=finca_id, fecha=fecha_obj).first()
    if not reg:
        reg = ClimaLluviaManual(id_finca=finca_id, fecha=fecha_obj)
        db.session.add(reg)
    reg.semana = sem_calc
    reg.lluvia_mm = round(float(lluvia_mm), 2)
    reg.observaciones = obs
    reg.responsable = resp_name

    # Sincronizar automáticamente `riego_diario` (recalculando aporte_total_mm y balance_mm) para esa fecha
    try:
        db.session.execute(
            text(
                """
                UPDATE riego_diario
                SET precipitacion_mm = :mm,
                    aporte_total_mm = ROUND((:mm + COALESCE(riego_goteo_mm, 0) + COALESCE(riego_caminos_mm, 0))::numeric, 4),
                    balance_mm = ROUND(((:mm + COALESCE(riego_goteo_mm, 0) + COALESCE(riego_caminos_mm, 0)) - COALESCE(evaporacion_mm, 0))::numeric, 4),
                    updated_at = CURRENT_TIMESTAMP
                WHERE fecha = :f
                """
            ),
            {'mm': reg.lluvia_mm, 'f': fecha_obj},
        )
    except Exception:
        pass

    db.session.commit()
    return jsonify({
        'ok': True,
        'item': reg.to_dict(),
        'mensaje': f'Pluviómetro guardado: {reg.lluvia_mm:.2f} mm para {fecha_obj.isoformat()} (Sem {sem_calc}).',
    })


@suelo_riego_bp.route('/api/lluvia-manual/<int:rec_id>/eliminar', methods=['POST'])
@login_required
def api_eliminar_lluvia_manual(rec_id):
    if _es_modo_operario_sr() and session.get('role') != 'ADMIN':
        return jsonify({'ok': False, 'error': 'Solo Admin o Agrónomo puede eliminar registros de pluviómetro.'}), 403
    reg = ClimaLluviaManual.query.get(rec_id)
    if not reg:
        return jsonify({'ok': False, 'error': 'Registro no encontrado.'}), 404
    fecha_txt = reg.fecha.isoformat() if reg.fecha else ''
    db.session.delete(reg)
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': f'Registro manual de {fecha_txt} eliminado (vuelve a Estación automática).'})


@suelo_riego_bp.route('/api/riegos/resumen')
@login_required
def api_riegos_resumen():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.service import obtener_resumen
    return jsonify({'ok': True, **obtener_resumen()})


@suelo_riego_bp.route('/api/riegos/bloques')
@login_required
def api_riegos_bloques():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.service import listar_bloques_activos
    cultivo = request.args.get('cultivo')
    zona = request.args.get('zona')
    return jsonify({
        'ok': True,
        'bloques': listar_bloques_activos(cultivo=cultivo, zona=zona, id_finca=_finca_activa()),
    })


@suelo_riego_bp.route('/api/riegos/clima')
@login_required
def api_riegos_clima():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.calculos import dia_actual_es, yyww_actual
    from app.modules.suelo_riego.riegos.service import obtener_clima_fecha
    semana = request.args.get('semana', type=int) or yyww_actual()
    dia = request.args.get('dia') or dia_actual_es()
    return jsonify({'ok': True, **obtener_clima_fecha(semana, dia)})


@suelo_riego_bp.route('/api/riegos/planilla')
@login_required
def api_riegos_planilla():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.calculos import dia_actual_es, yyww_actual
    from app.modules.suelo_riego.riegos.service import obtener_estado_zonas_semana, obtener_planilla_dia
    semana = request.args.get('semana', type=int) or yyww_actual()
    dia = request.args.get('dia') or dia_actual_es()
    zona = request.args.get('zona')
    cultivo = request.args.get('cultivo')
    estado = obtener_estado_zonas_semana(semana, dia, zona_activa=zona)
    zona_eff = zona if (zona and zona.upper() != 'TODAS') else estado.get('zona_activa')
    planilla = obtener_planilla_dia(semana, dia, zona=zona_eff, cultivo=cultivo)
    return jsonify({'ok': True, **planilla, 'estado_semana': estado})


@suelo_riego_bp.route('/api/riegos/zonas-estado')
@login_required
def api_riegos_zonas_estado():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.calculos import dia_actual_es, yyww_actual
    from app.modules.suelo_riego.riegos.service import obtener_estado_zonas_semana
    semana = request.args.get('semana', type=int) or yyww_actual()
    dia = request.args.get('dia') or dia_actual_es()
    zona = request.args.get('zona')
    return jsonify({'ok': True, **obtener_estado_zonas_semana(semana, dia, zona_activa=zona)})


@suelo_riego_bp.route('/api/riegos/guardar', methods=['POST'])
@login_required
def api_riegos_guardar():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.calculos import parsear_numero_campo
    from app.modules.suelo_riego.riegos.service import guardar_riego_diario
    data = request.get_json(silent=True) or {}
    semana = data.get('semana')
    bloque = (data.get('bloque') or '').strip()
    dia = (data.get('dia') or '').strip()
    if not semana or not bloque or not dia:
        return jsonify({'ok': False, 'error': 'Indica semana, bloque y día.'}), 400
    try:
        prec = data.get('precipitacion_mm')
        evap = data.get('evaporacion_mm')
        reg = guardar_riego_diario(
            semana=int(semana),
            bloque=bloque,
            dia=dia,
            veces_caminos=parsear_numero_campo(data.get('veces_caminos'), 0.0),
            min_goteo=parsear_numero_campo(data.get('min_goteo'), 0.0),
            tipo_riego=data.get('tipo_riego') or 'SOLO_AGUA',
            precipitacion_mm=parsear_numero_campo(prec, 0.0) if prec not in (None, '') else None,
            evaporacion_mm=parsear_numero_campo(evap, 0.0) if evap not in (None, '') else None,
            observaciones=data.get('observaciones'),
            usuario=session.get('username') or 'operario',
        )
        return jsonify({'ok': True, 'registro': reg}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 400


@suelo_riego_bp.route('/api/riegos/guardar-lote', methods=['POST'])
@login_required
def api_riegos_guardar_lote():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.calculos import parsear_numero_campo
    from app.modules.suelo_riego.riegos.service import guardar_lote_riegos
    data = request.get_json(silent=True) or {}
    semana = data.get('semana')
    dia = (data.get('dia') or '').strip()
    items = data.get('items') or []
    if not semana or not dia or not isinstance(items, list) or not items:
        return jsonify({'ok': False, 'error': 'Indica semana, día y al menos un bloque.'}), 400
    try:
        prec = data.get('precipitacion_mm')
        evap = data.get('evaporacion_mm')
        res = guardar_lote_riegos(
            semana=int(semana),
            dia=dia,
            items=items,
            precipitacion_mm=parsear_numero_campo(prec, 0.0) if prec not in (None, '') else None,
            evaporacion_mm=parsear_numero_campo(evap, 0.0) if evap not in (None, '') else None,
            usuario=session.get('username') or 'operario',
        )
        return jsonify({'ok': True, **res}), 201
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 400


@suelo_riego_bp.route('/api/riegos/registros')
@login_required
def api_riegos_registros():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.service import listar_registros_riegos
    return jsonify({
        'ok': True,
        **listar_registros_riegos(
            semana=request.args.get('semana', type=int),
            zona=request.args.get('zona'),
            bloque=request.args.get('bloque'),
            cultivo=request.args.get('cultivo'),
            origen=request.args.get('origen'),
            tipo_riego=request.args.get('tipo_riego'),
            solo_con_riego=request.args.get('solo_con_riego') in ('1', 'true', 'True'),
            page=request.args.get('page', type=int, default=1),
            per_page=request.args.get('per_page', type=int, default=50),
        ),
    })


@suelo_riego_bp.route('/api/riegos/<int:rec_id>/eliminar', methods=['POST'])
@login_required
def api_riegos_eliminar(rec_id):
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.service import eliminar_registro_web
    ok, msg = eliminar_registro_web(rec_id)
    return jsonify({'ok': ok, 'mensaje' if ok else 'error': msg}), (200 if ok else 400)


@suelo_riego_bp.route('/api/riegos/ciclos')
@login_required
def api_riegos_ciclos():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.service import listar_ciclos
    cultivo = request.args.get('cultivo')
    solo_modelos = request.args.get('solo_modelos') == '1'
    return jsonify({'ok': True, 'ciclos': listar_ciclos(cultivo=cultivo, solo_modelos=solo_modelos)})


@suelo_riego_bp.route('/api/riegos/comparativo')
@login_required
def api_riegos_comparativo():
    if not _puede_riegos():
        return jsonify({'ok': False, 'error': 'Sin permisos para Riegos.'}), 403
    from app.modules.suelo_riego.riegos.service import obtener_comparativo_ciclo
    id_blq = request.args.get('id_ciclo_bloque', '101_2026_C1')
    id_mod = request.args.get('id_ciclo_modelo', '103_2026_C1')
    return jsonify({'ok': True, **obtener_comparativo_ciclo(id_blq, id_mod)})


@suelo_riego_bp.route('/exportar/riegos.xlsx')
@login_required
def exportar_riegos_excel():
    if not _puede_riegos():
        abort(403)
    from app.modules.suelo_riego.riegos.service import generar_excel_riegos
    sem = request.args.get('semana', type=int)
    buf = generar_excel_riegos(
        semana=sem,
        zona=request.args.get('zona'),
        bloque=request.args.get('bloque'),
        cultivo=request.args.get('cultivo'),
        origen=request.args.get('origen'),
        solo_con_riego=request.args.get('solo_con_riego') in ('1', 'true', 'True'),
    )
    fname = f"riegos_mm_{sem or 'historico'}.xlsx"
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=fname,
    )


# =============================================================================
# BITÁCORA HISTÓRICA UNIFICADA (CONDUCTIVIDADES · TENSIOMETRÍA · RIEGOS)
# =============================================================================
def _puede_bitacora():
    return (
        _user_has_perm('conductividades')
        or _user_has_perm('tensiometros')
        or _user_has_perm('riegos')
    )


@suelo_riego_bp.route('/bitacora')
@login_required
def bitacora():
    if not _puede_bitacora():
        return redirect(url_for('dashboard'))
    from app.modules.suelo_riego.bitacora_service import _norm_tipo
    from app.modules.suelo_riego.riegos.calculos import parametros_tecnicos

    tipo_inicial = _norm_tipo(request.args.get('tipo') or 'CONDUCTIVIDADES')
    return render_template(
        'suelo_riego/bitacora.html',
        tipo_inicial=tipo_inicial,
        parametros=parametros_tecnicos(),
        puede_conductividades=_user_has_perm('conductividades'),
        puede_tensiometros=_user_has_perm('tensiometros'),
        puede_riegos=_puede_riegos(),
        puede_satelital=_puede_analisis_satelital(),
    )


@suelo_riego_bp.route('/api/bitacora/filtros')
@login_required
def api_bitacora_filtros():
    if not _puede_bitacora():
        return jsonify({'ok': False, 'error': 'Sin permisos para Bitácora.'}), 403
    from app.modules.suelo_riego.bitacora_service import obtener_filtros_bitacora
    tipo = request.args.get('tipo') or 'CONDUCTIVIDADES'
    return jsonify({'ok': True, **obtener_filtros_bitacora(tipo)})


@suelo_riego_bp.route('/api/bitacora/listar')
@login_required
def api_bitacora_listar():
    if not _puede_bitacora():
        return jsonify({'ok': False, 'error': 'Sin permisos para Bitácora.'}), 403
    from app.modules.suelo_riego.bitacora_service import listar_bitacora
    tipo = request.args.get('tipo') or 'CONDUCTIVIDADES'
    return jsonify({'ok': True, **listar_bitacora(tipo, request.args)})


@suelo_riego_bp.route('/api/bitacora/<tipo>/<int:rec_id>/editar', methods=['POST'])
@login_required
def api_bitacora_editar(tipo, rec_id):
    if not _puede_bitacora():
        return jsonify({'ok': False, 'error': 'Sin permisos para editar.'}), 403
    from app.modules.suelo_riego.bitacora_service import editar_registro_bitacora
    payload = request.get_json(silent=True) or {}
    try:
        ok, res = editar_registro_bitacora(
            tipo,
            rec_id,
            payload,
            usuario=session.get('username') or 'admin',
            id_finca=_finca_activa(),
        )
        if not ok:
            return jsonify({'ok': False, 'error': res}), 400
        return jsonify({'ok': True, 'registro': res})
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 400


@suelo_riego_bp.route('/api/bitacora/<tipo>/<int:rec_id>/eliminar', methods=['POST'])
@login_required
def api_bitacora_eliminar(tipo, rec_id):
    if not _puede_bitacora():
        return jsonify({'ok': False, 'error': 'Sin permisos para eliminar.'}), 403
    from app.modules.suelo_riego.bitacora_service import eliminar_registro_bitacora
    try:
        ok, msg = eliminar_registro_bitacora(tipo, rec_id)
        if not ok:
            return jsonify({'ok': False, 'error': msg}), 404
        return jsonify({'ok': True, 'mensaje': msg})
    except Exception as e:
        db.session.rollback()
        return jsonify({'ok': False, 'error': str(e)}), 400


@suelo_riego_bp.route('/exportar/bitacora.xlsx')
@login_required
def exportar_bitacora_excel():
    if not _puede_bitacora():
        abort(403)
    from app.modules.suelo_riego.bitacora_service import exportar_excel_bitacora
    tipo = request.args.get('tipo') or 'CONDUCTIVIDADES'
    buf, fname = exportar_excel_bitacora(tipo, request.args)
    return send_file(
        buf,
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        as_attachment=True,
        download_name=fname,
    )


@suelo_riego_bp.route('/api/tensiometros/clima-dia')
@login_required
@permission_required('tensiometros')
def api_tensiometros_clima_dia():
    """
    Consulta climática diaria por rango de fechas (o día puntual) para ETo, DPV, Temp Máx y Temp Mín.
    Para el día en curso (hoy) y días recientes sin cierre en `weather_readings`, consulta en vivo
    a Davis WeatherLink para reflejar cambios en tiempo real conforme avanza el día.
    """
    from datetime import timedelta as _td

    fecha_raw = (request.args.get('fecha') or '').strip()
    fi_raw = (request.args.get('fecha_inicio') or '').strip()
    ff_raw = (request.args.get('fecha_fin') or '').strip()

    hoy_ec = get_local_today()
    if fi_raw or ff_raw:
        f_ini = parse_fecha(fi_raw) or parse_fecha(ff_raw) or hoy_ec
        f_fin = parse_fecha(ff_raw) or f_ini
    elif fecha_raw:
        f_ini = parse_fecha(fecha_raw) or hoy_ec
        f_fin = f_ini
    else:
        f_ini = hoy_ec
        f_fin = hoy_ec

    if f_fin < f_ini:
        f_ini, f_fin = f_fin, f_ini

    # Limitar rango a máximo 45 días para mantener respuesta ágil
    if (f_fin - f_ini).days > 44:
        f_ini = f_fin - _td(days=44)

    fechas_lista = []
    cur = f_ini
    while cur <= f_fin:
        fechas_lista.append(cur)
        cur += _td(days=1)

    finca_st_map = {1: 'finca1', 3: 'finca2', 2: 'finca3'}
    st_key = finca_st_map.get(_finca_activa(), 'finca1')

    from app.modules.suelo_riego.riegos.service import _resolver_eto_por_fechas

    eto_map = _resolver_eto_por_fechas(fechas_lista, station_key=st_key)

    rows_wr = db.session.execute(
        text(
            """
            SELECT
                (event_time AT TIME ZONE 'America/Guayaquil')::date AS fecha_ec,
                ROUND(MAX(temp_celsius)::numeric, 1)::float AS temp_max,
                ROUND(MIN(temp_celsius)::numeric, 1)::float AS temp_min,
                ROUND(AVG(temp_celsius)::numeric, 1)::float AS temp_prom,
                ROUND(AVG(vpd_kpa)::numeric, 3)::float AS dpv_kpa,
                ROUND(MAX(vpd_kpa)::numeric, 3)::float AS dpv_max,
                ROUND(MIN(vpd_kpa)::numeric, 3)::float AS dpv_min,
                COUNT(*)::int AS n_lecturas
            FROM weather_readings
            WHERE station_key = :sk
              AND (event_time AT TIME ZONE 'America/Guayaquil')::date >= :fi
              AND (event_time AT TIME ZONE 'America/Guayaquil')::date <= :ff
            GROUP BY 1
            """
        ),
        {'sk': st_key, 'fi': f_ini, 'ff': f_fin},
    ).mappings().all()
    wr_map = {r['fecha_ec']: dict(r) for r in rows_wr if r['fecha_ec']}

    # Consulta en vivo a Davis WeatherLink para HOY (siempre en tiempo real) o días recientes (<= 28d) sin lecturas en BD
    fechas_live = [
        f for f in fechas_lista
        if (f == hoy_ec) or (0 <= (hoy_ec - f).days <= 28 and int((wr_map.get(f) or {}).get('n_lecturas') or 0) == 0)
    ]
    live_map = {}
    if fechas_live:
        try:
            from datetime import datetime as _dt, time as _time, timezone as _tz
            from app.modules.estacion_meteorologica.services.weather_service import get_weatherlink_client

            ecuador_tz = _tz(_td(hours=-5))
            wl_client, _ = get_weatherlink_client(st_key)
            if wl_client:
                dt_ini = _dt.combine(min(fechas_live), _time(0, 0, 0), tzinfo=ecuador_tz)
                dt_fin = _dt.combine(max(fechas_live), _time(23, 59, 59), tzinfo=ecuador_tz)
                hist = wl_client.get_historic_data(int(dt_ini.timestamp()), int(dt_fin.timestamp())) or {}
                recs = hist.get('records') or []
                por_dia_recs = {f: {'temps': [], 'vpds': [], 'et': 0.0, 'n': 0} for f in fechas_live}
                for r in recs:
                    ts = r.get('timestamp')
                    if not ts:
                        continue
                    f_rec = _dt.fromtimestamp(ts, tz=ecuador_tz).date()
                    if f_rec not in por_dia_recs:
                        continue
                    por_dia_recs[f_rec]['n'] += 1
                    t_raw = r.get('temperature')
                    if t_raw is not None:
                        tc = (float(t_raw) - 32.0) * 5.0 / 9.0
                        por_dia_recs[f_rec]['temps'].append(tc)
                        h_raw = r.get('humidity')
                        if h_raw is not None:
                            vpd_v = wl_client._calculate_vpd(float(t_raw), float(h_raw))
                            if vpd_v is not None:
                                por_dia_recs[f_rec]['vpds'].append(float(vpd_v))
                    et_r = r.get('et_day') or r.get('et_day_mm')
                    if et_r is not None:
                        try:
                            por_dia_recs[f_rec]['et'] = max(por_dia_recs[f_rec]['et'], float(et_r))
                        except Exception:
                            pass

                # Si hoy está en la consulta, complementar con condición actual en tiempo real de WeatherLink
                if hoy_ec in por_dia_recs:
                    try:
                        curr = wl_client.get_current_conditions() or {}
                        c_data = curr.get('data') or curr
                        if c_data.get('temperature') is not None:
                            tc_c = (float(c_data['temperature']) - 32.0) * 5.0 / 9.0
                            por_dia_recs[hoy_ec]['temps'].append(tc_c)
                            if c_data.get('humidity') is not None:
                                vpd_c = wl_client._calculate_vpd(float(c_data['temperature']), float(c_data['humidity']))
                                if vpd_c is not None:
                                    por_dia_recs[hoy_ec]['vpds'].append(float(vpd_c))
                            por_dia_recs[hoy_ec]['n'] += 1
                        et_c = c_data.get('et_day')
                        if et_c is not None:
                            # Davis reporta et_day en pulgadas en v2 si no se convirtió; usar solo si es razonable o usar _resolver_eto_por_fechas
                            pass
                    except Exception:
                        pass

                for f_l, info_l in por_dia_recs.items():
                    if info_l['n'] > 0:
                        live_map[f_l] = {
                            'temp_max': round(max(info_l['temps']), 1) if info_l['temps'] else None,
                            'temp_min': round(min(info_l['temps']), 1) if info_l['temps'] else None,
                            'temp_prom': round(sum(info_l['temps']) / len(info_l['temps']), 1) if info_l['temps'] else None,
                            'dpv_kpa': round(sum(info_l['vpds']) / len(info_l['vpds']), 3) if info_l['vpds'] else None,
                            'dpv_max': round(max(info_l['vpds']), 3) if info_l['vpds'] else None,
                            'n_lecturas': info_l['n'],
                        }
        except Exception:
            pass

    dias_es = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']
    dias_out = []
    etos_sum = 0.0
    dpvs_all = []
    dpvs_prom_all = []
    tmax_all = []
    tmin_all = []

    for f_d in fechas_lista:
        bd = wr_map.get(f_d) or {}
        lv = live_map.get(f_d) or {}

        # Para hoy, combinar BD + lectura en vivo (tomar el máximo de temp_max, mínimo de temp_min, y máximo de DPV)
        if f_d == hoy_ec and lv:
            tmax = max([v for v in (bd.get('temp_max'), lv.get('temp_max')) if v is not None], default=None)
            tmin = min([v for v in (bd.get('temp_min'), lv.get('temp_min')) if v is not None], default=None)
            dpv_max = max([v for v in (bd.get('dpv_max'), lv.get('dpv_max')) if v is not None], default=None)
            dpv_prom = lv.get('dpv_kpa') if lv.get('dpv_kpa') is not None else bd.get('dpv_kpa')
            n_lec = max(int(bd.get('n_lecturas') or 0), int(lv.get('n_lecturas') or 0))
            en_vivo = True
        else:
            tmax = bd.get('temp_max') if bd.get('temp_max') is not None else lv.get('temp_max')
            tmin = bd.get('temp_min') if bd.get('temp_min') is not None else lv.get('temp_min')
            dpv_max = bd.get('dpv_max') if bd.get('dpv_max') is not None else lv.get('dpv_max')
            dpv_prom = bd.get('dpv_kpa') if bd.get('dpv_kpa') is not None else lv.get('dpv_kpa')
            n_lec = int(bd.get('n_lecturas') or 0) or int(lv.get('n_lecturas') or 0)
            en_vivo = bool(lv and not bd)

        eto_v = round(float(eto_map.get(f_d, 0.0) or 0.0), 2)
        etos_sum += eto_v
        if dpv_max is not None:
            dpvs_all.append(float(dpv_max))
        if dpv_prom is not None:
            dpvs_prom_all.append(float(dpv_prom))
        if tmax is not None:
            tmax_all.append(float(tmax))
        if tmin is not None:
            tmin_all.append(float(tmin))

        dias_out.append({
            'fecha': f_d.isoformat(),
            'dia_semana': dias_es[f_d.weekday()],
            'eto_mm': eto_v,
            'dpv_kpa': dpv_max,
            'dpv_max': dpv_max,
            'dpv_prom_kpa': dpv_prom,
            'temp_max': tmax,
            'temp_min': tmin,
            'n_lecturas': n_lec,
            'en_vivo': en_vivo,
        })

    return jsonify({
        'ok': True,
        'fecha_inicio': f_ini.isoformat(),
        'fecha_fin': f_fin.isoformat(),
        'station_key': st_key,
        'dias': dias_out,
        'resumen': {
            'total_dias': len(dias_out),
            'eto_total_mm': round(etos_sum, 2),
            'dpv_max_periodo': round(max(dpvs_all), 3) if dpvs_all else None,
            'dpv_prom_kpa': round(sum(dpvs_prom_all) / len(dpvs_prom_all), 3) if dpvs_prom_all else None,
            'temp_max_periodo': round(max(tmax_all), 1) if tmax_all else None,
            'temp_min_periodo': round(min(tmin_all), 1) if tmin_all else None,
        },
    })
