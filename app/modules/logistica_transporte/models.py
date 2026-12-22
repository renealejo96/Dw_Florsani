from app.extensions import db
from app.shared.utils import get_local_now


TIPOS_MATERIAL = [
    {
        'codigo': 'DESECHO_RALEOS',
        'label': 'Desecho de Raleos',
        'icono': '🌿',
        'color': '#16a34a',
    },
    {
        'codigo': 'DESECHO_DESBROTE',
        'label': 'Desecho Desbrote',
        'icono': '🌱',
        'color': '#0284c7',
    },
    {
        'codigo': 'DESECHOS_PODA',
        'label': 'Desechos de Poda',
        'icono': '✂️',
        'color': '#d97706',
    },
]
TIPOS_MATERIAL_MAP = {m['codigo']: m for m in TIPOS_MATERIAL}


class LogisticaCarretaCapacidad(db.Model):
    __tablename__ = 'logistica_carreta_capacidad'

    id = db.Column(db.Integer, primary_key=True)
    carreta = db.Column(db.String(15), nullable=False)
    capacidad = db.Column(db.String(10), nullable=False)
    alto_m = db.Column(db.Numeric(8, 3), nullable=False)
    largo_m = db.Column(db.Numeric(8, 3), nullable=False)
    ancho_m = db.Column(db.Numeric(8, 3), nullable=False)
    volumen_m3 = db.Column(db.Numeric(10, 4), nullable=False)
    activo = db.Column(db.Boolean, default=True, nullable=False)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    def to_dict(self):
        return {
            'id': self.id,
            'carreta': self.carreta,
            'capacidad': self.capacidad,
            'alto_m': float(self.alto_m),
            'largo_m': float(self.largo_m),
            'ancho_m': float(self.ancho_m),
            'volumen_m3': round(float(self.volumen_m3), 4),
            'activo': bool(self.activo),
        }


class LogisticaViaje(db.Model):
    __tablename__ = 'logistica_viaje'

    id = db.Column(db.BigInteger, primary_key=True)
    id_finca = db.Column(db.Integer, default=1, nullable=False)
    fecha = db.Column(db.Date, nullable=False)
    hora = db.Column(db.Time, nullable=True)
    semana = db.Column(db.String(10), nullable=False)
    anio = db.Column(db.Integer, nullable=False)
    semana_num = db.Column(db.Integer, nullable=False)
    carreta = db.Column(db.String(15), nullable=False)
    capacidad = db.Column(db.String(10), nullable=False)
    alto_m = db.Column(db.Numeric(8, 3), nullable=False)
    largo_m = db.Column(db.Numeric(8, 3), nullable=False)
    ancho_m = db.Column(db.Numeric(8, 3), nullable=False)
    volumen_m3 = db.Column(db.Numeric(10, 4), nullable=False)
    tipo_material = db.Column(db.String(150), nullable=False)
    tractorista_user_id = db.Column(db.Integer, nullable=True)
    tractorista_nombre = db.Column(db.String(150), nullable=False)
    zona_origen = db.Column(db.String(80), nullable=True)
    bloques = db.Column(db.String(300), nullable=True, default='')
    observaciones = db.Column(db.Text, nullable=True)
    registrado_por = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    def to_dict(self):
        cods = [c.strip().upper() for c in str(self.tipo_material or '').split(',') if c.strip()]
        if not cods:
            cods = ['DESECHO_RALEOS']
        detalles = [
            TIPOS_MATERIAL_MAP.get(c, {'codigo': c, 'label': c, 'icono': '📦', 'color': '#64748b'})
            for c in cods
        ]
        blq_list = [b.strip().upper() for b in str(self.bloques or '').split(',') if b.strip()]
        return {
            'id': int(self.id),
            'id_finca': int(self.id_finca or 1),
            'fecha': self.fecha.isoformat() if self.fecha else None,
            'hora': self.hora.strftime('%H:%M') if self.hora else None,
            'semana': self.semana,
            'anio': int(self.anio),
            'semana_num': int(self.semana_num),
            'carreta': self.carreta,
            'capacidad': self.capacidad,
            'alto_m': round(float(self.alto_m), 3),
            'largo_m': round(float(self.largo_m), 3),
            'ancho_m': round(float(self.ancho_m), 3),
            'volumen_m3': round(float(self.volumen_m3), 4),
            'tipo_material': ','.join(cods),
            'tipos_material': cods,
            'tipos_material_detalle': detalles,
            'tipo_material_label': ' + '.join(m['label'] for m in detalles),
            'tipo_material_icono': ' '.join(m['icono'] for m in detalles),
            'tipo_material_color': detalles[0]['color'],
            'tractorista_user_id': self.tractorista_user_id,
            'tractorista_nombre': self.tractorista_nombre,
            'zona_origen': self.zona_origen or '',
            'bloques': ', '.join(blq_list),
            'bloques_list': blq_list,
            'observaciones': self.observaciones or '',
            'registrado_por': self.registrado_por or '',
            'created_at': self.created_at.isoformat() if self.created_at else None,
        }


