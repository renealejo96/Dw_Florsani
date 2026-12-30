from datetime import date, datetime
from app.extensions import db
from app.shared.utils import get_local_now


class GhArea(db.Model):
    __tablename__ = 'gh_areas'

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(100), unique=True, nullable=True, index=True)
    nombre = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.String(255), nullable=True)
    activo = db.Column(db.Boolean, default=True, nullable=False)

    def to_dict(self):
        return {
            'id': self.id,
            'codigo': self.codigo,
            'nombre': self.nombre,
            'descripcion': self.descripcion,
            'activo': self.activo,
        }


class GhProducto(db.Model):
    __tablename__ = 'gh_productos'

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(100), unique=True, nullable=True, index=True)
    nombre = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.String(255), nullable=True)
    densidad = db.Column(db.Float, nullable=True)
    tallos_por_malla = db.Column(db.Integer, nullable=True)
    activo = db.Column(db.Boolean, default=True, nullable=False)

    def to_dict(self):
        return {
            'id': self.id,
            'codigo': self.codigo,
            'nombre': self.nombre,
            'descripcion': self.descripcion,
            'densidad': self.densidad,
            'tallosPorMalla': self.tallos_por_malla,
            'activo': self.activo,
        }


class GhUnidadMedida(db.Model):
    __tablename__ = 'gh_unidades_medida'

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(100), unique=True, nullable=True, index=True)
    nombre = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.String(255), nullable=True)
    factor_a_horas = db.Column(db.Integer, default=1, nullable=False)
    tipo_conversion = db.Column(db.String(100), nullable=True)

    def to_dict(self):
        return {
            'id': self.id,
            'codigo': self.codigo,
            'nombre': self.nombre,
            'descripcion': self.descripcion,
            'factorAHoras': self.factor_a_horas,
            'tipoConversion': self.tipo_conversion,
        }


class GhActividad(db.Model):
    __tablename__ = 'gh_actividades'

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(180), unique=True, nullable=True, index=True)
    nombre = db.Column(db.String(200), nullable=False)
    labor_madre = db.Column(db.String(120), nullable=True, index=True)
    descripcion = db.Column(db.String(255), nullable=True)
    area_id = db.Column(db.Integer, db.ForeignKey('gh_areas.id'), nullable=True)
    producto_id = db.Column(db.Integer, db.ForeignKey('gh_productos.id'), nullable=True)
    requiere_bloque = db.Column(db.Boolean, default=True, nullable=False)
    requiere_pases = db.Column(db.Boolean, default=False, nullable=False)
    es_varios = db.Column(db.Boolean, default=False, nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)

    area = db.relationship('GhArea', lazy='joined')
    producto = db.relationship('GhProducto', lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'codigo': self.codigo,
            'nombre': self.nombre,
            'laborMadre': self.labor_madre,
            'descripcion': self.descripcion,
            'areaId': self.area_id,
            'area': self.area.to_dict() if self.area else None,
            'productoId': self.producto_id,
            'producto': self.producto.to_dict() if self.producto else None,
            'requiereBloque': self.requiere_bloque,
            'requierePases': self.requiere_pases,
            'esVarios': self.es_varios,
            'activo': self.activo,
        }


class GhRendimiento(db.Model):
    __tablename__ = 'gh_rendimientos'

    id = db.Column(db.Integer, primary_key=True)
    grupo = db.Column(db.String(120), nullable=True, index=True)
    producto_id = db.Column(db.Integer, db.ForeignKey('gh_productos.id'), nullable=True)
    actividad_id = db.Column(db.Integer, db.ForeignKey('gh_actividades.id'), nullable=True)
    unidad_id = db.Column(db.Integer, db.ForeignKey('gh_unidades_medida.id'), nullable=True)
    rendimiento = db.Column(db.Float, nullable=True)
    notas = db.Column(db.String(255), nullable=True)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    created_at = db.Column(db.DateTime, default=get_local_now)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    producto = db.relationship('GhProducto', lazy='joined')
    actividad = db.relationship('GhActividad', lazy='joined')
    unidad = db.relationship('GhUnidadMedida', lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'grupo': self.grupo,
            'productoId': self.producto_id,
            'producto': self.producto.to_dict() if self.producto else None,
            'actividadId': self.actividad_id,
            'actividad': self.actividad.to_dict() if self.actividad else None,
            'unidadId': self.unidad_id,
            'unidad': self.unidad.to_dict() if self.unidad else None,
            'rendimiento': self.rendimiento,
            'notas': self.notas,
            'activo': self.activo,
        }


