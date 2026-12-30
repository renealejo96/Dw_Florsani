import io
import os
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy import func

from app.extensions import db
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
from app.shared.utils import get_local_now

DATA_DIR = Path(__file__).resolve().parents[3] / 'data' / 'gestion_horas'

DENSIDADES_DEFAULT = {
    'GYPSOPHILA': 600.0,
    'VERONICA': 600.0,
    'HYPERICUM': 1200.0,
    'SOLIDAGO': 600.0,
    'SUNFLOWER': 1350.0,
}

TALLOS_POR_MALLA_DEFAULT = {
    'GYPSOPHILA': 25,
    'HYPERICUM': 25,
    'VERONICA': 25,
    'SOLIDAGO': 25,
    'SUNFLOWER': 30,
    'EUCALIPTO': 25,
    'EUCALITPOS': 25,
}

AREAS_DEFAULT = [
    ('PY_COSECHA', 'Cosecha', 'Personal de cosecha'),
    ('PY_SIEMBRA', 'Siembra', 'Personal de siembra y preparación'),
    ('PY_DESBROTE', 'Desbrote', 'Personal de desbrote y manejo'),
    ('PY_DESMALEZADO', 'Desmalezado', 'Personal de desmalezado y limpieza'),
    ('PY_FUMIGACION', 'Fumigación', 'Personal de fumigación'),
    ('PY_RIEGO', 'Riego', 'Personal de riego'),
    ('PY_FERTIRRIEGO', 'Fertirriego', 'Personal de fertirriego'),
    ('PY_CULTIVO', 'Cultivo General', 'Personal de labores generales de cultivo'),
]

DIAS_SEMANA = ['Lunes', 'Martes', 'Miércoles', 'Jueves', 'Viernes', 'Sábado', 'Domingo']

_ACENTOS_MAP = str.maketrans({
    'Á': 'A', 'À': 'A', 'Ä': 'A', 'Â': 'A',
    'É': 'E', 'È': 'E', 'Ë': 'E', 'Ê': 'E',
    'Í': 'I', 'Ì': 'I', 'Ï': 'I', 'Î': 'I',
    'Ó': 'O', 'Ò': 'O', 'Ö': 'O', 'Ô': 'O',
    'Ú': 'U', 'Ù': 'U', 'Ü': 'U', 'Û': 'U',
    'Ñ': 'N',
})


def generar_codigo(texto: str) -> str:
    s = (texto or '').upper().translate(_ACENTOS_MAP)
    s = re.sub(r'[^A-Z0-9]', '_', s)
    s = re.sub(r'_+', '_', s).strip('_')
    return s


def normalizar_key(producto: str, labor: str) -> str:
    s = f"{producto or ''}{labor or ''}".upper().translate(_ACENTOS_MAP)
    return re.sub(r'\s+', '', s)


def parse_fecha(val: Any) -> date | None:
    if isinstance(val, date) and not isinstance(val, datetime):
        return val
    if isinstance(val, datetime):
        return val.date()
    if not val:
        return None
    s = str(val).strip().split('T')[0]
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def es_actividad_cosecha(actividad: GhActividad | None) -> bool:
    if not actividad:
        return False
    lm = (actividad.labor_madre or '').upper()
    nom = (actividad.nombre or '').upper()
    cod = (actividad.codigo or '').upper()
    return 'COSECHA' in lm or 'COSECHA' in nom or 'COSECHA' in cod


def obtener_tallos_por_malla(producto: GhProducto | None) -> int:
    if not producto:
        return 25
    if producto.tallos_por_malla and producto.tallos_por_malla > 0:
        return int(producto.tallos_por_malla)
    cod = (producto.codigo or producto.nombre or '').upper().strip()
    return TALLOS_POR_MALLA_DEFAULT.get(cod, 25)


def obtener_unidad_abreviatura(codigo_unidad: str | None) -> str:
    c = (codigo_unidad or '').upper()
    if c == 'PLANTAS_HORA':
        return 'pl/h'
    if c == 'MALLAS_HORA':
        return 'm/h'
    if c == 'PINGOS_HORA':
        return 'pg/h'
    return 'cam/h'


def cargar_modulos_catalogo() -> list[str]:
    modulos = []
    # 1. Intentar leer bloques reales de Dw_Florsani si existen
    try:
        rows = db.session.execute(
            db.text("SELECT DISTINCT blq FROM dim_camas WHERE blq IS NOT NULL AND TRIM(blq) <> '' ORDER BY blq")
        ).fetchall()
        modulos = [str(r[0]).strip() for r in rows if r[0]]
    except Exception:
        db.session.rollback()

    # 2. Complementar con modulos.csv de horas_planing
    csv_path = DATA_DIR / 'modulos.csv'
    if csv_path.exists():
        seen = set(modulos)
        with open(csv_path, 'r', encoding='utf-8-sig') as f:
            for idx, line in enumerate(f):
                val = line.strip()
                if idx == 0 and val.lower() == 'modulo':
                    continue
                if val and val not in seen:
                    modulos.append(val)
                    seen.add(val)
    return modulos


# ==================== BOOTSTRAP & SEMILLAS ====================

def asegurar_esquema_y_semillas():
    """Garantiza que las tablas gh_* existan y siembra semanas/catálogos iniciales si están vacíos."""
    db.create_all()

    # 1. Áreas base
    if GhArea.query.count() == 0:
        for cod, nom, desc in AREAS_DEFAULT:
            db.session.add(GhArea(codigo=cod, nombre=nom, descripcion=desc, activo=True))
        db.session.commit()

    # 2. Unidades base
    for cod, nom in [
        ('CAMAS_HORA', 'Camas por hora'),
        ('PLANTAS_HORA', 'Plantas por hora'),
        ('MALLAS_HORA', 'Mallas por hora'),
        ('PINGOS_HORA', 'Pingos por hora'),
    ]:
        if not GhUnidadMedida.query.filter_by(codigo=cod).first():
            db.session.add(GhUnidadMedida(codigo=cod, nombre=nom, factor_a_horas=1))
    db.session.commit()

    # 3. Semanas del año actual y siguiente
    hoy = get_local_now().date()
    if GhSemana.query.filter_by(anio=hoy.year).count() == 0:
        generar_semanas_anio(hoy.year, 53)
    if GhSemana.query.filter_by(anio=hoy.year + 1).count() == 0:
        generar_semanas_anio(hoy.year + 1, 53)

    # Asegurar semana actual y siguiente activadas
    obtener_semana_actual()
    obtener_semana_siguiente()

    # 4. Importar rendimientos y personal semilla si la BD del módulo está vacía
    if GhRendimiento.query.count() == 0 and (DATA_DIR / 'cons_rendimientos.csv').exists():
        try:
            importar_rendimientos_con_grupos(str(DATA_DIR / 'cons_rendimientos.csv'))
        except Exception as ex:
            db.session.rollback()
            print(f"[GESTION_HORAS] Aviso sembrando cons_rendimientos.csv: {ex}")

    # 4b. Sincronizar todos los cultivos activos del ERP (crops, censo vivo y maestro Cosechas)
    try:
        sincronizar_productos_desde_erp()
    except Exception as ex:
        db.session.rollback()
        print(f"[GESTION_HORAS] Aviso sincronizando cultivos del ERP: {ex}")

    if GhTrabajador.query.count() == 0 and (DATA_DIR / 'personal.csv').exists():
        try:
            importar_personal_csv(str(DATA_DIR / 'personal.csv'))
        except Exception as ex:
            db.session.rollback()
            print(f"[GESTION_HORAS] Aviso sembrando personal.csv: {ex}")


