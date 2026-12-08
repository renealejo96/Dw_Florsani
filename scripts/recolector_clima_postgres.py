#!/usr/bin/env python3
"""
Recolector ultraligero WeatherLink API v2 -> PostgreSQL (florsani)
Reemplaza Kafka + Spark + Supabase con un único proceso Python (<35 MB RAM) que
consulta las 3 estaciones (Pyganflor, Urcuquí, Malchinguí), guarda en `weather_readings`,
actualiza eventos de lluvia en `rain_events` y refresca `clima_resumen_semanal`.

Uso:
    # Una sola recolección inmediata (ej. prueba o cron)
    .venv/bin/python scripts/recolector_clima_postgres.py --once

    # Servicio continuo cada 5 minutos (Docker / VPS)
    .venv/bin/python scripts/recolector_clima_postgres.py --loop --interval 300
"""
import argparse
import os
import signal
import sys
import time
from datetime import datetime

BASE_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)

from dotenv import load_dotenv

load_dotenv(os.path.join(BASE_DIR, '.env'))

from app import create_app
from app.modules.estacion_meteorologica.services.weather_service import (
    recolectar_desde_weatherlink_a_postgres,
)

_RUNNING = True


def _handle_stop(signum, _frame):
    global _RUNNING
    print(f'[{datetime.now().strftime("%Y-%m-%d %H:%M:%S")}] Señal {signum} recibida. Deteniendo recolector...', flush=True)
    _RUNNING = False


def ejecutar_ciclo(app):
    with app.app_context():
        res = recolectar_desde_weatherlink_a_postgres()
        ts = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
        print(
            f'[{ts}] Recolección WeatherLink -> Postgres: {res["guardadas"]} estación(es) guardada(s)'
            + (f' | errores={res["errores"]}' if res['errores'] else ''),
            flush=True,
        )
        return res


def main():
    parser = argparse.ArgumentParser(description='Recolector directo WeatherLink -> PostgreSQL')
    parser.add_argument('--once', action='store_true', help='Ejecuta una recolección y termina')
    parser.add_argument('--loop', action='store_true', help='Ejecuta en bucle continuo')
    parser.add_argument('--interval', type=int, default=int(os.getenv('WEATHER_POLL_SECONDS', '300')), help='Segundos entre recolecciones (default 300)')
    args = parser.parse_args()

    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)

    app = create_app()
    if args.once or not args.loop:
        ejecutar_ciclo(app)
        return

    interval = max(60, int(args.interval))
    print(f'🚀 Iniciando recolector WeatherLink -> PostgreSQL cada {interval}s...', flush=True)
    while _RUNNING:
        try:
            ejecutar_ciclo(app)
        except Exception as e:
            print(f'⚠️ Error en ciclo de recolección: {e}', flush=True)
        for _ in range(interval):
            if not _RUNNING:
                break
            time.sleep(1)
    print('🛑 Recolector detenido limpiamente.', flush=True)


if __name__ == '__main__':
    main()
