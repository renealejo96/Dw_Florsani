"""
Servicio unificado de Bitácora Histórica para 10. Suelo & Riego:
Centraliza búsqueda rápida, edición y eliminación de registros históricos y de campo
para Conductividades, Tensiometría y Riegos (mm).
"""
from datetime import date
from io import BytesIO

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func, or_, text

from app.extensions import db
from app.modules.suelo_riego.models import (
    SueloIdealConductividad,
    SueloIdealTensiometro,
    SueloLecturaConductividad,
    SueloLecturaTensiometro,
)
from app.modules.suelo_riego.riegos.calculos import (
    calcular_registro_diario_mm,
    normalizar_tipo_riego,
    parsear_numero_campo,
)
from app.modules.suelo_riego.services.suelo_service import (
    TIPOS_GOTERO_LABELS,
    calcular_promedio_tres_puntos,
    enriquecer_lectura_con_ideal,
    evaluar_estado_tensiometro,
    normalizar_tipo_gotero,
    obtener_catalogo_bloques,
    obtener_semana_por_fecha,
    parse_fecha,
    parse_float,
    parse_int,
)


def _norm_tipo(tipo: str | None) -> str:
    t = (tipo or 'CONDUCTIVIDADES').strip().upper()
    if t in ('TENSIOMETRIA', 'TENSIOMETROS', 'TENSIOMETRO'):
        return 'TENSIOMETROS'
    if t in ('RIEGO', 'RIEGOS'):
        return 'RIEGOS'
    return 'CONDUCTIVIDADES'


def obtener_conteos_bitacora() -> dict:
    c_cond = db.session.query(func.count(SueloLecturaConductividad.id)).scalar() or 0
    c_tens = db.session.query(func.count(SueloLecturaTensiometro.id)).filter(
        SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60])
    ).scalar() or 0
    c_rieg = db.session.execute(text('SELECT COUNT(*)::int FROM riego_diario')).scalar() or 0
    return {
        'conductividades': int(c_cond),
        'tensiometros': int(c_tens),
        'riegos': int(c_rieg),
    }


def obtener_filtros_bitacora(tipo: str) -> dict:
    t = _norm_tipo(tipo)
    conteos = obtener_conteos_bitacora()

    if t == 'CONDUCTIVIDADES':
        sems = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT semana FROM suelo_lectura_conductividad WHERE semana IS NOT NULL AND semana <> '' ORDER BY 1 DESC"
        )).all()]
        zonas = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT zona FROM suelo_lectura_conductividad WHERE zona IS NOT NULL AND zona <> '' ORDER BY 1"
        )).all()]
        bloques = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT codigo_bloque FROM suelo_lectura_conductividad WHERE codigo_bloque IS NOT NULL AND codigo_bloque <> '' ORDER BY 1"
        )).all()]
        cultivos = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT producto_maestro FROM suelo_lectura_conductividad WHERE producto_maestro IS NOT NULL AND producto_maestro <> '' ORDER BY 1"
        )).all()]
        variedades = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT variedad FROM suelo_lectura_conductividad WHERE variedad IS NOT NULL AND variedad <> '' ORDER BY 1"
        )).all()]
        tecnicos_balde_set = set()
        try:
            from app.modules.suelo_riego.services.suelo_service import obtener_catalogo_bloques
            for b in obtener_catalogo_bloques(finca_id=0):
                tr = str(b.get('tecnico_riego') or '').strip().upper()
                if tr:
                    tecnicos_balde_set.add(tr)
        except Exception:
            pass
        tecnicos_balde = sorted(tecnicos_balde_set)
    elif t == 'TENSIOMETROS':
        sems = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT semana FROM suelo_lectura_tensiometro WHERE profundidad_cm IN (15,20,40,60) AND semana IS NOT NULL AND semana <> '' ORDER BY 1 DESC"
        )).all()]
        zonas = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT zona FROM suelo_lectura_tensiometro WHERE profundidad_cm IN (15,20,40,60) AND zona IS NOT NULL AND zona <> '' ORDER BY 1"
        )).all()]
        bloques = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT codigo_bloque FROM suelo_lectura_tensiometro WHERE profundidad_cm IN (15,20,40,60) AND codigo_bloque IS NOT NULL AND codigo_bloque <> '' ORDER BY 1"
        )).all()]
        cultivos = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT producto_maestro FROM suelo_lectura_tensiometro WHERE profundidad_cm IN (15,20,40,60) AND producto_maestro IS NOT NULL AND producto_maestro <> '' ORDER BY 1"
        )).all()]
        variedades = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT variedad FROM suelo_lectura_tensiometro WHERE profundidad_cm IN (15,20,40,60) AND variedad IS NOT NULL AND variedad <> '' ORDER BY 1"
        )).all()]
    else:
        sems = [str(r[0]) for r in db.session.execute(text(
            "SELECT DISTINCT semana FROM riego_diario WHERE semana IS NOT NULL ORDER BY 1 DESC"
        )).all()]
        zonas = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT zona FROM riego_diario WHERE zona IS NOT NULL AND zona <> '' ORDER BY 1"
        )).all()]
        bloques = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT bloque FROM riego_diario WHERE bloque IS NOT NULL AND bloque <> '' ORDER BY 1"
        )).all()]
        cultivos = [r[0] for r in db.session.execute(text(
            "SELECT DISTINCT cultivo FROM riego_diario WHERE cultivo IS NOT NULL AND cultivo <> '' ORDER BY 1"
        )).all()]
        variedades = []

    return {
        'tipo': t,
        'conteos': conteos,
        'semanas': sems,
        'zonas': zonas,
        'bloques': bloques,
        'cultivos': cultivos,
        'variedades': variedades,
        'tecnicos_balde': tecnicos_balde if t == 'CONDUCTIVIDADES' else [],
    }