# ==================== SEMANAS ====================

def generar_semanas_anio(anio: int, cantidad: int = 53) -> list[GhSemana]:
    jan1 = date(anio, 1, 1)
    fecha = jan1 - timedelta(days=jan1.weekday())  # Lunes de la semana del 1 de enero
    if fecha.year < anio:
        fecha = fecha + timedelta(days=7)

    creadas = []
    for _ in range(max(cantidad, 53)):
        if fecha.year > anio:
            break
        iso_y, iso_week, _ = fecha.isocalendar()
        codigo = f"{iso_y % 100:02d}{iso_week:02d}"
        if not GhSemana.query.filter_by(codigo_aass=codigo).first():
            sem = GhSemana(
                codigo_aass=codigo,
                anio=iso_y,
                semana=iso_week,
                fecha_inicio=fecha,
                fecha_fin=fecha + timedelta(days=6),
                estado='FUTURA',
                planificacion_habilitada=False,
                planificacion_cerrada=False,
            )
            db.session.add(sem)
            creadas.append(sem)
        fecha = fecha + timedelta(days=7)

    if creadas:
        db.session.commit()
    return creadas


def obtener_semana_por_fecha(fecha_objetivo: date) -> GhSemana | None:
    sem = GhSemana.query.filter(
        GhSemana.fecha_inicio <= fecha_objetivo,
        GhSemana.fecha_fin >= fecha_objetivo,
    ).first()
    if sem:
        return sem
    iso = fecha_objetivo.isocalendar()
    return GhSemana.query.filter_by(anio=iso.year, semana=iso.week).first()


def obtener_semana_actual() -> GhSemana | None:
    hoy = get_local_now().date()
    # Garantizar que existan semanas del año actual y siguiente
    if GhSemana.query.filter_by(anio=hoy.year).count() == 0:
        generar_semanas_anio(hoy.year, 53)
    if GhSemana.query.filter_by(anio=hoy.year + 1).count() == 0:
        generar_semanas_anio(hoy.year + 1, 53)

    en_ejec = GhSemana.query.filter_by(estado='EN_EJECUCION').order_by(GhSemana.codigo_aass.desc()).first()
    # Si la semana en ejecución ya terminó en calendario (fecha_fin < hoy), avanzar automáticamente a la semana actual
    if en_ejec and en_ejec.fecha_fin and en_ejec.fecha_fin < hoy:
        sem_hoy = obtener_semana_por_fecha(hoy)
        if sem_hoy and sem_hoy.id != en_ejec.id:
            en_ejec.estado = 'CERRADA'
            en_ejec.planificacion_cerrada = True
            sem_hoy.estado = 'EN_EJECUCION'
            sem_hoy.planificacion_habilitada = True
            sem_hoy.planificacion_cerrada = False
            db.session.commit()
            en_ejec = sem_hoy
            # Asegurar que la siguiente semana calendario pase a PLANIFICACION
            obtener_semana_siguiente()

    if en_ejec:
        return en_ejec

    sem = obtener_semana_por_fecha(hoy)
    if sem and sem.estado not in ('EN_EJECUCION', 'CERRADA'):
        sem.estado = 'EN_EJECUCION'
        sem.planificacion_habilitada = True
        sem.planificacion_cerrada = False
        db.session.commit()
    return sem


def obtener_semana_siguiente() -> GhSemana | None:
    actual = obtener_semana_actual()
    if actual and actual.fecha_fin:
        proximo_lunes = actual.fecha_fin + timedelta(days=1)
    else:
        hoy = get_local_now().date()
        proximo_lunes = hoy - timedelta(days=hoy.weekday()) + timedelta(days=7)

    # Buscar si ya existe una semana en PLANIFICACION posterior a la semana actual
    en_plan_q = GhSemana.query.filter_by(estado='PLANIFICACION')
    if actual and actual.fecha_fin:
        en_plan_q = en_plan_q.filter(GhSemana.fecha_inicio > actual.fecha_fin)
    en_plan = en_plan_q.order_by(GhSemana.fecha_inicio.asc()).first()
    if en_plan:
        return en_plan

    sem = obtener_semana_por_fecha(proximo_lunes)
    if sem and sem.estado == 'FUTURA':
        sem.estado = 'PLANIFICACION'
        sem.planificacion_habilitada = True
        sem.planificacion_cerrada = False
        db.session.commit()
    return sem


def obtener_semanas_disponibles() -> list[GhSemana]:
    return (
        GhSemana.query.filter(GhSemana.estado.in_(['PLANIFICACION', 'EN_EJECUCION']))
        .order_by(GhSemana.fecha_inicio.asc())
        .all()
    )


def cambiar_estado_semana(codigo_aass: str, nuevo_estado: str) -> GhSemana:
    sem = GhSemana.query.filter_by(codigo_aass=codigo_aass).first()
    if not sem:
        raise ValueError(f"Semana {codigo_aass} no encontrada")

    nuevo_estado = nuevo_estado.upper().strip()
    if nuevo_estado not in ('FUTURA', 'PLANIFICACION', 'EN_EJECUCION', 'CERRADA'):
        raise ValueError(f"Estado inválido: {nuevo_estado}")

    if nuevo_estado == 'EN_EJECUCION':
        otras = GhSemana.query.filter(
            GhSemana.estado == 'EN_EJECUCION',
            GhSemana.codigo_aass != codigo_aass,
        ).all()
        for otra in otras:
            otra.estado = 'CERRADA'
            otra.planificacion_cerrada = True

    sem.estado = nuevo_estado
    if nuevo_estado in ('PLANIFICACION', 'EN_EJECUCION'):
        sem.planificacion_habilitada = True
        sem.planificacion_cerrada = False
    elif nuevo_estado == 'CERRADA':
        sem.planificacion_cerrada = True
    else:
        sem.planificacion_habilitada = False
        sem.planificacion_cerrada = False

    db.session.commit()
    # Si activamos una semana en ejecución, asegurar que la siguiente pase a PLANIFICACION
    if nuevo_estado == 'EN_EJECUCION':
        obtener_semana_siguiente()
    return sem


