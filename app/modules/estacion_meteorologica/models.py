from datetime import datetime
from app.extensions import db


class ClimaResumenSemanal(db.Model):
    __tablename__ = 'clima_resumen_semanal'
    __table_args__ = (
        db.UniqueConstraint('station_key', 'semana', name='uq_clima_resumen_station_semana'),
    )

    id = db.Column(db.Integer, primary_key=True)
    station_key = db.Column(db.String(30), nullable=False, default='finca1')
    id_finca = db.Column(db.Integer, nullable=False, default=1)
    semana = db.Column(db.String(10), nullable=False, index=True)
    anio = db.Column(db.Integer, nullable=False)
    semana_num = db.Column(db.Integer, nullable=False)
    lluvia_mm = db.Column(db.Float, nullable=False, default=0.0)
    temp_prom_c = db.Column(db.Float, nullable=True)
    humedad_prom = db.Column(db.Float, nullable=True)
    dpv_prom_kpa = db.Column(db.Float, nullable=True)
    viento_prom_kmh = db.Column(db.Float, nullable=True)
    radiacion_prom = db.Column(db.Float, nullable=True)
    fuente = db.Column(db.String(30), nullable=False, default='WEATHERLINK')
    updated_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, onupdate=datetime.utcnow)

    def to_dict(self):
        return {
            'id': self.id,
            'station_key': self.station_key,
            'id_finca': self.id_finca,
            'semana': self.semana,
            'anio': self.anio,
            'semana_num': self.semana_num,
            'lluvia_mm': round(float(self.lluvia_mm or 0.0), 2),
            'temp_prom_c': round(float(self.temp_prom_c), 2) if self.temp_prom_c is not None else None,
            'humedad_prom': round(float(self.humedad_prom), 1) if self.humedad_prom is not None else None,
            'dpv_prom_kpa': round(float(self.dpv_prom_kpa), 2) if self.dpv_prom_kpa is not None else None,
            'viento_prom_kmh': round(float(self.viento_prom_kmh), 1) if self.viento_prom_kmh is not None else None,
            'radiacion_prom': round(float(self.radiacion_prom), 1) if self.radiacion_prom is not None else None,
            'fuente': self.fuente,
            'updated_at': self.updated_at.strftime('%Y-%m-%d %H:%M') if self.updated_at else '',
        }