def listar_bitacora(tipo: str, args: dict) -> dict:
    t = _norm_tipo(tipo)
    q_txt = (args.get('q') or '').strip()
    semana = (args.get('semana') or '').strip()
    bloque = (args.get('bloque') or '').strip()
    zona = (args.get('zona') or '').strip()
    cultivo = (args.get('cultivo') or '').strip()
    variedad = (args.get('variedad') or '').strip()
    origen = (args.get('origen') or '').strip()
    fecha_desde = parse_fecha(args.get('fecha_desde'))
    fecha_hasta = parse_fecha(args.get('fecha_hasta'))
    page = max(1, parse_int(args.get('page')) or 1)
    per_page = max(10, min(parse_int(args.get('per_page')) or 50, 200))

    if t == 'CONDUCTIVIDADES':
        tipo_muestra = (args.get('tipo_muestra') or '').strip().upper()
        q = SueloLecturaConductividad.query
        if semana and semana.upper() != 'TODAS':
            q = q.filter(SueloLecturaConductividad.semana == semana)
        if bloque and bloque.upper() != 'TODOS':
            q = q.filter(func.upper(SueloLecturaConductividad.codigo_bloque) == bloque.upper())
        if zona and zona.upper() != 'TODAS':
            q = q.filter(func.upper(SueloLecturaConductividad.zona) == zona.upper())
        if cultivo and cultivo.upper() != 'TODOS':
            q = q.filter(func.upper(SueloLecturaConductividad.producto_maestro) == cultivo.upper())
        if variedad and variedad.upper() != 'TODAS':
            q = q.filter(func.upper(SueloLecturaConductividad.variedad) == variedad.upper())
        if tipo_muestra and tipo_muestra != 'TODOS':
            q = q.filter(func.upper(SueloLecturaConductividad.tipo_muestra) == tipo_muestra)
        tecnico_balde = (args.get('tecnico_balde') or '').strip()
        if tecnico_balde and tecnico_balde.upper() != 'TODOS':
            tec_u = tecnico_balde.upper()
            blqs_tec = []
            try:
                from app.modules.suelo_riego.services.suelo_service import obtener_catalogo_bloques, normalizar_codigo_bloque
                for b in obtener_catalogo_bloques(finca_id=0):
                    if str(b.get('tecnico_riego') or '').strip().upper() == tec_u:
                        cod = normalizar_codigo_bloque(b.get('codigo_bloque'))
                        if cod:
                            blqs_tec.append(cod)
            except Exception:
                pass
            conds_tec = [
                func.upper(func.trim(SueloLecturaConductividad.responsable)) == tec_u,
                SueloLecturaConductividad.observaciones.ilike(f'%{tecnico_balde}%'),
            ]
            if blqs_tec:
                conds_tec.append(func.upper(func.trim(SueloLecturaConductividad.codigo_bloque)).in_(blqs_tec))
            q = q.filter(or_(*conds_tec))
        if origen and origen.upper() != 'TODOS':
            q = q.filter(SueloLecturaConductividad.origen == origen.upper())
        if fecha_desde:
            q = q.filter(SueloLecturaConductividad.fecha >= fecha_desde)
        if fecha_hasta:
            q = q.filter(SueloLecturaConductividad.fecha <= fecha_hasta)
        if q_txt:
            like = f'%{q_txt}%'
            q = q.filter(or_(
                SueloLecturaConductividad.codigo_bloque.ilike(like),
                SueloLecturaConductividad.semana.ilike(like),
                SueloLecturaConductividad.zona.ilike(like),
                SueloLecturaConductividad.producto_maestro.ilike(like),
                SueloLecturaConductividad.variedad.ilike(like),
                SueloLecturaConductividad.tipo_gotero.ilike(like),
                SueloLecturaConductividad.observaciones.ilike(like),
                SueloLecturaConductividad.responsable.ilike(like),
            ))

        total = q.count()
        rows = (
            q.order_by(SueloLecturaConductividad.fecha.desc(), SueloLecturaConductividad.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .all()
        )
        ideales_ce = SueloIdealConductividad.query.filter_by(activo=True).all()
        items = []
        for r in rows:
            d = enriquecer_lectura_con_ideal(r.to_dict(), ideales_ce)
            est_ce = (d.get('estado_ideal') or d.get('estados') or {}).get('ce')
            d['estado_ce'] = est_ce or 'SIN_IDEAL'
            rango_ce = (d.get('rangos_ideal') or d.get('rangos') or {}).get('ce') or {}
            d['ideal_min'] = rango_ce.get('min')
            d['ideal_max'] = rango_ce.get('max')
            items.append(d)

        return {
            'tipo': t,
            'total': total,
            'page': page,
            'per_page': per_page,
            'pages': max(1, (total + per_page - 1) // per_page),
            'items': items,
        }

    if t == 'TENSIOMETROS':
        prof = parse_int(args.get('profundidad_cm'))
        q = SueloLecturaTensiometro.query.filter(
            SueloLecturaTensiometro.profundidad_cm.in_([15, 20, 40, 60])
        )
        if semana and semana.upper() != 'TODAS':
            q = q.filter(SueloLecturaTensiometro.semana == semana)
        if bloque and bloque.upper() != 'TODOS':
            q = q.filter(func.upper(SueloLecturaTensiometro.codigo_bloque) == bloque.upper())
        if zona and zona.upper() != 'TODAS':
            q = q.filter(func.upper(SueloLecturaTensiometro.zona) == zona.upper())
        if cultivo and cultivo.upper() != 'TODOS':
            q = q.filter(func.upper(SueloLecturaTensiometro.producto_maestro) == cultivo.upper())
        if variedad and variedad.upper() != 'TODAS':
            q = q.filter(func.upper(SueloLecturaTensiometro.variedad) == variedad.upper())
        if prof in (15, 20, 40, 60):
            q = q.filter(SueloLecturaTensiometro.profundidad_cm == prof)
        if origen and origen.upper() != 'TODOS':
            q = q.filter(SueloLecturaTensiometro.origen == origen.upper())
        if fecha_desde:
            q = q.filter(SueloLecturaTensiometro.fecha >= fecha_desde)
        if fecha_hasta:
            q = q.filter(SueloLecturaTensiometro.fecha <= fecha_hasta)
        if q_txt:
            like = f'%{q_txt}%'
            q = q.filter(or_(
                SueloLecturaTensiometro.codigo_bloque.ilike(like),
                SueloLecturaTensiometro.semana.ilike(like),
                SueloLecturaTensiometro.zona.ilike(like),
                SueloLecturaTensiometro.producto_maestro.ilike(like),
                SueloLecturaTensiometro.variedad.ilike(like),
                SueloLecturaTensiometro.observaciones.ilike(like),
                SueloLecturaTensiometro.responsable.ilike(like),
            ))

        total = q.count()
        rows = (
            q.order_by(SueloLecturaTensiometro.fecha.desc(), SueloLecturaTensiometro.id.desc())
            .offset((page - 1) * per_page)
            .limit(per_page)
            .all()
        )
        ideales_t = SueloIdealTensiometro.query.filter_by(activo=True).all()
        items = []
        for r in rows:
            d = r.to_dict()
            est, tmin, tmax = evaluar_estado_tensiometro(r.tension_kpa, r.profundidad_cm, ideales_t)
            d['estado_tension'] = est
            d['ideal_min'] = tmin
            d['ideal_max'] = tmax
            items.append(d)

        return {
            'tipo': t,
            'total': total,
            'page': page,
            'per_page': per_page,
            'pages': max(1, (total + per_page - 1) // per_page),
            'items': items,
        }

    # RIEGOS
    tipo_riego = (args.get('tipo_riego') or '').strip().upper()
    solo_con_riego = str(args.get('solo_con_riego') or '').lower() in ('1', 'true', 'on')
    conds, params = [], {}
    if semana and semana.upper() != 'TODAS':
        try:
            conds.append('semana = :semana')
            params['semana'] = int(semana)
        except ValueError:
            pass
    if bloque and bloque.upper() != 'TODOS':
        conds.append('UPPER(TRIM(bloque)) = :bloque')
        params['bloque'] = bloque.upper()
    if zona and zona.upper() != 'TODAS':
        conds.append('UPPER(TRIM(zona)) = :zona')
        params['zona'] = zona.upper()
    if cultivo and cultivo.upper() != 'TODOS':
        conds.append('UPPER(TRIM(cultivo)) = :cultivo')
        params['cultivo'] = cultivo.upper()
    if origen and origen.upper() != 'TODOS':
        conds.append('origen = :origen')
        params['origen'] = origen.upper()
    if tipo_riego and tipo_riego != 'TODOS':
        conds.append('tipo_riego = :tipo_riego')
        params['tipo_riego'] = normalizar_tipo_riego(tipo_riego)
    if solo_con_riego:
        conds.append('(veces_caminos > 0 OR min_goteo > 0)')
    if fecha_desde:
        conds.append('fecha >= :f_desde')
        params['f_desde'] = fecha_desde
    if fecha_hasta:
        conds.append('fecha <= :f_hasta')
        params['f_hasta'] = fecha_hasta
    if q_txt:
        conds.append("""(
            bloque ILIKE :q OR zona ILIKE :q OR cultivo ILIKE :q
            OR CAST(semana AS TEXT) ILIKE :q OR dia ILIKE :q
            OR COALESCE(observaciones, '') ILIKE :q OR COALESCE(usuario, '') ILIKE :q
        )""")
        params['q'] = f'%{q_txt}%'

    where_sql = f"WHERE {' AND '.join(conds)}" if conds else ''
    total = db.session.execute(text(f'SELECT COUNT(*)::int FROM riego_diario {where_sql}'), params).scalar() or 0
    rows = db.session.execute(
        text(
            f"""
            SELECT id, semana, fecha, dia, orden_dia, zona, bloque, cultivo,
                   tipo_riego, veces_caminos::float AS veces_caminos,
                   min_goteo::float AS min_goteo,
                   precipitacion_mm::float AS precipitacion_mm,
                   riego_caminos_mm::float AS riego_caminos_mm,
                   riego_goteo_mm::float AS riego_goteo_mm,
                   evaporacion_mm::float AS evaporacion_mm,
                   aporte_total_mm::float AS aporte_total_mm,
                   balance_mm::float AS balance_mm,
                   observaciones, origen, usuario, updated_at
            FROM riego_diario
            {where_sql}
            ORDER BY semana DESC, orden_dia DESC, bloque ASC
            LIMIT :lim OFFSET :off
            """
        ),
        {**params, 'lim': per_page, 'off': (page - 1) * per_page},
    ).mappings().all()

    items = []
    for r in rows:
        d = dict(r)
        d['fecha'] = d['fecha'].isoformat() if d.get('fecha') else None
        d['updated_at'] = d['updated_at'].isoformat() if d.get('updated_at') else None
        items.append(d)

    return {
        'tipo': t,
        'total': total,
        'page': page,
        'per_page': per_page,
        'pages': max(1, (total + per_page - 1) // per_page),
        'items': items,
    }


def editar_registro_bitacora(tipo: str, rec_id: int, payload: dict, usuario: str = 'admin', id_finca: int = 1) -> tuple[bool, dict | str]:
    t = _norm_tipo(tipo)

    if t == 'CONDUCTIVIDADES':
        rec = SueloLecturaConductividad.query.get(rec_id)
        if not rec:
            return False, 'Registro de conductividad no encontrado.'

        if payload.get('fecha'):
            f_new = parse_fecha(payload.get('fecha'))
            if f_new:
                rec.fecha = f_new
                sem_s, anio_i, sem_n, _ = obtener_semana_por_fecha(f_new)
                rec.semana = sem_s
                rec.anio = anio_i
                rec.semana_num = sem_n

        if payload.get('codigo_bloque'):
            blq_new = str(payload.get('codigo_bloque')).strip().upper()
            if blq_new and blq_new != (rec.codigo_bloque or '').upper():
                rec.codigo_bloque = blq_new
                cat = {str(b.get('codigo_bloque') or '').upper(): b for b in obtener_catalogo_bloques(finca_id=id_finca)}
                info = cat.get(blq_new)
                if info:
                    rec.zona = info.get('zona') or rec.zona
                    rec.producto_maestro = info.get('producto_maestro') or rec.producto_maestro
                    rec.variedad = info.get('variedad') or rec.variedad
                    if info.get('edad_semanas') is not None:
                        rec.edad_semanas = info.get('edad_semanas')

        if payload.get('zona') is not None and str(payload.get('zona')).strip():
            rec.zona = str(payload.get('zona')).strip()
        if payload.get('producto_maestro') is not None and str(payload.get('producto_maestro')).strip():
            rec.producto_maestro = str(payload.get('producto_maestro')).strip().upper()
        if payload.get('variedad') is not None:
            rec.variedad = str(payload.get('variedad')).strip() or None
        if payload.get('edad_semanas') not in (None, ''):
            rec.edad_semanas = parse_int(payload.get('edad_semanas'))
        if payload.get('tipo_muestra'):
            rec.tipo_muestra = str(payload.get('tipo_muestra')).strip().upper()

        for field in (
            'ce', 'ce_inicio', 'ce_medio', 'ce_final',
            'ph', 'ph_inicio', 'ph_medio', 'ph_final',
            'nho2', 'nho3',
            'aforo', 'aforo_inicio', 'aforo_medio', 'aforo_final',
        ):
            if field in payload:
                val = payload.get(field)
                setattr(rec, field, None if val in (None, '') else parse_float(val))
        if 'tipo_gotero' in payload:
            rec.tipo_gotero = normalizar_tipo_gotero(payload.get('tipo_gotero'))
        if 'tiempo_riego_min' in payload:
            t_v = payload.get('tiempo_riego_min')
            rec.tiempo_riego_min = None if t_v in (None, '') else parse_int(t_v)

        if (rec.tipo_muestra or '').upper() == 'GOTEROS':
            ce_p = calcular_promedio_tres_puntos(rec.ce_inicio, rec.ce_medio, rec.ce_final)
            if ce_p is not None:
                rec.ce = ce_p
            ph_p = calcular_promedio_tres_puntos(rec.ph_inicio, rec.ph_medio, rec.ph_final)
            if ph_p is not None:
                rec.ph = ph_p
            af_p = calcular_promedio_tres_puntos(rec.aforo_inicio, rec.aforo_medio, rec.aforo_final)
            if af_p is not None:
                rec.aforo = af_p
        elif (rec.tipo_muestra or '').upper() == 'PRUEBA_BALDE':
            rec.ce_inicio = rec.ce_medio = rec.ce_final = None
            rec.ph_inicio = rec.ph_medio = rec.ph_final = None
            rec.aforo = rec.aforo_inicio = rec.aforo_medio = rec.aforo_final = None
            rec.tipo_gotero = None
        else:
            rec.ce_inicio = rec.ce_medio = rec.ce_final = None
            rec.ph_inicio = rec.ph_medio = rec.ph_final = None
            rec.aforo = rec.aforo_inicio = rec.aforo_medio = rec.aforo_final = None
            rec.tipo_gotero = None
            rec.tiempo_riego_min = None

        if 'observacion' in payload or 'observaciones' in payload:
            obs_v = payload.get('observaciones') if 'observaciones' in payload else payload.get('observacion')
            rec.observaciones = (obs_v or '').strip() or None

        db.session.commit()
        return True, rec.to_dict()

    if t == 'TENSIOMETROS':
        rec = SueloLecturaTensiometro.query.get(rec_id)
        if not rec:
            return False, 'Registro de tensiometría no encontrado.'

        if payload.get('fecha'):
            f_new = parse_fecha(payload.get('fecha'))
            if f_new:
                rec.fecha = f_new
                sem_s, anio_i, sem_n, _ = obtener_semana_por_fecha(f_new)
                rec.semana = sem_s
                rec.anio = anio_i
                rec.semana_num = sem_n

        if payload.get('codigo_bloque'):
            blq_new = str(payload.get('codigo_bloque')).strip().upper()
            if blq_new and blq_new != (rec.codigo_bloque or '').upper():
                rec.codigo_bloque = blq_new
                cat = {str(b.get('codigo_bloque') or '').upper(): b for b in obtener_catalogo_bloques(finca_id=id_finca)}
                info = cat.get(blq_new)
                if info:
                    rec.zona = info.get('zona') or rec.zona
                    rec.producto_maestro = info.get('producto_maestro') or rec.producto_maestro
                    rec.variedad = info.get('variedad') or rec.variedad
                    if info.get('edad_semanas') is not None:
                        rec.edad_semanas = info.get('edad_semanas')

        if payload.get('zona') is not None and str(payload.get('zona')).strip():
            rec.zona = str(payload.get('zona')).strip()
        if payload.get('producto_maestro') is not None and str(payload.get('producto_maestro')).strip():
            rec.producto_maestro = str(payload.get('producto_maestro')).strip().upper()
        if payload.get('variedad') is not None:
            rec.variedad = str(payload.get('variedad')).strip() or None
        if payload.get('edad_semanas') not in (None, ''):
            rec.edad_semanas = parse_int(payload.get('edad_semanas'))

        if payload.get('profundidad_cm') not in (None, ''):
            p_new = parse_int(payload.get('profundidad_cm'))
            if p_new not in (15, 20, 40, 60):
                return False, 'La profundidad debe ser 15, 20, 40 o 60 cm.'
            rec.profundidad_cm = p_new

        if payload.get('tension_kpa') not in (None, ''):
            t_val = parse_float(payload.get('tension_kpa'))
            if t_val is None or t_val < 0:
                return False, 'Valor de tensión inválido.'
            rec.tension_kpa = t_val

        if 'observacion' in payload or 'observaciones' in payload:
            obs_v = payload.get('observaciones') if 'observaciones' in payload else payload.get('observacion')
            rec.observaciones = (obs_v or '').strip() or None

        db.session.commit()
        return True, rec.to_dict()

    # RIEGOS
    row = db.session.execute(
        text(
            """
            SELECT id, semana, fecha, dia, zona, bloque, cultivo,
                   veces_caminos::float AS veces_caminos, min_goteo::float AS min_goteo,
                   tipo_riego, precipitacion_mm::float AS precipitacion_mm,
                   evaporacion_mm::float AS evaporacion_mm, observaciones
            FROM riego_diario
            WHERE id = :id
            """
        ),
        {'id': int(rec_id)},
    ).mappings().first()
    if not row:
        return False, 'Registro de riego no encontrado.'

    veces = parsear_numero_campo(payload['veces_caminos'], 0.0) if payload.get('veces_caminos') not in (None, '') else float(row['veces_caminos'])
    mins = parsear_numero_campo(payload['min_goteo'], 0.0) if payload.get('min_goteo') not in (None, '') else float(row['min_goteo'])
    prec = parsear_numero_campo(payload['precipitacion_mm'], 0.0) if payload.get('precipitacion_mm') not in (None, '') else float(row['precipitacion_mm'])
    evap = parsear_numero_campo(payload['evaporacion_mm'], 0.0) if payload.get('evaporacion_mm') not in (None, '') else float(row['evaporacion_mm'])
    tipo_r = normalizar_tipo_riego(payload.get('tipo_riego') or row['tipo_riego']) if mins > 0 else 'SOLO_AGUA'
    obs = (payload['observaciones'].strip() or None) if 'observaciones' in payload and payload['observaciones'] is not None else row['observaciones']

    calc = calcular_registro_diario_mm(
        veces_caminos=veces,
        min_goteo=mins,
        precipitacion_mm=prec,
        evaporacion_mm=evap,
    )

    db.session.execute(
        text(
            """
            UPDATE riego_diario
            SET veces_caminos = :veces_caminos,
                min_goteo = :min_goteo,
                tipo_riego = :tipo_riego,
                precipitacion_mm = :precipitacion_mm,
                riego_caminos_mm = :riego_caminos_mm,
                riego_goteo_mm = :riego_goteo_mm,
                evaporacion_mm = :evaporacion_mm,
                aporte_total_mm = :aporte_total_mm,
                balance_mm = :balance_mm,
                observaciones = :observaciones,
                origen = 'FORMULARIO_WEB',
                usuario = :usuario,
                updated_at = CURRENT_TIMESTAMP
            WHERE id = :id
            """
        ),
        {
            'id': int(rec_id),
            'veces_caminos': calc['veces_caminos'],
            'min_goteo': calc['min_goteo'],
            'tipo_riego': tipo_r,
            'precipitacion_mm': calc['precipitacion_mm'],
            'riego_caminos_mm': calc['riego_caminos_mm'],
            'riego_goteo_mm': calc['riego_goteo_mm'],
            'evaporacion_mm': calc['evaporacion_mm'],
            'aporte_total_mm': calc['aporte_total_mm'],
            'balance_mm': calc['balance_mm'],
            'observaciones': obs,
            'usuario': usuario,
        },
    )
    db.session.commit()
    return True, {
        'id': int(rec_id),
        'semana': row['semana'],
        'fecha': row['fecha'].isoformat() if row['fecha'] else None,
        'dia': row['dia'],
        'bloque': row['bloque'],
        'zona': row['zona'],
        'cultivo': row['cultivo'],
        'tipo_riego': tipo_r,
        'observaciones': obs,
        **calc,
    }


def eliminar_registro_bitacora(tipo: str, rec_id: int) -> tuple[bool, str]:
    t = _norm_tipo(tipo)
    if t == 'CONDUCTIVIDADES':
        rec = SueloLecturaConductividad.query.get(rec_id)
        if not rec:
            return False, 'Registro de conductividad no encontrado.'
        db.session.delete(rec)
        db.session.commit()
        return True, f'Lectura de conductividad #{rec_id} eliminada.'
    if t == 'TENSIOMETROS':
        rec = SueloLecturaTensiometro.query.get(rec_id)
        if not rec:
            return False, 'Registro de tensiometría no encontrado.'
        db.session.delete(rec)
        db.session.commit()
        return True, f'Lectura de tensiometría #{rec_id} eliminada.'

    res = db.session.execute(text('DELETE FROM riego_diario WHERE id = :id RETURNING id'), {'id': int(rec_id)}).first()
    if not res:
        return False, 'Registro de riego no encontrado.'
    db.session.commit()
    return True, f'Registro de riego #{rec_id} eliminado.'


def exportar_excel_bitacora(tipo: str, args: dict) -> tuple[BytesIO, str]:
    t = _norm_tipo(tipo)
    export_args = dict(args)
    export_args['page'] = 1
    export_args['per_page'] = 200
    # Para Excel traemos hasta 10,000 filas sin paginar a 200
    if t == 'RIEGOS':
        from app.modules.suelo_riego.riegos.service import generar_excel_riegos
        sem_i = parse_int(args.get('semana'))
        buf = generar_excel_riegos(
            semana=sem_i,
            zona=args.get('zona'),
            bloque=args.get('bloque'),
            cultivo=args.get('cultivo'),
            origen=args.get('origen'),
            solo_con_riego=str(args.get('solo_con_riego') or '').lower() in ('1', 'true', 'on'),
            tipo_riego=args.get('tipo_riego'),
            fecha_desde=args.get('fecha_desde'),
            fecha_hasta=args.get('fecha_hasta'),
            q=args.get('q'),
        )
        return buf, f"bitacora_riegos_{sem_i or 'historico'}.xlsx"

    # Conductividades o Tensiometría
    res_p1 = listar_bitacora(t, {**args, 'page': 1, 'per_page': 200})
    items = list(res_p1['items'])
    for p in range(2, min(res_p1['pages'], 50) + 1):
        items.extend(listar_bitacora(t, {**args, 'page': p, 'per_page': 200})['items'])

    wb = Workbook()
    ws = wb.active
    ws.title = 'Bitacora_' + t[:15]
    fill = PatternFill(start_color='0F172A', end_color='0F172A', fill_type='solid')
    font = Font(color='FFFFFF', bold=True)

    _DIAS_ES = ('LUNES', 'MARTES', 'MIÉRCOLES', 'JUEVES', 'VIERNES', 'SÁBADO', 'DOMINGO')

    def _dia_texto_mayus(f_val):
        f_obj = parse_fecha(f_val) if not isinstance(f_val, date) else f_val
        if not f_obj:
            return ''
        return _DIAS_ES[f_obj.weekday()]

    if t == 'CONDUCTIVIDADES':
        headers = [
            'ID', 'Semana', 'Fecha', 'Dia', 'Zona', 'Bloque', 'Cultivo', 'Variedad', 'Edad (sem)',
            'Muestra', 'Parametro', 'Valor',
            'Tipo Gotero', 'Pase (min)',
            'Aforo (mL)', 'Aforo Inicio', 'Aforo Medio', 'Aforo Final',
            'Inicio', 'Medio', 'Final',
            'Estado', 'Origen', 'Responsable', 'Observaciones',
        ]
        rows_data = []
        for r in items:
            est_map = r.get('estado_ideal') or r.get('estados') or {}
            prefix_before_param = [
                r.get('id'), r.get('semana'), r.get('fecha'), _dia_texto_mayus(r.get('fecha')),
                r.get('zona'), r.get('codigo_bloque'),
                r.get('producto_maestro'), r.get('variedad') or '', r.get('edad_semanas'),
                r.get('tipo_muestra'),
            ]
            mid_gotero_aforo = [
                TIPOS_GOTERO_LABELS.get(r.get('tipo_gotero'), r.get('tipo_gotero') or ''),
                r.get('tiempo_riego_min'),
                r.get('aforo'), r.get('aforo_inicio'), r.get('aforo_medio'), r.get('aforo_final'),
            ]
            base_suffix = [
                r.get('origen'), r.get('responsable') or '', r.get('observaciones') or '',
            ]
            # Orden exacto solicitado por fila agrupada: pH, CE, NHO2, NHO3
            params_orden = [
                ('pH', r.get('ph'), r.get('ph_inicio'), r.get('ph_medio'), r.get('ph_final'), est_map.get('ph') or ''),
                ('CE', r.get('ce'), r.get('ce_inicio'), r.get('ce_medio'), r.get('ce_final'), est_map.get('ce') or r.get('estado_ce') or ''),
                ('NHO2', r.get('nho2'), None, None, None, est_map.get('nho2') or ''),
                ('NHO3', r.get('nho3'), None, None, None, est_map.get('nho3') or ''),
            ]
            added_any = False
            for p_lbl, p_val, p_ini, p_med, p_fin, p_est in params_orden:
                if p_val is None and p_ini is None and p_med is None and p_fin is None:
                    continue
                rows_data.append(
                    prefix_before_param
                    + [p_lbl, p_val]
                    + mid_gotero_aforo
                    + [p_ini, p_med, p_fin, p_est]
                    + base_suffix
                )
                added_any = True
            # Si una lectura solo tuvo aforo sin valores químicos, conservar 1 fila para no perder el registro
            if not added_any:
                rows_data.append(
                    prefix_before_param
                    + ['Aforo', r.get('aforo')]
                    + mid_gotero_aforo
                    + [r.get('aforo_inicio'), r.get('aforo_medio'), r.get('aforo_final'), '']
                    + base_suffix
                )
    else:
        headers = ['ID', 'Semana', 'Fecha', 'Dia', 'Zona', 'Bloque', 'Cultivo', 'Variedad', 'Edad (sem)', 'Prof (cm)', 'Tensión (cb)', 'Estado', 'DPV Día', 'Lluvia (mm)', 'Origen', 'Responsable', 'Observaciones']
        rows_data = [
            [
                r.get('id'), r.get('semana'), r.get('fecha'), _dia_texto_mayus(r.get('fecha')),
                r.get('zona'), r.get('codigo_bloque'),
                r.get('producto_maestro'), r.get('variedad') or '', r.get('edad_semanas'),
                r.get('profundidad_cm'), r.get('tension_kpa'), r.get('estado_tension'),
                r.get('dpv_kpa'), r.get('precipitacion_mm'), r.get('origen'),
                r.get('responsable') or '', r.get('observaciones') or '',
            ]
            for r in items
        ]

    for c_i, h in enumerate(headers, 1):
        cell = ws.cell(row=1, column=c_i, value=h)
        cell.fill = fill
        cell.font = font
        cell.alignment = Alignment(horizontal='center')

    for r_i, row_vals in enumerate(rows_data, 2):
        for c_i, val in enumerate(row_vals, 1):
            ws.cell(row=r_i, column=c_i, value=val)

    for col in ws.columns:
        max_len = max((len(str(c.value or '')) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 3, 30)

    # Nombre del archivo con el rango de fechas seleccionadas (o semana / rango real exportado)
    f_des_raw = (args.get('fecha_desde') or '').strip()[:10]
    f_has_raw = (args.get('fecha_hasta') or '').strip()[:10]
    sem_raw = (args.get('semana') or '').strip()
    if f_des_raw and f_has_raw:
        sufijo_fecha = f_des_raw if f_des_raw == f_has_raw else f"{f_des_raw}_a_{f_has_raw}"
    elif f_des_raw:
        sufijo_fecha = f"desde_{f_des_raw}"
    elif f_has_raw:
        sufijo_fecha = f"hasta_{f_has_raw}"
    elif sem_raw and sem_raw.upper() != 'TODAS':
        sufijo_fecha = f"sem_{sem_raw}"
    else:
        fechas_items = sorted(str(r.get('fecha'))[:10] for r in items if r.get('fecha'))
        if fechas_items:
            sufijo_fecha = fechas_items[0] if fechas_items[0] == fechas_items[-1] else f"{fechas_items[0]}_a_{fechas_items[-1]}"
        else:
            sufijo_fecha = 'historico'

    buf = BytesIO()
    wb.save(buf)
    buf.seek(0)
    return buf, f"bitacora_{t.lower()}_{sufijo_fecha}.xlsx"
