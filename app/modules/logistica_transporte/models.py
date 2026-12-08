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