# ==================== PLANIFICACIÓN SEMANAL ====================

def calcular_horas_plan(plan: GhPlanificacionActividad, conservar_ajustadas: bool = True):
    rend = float(plan.rendimiento_usado or 0.0)
    unid = float(plan.unidades_planificadas or 0.0)
    if rend > 0 and plan.unidades_planificadas is not None:
        if es_actividad_cosecha(plan.actividad):
            tpm = obtener_tallos_por_malla(plan.actividad.producto if plan.actividad else None)
            mallas = unid / tpm if tpm > 0 else 0.0
            calc = round(mallas / rend, 4)
        else:
            calc = round(unid / rend, 4)
        plan.horas_calculadas = calc
        if not conservar_ajustadas or plan.horas_ajustadas is None:
            plan.horas_ajustadas = calc


def planificar_actividad(data: dict, user_id: int | None = None) -> GhPlanificacionActividad:
    sem_id = data.get('semanaId') or (data.get('semana') or {}).get('id')
    act_id = data.get('actividadId') or (data.get('actividad') or {}).get('id')
    if not sem_id or not act_id:
        raise ValueError("Semana y actividad son requeridas")

    sem = db.session.get(GhSemana, int(sem_id))
    act = db.session.get(GhActividad, int(act_id))
    if not sem or not act:
        raise ValueError("Semana o actividad no encontrada")
    if sem.planificacion_cerrada or sem.estado == 'CERRADA':
        raise ValueError("La planificación de esta semana ya está cerrada")

    bloque = (data.get('bloque') or '').strip() or None
    valvulas = (data.get('valvulas') or '').strip() or None
    if not es_actividad_cosecha(act) and not bloque and not valvulas:
        raise ValueError("Debe ingresar el bloque o válvulas para esta actividad")

    unidades = float(data.get('unidadesPlanificadas') or 0.0)
    rendimiento = float(data.get('rendimientoUsado') or 0.0)
    horas_ajustadas = data.get('horasAjustadas')
    horas_ajustadas = float(horas_ajustadas) if horas_ajustadas is not None and horas_ajustadas != '' else None

    plan = GhPlanificacionActividad(
        semana_id=sem.id,
        actividad_id=act.id,
        semana=sem,
        actividad=act,
        bloque=bloque,
        valvulas=valvulas,
        unidades_planificadas=unidades,
        rendimiento_usado=rendimiento,
        horas_ajustadas=horas_ajustadas,
        horas_ejecutadas=0.0,
        unidades_ejecutadas=0.0,
        creado_por=user_id,
    )
    calcular_horas_plan(plan, conservar_ajustadas=True)
    db.session.add(plan)
    db.session.commit()
    return plan


def actualizar_planificacion(plan_id: int, data: dict) -> GhPlanificacionActividad:
    plan = db.session.get(GhPlanificacionActividad, plan_id)
    if not plan:
        raise ValueError("Planificación no encontrada")
    if plan.semana and (plan.semana.planificacion_cerrada or plan.semana.estado == 'CERRADA'):
        raise ValueError("La semana está cerrada")

    if 'unidadesPlanificadas' in data and data['unidadesPlanificadas'] is not None:
        plan.unidades_planificadas = float(data['unidadesPlanificadas'])
    if 'rendimientoUsado' in data and data['rendimientoUsado'] is not None:
        plan.rendimiento_usado = float(data['rendimientoUsado'])
    if 'bloque' in data:
        plan.bloque = (data.get('bloque') or '').strip() or None
    if 'valvulas' in data:
        plan.valvulas = (data.get('valvulas') or '').strip() or None

    if 'horasAjustadas' in data and data['horasAjustadas'] is not None and data['horasAjustadas'] != '':
        plan.horas_ajustadas = float(data['horasAjustadas'])
        calcular_horas_plan(plan, conservar_ajustadas=True)
    else:
        calcular_horas_plan(plan, conservar_ajustadas=False)

    db.session.commit()
    return plan


def eliminar_planificacion(plan_id: int) -> bool:
    plan = db.session.get(GhPlanificacionActividad, plan_id)
    if not plan:
        return False
    # 1. Eliminar planificaciones diarias
    GhPlanificacionDiaria.query.filter_by(planificacion_id=plan_id).delete()
    # 2. Desvincular ejecuciones (preservar historial real)
    GhEjecucionActividad.query.filter_by(planificacion_id=plan_id).update({'planificacion_id': None})
    # 3. Eliminar planificación
    db.session.delete(plan)
    db.session.commit()
    return True


def propagar_rendimiento(rend: GhRendimiento):
    if not rend or not rend.actividad_id or not rend.rendimiento or rend.rendimiento <= 0:
        return
    planes = (
        GhPlanificacionActividad.query.join(GhSemana)
        .filter(
            GhPlanificacionActividad.actividad_id == rend.actividad_id,
            GhSemana.estado != 'CERRADA',
        )
        .all()
    )
    for plan in planes:
        if plan.unidades_planificadas is None:
            continue
        old_horas = float(plan.horas_calculadas or 0.0)
        plan.rendimiento_usado = float(rend.rendimiento)
        calcular_horas_plan(plan, conservar_ajustadas=True)
        new_horas = float(plan.horas_calculadas or 0.0)
        if plan.horas_ajustadas is None or abs(float(plan.horas_ajustadas) - old_horas) < 0.001:
            plan.horas_ajustadas = new_horas
    db.session.commit()


def copiar_planificacion(codigo_origen: str, codigo_destino: str, user_id: int | None = None) -> dict:
    sem_orig = GhSemana.query.filter_by(codigo_aass=codigo_origen).first()
    sem_dest = GhSemana.query.filter_by(codigo_aass=codigo_destino).first()
    if not sem_orig or not sem_dest:
        raise ValueError("Semana origen o destino no encontrada")
    if sem_dest.planificacion_cerrada or sem_dest.estado == 'CERRADA':
        raise ValueError("La semana destino está cerrada")

    orig_items = GhPlanificacionActividad.query.filter_by(semana_id=sem_orig.id).all()
    dest_items = GhPlanificacionActividad.query.filter_by(semana_id=sem_dest.id).all()
    existentes = {
        (p.actividad_id, (p.bloque or '').strip().upper(), (p.valvulas or '').strip().upper())
        for p in dest_items
    }

    copiados = 0
    for item in orig_items:
        key = (item.actividad_id, (item.bloque or '').strip().upper(), (item.valvulas or '').strip().upper())
        if key in existentes:
            continue
        clon = GhPlanificacionActividad(
            semana_id=sem_dest.id,
            actividad_id=item.actividad_id,
            bloque=item.bloque,
            valvulas=item.valvulas,
            unidades_planificadas=item.unidades_planificadas,
            rendimiento_usado=item.rendimiento_usado,
            horas_calculadas=item.horas_calculadas,
            horas_ajustadas=item.horas_ajustadas,
            horas_ejecutadas=0.0,
            unidades_ejecutadas=0.0,
            creado_por=user_id,
        )
        db.session.add(clon)
        existentes.add(key)
        copiados += 1

    db.session.commit()
    return {'mensaje': f'Se copiaron {copiados} actividades a la semana {codigo_destino}', 'cantidad': copiados}


