from datetime import datetime, timedelta
from io import BytesIO

from flask import jsonify, render_template, request, send_file, session
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill

from app.extensions import db
from app.modules.auth.routes import login_required, permission_required, resolver_ruta_erp_con_menu
from app.shared.models import User
from app.modules.estacion_meteorologica import estacion_meteorologica_bp
from app.modules.estacion_meteorologica.models import ClimaResumenSemanal
from app.modules.estacion_meteorologica.services.local_weather_db import calcular_eto_diario_estacion
from app.modules.estacion_meteorologica.services.weather_service import (
    FINCA_TO_STATION,
    _upsert_semana,
    get_cache_key,
    get_cached_data,
    get_config_status,
    get_stations_config,
    get_weather_db,
    get_weatherlink_client,
    obtener_precipitacion_semanal,
    recolectar_desde_weatherlink_a_postgres,
    set_cached_data,
    sincronizar_lluvia_semanal,
)


def _stations_public():
    cfg = get_stations_config()
    return {k: {'name': v['name'], 'id_finca': v['id_finca']} for k, v in cfg.items()}


@estacion_meteorologica_bp.context_processor
def _inject_erp_return_url():
    uid = session.get('user_id')
    user = db.session.get(User, uid) if uid else None
    return {
        'url_volver_erp': resolver_ruta_erp_con_menu(user, excluir_perms={'estacion_meteorologica'}) if user else '/'
    }


@estacion_meteorologica_bp.route('/')
@login_required
@permission_required('estacion_meteorologica')
def index():
    status = get_config_status()
    return render_template(
        'estacion_meteorologica/index.html',
        stations=_stations_public(),
        supabase_enabled=status['supabase_enabled'],
        config_status=status,
    )


@estacion_meteorologica_bp.route('/rain/events')
@login_required
@permission_required('estacion_meteorologica')
def rain_events_dashboard():
    status = get_config_status()
    return render_template(
        'estacion_meteorologica/rain_events.html',
        stations=_stations_public(),
        config_status=status,
    )


@estacion_meteorologica_bp.route('/station/<station_key>')
@login_required
@permission_required('estacion_meteorologica')
def station_detail(station_key):
    stations = _stations_public()
    if station_key not in stations:
        return 'Estación no encontrada', 404
    return render_template(
        'estacion_meteorologica/station_detail.html',
        station_key=station_key,
        station=stations[station_key],
        config_status=get_config_status(),
    )


@estacion_meteorologica_bp.route('/compare')
@login_required
@permission_required('estacion_meteorologica')
def compare_stations():
    return render_template(
        'estacion_meteorologica/compare.html',
        stations=_stations_public(),
        config_status=get_config_status(),
    )