LABORES_TRACTOR = [
    {'codigo': 'SUBSOLADO', 'label': 'Subsolado', 'icono': '⚙️', 'color': '#2563eb'},
    {'codigo': 'RASTRA', 'label': 'Rastra', 'icono': '🚜', 'color': '#16a34a'},
    {'codigo': 'RASURADORA', 'label': 'Rasuradora', 'icono': '🌾', 'color': '#0d9488'},
    {'codigo': 'RASTRA_CLAVOS', 'label': 'Rastra de Clavos', 'icono': '🔩', 'color': '#7c3aed'},
    {'codigo': 'TANQUERO', 'label': 'Tanquero', 'icono': '💧', 'color': '#0284c7'},
    {'codigo': 'OTRA_LABOR', 'label': 'Otra Labor', 'icono': '📋', 'color': '#475569'},
]
LABORES_TRACTOR_MAP = {x['codigo']: x for x in LABORES_TRACTOR}

MOTIVOS_TIEMPO_MUERTO = [
    {'codigo': 'CAMBIO_APERO', 'label': 'Cambio de Apero', 'icono': '🔧', 'color': '#d97706'},
    {'codigo': 'TRASLADO', 'label': 'Traslado entre Bloques', 'icono': '🛣️', 'color': '#ea580c'},
    {'codigo': 'COMBUSTIBLE', 'label': 'Tanqueo / Combustible', 'icono': '⛽', 'color': '#b45309'},
    {'codigo': 'DANO_MECANICO', 'label': 'Daño Mecánico', 'icono': '🛠️', 'color': '#dc2626'},
    {'codigo': 'ESPERA_LLUVIA', 'label': 'Espera / Lluvia / Bloque', 'icono': '🌧️', 'color': '#64748b'},
    {'codigo': 'OTRO_MUERTO', 'label': 'Otro Tiempo Muerto', 'icono': '⏸️', 'color': '#6b7280'},
]
MOTIVOS_TIEMPO_MUERTO_MAP = {x['codigo']: x for x in MOTIVOS_TIEMPO_MUERTO}