# ==================== PLANIFICACIÓN DIARIA ====================

def upsert_planificacion_diaria(plan_id: int, fecha_val: date, horas_asignadas: float,
                                unidades_asignadas: float | None = None,
                                observacion: str | None = None) -> GhPlanificacionDiaria:
    plan = db.session.get(GhPlanificacionActividad, plan_id)
    if not plan:
        raise ValueError("Planificación semanal no encontrada")

    existente = GhPlanificacionDiaria.query.filter_by(planificacion_id=plan_id, fecha=fecha_val).first()
    if existente:
        existente.horas_asignadas = float(horas_asignadas)
        existente.unidades_asignadas = float(unidades_asignadas) if unidades_asignadas is not None else existente.unidades_asignadas
        if observacion is not None:
            existente.observacion = observacion
        db.session.commit()
        return existente

    nuevo = GhPlanificacionDiaria(
        planificacion_id=plan_id,
        fecha=fecha_val,
        horas_asignadas=float(horas_asignadas),
        unidades_asignadas=float(unidades_asignadas) if unidades_asignadas is not None else None,
        observacion=observacion,
    )
    db.session.add(nuevo)
    db.session.commit()
    return nuevo


def obtener_horas_disponibles(plan_id: int) -> float:
    plan = db.session.get(GhPlanificacionActividad, plan_id)
    if not plan:
        return 0.0
    total_plan = float(plan.horas_ajustadas if plan.horas_ajustadas is not None else (plan.horas_calculadas or 0.0))
    usadas = db.session.query(func.coalesce(func.sum(GhPlanificacionDiaria.horas_asignadas), 0.0)).filter(
        GhPlanificacionDiaria.planificacion_id == plan_id
    ).scalar() or 0.0
    return round(total_plan - float(usadas), 3)


# ==================== EJECUCIÓN ====================

def actualizar_contadores_planificacion(plan_id: int | None):
    if not plan_id:
        return
    plan = db.session.get(GhPlanificacionActividad, plan_id)
    if not plan:
        return
    sum_h, sum_u = db.session.query(
        func.coalesce(func.sum(GhEjecucionActividad.horas_reales), 0.0),
        func.coalesce(func.sum(GhEjecucionActividad.unidades_reales), 0.0),
    ).filter(GhEjecucionActividad.planificacion_id == plan_id).first()
    plan.horas_ejecutadas = round(float(sum_h or 0.0), 4)
    plan.unidades_ejecutadas = round(float(sum_u or 0.0), 4)


def registrar_ejecucion(data: dict) -> GhEjecucionActividad:
    plan_id = data.get('planificacionId') or (data.get('planificacion') or {}).get('id')
    if not plan_id:
        raise ValueError("La ejecución debe estar vinculada a una planificación semanal")

    plan = db.session.get(GhPlanificacionActividad, int(plan_id))
    if not plan:
        raise ValueError("Planificación no encontrada")

    fecha_val = parse_fecha(data.get('fecha')) or get_local_now().date()
    horas_reales = float(data.get('horasReales') or 0.0)
    unidades_reales = float(data.get('unidadesReales') or 0.0)
    rend_real = round(unidades_reales / horas_reales, 4) if horas_reales > 0 else 0.0

    ej = GhEjecucionActividad(
        fecha=fecha_val,
        planificacion_id=plan.id,
        semana_id=plan.semana_id,
        actividad_id=plan.actividad_id,
        horas_reales=horas_reales,
        unidades_reales=unidades_reales,
        rendimiento_real=rend_real,
        observacion=data.get('observacion'),
    )
    db.session.add(ej)
    db.session.flush()
    actualizar_contadores_planificacion(plan.id)
    db.session.commit()
    return ej


def actualizar_ejecucion(ej_id: int, data: dict) -> GhEjecucionActividad:
    ej = db.session.get(GhEjecucionActividad, ej_id)
    if not ej:
        raise ValueError("Ejecución no encontrada")

    if 'fecha' in data and data['fecha']:
        f = parse_fecha(data['fecha'])
        if f:
            ej.fecha = f
    if 'horasReales' in data and data['horasReales'] is not None:
        ej.horas_reales = float(data['horasReales'])
    if 'unidadesReales' in data and data['unidadesReales'] is not None:
        ej.unidades_reales = float(data['unidadesReales'])
    if 'observacion' in data:
        ej.observacion = data.get('observacion')

    ej.rendimiento_real = round(ej.unidades_reales / ej.horas_reales, 4) if (ej.horas_reales or 0) > 0 else 0.0
    db.session.flush()
    actualizar_contadores_planificacion(ej.planificacion_id)
    db.session.commit()
    return ej


def eliminar_ejecucion(ej_id: int) -> bool:
    ej = db.session.get(GhEjecucionActividad, ej_id)
    if not ej:
        return False
    plan_id = ej.planificacion_id
    db.session.delete(ej)
    db.session.flush()
    actualizar_contadores_planificacion(plan_id)
    db.session.commit()
    return True


def recalcular_todo_ejecuciones():
    planes = GhPlanificacionActividad.query.all()
    for p in planes:
        actualizar_contadores_planificacion(p.id)
    db.session.commit()
    return len(planes)


# ==================== COMPARATIVA & ALERTAS ====================

def verificar_alerta(codigo_aass: str) -> dict:
    sem = GhSemana.query.filter_by(codigo_aass=codigo_aass).first()
    if not sem:
        return {
            'alertaActiva': False, 'porcentajeAvance': 0.0,
            'horasPlanificadas': 0.0, 'horasEjecutadas': 0.0,
            'horasRestantes': 0.0, 'mensaje': 'Semana no encontrada', 'nivel': 'normal',
        }

    planes = GhPlanificacionActividad.query.filter_by(semana_id=sem.id).all()
    h_plan = sum(float(p.horas_ajustadas if p.horas_ajustadas is not None else (p.horas_calculadas or 0.0)) for p in planes)
    h_ejec = float(
        db.session.query(func.coalesce(func.sum(GhEjecucionActividad.horas_reales), 0.0))
        .filter(GhEjecucionActividad.semana_id == sem.id)
        .scalar() or 0.0
    )
    h_rest = h_plan - h_ejec
    pct = (h_ejec / h_plan * 100.0) if h_plan > 0 else 0.0

    if pct >= 90.0:
        alerta_activa, nivel = True, 'danger'
        mensaje = f"⚠️ CRÍTICO: {pct:.0f}% de horas consumidas. Solo quedan {h_rest:.1f} horas."
    elif pct >= 80.0:
        alerta_activa, nivel = True, 'warning'
        mensaje = f"⚠️ {pct:.0f}% de horas semanales consumidas. Quedan {h_rest:.1f} horas."
    else:
        alerta_activa, nivel = False, 'normal'
        mensaje = f"{pct:.0f}% de avance. Quedan {h_rest:.1f} horas disponibles."

    return {
        'alertaActiva': alerta_activa,
        'porcentajeAvance': round(pct, 2),
        'horasPlanificadas': round(h_plan, 2),
        'horasEjecutadas': round(h_ejec, 2),
        'horasRestantes': round(h_rest, 2),
        'mensaje': mensaje,
        'nivel': nivel,
    }