# =============================================================================
# APIs WEATHERLINK V2
# =============================================================================
@estacion_meteorologica_bp.route('/api/current/<station_key>')
@login_required
def get_current_data(station_key):
    client, cfg = get_weatherlink_client(station_key)
    if not cfg:
        return jsonify({'error': 'Estación no encontrada'}), 404
    if not client:
        return jsonify({
            'error': f"Credenciales WeatherLink pendientes en .env para {cfg['name']}.",
            'needs_env': True,
        }), 503
    try:
        data = client.get_current_conditions()
        if data.get('et_day_mm') is None:
            native_clima = client.get_native_daily_clima()
            if native_clima and native_clima.get('et_mm') is not None:
                data['et_day_mm'] = native_clima['et_mm']
                data['et_source'] = 'Davis'
                data['et_date'] = native_clima.get('date')
            else:
                eto_hist = calcular_eto_diario_estacion(station_key, days=3)
                valid_eto = [r for r in eto_hist if r.get('et_mm') is not None]
                if valid_eto:
                    last_eto = valid_eto[-1]
                    data['et_day_mm'] = last_eto['et_mm']
                    data['et_source'] = last_eto.get('source') or 'FAO-56'
                    data['et_date'] = last_eto.get('date')
        return jsonify(data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@estacion_meteorologica_bp.route('/api/eto/<station_key>')
@login_required
def get_eto_daily(station_key):
    stations = _stations_public()
    if station_key not in stations:
        return jsonify({'error': 'Estación no encontrada'}), 404
    days = request.args.get('days', type=int, default=14)
    days = max(1, min(days, 365))
    records = calcular_eto_diario_estacion(station_key, days=days)
    return jsonify({
        'success': True,
        'station_key': station_key,
        'station_name': stations[station_key]['name'],
        'records': records,
    })


@estacion_meteorologica_bp.route('/api/historical/<station_key>')
@login_required
def get_historical_data(station_key):
    client, cfg = get_weatherlink_client(station_key)
    if not cfg:
        return jsonify({'error': 'Estación no encontrada'}), 404
    if not client:
        return jsonify({
            'error': f"Credenciales WeatherLink pendientes en .env para {cfg['name']}.",
            'needs_env': True,
            'records': [],
        }), 503

    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    days = request.args.get('days', type=int, default=7)

    try:
        if start_date and end_date:
            start_ts = int(datetime.strptime(start_date, '%Y-%m-%d').timestamp())
            end_ts = int(datetime.strptime(end_date, '%Y-%m-%d').timestamp()) + 86399
        else:
            end_ts = int(datetime.now().timestamp())
            start_ts = int((datetime.now() - timedelta(days=days)).timestamp())

        cache_key = get_cache_key(station_key, start_ts, end_ts)
        cached = get_cached_data(cache_key, start_ts, end_ts)
        if cached:
            cached['from_cache'] = True
            return jsonify(cached)

        data = client.get_historic_data(start_ts, end_ts)
        data['from_cache'] = False
        set_cached_data(cache_key, data)
        return jsonify(data)
    except Exception as e:
        return jsonify({'error': str(e)}), 500


@estacion_meteorologica_bp.route('/api/compare')
@login_required
def get_compare_data():
    days = request.args.get('days', type=int, default=7)
    end_ts = int(datetime.now().timestamp())
    start_ts = int((datetime.now() - timedelta(days=days)).timestamp())

    result = {}
    for key in get_stations_config().keys():
        client, cfg = get_weatherlink_client(key)
        if not client:
            result[key] = {
                'name': cfg['name'],
                'error': 'Credenciales WeatherLink pendientes en .env',
                'needs_env': True,
            }
            continue
        try:
            data = client.get_historic_data(start_ts, end_ts)
            result[key] = {'name': cfg['name'], 'data': data}
        except Exception as e:
            result[key] = {'name': cfg['name'], 'error': str(e)}
    return jsonify(result)


@estacion_meteorologica_bp.route('/api/export/<station_key>')
@login_required
def export_to_excel(station_key):
    client, cfg = get_weatherlink_client(station_key)
    if not cfg:
        return jsonify({'error': 'Estación no encontrada'}), 404
    if not client:
        return jsonify({'error': 'Credenciales WeatherLink pendientes en .env'}), 503

    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    days = request.args.get('days', type=int, default=7)

    try:
        if start_date and end_date:
            start_ts = int(datetime.strptime(start_date, '%Y-%m-%d').timestamp())
            end_ts = int(datetime.strptime(end_date, '%Y-%m-%d').timestamp()) + 86399
        else:
            end_ts = int(datetime.now().timestamp())
            start_ts = int((datetime.now() - timedelta(days=days)).timestamp())

        data = client.get_historic_data(start_ts, end_ts)
        records = data.get('records', [])

        wb = Workbook()
        ws = wb.active
        ws.title = 'Datos Meteorológicos'

        header_fill = PatternFill(start_color='4472C4', end_color='4472C4', fill_type='solid')
        header_font = Font(color='FFFFFF', bold=True)
        headers = [
            'Fecha y Hora', 'Temperatura (°C)', 'Humedad (%)', 'Viento (km/h)',
            'Lluvia (mm)', 'Radiación Solar (W/m²)', 'DPV (kPa)',
        ]
        for col, header in enumerate(headers, 1):
            cell = ws.cell(row=1, column=col, value=header)
            cell.fill = header_fill
            cell.font = header_font
            cell.alignment = Alignment(horizontal='center')

        for row_idx, record in enumerate(records, 2):
            ts = record['timestamp']
            ecuador_dt = datetime.utcfromtimestamp(ts) - timedelta(hours=5)
            ws.cell(row=row_idx, column=1, value=ecuador_dt.strftime('%Y-%m-%d %H:%M:%S'))
            temp_c = ((record.get('temperature', 0) - 32) * 5 / 9) if record.get('temperature') else None
            ws.cell(row=row_idx, column=2, value=round(temp_c, 2) if temp_c is not None else '')
            ws.cell(row=row_idx, column=3, value=record.get('humidity', ''))
            wind_kmh = (record.get('wind_speed', 0) * 1.60934) if record.get('wind_speed') else None
            ws.cell(row=row_idx, column=4, value=round(wind_kmh, 2) if wind_kmh is not None else '')
            rain_mm = record.get('rain')
            ws.cell(row=row_idx, column=5, value=round(rain_mm, 2) if rain_mm is not None else '')
            ws.cell(row=row_idx, column=6, value=record.get('solar_radiation', ''))
            if record.get('temperature') and record.get('humidity'):
                tc = (record['temperature'] - 32) * 5 / 9
                vpsat = 0.6108 * (2.718281828 ** ((17.27 * tc) / (tc + 237.3)))
                vpactual = (record['humidity'] / 100) * vpsat
                ws.cell(row=row_idx, column=7, value=round(vpsat - vpactual, 3))
            else:
                ws.cell(row=row_idx, column=7, value='')

        for col in ws.columns:
            max_len = max((len(str(c.value or '')) for c in col), default=10)
            ws.column_dimensions[col[0].column_letter].width = min(max_len + 2, 30)

        output = BytesIO()
        wb.save(output)
        output.seek(0)
        filename = f"{cfg['name']}_datos_{datetime.now().strftime('%Y%m%d_%H%M%S')}.xlsx"
        return send_file(
            output,
            mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            as_attachment=True,
            download_name=filename,
        )
    except Exception as e:
        return jsonify({'error': str(e)}), 500


# =============================================================================
# APIs BD CLIMÁTICA NATIVA (POSTGRESQL LOCAL / VPS — COMPATIBLE CON RUTAS PREVIAS)
# =============================================================================
@estacion_meteorologica_bp.route('/api/supabase/latest')
@login_required
def api_supabase_latest():
    wdb = get_weather_db()
    result = wdb.get_latest_readings()
    if result.get('success'):
        return jsonify(result['data'])
    return jsonify({'error': result.get('error')}), 500


@estacion_meteorologica_bp.route('/api/supabase/station/<station_key>/history')
@login_required
def api_supabase_history(station_key):
    wdb = get_weather_db()
    hours = int(request.args.get('hours', 24))
    result = wdb.get_station_history(station_key, hours)
    if result.get('success'):
        return jsonify(result['data'])
    return jsonify({'error': result.get('error')}), 500


@estacion_meteorologica_bp.route('/api/supabase/station/<station_key>/daily')
@login_required
def api_supabase_daily(station_key):
    wdb = get_weather_db()
    days = int(request.args.get('days', 7))
    result = wdb.get_daily_summary(station_key, days)
    if result.get('success'):
        return jsonify(result['data'])
    return jsonify({'error': result.get('error')}), 500


@estacion_meteorologica_bp.route('/api/supabase/comparison')
@login_required
def api_supabase_comparison():
    wdb = get_weather_db()
    result = wdb.get_all_stations_comparison()
    if result.get('success'):
        return jsonify(result['data'])
    return jsonify({'error': result.get('error')}), 500


@estacion_meteorologica_bp.route('/api/rain/events/active')
@login_required
def api_rain_events_active():
    wdb = get_weather_db()
    result = wdb.get_active_rain_events()
    return jsonify(result), (200 if result.get('success') else 500)


@estacion_meteorologica_bp.route('/api/rain/events/history')
@login_required
def api_rain_events_history():
    wdb = get_weather_db()
    station_key = request.args.get('station_key')
    limit = request.args.get('limit', 10, type=int)
    result = wdb.get_rain_events_history(station_key=station_key, limit=limit)
    return jsonify(result), (200 if result.get('success') else 500)


@estacion_meteorologica_bp.route('/api/rain/accumulated')
@login_required
def api_rain_accumulated():
    wdb = get_weather_db()
    stations_pub = _stations_public()
    result = wdb.get_accumulated_rain(weeks=12)
    if result.get('success'):
        result['data']['stations'] = {k: v['name'] for k, v in stations_pub.items()}
        return jsonify(result)

    # Fallback desde tabla local PostgreSQL clima_resumen_semanal
    by_week = {}
    rows = ClimaResumenSemanal.query.order_by(ClimaResumenSemanal.anio.desc(), ClimaResumenSemanal.semana_num.desc()).limit(100).all()
    for r in rows:
        wk_dash = f'{r.semana[:2]}-{r.semana[2:]}' if len(r.semana) == 4 else r.semana
        by_week.setdefault(r.station_key, {})[wk_dash] = round(float(r.lluvia_mm or 0.0), 2)
    return jsonify({
        'success': True,
        'data': {
            'by_week': by_week,
            'by_day': {},
            'stations': {k: v['name'] for k, v in stations_pub.items()},
        },
        'source': 'local_postgres',
    })


# =============================================================================
# API INTERNA ERP: CLIMA SEMANAL (PARA CONDUCTIVIDADES, TENSIOMETRÍA Y SYNC)
# =============================================================================
@estacion_meteorologica_bp.route('/api/clima-semanal', methods=['GET'])
@login_required
def api_clima_semanal():
    id_finca = request.args.get('id_finca', type=int) or int(session.get('finca_id') or 1)
    if id_finca == 0:
        id_finca = 1
    st_key = FINCA_TO_STATION.get(id_finca, 'finca1')
    semanas_csv = (request.args.get('semanas') or '').strip()
    if semanas_csv:
        sems = [s.strip() for s in semanas_csv.split(',') if s.strip()]
        return jsonify({'ok': True, **obtener_precipitacion_semanal(sems, id_finca=id_finca)})

    rows = (
        ClimaResumenSemanal.query
        .filter_by(station_key=st_key)
        .order_by(ClimaResumenSemanal.anio.desc(), ClimaResumenSemanal.semana_num.desc())
        .limit(52)
        .all()
    )
    return jsonify({'ok': True, 'station_key': st_key, 'items': [r.to_dict() for r in rows]})


@estacion_meteorologica_bp.route('/api/clima-semanal/sincronizar', methods=['POST'])
@login_required
def api_sincronizar_clima():
    res = sincronizar_lluvia_semanal(force=True, weeks=52)
    return jsonify({'ok': True, **res})


@estacion_meteorologica_bp.route('/api/clima-semanal/guardar', methods=['POST'])
@login_required
def api_guardar_clima_semanal():
    data = request.get_json(silent=True) or {}
    st_key = (data.get('station_key') or FINCA_TO_STATION.get(int(session.get('finca_id') or 1), 'finca1')).strip()
    semana = (data.get('semana') or '').strip()
    lluvia = data.get('lluvia_mm')
    if not semana or lluvia is None:
        return jsonify({'ok': False, 'error': 'Indica semana (ej. 2649) y lluvia_mm.'}), 400
    _upsert_semana(st_key, semana, float(lluvia), fuente='MANUAL')
    db.session.commit()
    return jsonify({'ok': True, 'mensaje': f'Lluvia semanal {semana} guardada ({lluvia} mm).'})
