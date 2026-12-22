from app.extensions import db
from app.shared.utils import get_local_now


DEFAULT_REGLAS_LUCES = [
    # (producto_maestro, actividad, semana_ingreso, semanas_duracion_luz, requiere_altura, alt_min, alt_max, salida_criterio_agronomo)
    ('SOLIDAGO', 'SIEMBRA', 3, 9, False, None, None, False),
    ('SOLIDAGO', 'PODA', 1, 8, False, None, None, False),
    ('HYPERICUM', 'SIEMBRA', 10, 7, True, 35.0, 45.0, False),
    ('HYPERICUM', 'PODA', 8, 7, True, 35.0, 45.0, False),
    ('GYPSOPHILA', 'SIEMBRA', 5, 6, False, None, None, False),
    ('GYPSOPHILA', 'PODA', 4, 6, False, None, None, False),
    ('ASTER', 'SIEMBRA', 2, None, False, None, None, True),
    ('ASTER', 'PODA', 2, None, False, None, None, True),
    ('VERONICA', 'SIEMBRA', 5, 5, False, None, None, True),
    ('VERONICA', 'PODA', 5, 5, False, None, None, True),
]

DEFAULT_ALTURAS_HYPERICUM = [
    ('HYPERICUM', 'MAGICAL MAJESTIC PINK', 35.0, 40.0),
    ('HYPERICUM', 'MAGICAL RENATA GREEN', 40.0, 45.0),
    ('HYPERICUM', 'MAGICAL CHERRY', 35.0, 45.0),
    ('HYPERICUM', 'MAGICAL RED WINE', 35.0, 45.0),
    ('HYPERICUM', 'MAGICAL ROYAL PRINCESS', 35.0, 45.0),
    ('HYPERICUM', 'MAGICAL SNOW PRINCE', 35.0, 45.0),
    ('HYPERICUM', 'MAGICAL TRIUMPH', 35.0, 45.0),
    ('HYPERICUM', 'H21-117-1', 35.0, 45.0),
    ('HYPERICUM', 'H21-67-3', 35.0, 45.0),
    ('HYPERICUM', 'H21-68-7', 35.0, 45.0),
    ('HYPERICUM', '150010-003', 35.0, 45.0),
]