def obtener_comparativa_dia(fecha_val: date) -> dict:
    sem = obtener_semana_por_fecha(fecha_val)
    if not sem:
        return {
            'fecha': fecha_val.isoformat(),
            'items': [],
            'totalPlanificado': 0.0,
            'totalEjecutado': 0.0,
            'diferencia': 0.0,
            'porcentajeAvance': 0.0,
        }

    diarias = (
        GhPlanificacionDiaria.query.join(GhPlanificacionActividad)
        .filter(
            GhPlanificacionActividad.semana_id == sem.id,
            GhPlanificacionDiaria.fecha == fecha_val,
        )
        .all()
    )
    ejecuciones = GhEjecucionActividad.query.filter_by(semana_id=sem.id, fecha=fecha_val).all()

    ejec_por_plan: dict[int, float] = {}
    ejec_obj_por_plan: dict[int, GhEjecucionActividad] = {}
    for ej in ejecuciones:
        if ej.planificacion_id:
            ejec_por_plan[ej.planificacion_id] = ejec_por_plan.get(ej.planificacion_id, 0.0) + float(ej.horas_reales or 0.0)
            ejec_obj_por_plan[ej.planificacion_id] = ej

    items = []
    planes_cubiertos = set()
    for pd in diarias:
        plan = pd.planificacion
        act = plan.actividad if plan else None
        prod_nom = (act.producto.nombre + ' - ') if (act and act.producto) else ''
        act_nom = prod_nom + (act.nombre if act else 'Actividad')
        h_plan = float(pd.horas_asignadas or 0.0)
        h_ejec = ejec_por_plan.get(pd.planificacion_id, 0.0)
        planes_cubiertos.add(pd.planificacion_id)
        items.append({
            'planificacionId': pd.planificacion_id,
            'actividad': act_nom,
            'bloque': (plan.bloque or plan.valvulas or '-') if plan else '-',
            'horasPlanificadas': round(h_plan, 2),
            'horasEjecutadas': round(h_ejec, 2),
            'diferencia': round(h_plan - h_ejec, 2),
            'porcentajeAvance': round((h_ejec / h_plan * 100.0) if h_plan > 0 else 0.0, 2),
        })

    # Ejecuciones sin plan diario
    for pid, h_ejec in ejec_por_plan.items():
        if pid in planes_cubiertos:
            continue
        ej = ejec_obj_por_plan[pid]
        plan = ej.planificacion
        act = ej.actividad or (plan.actividad if plan else None)
        prod_nom = (act.producto.nombre + ' - ') if (act and act.producto) else ''
        act_nom = prod_nom + (act.nombre if act else 'Actividad') + ' [SIN PLAN DIARIO]'
        items.append({
            'planificacionId': pid,
            'actividad': act_nom,
            'bloque': (plan.bloque or plan.valvulas or '-') if plan else '-',
            'horasPlanificadas': 0.0,
            'horasEjecutadas': round(h_ejec, 2),
            'diferencia': round(-h_ejec, 2),
            'porcentajeAvance': 0.0,
        })

    total_plan = sum(i['horasPlanificadas'] for i in items)
    total_ejec = sum(i['horasEjecutadas'] for i in items)
    return {
        'fecha': fecha_val.isoformat(),
        'items': items,
        'totalPlanificado': round(total_plan, 2),
        'totalEjecutado': round(total_ejec, 2),
        'diferencia': round(total_plan - total_ejec, 2),
        'porcentajeAvance': round((total_ejec / total_plan * 100.0) if total_plan > 0 else 0.0, 2),
    }


def obtener_comparativa_semana(codigo_aass: str) -> dict:
    sem = GhSemana.query.filter_by(codigo_aass=codigo_aass).first()
    if not sem:
        raise ValueError(f"Semana {codigo_aass} no encontrada")

    alerta = verificar_alerta(codigo_aass)
    dias = []
    f = sem.fecha_inicio
    idx = 0
    while f <= sem.fecha_fin and idx < 7:
        h_plan = float(
            db.session.query(func.coalesce(func.sum(GhPlanificacionDiaria.horas_asignadas), 0.0))
            .join(GhPlanificacionActividad)
            .filter(
                GhPlanificacionActividad.semana_id == sem.id,
                GhPlanificacionDiaria.fecha == f,
            )
            .scalar() or 0.0
        )
        h_ejec = float(
            db.session.query(func.coalesce(func.sum(GhEjecucionActividad.horas_reales), 0.0))
            .filter(
                GhEjecucionActividad.semana_id == sem.id,
                GhEjecucionActividad.fecha == f,
            )
            .scalar() or 0.0
        )
        dias.append({
            'fecha': f.isoformat(),
            'diaSemana': DIAS_SEMANA[f.weekday()],
            'horasPlanificadas': round(h_plan, 2),
            'horasEjecutadas': round(h_ejec, 2),
            'diferencia': round(h_plan - h_ejec, 2),
            'porcentajeAvance': round((h_ejec / h_plan * 100.0) if h_plan > 0 else 0.0, 2),
        })
        f += timedelta(days=1)
        idx += 1

    return {
        'codigoAass': sem.codigo_aass,
        'fechaInicio': sem.fecha_inicio.isoformat(),
        'fechaFin': sem.fecha_fin.isoformat(),
        'diasSemana': dias,
        'totalHorasPlanificadasSemana': alerta['horasPlanificadas'],
        'totalHorasEjecutadasSemana': alerta['horasEjecutadas'],
        'porcentajeAvanceSemana': alerta['porcentajeAvance'],
        'alertaActiva': alerta['alertaActiva'],
        'mensajeAlerta': alerta['mensaje'],
        'alerta': alerta,
    }


# ==================== IMPORTACIÓN CSV ====================

def _obtener_o_crear_unidad(codigo: str, nombre: str) -> GhUnidadMedida:
    u = GhUnidadMedida.query.filter_by(codigo=codigo).first()
    if not u:
        u = GhUnidadMedida(codigo=codigo, nombre=nombre, factor_a_horas=1)
        db.session.add(u)
        db.session.flush()
    return u