class LogisticaTractorEvento(db.Model):
    __tablename__ = 'logistica_tractor_evento'

    id = db.Column(db.BigInteger, primary_key=True)
    id_finca = db.Column(db.Integer, default=1, nullable=False)
    fecha = db.Column(db.Date, nullable=False, index=True)
    semana = db.Column(db.String(10), nullable=False, index=True)
    anio = db.Column(db.Integer, nullable=False)
    semana_num = db.Column(db.Integer, nullable=False)

    tractorista_nombre = db.Column(db.String(150), nullable=False)
    proveedor_tractor = db.Column(db.String(120), nullable=True)

    # LABOR_PRODUCTIVA | TIEMPO_MUERTO
    categoria = db.Column(db.String(25), nullable=False, default='LABOR_PRODUCTIVA', index=True)
    labor = db.Column(db.String(40), nullable=False)
    zona = db.Column(db.String(80), nullable=True)
    bloque = db.Column(db.String(30), nullable=True, index=True)

    hora_inicio = db.Column(db.Time, nullable=False)
    hora_fin = db.Column(db.Time, nullable=True)  # None mientras está en curso
    duracion_min = db.Column(db.Float, default=0.0, nullable=False)
    costo_hora = db.Column(db.Float, nullable=True)

    # Sello GPS puntual de inicio y salida
    gps_ini_lat = db.Column(db.Float, nullable=True)
    gps_ini_lng = db.Column(db.Float, nullable=True)
    gps_ini_acc_m = db.Column(db.Float, nullable=True)
    gps_ini_bloque_detectado = db.Column(db.String(30), nullable=True)
    gps_ini_dist_m = db.Column(db.Float, nullable=True)
    gps_ini_estado = db.Column(db.String(20), nullable=True, default='SIN_GPS')

    gps_fin_lat = db.Column(db.Float, nullable=True)
    gps_fin_lng = db.Column(db.Float, nullable=True)
    gps_fin_acc_m = db.Column(db.Float, nullable=True)
    gps_fin_bloque_detectado = db.Column(db.String(30), nullable=True)
    gps_fin_dist_m = db.Column(db.Float, nullable=True)
    gps_fin_estado = db.Column(db.String(20), nullable=True, default='SIN_GPS')

    observaciones = db.Column(db.Text, nullable=True)
    registrado_por = db.Column(db.String(80), nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)
    updated_at = db.Column(db.DateTime, default=get_local_now, onupdate=get_local_now)

    def to_dict(self):
        cat_map = LABORES_TRACTOR_MAP if self.categoria == 'LABOR_PRODUCTIVA' else MOTIVOS_TIEMPO_MUERTO_MAP
        meta = cat_map.get(self.labor, {'label': self.labor, 'icono': '🚜', 'color': '#475569'})
        dur_h = round(float(self.duracion_min or 0.0) / 60.0, 2)
        costo_est = round(dur_h * float(self.costo_hora), 2) if self.costo_hora else None
        return {
            'id': int(self.id),
            'fecha': self.fecha.isoformat() if self.fecha else None,
            'semana': self.semana,
            'tractorista_nombre': self.tractorista_nombre,
            'proveedor_tractor': self.proveedor_tractor or '',
            'categoria': self.categoria,
            'labor': self.labor,
            'labor_label': meta['label'],
            'labor_icono': meta['icono'],
            'labor_color': meta['color'],
            'zona': self.zona or '',
            'bloque': self.bloque or '',
            'hora_inicio': self.hora_inicio.strftime('%H:%M') if self.hora_inicio else '',
            'hora_fin': self.hora_fin.strftime('%H:%M') if self.hora_fin else None,
            'en_curso': self.hora_fin is None,
            'duracion_min': round(float(self.duracion_min or 0.0), 1),
            'duracion_horas': dur_h,
            'costo_hora': float(self.costo_hora) if self.costo_hora is not None else None,
            'costo_estimado': costo_est,
            'gps_ini_estado': self.gps_ini_estado or 'SIN_GPS',
            'gps_ini_bloque': self.gps_ini_bloque_detectado or '',
            'gps_ini_dist_m': self.gps_ini_dist_m,
            'gps_fin_estado': self.gps_fin_estado or 'SIN_GPS',
            'gps_fin_bloque': self.gps_fin_bloque_detectado or '',
            'gps_fin_dist_m': self.gps_fin_dist_m,
            'observaciones': self.observaciones or '',
            'registrado_por': self.registrado_por or '',
        }


class LogisticaTractorGpsPunto(db.Model):
    """Puntos continuos de telemetría GPS enviados por Traccar Client (iPhone / Android)."""
    __tablename__ = 'logistica_tractor_gps_puntos'

    id = db.Column(db.Integer, primary_key=True)
    id_finca = db.Column(db.Integer, default=1, nullable=False, index=True)
    fecha = db.Column(db.Date, nullable=False, index=True)
    timestamp_local = db.Column(db.DateTime, nullable=False, index=True)
    device_id = db.Column(db.String(60), nullable=False, default='tractor-1', index=True)
    lat = db.Column(db.Float, nullable=False)
    lng = db.Column(db.Float, nullable=False)
    velocidad_kmh = db.Column(db.Float, nullable=True)
    bateria = db.Column(db.Float, nullable=True)
    precision_m = db.Column(db.Float, nullable=True)
    bloque_detectado = db.Column(db.String(30), nullable=True)
    created_at = db.Column(db.DateTime, default=get_local_now)

    def to_dict(self):
        return {
            'id': int(self.id),
            'fecha': self.fecha.isoformat() if self.fecha else None,
            'hora': self.timestamp_local.strftime('%H:%M:%S') if self.timestamp_local else '',
            'timestamp': self.timestamp_local.isoformat() if self.timestamp_local else '',
            'device_id': self.device_id,
            'lat': round(float(self.lat), 6),
            'lng': round(float(self.lng), 6),
            'velocidad_kmh': round(float(self.velocidad_kmh), 1) if self.velocidad_kmh is not None else 0.0,
            'bateria': round(float(self.bateria), 0) if self.bateria is not None else None,
            'precision_m': round(float(self.precision_m), 1) if self.precision_m is not None else None,
            'bloque_detectado': self.bloque_detectado or '',
        }

