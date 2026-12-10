from datetime import datetime
from app.extensions import db


class SueloIdealConductividad(db.Model):
    __tablename__ = 'suelo_ideal_conductividad'

    id = db.Column(db.Integer, primary_key=True)
    producto_maestro = db.Column(db.String(100), nullable=False, index=True)
    variedad = db.Column(db.String(120), nullable=True)
    tipo_muestra = db.Column(db.String(30), nullable=False, default='TODOS')
    edad_min = db.Column(db.Integer, nullable=True)
    edad_max = db.Column(db.Integer, nullable=True)
    ce_min = db.Column(db.Float, nullable=True)
    ce_max = db.Column(db.Float, nullable=True)
    ph_min = db.Column(db.Float, nullable=True)
    ph_max = db.Column(db.Float, nullable=True)
    nho2_min = db.Column(db.Float, nullable=True)
    nho2_max = db.Column(db.Float, nullable=True)
    nho3_min = db.Column(db.Float, nullable=True)
    nho3_max = db.Column(db.Float, nullable=True)
    observaciones = db.Column(db.Text, nullable=True)
    activo = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'producto_maestro': self.producto_maestro,
            'variedad': self.variedad or '',
            'tipo_muestra': self.tipo_muestra,
            'edad_min': self.edad_min,
            'edad_max': self.edad_max,
            'ce_min': self.ce_min,
            'ce_max': self.ce_max,
            'ph_min': self.ph_min,
            'ph_max': self.ph_max,
            'nho2_min': self.nho2_min,
            'nho2_max': self.nho2_max,
            'nho3_min': self.nho3_min,
            'nho3_max': self.nho3_max,
            'observaciones': self.observaciones or '',
            'activo': self.activo,
        }


class SueloLecturaConductividad(db.Model):
    __tablename__ = 'suelo_lectura_conductividad'

    id = db.Column(db.Integer, primary_key=True)
    id_finca = db.Column(db.Integer, nullable=False, default=1)
    fecha = db.Column(db.Date, nullable=False)
    semana = db.Column(db.String(10), nullable=False, index=True)
    anio = db.Column(db.Integer, nullable=False)
    semana_num = db.Column(db.Integer, nullable=False)
    codigo_bloque = db.Column(db.String(40), nullable=False, index=True)
    zona = db.Column(db.String(80), nullable=False, default='')
    producto_maestro = db.Column(db.String(100), nullable=False, index=True)
    variedad = db.Column(db.String(120), nullable=False, default='')
    edad_semanas = db.Column(db.Integer, nullable=True, index=True)
    tipo_muestra = db.Column(db.String(30), nullable=False, default='SONDA')
    punto_muestreo = db.Column(db.String(60), nullable=True)
    ce = db.Column(db.Float, nullable=True)
    ce_inicio = db.Column(db.Float, nullable=True)
    ce_medio = db.Column(db.Float, nullable=True)
    ce_final = db.Column(db.Float, nullable=True)
    ph = db.Column(db.Float, nullable=True)
    ph_inicio = db.Column(db.Float, nullable=True)
    ph_medio = db.Column(db.Float, nullable=True)
    ph_final = db.Column(db.Float, nullable=True)
    nho2 = db.Column(db.Float, nullable=True)
    nho3 = db.Column(db.Float, nullable=True)
    aforo = db.Column(db.Float, nullable=True)
    aforo_inicio = db.Column(db.Float, nullable=True)
    aforo_medio = db.Column(db.Float, nullable=True)
    aforo_final = db.Column(db.Float, nullable=True)
    tipo_gotero = db.Column(db.String(40), nullable=True)
    tiempo_riego_min = db.Column(db.Integer, nullable=True)
    foto_path = db.Column(db.String(300), nullable=True)
    observaciones = db.Column(db.Text, nullable=True)
    responsable = db.Column(db.String(120), nullable=False, default='')
    user_id = db.Column(db.Integer, nullable=True)
    origen = db.Column(db.String(30), nullable=False, default='CAMPO')
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'id_finca': self.id_finca,
            'fecha': self.fecha.isoformat() if self.fecha else '',
            'semana': self.semana,
            'anio': self.anio,
            'semana_num': self.semana_num,
            'codigo_bloque': self.codigo_bloque,
            'zona': self.zona or '',
            'producto_maestro': self.producto_maestro,
            'variedad': self.variedad or '',
            'edad_semanas': self.edad_semanas,
            'tipo_muestra': self.tipo_muestra,
            'punto_muestreo': self.punto_muestreo or '',
            'ce': self.ce,
            'ce_inicio': self.ce_inicio,
            'ce_medio': self.ce_medio,
            'ce_final': self.ce_final,
            'ph': self.ph,
            'ph_inicio': self.ph_inicio,
            'ph_medio': self.ph_medio,
            'ph_final': self.ph_final,
            'nho2': self.nho2,
            'nho3': self.nho3,
            'aforo': self.aforo,
            'aforo_inicio': self.aforo_inicio,
            'aforo_medio': self.aforo_medio,
            'aforo_final': self.aforo_final,
            'tipo_gotero': self.tipo_gotero or '',
            'tiempo_riego_min': self.tiempo_riego_min,
            'foto_path': self.foto_path or '',
            'foto_url': f'/suelo-riego/media/{self.foto_path}' if self.foto_path else '',
            'observaciones': self.observaciones or '',
            'responsable': self.responsable or '',
            'user_id': self.user_id,
            'origen': self.origen or 'CAMPO',
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
        }