class GhSemana(db.Model):
    __tablename__ = 'gh_semanas'

    id = db.Column(db.Integer, primary_key=True)
    codigo_aass = db.Column(db.String(20), unique=True, nullable=False, index=True)
    anio = db.Column(db.Integer, nullable=False)
    semana = db.Column(db.Integer, nullable=False)
    fecha_inicio = db.Column(db.Date, nullable=False)
    fecha_fin = db.Column(db.Date, nullable=False)
    estado = db.Column(db.String(30), default='FUTURA', nullable=False)  # FUTURA, PLANIFICACION, EN_EJECUCION, CERRADA
    planificacion_habilitada = db.Column(db.Boolean, default=False, nullable=False)
    planificacion_cerrada = db.Column(db.Boolean, default=False, nullable=False)

    def to_dict(self):
        return {
            'id': self.id,
            'codigoAass': self.codigo_aass,
            'anio': self.anio,
            'semana': self.semana,
            'fechaInicio': self.fecha_inicio.isoformat() if self.fecha_inicio else None,
            'fechaFin': self.fecha_fin.isoformat() if self.fecha_fin else None,
            'estado': self.estado,
            'planificacionHabilitada': self.planificacion_habilitada,
            'planificacionCerrada': self.planificacion_cerrada,
        }


class GhPlanificacionActividad(db.Model):
    __tablename__ = 'gh_planificacion_actividades'

    id = db.Column(db.Integer, primary_key=True)
    semana_id = db.Column(db.Integer, db.ForeignKey('gh_semanas.id'), nullable=False, index=True)
    actividad_id = db.Column(db.Integer, db.ForeignKey('gh_actividades.id'), nullable=False, index=True)
    bloque = db.Column(db.String(150), nullable=True)
    valvulas = db.Column(db.String(150), nullable=True)
    unidades_planificadas = db.Column(db.Float, default=0.0, nullable=True)
    rendimiento_usado = db.Column(db.Float, default=0.0, nullable=True)
    horas_calculadas = db.Column(db.Float, default=0.0, nullable=True)
    horas_ajustadas = db.Column(db.Float, nullable=True)
    horas_ejecutadas = db.Column(db.Float, default=0.0, nullable=False)
    unidades_ejecutadas = db.Column(db.Float, default=0.0, nullable=False)
    creado_por = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)

    semana = db.relationship('GhSemana', lazy='joined')
    actividad = db.relationship('GhActividad', lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'semanaId': self.semana_id,
            'semana': self.semana.to_dict() if self.semana else None,
            'actividadId': self.actividad_id,
            'actividad': self.actividad.to_dict() if self.actividad else None,
            'bloque': self.bloque,
            'valvulas': self.valvulas,
            'unidadesPlanificadas': self.unidades_planificadas,
            'rendimientoUsado': self.rendimiento_usado,
            'horasCalculadas': self.horas_calculadas,
            'horasAjustadas': self.horas_ajustadas,
            'horasEjecutadas': self.horas_ejecutadas or 0.0,
            'unidadesEjecutadas': self.unidades_ejecutadas or 0.0,
            'creadoPor': self.creado_por,
            'createdAt': self.created_at.isoformat() if self.created_at else None,
        }


class GhPlanificacionDiaria(db.Model):
    __tablename__ = 'gh_planificacion_diaria'
    __table_args__ = (
        db.UniqueConstraint('planificacion_id', 'fecha', name='uq_gh_plan_diaria_plan_fecha'),
    )

    id = db.Column(db.Integer, primary_key=True)
    planificacion_id = db.Column(db.Integer, db.ForeignKey('gh_planificacion_actividades.id', ondelete='CASCADE'), nullable=False, index=True)
    fecha = db.Column(db.Date, nullable=False, index=True)
    horas_asignadas = db.Column(db.Float, nullable=False, default=0.0)
    unidades_asignadas = db.Column(db.Float, nullable=True)
    observacion = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    planificacion = db.relationship('GhPlanificacionActividad', lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'planificacionId': self.planificacion_id,
            'planificacion': self.planificacion.to_dict() if self.planificacion else None,
            'fecha': self.fecha.isoformat() if self.fecha else None,
            'horasAsignadas': self.horas_asignadas,
            'unidadesAsignadas': self.unidades_asignadas,
            'observacion': self.observacion,
        }