def sincronizar_productos_desde_erp() -> int:
    """
    Migra y sincroniza automáticamente todos los cultivos activos del ERP
    (catálogo `crops`, censo vivo `mrt_estado_cultivo_actual` y maestro de Cosechas)
    hacia `gh_productos` sin duplicar ni sobrescribir parámetros ya editados.
    """
    ignorar = {
        '', 'VACIO', 'PROD.NUEVOS', 'PROD NUEVOS', 'ERRADICADO', 'TOTAL',
        'NAN', 'PIV', 'SIN CULTIVO', 'SIN CLASIFICAR', 'DESCARTE', 'TUMBAR',
    }
    aliases = {
        'EUCALIPTOS': 'EUCALIPTO',
        'MOSTAZA CALIENTE': 'MOSTAZA',
        'VICIA-AVENA': 'VICIA',
    }
    densidades_erp: dict[str, float] = {'EUCALIPTO': 250.0}
    try:
        for r in db.session.execute(db.text("SELECT UPPER(TRIM(producto_maestro)), plantas_por_cama FROM dim_densidad_plantas WHERE producto_maestro IS NOT NULL")).fetchall():
            if r[0] and r[1]:
                densidades_erp[str(r[0]).strip().upper()] = float(r[1])
    except Exception:
        db.session.rollback()

    candidatos: set[str] = set()
    # 1. Tabla crops del ERP
    try:
        for r in db.session.execute(db.text("SELECT name FROM crops WHERE is_active = TRUE AND name IS NOT NULL")).fetchall():
            if r[0]:
                candidatos.add(str(r[0]).strip().upper())
    except Exception:
        db.session.rollback()

    # 2. Censo vivo mrt_estado_cultivo_actual
    try:
        for r in db.session.execute(db.text("SELECT DISTINCT producto_actual FROM mrt_estado_cultivo_actual WHERE producto_actual IS NOT NULL")).fetchall():
            if r[0]:
                candidatos.add(str(r[0]).strip().upper())
    except Exception:
        db.session.rollback()

    # 3. Maestro de productos de Cosechas
    try:
        from app.modules.cosechas.utils import cargar_maestro_productos
        for v in cargar_maestro_productos().values():
            if v:
                candidatos.add(str(v).strip().upper())
    except Exception:
        pass

    existentes = {p.codigo.upper(): p for p in GhProducto.query.all() if p.codigo}
    creados = 0
    for raw in sorted(candidatos):
        norm = aliases.get(raw, raw)
        if norm in ignorar:
            continue
        cod = generar_codigo(norm)
        if not cod or cod in existentes:
            continue
        dens = densidades_erp.get(norm) or DENSIDADES_DEFAULT.get(cod)
        tpm = TALLOS_POR_MALLA_DEFAULT.get(cod, 25)
        p = GhProducto(
            codigo=cod,
            nombre=norm.title(),
            densidad=dens,
            tallos_por_malla=tpm,
            activo=True,
        )
        db.session.add(p)
        existentes[cod] = p
        creados += 1

    if creados > 0:
        db.session.commit()
    return creados


def _obtener_o_crear_producto(codigo_upper: str) -> tuple[GhProducto, bool]:
    codigo = codigo_upper.strip().upper()
    p = GhProducto.query.filter_by(codigo=codigo).first()
    if p:
        return p, False
    nombre = codigo[0] + codigo[1:].lower() if len(codigo) > 1 else codigo
    p = GhProducto(
        codigo=codigo,
        nombre=nombre,
        densidad=DENSIDADES_DEFAULT.get(codigo),
        tallos_por_malla=TALLOS_POR_MALLA_DEFAULT.get(codigo, 25),
        activo=True,
    )
    db.session.add(p)
    db.session.flush()
    return p, True


def _cargar_mapa_unidades_rendimientos_csv() -> dict[str, str]:
    mapa = {}
    ruta = DATA_DIR / 'rendimientos.csv'
    if not ruta.exists():
        return mapa
    with open(ruta, 'r', encoding='utf-8-sig') as f:
        lines = f.read().splitlines()
    for line in lines[1:]:
        parts = [c.strip() for c in line.split(';')]
        if len(parts) >= 3 and parts[0] and parts[1]:
            key = normalizar_key(parts[0], parts[1])
            mapa[key] = parts[2].lower()
    return mapa


def importar_rendimientos_csv(ruta_archivo: str | None = None) -> dict:
    ruta = Path(ruta_archivo) if ruta_archivo else (DATA_DIR / 'rendimientos.csv')
    if not ruta.is_absolute():
        ruta = DATA_DIR / ruta
    if not ruta.exists():
        raise FileNotFoundError(f"Archivo no encontrado: {ruta.name}")

    u_camas = _obtener_o_crear_unidad('CAMAS_HORA', 'Camas por hora')
    u_mallas = _obtener_o_crear_unidad('MALLAS_HORA', 'Mallas por hora')
    u_pingos = _obtener_o_crear_unidad('PINGOS_HORA', 'Pingos por hora')

    prods_creados = acts_creadas = importados = actualizados = 0
    errores = []

    with open(ruta, 'r', encoding='utf-8-sig') as f:
        lines = f.read().splitlines()

    for i, raw in enumerate(lines[1:], start=2):
        line = raw.strip()
        if not line:
            continue
        parts = line.split(';')
        if len(parts) < 4:
            errores.append(f"Línea {i}: formato inválido")
            continue
        try:
            cultivo = parts[0].strip().upper()
            labor = parts[1].strip()
            unidad_orig = parts[2].strip().lower()
            rend_orig = float(parts[3].strip().replace(',', '.'))

            prod, prod_nuevo = _obtener_o_crear_producto(cultivo)
            if prod_nuevo:
                prods_creados += 1

            act_cod = f"{generar_codigo(labor)}_{cultivo}"
            act = GhActividad.query.filter_by(codigo=act_cod).first()
            if not act:
                act = GhActividad(codigo=act_cod, nombre=labor, producto_id=prod.id, activo=True)
                db.session.add(act)
                db.session.flush()
                acts_creadas += 1

            notas = None
            if unidad_orig in ('plantas/hora', 'semillas/hora'):
                dens = prod.densidad or DENSIDADES_DEFAULT.get(cultivo)
                if dens and dens > 0:
                    rend_norm = round(rend_orig / dens, 4)
                    u_final = u_camas
                    notas = f"Convertido de {rend_orig:.2f} {unidad_orig} (densidad: {dens:.0f})"
                else:
                    rend_norm = rend_orig
                    u_final = u_camas
                    notas = "Sin conversión - densidad no definida"
            elif unidad_orig == 'mallas/hora':
                rend_norm, u_final = rend_orig, u_mallas
            elif unidad_orig == 'pingos/hora':
                rend_norm, u_final = rend_orig, u_pingos
            else:
                rend_norm, u_final = rend_orig, u_camas

            rend = GhRendimiento.query.filter_by(producto_id=prod.id, actividad_id=act.id).first()
            if rend:
                rend.rendimiento = rend_norm
                rend.unidad_id = u_final.id
                rend.notas = notas
                rend.activo = True
                actualizados += 1
            else:
                rend = GhRendimiento(
                    producto_id=prod.id,
                    actividad_id=act.id,
                    unidad_id=u_final.id,
                    rendimiento=rend_norm,
                    notas=notas,
                    activo=True,
                )
                db.session.add(rend)
                db.session.flush()
                importados += 1
            propagar_rendimiento(rend)
        except Exception as ex:
            errores.append(f"Línea {i}: {ex}")

    db.session.commit()
    return {
        'productosCreados': prods_creados,
        'actividadesCreadas': acts_creadas,
        'rendimientosImportados': importados,
        'rendimientosActualizados': actualizados,
        'totalProcesados': importados + actualizados,
        'errores': errores,
    }