class SueloIdealTensiometro(db.Model):
    __tablename__ = 'suelo_ideal_tensiometro'

    id = db.Column(db.Integer, primary_key=True)
    profundidad_cm = db.Column(db.Integer, nullable=False, unique=True)
    etiqueta = db.Column(db.String(40), nullable=False)
    tension_min = db.Column(db.Float, nullable=False)
    tension_max = db.Column(db.Float, nullable=False)
    activo = db.Column(db.Boolean, nullable=False, default=True)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'profundidad_cm': self.profundidad_cm,
            'etiqueta': self.etiqueta,
            'tension_min': self.tension_min,
            'tension_max': self.tension_max,
            'activo': self.activo,
        }


class SueloLecturaTensiometro(db.Model):
    __tablename__ = 'suelo_lectura_tensiometro'

    id = db.Column(db.Integer, primary_key=True)
    id_finca = db.Column(db.Integer, nullable=False, default=1)
    fecha = db.Column(db.Date, nullable=False)
    semana = db.Column(db.String(10), nullable=False, index=True)
    anio = db.Column(db.Integer, nullable=False)
    semana_num = db.Column(db.Integer, nullable=False)
    codigo_bloque = db.Column(db.String(40), nullable=False, index=True)
    zona = db.Column(db.String(80), nullable=False, default='')
    producto_maestro = db.Column(db.String(100), nullable=False, index=True)
    variedad = db.Column(db.String(120), nullable=False, default='')
    edad_semanas = db.Column(db.Integer, nullable=True)
    profundidad_cm = db.Column(db.Integer, nullable=False, default=15)
    ubicacion_punto = db.Column(db.String(60), nullable=True)
    tension_kpa = db.Column(db.Float, nullable=False)
    estado_humedad = db.Column(db.String(30), nullable=True)
    dpv_kpa = db.Column(db.Float, nullable=True)
    precipitacion_mm = db.Column(db.Float, nullable=True)
    foto_path = db.Column(db.String(300), nullable=True)
    observaciones = db.Column(db.Text, nullable=True)
    responsable = db.Column(db.String(120), nullable=False, default='')
    user_id = db.Column(db.Integer, nullable=True)
    origen = db.Column(db.String(30), nullable=False, default='CAMPO')
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'id_finca': self.id_finca,
            'fecha': self.fecha.isoformat() if self.fecha else '',
            'semana': self.semana,
            'anio': self.anio,
            'semana_num': self.semana_num,
            'codigo_bloque': self.codigo_bloque,
            'zona': self.zona or '',
            'producto_maestro': self.producto_maestro,
            'variedad': self.variedad or '',
            'edad_semanas': self.edad_semanas,
            'profundidad_cm': self.profundidad_cm,
            'ubicacion_punto': self.ubicacion_punto or '',
            'tension_kpa': self.tension_kpa,
            'estado_humedad': self.estado_humedad or '',
            'dpv_kpa': round(float(self.dpv_kpa), 3) if self.dpv_kpa is not None else None,
            'precipitacion_mm': round(float(self.precipitacion_mm), 2) if self.precipitacion_mm is not None else None,
            'foto_path': self.foto_path or '',
            'foto_url': f'/suelo-riego/media/{self.foto_path}' if self.foto_path else '',
            'observaciones': self.observaciones or '',
            'responsable': self.responsable or '',
            'user_id': self.user_id,
            'origen': self.origen or 'CAMPO',
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
        }


class SueloHojaEvidencia(db.Model):
    __tablename__ = 'suelo_hoja_evidencia'

    id = db.Column(db.Integer, primary_key=True)
    id_finca = db.Column(db.Integer, nullable=False, default=1)
    fecha = db.Column(db.Date, nullable=False)
    semana = db.Column(db.String(10), nullable=False, index=True)
    tipo_muestra = db.Column(db.String(30), nullable=False, default='SONDA')
    zona = db.Column(db.String(80), nullable=False, default='')
    bloques_ref = db.Column(db.String(200), nullable=False, default='')
    observaciones = db.Column(db.Text, nullable=True)
    foto_path = db.Column(db.String(300), nullable=False)
    responsable = db.Column(db.String(120), nullable=False, default='')
    user_id = db.Column(db.Integer, nullable=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'id_finca': self.id_finca,
            'fecha': self.fecha.isoformat() if self.fecha else '',
            'semana': self.semana,
            'tipo_muestra': self.tipo_muestra or 'SONDA',
            'zona': self.zona or '',
            'bloques_ref': self.bloques_ref or '',
            'observaciones': self.observaciones or '',
            'foto_path': self.foto_path or '',
            'foto_url': f'/suelo-riego/media/{self.foto_path}' if self.foto_path else '',
            'responsable': self.responsable or '',
            'user_id': self.user_id,
            'created_at': self.created_at.strftime('%Y-%m-%d %H:%M') if self.created_at else '',
        }
