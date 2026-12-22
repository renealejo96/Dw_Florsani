import datetime
import math
import re
import unicodedata
from app.extensions import db
from app.shared.utils import get_local_now


def fecha_actual_local() -> datetime.date:
    return get_local_now().date()


def calcular_semana_comercial(fecha: datetime.date = None) -> str:
    """
    Calcula la semana del año en formato comercial YYWW (ej. 2026-11-10 -> '2646').
    """
    if not fecha:
        fecha = fecha_actual_local()
    if isinstance(fecha, datetime.datetime):
        fecha = fecha.date()
    iso_year, iso_week, _ = fecha.isocalendar()
    return f"{str(iso_year)[-2:]}{iso_week:02d}"


def slugify_text(value: str) -> str:
    value = unicodedata.normalize('NFKD', str(value or '')).encode('ascii', 'ignore').decode('ascii')
    value = re.sub(r'[^\w\s-]', '', value.lower())
    return re.sub(r'[-\s]+', '-', value).strip('-_')


class RecepcionProductoMaestro(db.Model):
    __tablename__ = 'recepcion_producto_maestro'

    id = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(120), unique=True, nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    creado_en = db.Column(db.DateTime, default=get_local_now)

    variedades = db.relationship(
        'RecepcionVariedadCatalogo',
        backref='producto_maestro',
        cascade='all, delete-orphan',
        lazy='select',
    )

    def __repr__(self):
        return f"<RecepcionProductoMaestro {self.nombre}>"