def importar_rendimientos_con_grupos(ruta_archivo: str | None = None) -> dict:
    ruta = Path(ruta_archivo) if ruta_archivo else (DATA_DIR / 'cons_rendimientos.csv')
    if not ruta.is_absolute():
        ruta = DATA_DIR / ruta
    if not ruta.exists():
        raise FileNotFoundError(f"Archivo no encontrado: {ruta.name}")

    unidades_map = _cargar_mapa_unidades_rendimientos_csv()
    u_camas = _obtener_o_crear_unidad('CAMAS_HORA', 'Camas por hora')
    u_plantas = _obtener_o_crear_unidad('PLANTAS_HORA', 'Plantas por hora')
    u_mallas = _obtener_o_crear_unidad('MALLAS_HORA', 'Mallas por hora')
    u_pingos = _obtener_o_crear_unidad('PINGOS_HORA', 'Pingos por hora')

    prods_creados = acts_creadas = importados = actualizados = omitidos = 0
    errores = []

    with open(ruta, 'r', encoding='utf-8-sig') as f:
        lines = f.read().splitlines()

    for i, raw in enumerate(lines[1:], start=2):
        line = raw.strip()
        if not line:
            continue
        parts = line.split(';')
        if len(parts) < 4:
            errores.append(f"Línea {i}: formato inválido")
            continue
        try:
            grupo = parts[0].strip().upper()
            prod_cod = parts[1].strip().upper()
            labor = parts[2].strip()
            rend_str = parts[3].strip().replace(',', '.')
            if not rend_str:
                omitidos += 1
                continue
            rend_val = float(rend_str)
            if rend_val <= 0:
                omitidos += 1
                continue

            prod, prod_nuevo = _obtener_o_crear_producto(prod_cod)
            if prod_nuevo:
                prods_creados += 1

            key = normalizar_key(prod_cod, labor)
            u_raw = unidades_map.get(key)
            if u_raw:
                if 'planta' in u_raw or 'semilla' in u_raw:
                    u_final = u_plantas
                elif 'malla' in u_raw:
                    u_final = u_mallas
                elif 'pingo' in u_raw:
                    u_final = u_pingos
                else:
                    u_final = u_camas
            else:
                if 'COSECHA' in grupo:
                    u_final = u_mallas
                else:
                    u_final = u_plantas if rend_val > 100 else u_camas

            act_cod = f"{generar_codigo(grupo)}_{generar_codigo(prod_cod)}_{generar_codigo(labor)}"
            act = GhActividad.query.filter_by(codigo=act_cod).first()
            if not act:
                act = GhActividad(
                    codigo=act_cod,
                    nombre=labor,
                    labor_madre=grupo,
                    producto_id=prod.id,
                    activo=True,
                )
                db.session.add(act)
                db.session.flush()
                acts_creadas += 1
            else:
                act.labor_madre = grupo
                act.producto_id = prod.id
                act.activo = True

            rend = GhRendimiento.query.filter_by(producto_id=prod.id, actividad_id=act.id).first()
            if rend:
                rend.grupo = grupo
                rend.rendimiento = rend_val
                rend.unidad_id = u_final.id
                rend.activo = True
                actualizados += 1
            else:
                rend = GhRendimiento(
                    grupo=grupo,
                    producto_id=prod.id,
                    actividad_id=act.id,
                    unidad_id=u_final.id,
                    rendimiento=rend_val,
                    activo=True,
                )
                db.session.add(rend)
                db.session.flush()
                importados += 1
            propagar_rendimiento(rend)
        except Exception as ex:
            errores.append(f"Línea {i}: {ex}")

    db.session.commit()
    return {
        'productosCreados': prods_creados,
        'actividadesCreadas': acts_creadas,
        'rendimientosImportados': importados,
        'rendimientosActualizados': actualizados,
        'omitidosSinRendimiento': omitidos,
        'totalProcesados': importados + actualizados,
        'errores': errores,
    }


def _inferir_area_codigo(cargo: str) -> str | None:
    c = (cargo or '').strip().upper()
    if not c:
        return None
    if c.startswith('PY_'):
        return c
    if 'COSECHA' in c:
        return 'PY_COSECHA'
    if 'SIEMBRA' in c:
        return 'PY_SIEMBRA'
    if 'DESBROT' in c:
        return 'PY_DESBROTE'
    if 'DESMALEZAD' in c:
        return 'PY_DESMALEZADO'
    if 'FUMIG' in c:
        return 'PY_FUMIGACION'
    if 'FERTIRRI' in c:
        return 'PY_FERTIRRIEGO'
    if 'RIEGO' in c:
        return 'PY_RIEGO'
    return 'PY_CULTIVO'


def importar_personal_csv(ruta_archivo: str | None = None) -> dict:
    ruta = Path(ruta_archivo) if ruta_archivo else (DATA_DIR / 'personal.csv')
    if not ruta.is_absolute():
        ruta = DATA_DIR / ruta
    if not ruta.exists():
        raise FileNotFoundError(f"Archivo no encontrado: {ruta.name}")

    creados = actualizados = 0
    errores = []
    with open(ruta, 'r', encoding='utf-8-sig') as f:
        lines = f.read().splitlines()

    for i, raw in enumerate(lines[1:], start=2):
        line = raw.strip()
        if not line:
            continue
        parts = [p.strip() for p in line.split(';')]
        if len(parts) < 3 or not parts[0]:
            errores.append(f"Línea {i}: formato inválido")
            continue
        try:
            cedula = parts[0]
            nombre = parts[1].upper()
            cargo = parts[2].upper()
            area_cod = _inferir_area_codigo(cargo)
            area = None
            if area_cod:
                area = GhArea.query.filter_by(codigo=area_cod).first()
                if not area:
                    area = GhArea(
                        codigo=area_cod,
                        nombre=area_cod.replace('PY_', '').replace('_', ' ').title(),
                        activo=True,
                    )
                    db.session.add(area)
                    db.session.flush()

            trab = GhTrabajador.query.filter_by(cedula=cedula).first()
            if trab:
                trab.nombre = nombre
                trab.cargo = cargo
                if area:
                    trab.area_id = area.id
                trab.activo = True
                actualizados += 1
            else:
                trab = GhTrabajador(
                    cedula=cedula,
                    nombre=nombre,
                    cargo=cargo,
                    area_id=area.id if area else None,
                    activo=True,
                )
                db.session.add(trab)
                creados += 1
        except Exception as ex:
            errores.append(f"Línea {i}: {ex}")

    db.session.commit()
    return {
        'creados': creados,
        'actualizados': actualizados,
        'errores': len(errores),
        'totalProcesados': creados + actualizados,
        'detallesErrores': errores,
    }