class GhEjecucionActividad(db.Model):
    __tablename__ = 'gh_ejecucion_actividades'

    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.Date, nullable=False, index=True)
    planificacion_id = db.Column(db.Integer, db.ForeignKey('gh_planificacion_actividades.id', ondelete='SET NULL'), nullable=True, index=True)
    semana_id = db.Column(db.Integer, db.ForeignKey('gh_semanas.id'), nullable=True, index=True)
    actividad_id = db.Column(db.Integer, db.ForeignKey('gh_actividades.id'), nullable=True)
    horas_reales = db.Column(db.Float, default=0.0, nullable=False)
    unidades_reales = db.Column(db.Float, default=0.0, nullable=False)
    rendimiento_real = db.Column(db.Float, default=0.0, nullable=True)
    observacion = db.Column(db.Text, nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)

    planificacion = db.relationship('GhPlanificacionActividad', lazy='joined')
    semana = db.relationship('GhSemana', lazy='joined')
    actividad = db.relationship('GhActividad', lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'fecha': self.fecha.isoformat() if self.fecha else None,
            'planificacionId': self.planificacion_id,
            'planificacion': self.planificacion.to_dict() if self.planificacion else None,
            'semanaId': self.semana_id,
            'semana': self.semana.to_dict() if self.semana else None,
            'actividadId': self.actividad_id,
            'actividad': self.actividad.to_dict() if self.actividad else None,
            'horasReales': self.horas_reales,
            'unidadesReales': self.unidades_reales,
            'rendimientoReal': self.rendimiento_real,
            'observacion': self.observacion,
            'createdAt': self.created_at.isoformat() if self.created_at else None,
        }


class GhTrabajador(db.Model):
    __tablename__ = 'gh_trabajadores'

    id = db.Column(db.Integer, primary_key=True)
    cedula = db.Column(db.String(50), unique=True, nullable=False, index=True)
    nombre = db.Column(db.String(200), nullable=False)
    cargo = db.Column(db.String(150), nullable=True)
    area_id = db.Column(db.Integer, db.ForeignKey('gh_areas.id'), nullable=True)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    fecha_ingreso = db.Column(db.Date, nullable=True)
    fecha_baja = db.Column(db.Date, nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    area = db.relationship('GhArea', lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'cedula': self.cedula,
            'nombre': self.nombre,
            'cargo': self.cargo,
            'areaId': self.area_id,
            'area': self.area.to_dict() if self.area else None,
            'activo': self.activo,
            'fechaIngreso': self.fecha_ingreso.isoformat() if self.fecha_ingreso else None,
            'fechaBaja': self.fecha_baja.isoformat() if self.fecha_baja else None,
        }


class GhAsignacionPersonal(db.Model):
    __tablename__ = 'gh_asignacion_personal'

    id = db.Column(db.Integer, primary_key=True)
    fecha = db.Column(db.Date, nullable=False, index=True)
    trabajador_id = db.Column(db.Integer, db.ForeignKey('gh_trabajadores.id'), nullable=False)
    bloque_nombre = db.Column(db.String(100), nullable=True)
    actividad_planificada_id = db.Column(db.Integer, db.ForeignKey('gh_actividades.id'), nullable=True)
    actividad_real_id = db.Column(db.Integer, db.ForeignKey('gh_actividades.id'), nullable=True)
    horas = db.Column(db.Float, default=0.0, nullable=False)
    supervisor_id = db.Column(db.Integer, nullable=True)
    observacion = db.Column(db.Text, nullable=True)

    trabajador = db.relationship('GhTrabajador', lazy='joined')
    actividad_planificada = db.relationship('GhActividad', foreign_keys=[actividad_planificada_id], lazy='joined')
    actividad_real = db.relationship('GhActividad', foreign_keys=[actividad_real_id], lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'fecha': self.fecha.isoformat() if self.fecha else None,
            'trabajadorId': self.trabajador_id,
            'trabajador': self.trabajador.to_dict() if self.trabajador else None,
            'bloque': self.bloque_nombre,
            'actividadPlanificadaId': self.actividad_planificada_id,
            'actividadPlanificada': self.actividad_planificada.to_dict() if self.actividad_planificada else None,
            'actividadRealId': self.actividad_real_id,
            'actividadReal': self.actividad_real.to_dict() if self.actividad_real else None,
            'horas': self.horas,
            'supervisorId': self.supervisor_id,
            'observacion': self.observacion,
        }