class RecepcionVariedadCatalogo(db.Model):
    __tablename__ = 'recepcion_variedad_catalogo'
    __table_args__ = (
        db.UniqueConstraint('producto_maestro_id', 'nombre', name='uq_recepcion_variedad_pm_nombre'),
    )

    id = db.Column(db.Integer, primary_key=True)
    producto_maestro_id = db.Column(
        db.Integer,
        db.ForeignKey('recepcion_producto_maestro.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    nombre = db.Column(db.String(120), nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    es_provisional = db.Column(db.Boolean, default=False, nullable=False)
    creado_en = db.Column(db.DateTime, default=get_local_now)

    def __repr__(self):
        return f"<RecepcionVariedadCatalogo {self.nombre}>"


class RecepcionVariedadAlias(db.Model):
    __tablename__ = 'recepcion_variedad_alias'

    id = db.Column(db.Integer, primary_key=True)
    alias_nombre = db.Column(db.String(140), unique=True, nullable=False)
    variedad_oficial_id = db.Column(
        db.Integer,
        db.ForeignKey('recepcion_variedad_catalogo.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    producto_maestro_nombre = db.Column(db.String(120), default='', nullable=False)
    variedad_oficial_nombre = db.Column(db.String(120), default='', nullable=False)
    creado_por = db.Column(db.String(120), default='', nullable=False)
    creado_en = db.Column(db.DateTime, default=get_local_now)

    variedad_oficial = db.relationship('RecepcionVariedadCatalogo', lazy='joined')

    def to_dict(self):
        return {
            'id': self.id,
            'alias_nombre': self.alias_nombre,
            'variedad_oficial_id': self.variedad_oficial_id,
            'variedad_oficial_nombre': self.variedad_oficial_nombre or (self.variedad_oficial.nombre if self.variedad_oficial else ''),
            'producto_maestro_nombre': self.producto_maestro_nombre,
            'creado_por': self.creado_por,
            'creado_en': self.creado_en.strftime('%Y-%m-%d %H:%M') if self.creado_en else '',
        }


class RecepcionParametroCatalogo(db.Model):
    __tablename__ = 'recepcion_parametro_catalogo'

    id = db.Column(db.Integer, primary_key=True)
    codigo = db.Column(db.String(60), unique=True, nullable=False)
    nombre = db.Column(db.String(140), nullable=False)
    nombre_corto = db.Column(db.String(60), nullable=False)
    descripcion = db.Column(db.String(280), default='', nullable=False)
    placeholder_obs = db.Column(
        db.String(180),
        default='Ej: Detalle de observación o % de incidencia...',
        nullable=False,
    )
    sugerencias_csv = db.Column(db.Text, default='', nullable=False)
    es_critico = db.Column(db.Boolean, default=False, nullable=False)
    orden = db.Column(db.Integer, default=10, nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)

    def obtener_sugerencias(self):
        if not self.sugerencias_csv:
            return []
        return [s.strip() for s in self.sugerencias_csv.split(',') if s.strip()]

    def to_dict(self):
        return {
            'id': self.id,
            'codigo': self.codigo,
            'nombre': self.nombre,
            'nombre_corto': self.nombre_corto,
            'descripcion': self.descripcion,
            'placeholder_obs': self.placeholder_obs,
            'sugerencias': self.obtener_sugerencias(),
            'es_critico': bool(self.es_critico),
            'orden': self.orden,
            'activo': bool(self.activo),
        }

    @classmethod
    def generar_codigo_unico(cls, nombre: str) -> str:
        base_slug = slugify_text(nombre).replace('-', '_')[:50] or 'parametro'
        slug = base_slug
        cnt = 1
        while cls.query.filter_by(codigo=slug).first() is not None:
            cnt += 1
            slug = f"{base_slug}_{cnt}"
        return slug


class RecepcionGuia(db.Model):
    __tablename__ = 'recepcion_guia'

    ESTADO_FLUJO_CHOICES = [
        ('EN_CONTEO', 'En Conteo (Paso 2)'),
        ('VALIDADO_DESCARGUE', 'Descargue Validado (Listo para Calidad)'),
        ('COMPLETADA', 'Calificación Completada'),
        ('CERRADA', 'Calificación Cerrada'),
        ('NO_CALIFICO', 'No Calificó (Envío de Complemento)'),
    ]

    id = db.Column(db.Integer, primary_key=True)
    codigo_guia = db.Column(db.String(60), unique=True, nullable=False)
    numero_factura = db.Column(db.String(140), default='', nullable=False)
    fecha_factura = db.Column(db.String(120), default='', nullable=False)
    fecha_recepcion = db.Column(db.Date, default=fecha_actual_local, nullable=False, index=True)
    semana = db.Column(db.String(10), default='', nullable=False, index=True)
    usuario_id = db.Column(db.Integer, db.ForeignKey('users.id', ondelete='SET NULL'), nullable=True)
    responsable = db.Column(db.String(120), nullable=False)
    responsable_descargue = db.Column(db.String(120), default='', nullable=False)
    producto_maestro = db.Column(db.String(120), nullable=False, index=True)
    modulo_destino = db.Column(db.String(60), default='', nullable=False)
    tiene_novedades_descargue = db.Column(db.Boolean, default=False, nullable=False)
    observaciones_descargue = db.Column(db.Text, default='', nullable=False)
    observaciones_generales = db.Column(db.Text, default='', nullable=False)
    estado_flujo = db.Column(db.String(25), default='COMPLETADA', nullable=False, index=True)

    # Totales consolidados de Primera Revisión
    total_variedades_evaluadas = db.Column(db.Integer, default=0, nullable=False)
    total_plantas_recibidas = db.Column(db.Integer, default=0, nullable=False)
    total_contenedores_recibidos = db.Column(db.Integer, default=0, nullable=False)
    total_contenedores_muestreados = db.Column(db.Integer, default=0, nullable=False)
    total_plantas_muestreadas = db.Column(db.Integer, default=0, nullable=False)

    # Calificaciones consolidadas por Producto Maestro (sobre 3.00 puntos y %)
    calificacion_producto_maestro = db.Column(db.Float, default=0.0, nullable=False)
    calificacion_ponderada_maestro = db.Column(db.Float, default=0.0, nullable=False)
    porcentaje_calidad_maestro = db.Column(db.Float, default=0.0, nullable=False)
    estado_calidad_maestro = db.Column(db.String(30), default='MUY_BUENO', nullable=False)
    alerta_empaque_critica = db.Column(db.Boolean, default=False, nullable=False)

    creado_en = db.Column(db.DateTime, default=get_local_now)

    variedades = db.relationship(
        'RecepcionEvaluacionVariedad',
        backref='recepcion',
        cascade='all, delete-orphan',
        order_by='RecepcionEvaluacionVariedad.id.asc()',
        lazy='select',
    )
    fotos = db.relationship(
        'RecepcionFotoEvidencia',
        backref='recepcion',
        cascade='all, delete-orphan',
        order_by='RecepcionFotoEvidencia.id.desc()',
        lazy='select',
    )

    def recalcular_consolidado(self):
        variedades = list(self.variedades)
        if not variedades:
            return

        if not self.semana:
            self.semana = calcular_semana_comercial(self.fecha_recepcion)
        self.total_variedades_evaluadas = len(variedades)
        self.total_plantas_recibidas = sum(v.plantas_recibidas for v in variedades)
        self.total_contenedores_recibidos = sum(v.contenedores_recibidos for v in variedades)
        self.total_contenedores_muestreados = sum(v.contenedores_a_revisar for v in variedades)
        self.total_plantas_muestreadas = sum(v.total_plantas_a_revisar for v in variedades)

        vars_con_planta = [v for v in variedades if (v.plantas_recibidas or 0) > 0]
        base_prom = vars_con_planta if vars_con_planta else variedades
        promedio_simple = sum(v.calificacion_variedad for v in base_prom) / len(base_prom)
        self.calificacion_producto_maestro = round(promedio_simple, 2)

        if self.total_plantas_recibidas > 0:
            suma_ponderada = sum(v.calificacion_variedad * v.plantas_recibidas for v in variedades)
            self.calificacion_ponderada_maestro = round(suma_ponderada / self.total_plantas_recibidas, 2)
            suma_pct_pond = sum(v.porcentaje_calidad * v.plantas_recibidas for v in variedades)
            self.porcentaje_calidad_maestro = round(suma_pct_pond / self.total_plantas_recibidas, 1)
        else:
            self.calificacion_ponderada_maestro = self.calificacion_producto_maestro
            self.porcentaje_calidad_maestro = round((self.calificacion_producto_maestro / 3.0) * 100.0, 1)

        self.alerta_empaque_critica = any(v.alerta_empaque for v in variedades)

        if self.calificacion_ponderada_maestro >= 2.60:
            self.estado_calidad_maestro = 'MUY_BUENO'
        elif self.calificacion_ponderada_maestro >= 1.85:
            self.estado_calidad_maestro = 'REGULAR'
        else:
            self.estado_calidad_maestro = 'MUY_MALO'


class RecepcionEvaluacionVariedad(db.Model):
    __tablename__ = 'recepcion_evaluacion_variedad'

    id = db.Column(db.Integer, primary_key=True)
    recepcion_id = db.Column(
        db.Integer,
        db.ForeignKey('recepcion_guia.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    variedad = db.Column(db.String(120), nullable=False, index=True)
    tipo_contenedor = db.Column(db.String(20), default='BANDEJA', nullable=False)

    plantas_factura = db.Column(db.Integer, default=0, nullable=False)
    contenedores_factura = db.Column(db.Integer, default=0, nullable=False)
    plantas_recibidas = db.Column(db.Integer, default=0, nullable=False)
    contenedores_recibidos = db.Column(db.Integer, default=0, nullable=False)
    detalle_lotes_json = db.Column(db.Text, default='[]', nullable=False)

    plantas_por_contenedor = db.Column(db.Float, default=0.0, nullable=False)
    muestreo_diez_porciento_exacto = db.Column(db.Float, default=0.0, nullable=False)
    contenedores_a_revisar = db.Column(db.Integer, default=1, nullable=False)
    plantas_por_contenedor_muestreo = db.Column(db.Integer, default=15, nullable=False)
    plantas_inicio = db.Column(db.Integer, default=5, nullable=False)
    plantas_medio = db.Column(db.Integer, default=5, nullable=False)
    plantas_final = db.Column(db.Integer, default=5, nullable=False)
    total_plantas_a_revisar = db.Column(db.Integer, default=15, nullable=False)

    suma_puntos = db.Column(db.Integer, default=33, nullable=False)
    maximo_puntos = db.Column(db.Integer, default=33, nullable=False)
    calificacion_variedad = db.Column(db.Float, default=3.0, nullable=False)
    porcentaje_calidad = db.Column(db.Float, default=100.0, nullable=False)
    estado_calidad = db.Column(db.String(30), default='MUY_BUENO', nullable=False)
    alerta_empaque = db.Column(db.Boolean, default=False, nullable=False)
    observacion_general_variedad = db.Column(db.Text, default='', nullable=False)

    parametros = db.relationship(
        'RecepcionCalificacionParametro',
        backref='evaluacion_variedad',
        cascade='all, delete-orphan',
        order_by='RecepcionCalificacionParametro.id.asc()',
        lazy='select',
    )

    def calcular_muestreo(self):
        if self.contenedores_recibidos > 0:
            self.plantas_por_contenedor = round(self.plantas_recibidas / self.contenedores_recibidos, 2)
            self.muestreo_diez_porciento_exacto = round(self.contenedores_recibidos * 0.10, 2)
            self.contenedores_a_revisar = max(1, math.ceil(self.contenedores_recibidos * 0.10))
            self.plantas_por_contenedor_muestreo = int(round(self.plantas_por_contenedor))
            self.total_plantas_a_revisar = int(round(self.contenedores_a_revisar * self.plantas_por_contenedor))
        else:
            self.plantas_por_contenedor = 0.0
            self.muestreo_diez_porciento_exacto = 0.0
            self.contenedores_a_revisar = 0
            self.plantas_por_contenedor_muestreo = 0
            self.total_plantas_a_revisar = 0

        self.plantas_inicio = 0
        self.plantas_medio = 0
        self.plantas_final = 0


class RecepcionCalificacionParametro(db.Model):
    __tablename__ = 'recepcion_calificacion_parametro'

    id = db.Column(db.Integer, primary_key=True)
    evaluacion_variedad_id = db.Column(
        db.Integer,
        db.ForeignKey('recepcion_evaluacion_variedad.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    codigo_parametro = db.Column(db.String(60), nullable=False)
    nombre_parametro = db.Column(db.String(140), nullable=False)
    puntaje = db.Column(db.SmallInteger, default=3, nullable=False)
    plantas_afectadas = db.Column(db.Integer, default=0, nullable=False)
    porcentaje_afectacion = db.Column(db.Float, default=0.0, nullable=False)
    foto_path = db.Column(db.String(255), default='', nullable=True)
    observacion = db.Column(db.Text, default='', nullable=False)

    @property
    def foto_url(self) -> str:
        if not self.foto_path:
            return ''
        clean = self.foto_path.lstrip('/')
        if clean.startswith('recepcion-planta/media/'):
            return '/' + clean
        return f"/recepcion-planta/media/{clean}"


class RecepcionFotoEvidencia(db.Model):
    __tablename__ = 'recepcion_foto_evidencia'

    id = db.Column(db.Integer, primary_key=True)
    recepcion_id = db.Column(
        db.Integer,
        db.ForeignKey('recepcion_guia.id', ondelete='CASCADE'),
        nullable=False,
        index=True,
    )
    variedad = db.Column(db.String(120), default='', nullable=False)
    tipo_foto = db.Column(db.String(20), default='CALIDAD', nullable=False)
    imagen_path = db.Column(db.String(255), default='', nullable=False)
    comentario = db.Column(db.String(240), default='', nullable=False)
    creado_en = db.Column(db.DateTime, default=get_local_now)

    @property
    def url(self) -> str:
        if not self.imagen_path:
            return ''
        clean = self.imagen_path.lstrip('/')
        if clean.startswith('recepcion-planta/media/'):
            return '/' + clean
        return f"/recepcion-planta/media/{clean}"

    def to_dict(self):
        return {
            'id': self.id,
            'variedad': self.variedad,
            'tipo_foto': self.tipo_foto,
            'url': self.url,
            'comentario': self.comentario,
            'creado_en': self.creado_en.strftime('%d/%m/%Y %H:%M') if self.creado_en else '',
        }


class RecepcionSemanaCerrada(db.Model):
    __tablename__ = 'recepcion_semana_cerrada'

    semana = db.Column(db.String(10), primary_key=True)
    cerrado_por = db.Column(db.String(120), default='', nullable=False)
    cerrado_en = db.Column(db.DateTime, default=get_local_now, nullable=False)


class RecepcionPerfilUsuario(db.Model):
    """
    Sub-rol operativo dentro del módulo de Recepción de Planta:
    - ADMIN: Administrador General con acceso a todo el módulo.
    - DESCARGUE: Personal de Descargue (Cargar Facturas + Descargue Físico + Reportes).
    - CALIDAD: Asegurador de Calidad (Calidad de Planta 1-2-3 + Reportes).
    """
    __tablename__ = 'recepcion_perfil_usuario'

    ROL_CHOICES = {
        'ADMIN': 'Administrador General',
        'DESCARGUE': 'Personal de Descargue',
        'CALIDAD': 'Asegurador de Calidad',
    }

    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(
        db.Integer,
        db.ForeignKey('users.id', ondelete='CASCADE'),
        unique=True,
        nullable=False,
    )
    rol = db.Column(db.String(20), default='CALIDAD', nullable=False)