# ==================== INTEGRACIÓN NATIVA CON COSECHAS DEL ERP ====================

def obtener_cosechas_erp_semana(codigo_aass: str) -> dict:
    """Lee directamente los registros reales del módulo Cosechas de Dw_Florsani (sin Render/HTTP externo)."""
    from app.modules.cosechas.utils import cargar_maestro_productos, parse_semana_to_range
    from app.shared.models import RegistroCosecha

    maestro_raw = cargar_maestro_productos()
    maestro_up = {str(k).strip().upper(): str(v).strip().upper() for k, v in maestro_raw.items() if k}
    year, week_num, lunes, domingo = parse_semana_to_range(codigo_aass)
    registros = (
        RegistroCosecha.query.filter(
            func.date(RegistroCosecha.fecha) >= lunes,
            func.date(RegistroCosecha.fecha) <= domingo,
        )
        .order_by(RegistroCosecha.fecha.asc(), RegistroCosecha.hora.asc())
        .all()
    )

    known_prods = ('GYPSOPHILA', 'HYPERICUM', 'SOLIDAGO', 'VERONICA', 'SUNFLOWER', 'EUCALIPTO', 'LIMONIUM', 'ASTER', 'ACHILLEA', 'CRASPEDIA')
    datos = []
    totales_por_fecha_producto: dict[str, dict[str, dict]] = {}
    totales_semana_producto: dict[str, dict] = {}

    for r in registros:
        var_raw = str(r.variedad or '').strip()
        var_up = var_raw.upper()
        pm = maestro_up.get(var_up) or str(maestro_raw.get(var_raw) or '').strip().upper()
        if not pm:
            for kp in known_prods:
                if kp in var_up:
                    pm = kp
                    break
        if not pm:
            pm = 'SIN CLASIFICAR'

        f_date = r.fecha.date() if hasattr(r.fecha, 'date') else r.fecha
        f_iso = f_date.isoformat() if f_date else ''
        tallos_tot = int(r.total_tallos or 0)
        mallas_tot = int(r.mallas or 0)

        datos.append({
            'semana': codigo_aass,
            'producto_maestro': pm,
            'variedad': var_raw,
            'fecha': f_iso,
            'dia_semana': DIAS_SEMANA[f_date.weekday()] if f_date else '',
            'modulo': r.modulo,
            'hora_cosecha': r.hora.strftime('%H:%M:%S') if r.hora else '08:00:00',
            'tallos_por_malla': r.tallos,
            'mallas': mallas_tot,
            'total_tallos': tallos_tot,
            'responsable': r.responsable,
            'viaje': r.viaje,
        })

        if f_iso:
            day_map = totales_por_fecha_producto.setdefault(f_iso, {})
            d_acc = day_map.setdefault(pm, {'tallos': 0, 'mallas': 0, 'viajes': 0})
            d_acc['tallos'] += tallos_tot
            d_acc['mallas'] += mallas_tot
            d_acc['viajes'] += 1

        w_acc = totales_semana_producto.setdefault(pm, {'tallos': 0, 'mallas': 0, 'viajes': 0})
        w_acc['tallos'] += tallos_tot
        w_acc['mallas'] += mallas_tot
        w_acc['viajes'] += 1

    return {
        'semana': codigo_aass,
        'fuente': 'ERP_LOCAL',
        'rango': {'inicio': lunes.isoformat(), 'fin': domingo.isoformat()},
        'total_registros': len(datos),
        'totales_por_fecha_producto': totales_por_fecha_producto,
        'totales_semana_producto': totales_semana_producto,
        'datos': datos,
    }


# ==================== EXPORTACIÓN EXCEL RESUMEN ====================

def generar_excel_resumen(codigo_aass: str | None = None) -> tuple[io.BytesIO, str]:
    sem = None
    if codigo_aass:
        sem = GhSemana.query.filter_by(codigo_aass=codigo_aass).first()
    if not sem:
        sem = obtener_semana_actual() or GhSemana.query.order_by(GhSemana.codigo_aass.desc()).first()
    if not sem:
        raise ValueError("No hay semanas disponibles")

    ejecuciones = (
        GhEjecucionActividad.query.filter_by(semana_id=sem.id)
        .order_by(GhEjecucionActividad.fecha.asc(), GhEjecucionActividad.id.asc())
        .all()
    )

    wb = Workbook()
    ws = wb.active
    ws.title = 'Resumen Horas'

    headers = [
        'Semana', 'Grupo / Labor Madre', 'Producto', 'Actividad',
        'Bloque / Válvulas', 'Fecha', 'Día Semana', 'Horas Reales',
        'Unidades Reales', 'Rendimiento Real', 'Observación',
    ]
    header_fill = PatternFill(start_color='059669', end_color='059669', fill_type='solid')
    header_font = Font(bold=True, color='FFFFFF')

    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center', vertical='center')

    for ej in ejecuciones:
        act = ej.actividad or (ej.planificacion.actividad if ej.planificacion else None)
        prod = act.producto if act else None
        bloque = (ej.planificacion.bloque or ej.planificacion.valvulas or '-') if ej.planificacion else '-'
        ws.append([
            sem.codigo_aass,
            (act.labor_madre if act and act.labor_madre else 'GENERAL'),
            (prod.nombre if prod else 'General'),
            (act.nombre if act else 'Actividad'),
            bloque,
            ej.fecha.isoformat() if ej.fecha else '',
            DIAS_SEMANA[ej.fecha.weekday()] if ej.fecha else '',
            round(float(ej.horas_reales or 0.0), 2),
            round(float(ej.unidades_reales or 0.0), 2),
            round(float(ej.rendimiento_real or 0.0), 2),
            ej.observacion or '',
        ])

    for col in ws.columns:
        max_len = max(len(str(c.value or '')) for c in col)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 42)

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"resumen_horas_semana_{sem.codigo_aass}.xlsx"
    return buf, filename