class LucesConfigRegla(db.Model):
    __tablename__ = 'luces_config_regla'

    id = db.Column(db.Integer, primary_key=True)
    producto_maestro = db.Column(db.String(60), nullable=False)
    actividad = db.Column(db.String(20), nullable=False)  # SIEMBRA | PODA
    semana_ingreso = db.Column(db.Integer, nullable=False)
    semanas_duracion_luz = db.Column(db.Integer, nullable=True)  # None = salida libre por criterio del agrónomo
    requiere_altura = db.Column(db.Boolean, default=False, nullable=False)
    altura_min_cm = db.Column(db.Float, nullable=True)
    altura_max_cm = db.Column(db.Float, nullable=True)
    salida_criterio_agronomo = db.Column(db.Boolean, default=False, nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    __table_args__ = (
        db.UniqueConstraint('producto_maestro', 'actividad', name='uq_luces_regla_prod_act'),
    )

    def to_dict(self):
        return {
            'id': self.id,
            'producto_maestro': self.producto_maestro,
            'actividad': self.actividad,
            'semana_ingreso': int(self.semana_ingreso),
            'semanas_duracion_luz': int(self.semanas_duracion_luz) if self.semanas_duracion_luz is not None else None,
            'requiere_altura': bool(self.requiere_altura),
            'altura_min_cm': float(self.altura_min_cm) if self.altura_min_cm is not None else None,
            'altura_max_cm': float(self.altura_max_cm) if self.altura_max_cm is not None else None,
            'salida_criterio_agronomo': bool(self.salida_criterio_agronomo),
            'activo': bool(self.activo),
        }


class LucesConfigAlturaVariedad(db.Model):
    __tablename__ = 'luces_config_altura_variedad'

    id = db.Column(db.Integer, primary_key=True)
    producto_maestro = db.Column(db.String(60), nullable=False, default='HYPERICUM')
    variedad = db.Column(db.String(100), nullable=False)
    altura_min_cm = db.Column(db.Float, nullable=False)
    altura_max_cm = db.Column(db.Float, nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    __table_args__ = (
        db.UniqueConstraint('producto_maestro', 'variedad', name='uq_luces_altura_prod_var'),
    )

    def to_dict(self):
        return {
            'id': self.id,
            'producto_maestro': self.producto_maestro,
            'variedad': self.variedad,
            'altura_min_cm': float(self.altura_min_cm),
            'altura_max_cm': float(self.altura_max_cm),
            'activo': bool(self.activo),
        }


class LucesCicloSegmento(db.Model):
    __tablename__ = 'luces_ciclo_segmento'

    id = db.Column(db.BigInteger, primary_key=True)
    id_finca = db.Column(db.Integer, default=1, nullable=False)
    segmento_key = db.Column(db.String(220), nullable=False, unique=True, index=True)
    zona = db.Column(db.String(60), nullable=False)
    bloque = db.Column(db.String(30), nullable=False, index=True)
    cama_inicio = db.Column(db.Integer, nullable=False)
    cama_fin = db.Column(db.Integer, nullable=False)
    rango_camas = db.Column(db.String(60), nullable=False)
    cantidad_camas = db.Column(db.Integer, default=1, nullable=False)
    camas_estandar = db.Column(db.Float, default=0.0, nullable=False)
    producto_maestro = db.Column(db.String(60), nullable=False, index=True)
    variedad = db.Column(db.String(100), nullable=True)
    actividad = db.Column(db.String(20), nullable=False)  # SIEMBRA | PODA
    semana_evento_origen = db.Column(db.String(10), nullable=False)  # YYWW
    semana_siembra = db.Column(db.String(10), nullable=True)  # YYWW
    semana_poda = db.Column(db.String(10), nullable=True)  # YYWW

    # Estado del ciclo de luz:
    # PENDIENTE_INGRESO | RETRASADO_INGRESO | CON_LUZ | PENDIENTE_SALIDA | CERRADO
    estado = db.Column(db.String(30), default='PENDIENTE_INGRESO', nullable=False, index=True)

    semana_ingreso_programada = db.Column(db.String(10), nullable=False)  # YYWW
    semana_ingreso_real = db.Column(db.String(10), nullable=True)
    fecha_ingreso_real = db.Column(db.Date, nullable=True)
    altura_ingreso_cm = db.Column(db.Float, nullable=True)
    semanas_retraso_ingreso = db.Column(db.Integer, default=0, nullable=False)

    semana_salida_programada = db.Column(db.String(10), nullable=True)  # YYWW o None (Aster/Verónica)
    semanas_extension_salida = db.Column(db.Integer, default=0, nullable=False)
    semana_salida_real = db.Column(db.String(10), nullable=True)
    fecha_salida_real = db.Column(db.Date, nullable=True)
    altura_salida_cm = db.Column(db.Float, nullable=True)

    observaciones = db.Column(db.Text, nullable=True)
    usuario_registro = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    def to_dict(self):
        return {
            'id': int(self.id),
            'segmento_key': self.segmento_key,
            'zona': self.zona,
            'bloque': self.bloque,
            'cama_inicio': int(self.cama_inicio),
            'cama_fin': int(self.cama_fin),
            'rango_camas': self.rango_camas,
            'cantidad_camas': int(self.cantidad_camas or 0),
            'camas_estandar': round(float(self.camas_estandar or 0.0), 2),
            'producto_maestro': self.producto_maestro,
            'variedad': self.variedad or '',
            'actividad': self.actividad,
            'semana_evento_origen': self.semana_evento_origen,
            'semana_siembra': self.semana_siembra or '',
            'semana_poda': self.semana_poda or '',
            'estado': self.estado,
            'semana_ingreso_programada': self.semana_ingreso_programada,
            'semana_ingreso_real': self.semana_ingreso_real,
            'fecha_ingreso_real': self.fecha_ingreso_real.isoformat() if self.fecha_ingreso_real else None,
            'altura_ingreso_cm': self.altura_ingreso_cm,
            'semanas_retraso_ingreso': int(self.semanas_retraso_ingreso or 0),
            'semana_salida_programada': self.semana_salida_programada,
            'semanas_extension_salida': int(self.semanas_extension_salida or 0),
            'semana_salida_real': self.semana_salida_real,
            'fecha_salida_real': self.fecha_salida_real.isoformat() if self.fecha_salida_real else None,
            'altura_salida_cm': self.altura_salida_cm,
            'observaciones': self.observaciones or '',
            'usuario_registro': self.usuario_registro or '',
        }


class LucesRevisionNocturna(db.Model):
    __tablename__ = 'luces_revision_nocturna'

    id = db.Column(db.BigInteger, primary_key=True)
    id_finca = db.Column(db.Integer, default=1, nullable=False)
    fecha = db.Column(db.Date, nullable=False, index=True)
    semana = db.Column(db.String(10), nullable=False, index=True)
    zona = db.Column(db.String(60), nullable=False, index=True)
    bloque = db.Column(db.String(30), nullable=False, index=True)
    segmento_key = db.Column(db.String(220), nullable=False, default='')
    rango_camas = db.Column(db.String(60), nullable=True)
    producto_maestro = db.Column(db.String(60), nullable=True)
    variedad = db.Column(db.String(100), nullable=True)
    # ENCENDIDA_OK | LAMPARAS_MENOS | BLOQUE_APAGADO
    estado_luz = db.Column(db.String(25), default='ENCENDIDA_OK', nullable=False)
    lamparas_menos = db.Column(db.Integer, default=0, nullable=False)
    observaciones = db.Column(db.Text, nullable=True)
    responsable = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    __table_args__ = (
        db.UniqueConstraint('fecha', 'bloque', 'segmento_key', name='uq_luces_rev_fecha_bloque_seg'),
    )

    def to_dict(self):
        return {
            'id': int(self.id),
            'fecha': self.fecha.isoformat() if self.fecha else None,
            'semana': self.semana,
            'zona': self.zona,
            'bloque': self.bloque,
            'segmento_key': self.segmento_key or '',
            'rango_camas': self.rango_camas or '',
            'producto_maestro': self.producto_maestro or '',
            'variedad': self.variedad or '',
            'estado_luz': self.estado_luz,
            'lamparas_menos': int(self.lamparas_menos or 0),
            'observaciones': self.observaciones or '',
            'responsable': self.responsable or '',
        }
