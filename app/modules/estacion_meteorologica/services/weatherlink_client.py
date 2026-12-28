import datetime
import time
import requests

_NATIVE_CLIMA_CACHE = {}
_TZ_EC = datetime.timezone(datetime.timedelta(hours=-5))


class WeatherLinkClient:
    """Cliente para interactuar con la API de WeatherLink v2"""
    
    BASE_URL = "https://api.weatherlink.com/v2"
    
    def __init__(self, api_key, api_secret, station_id):
        self.api_key = api_key
        self.api_secret = api_secret
        self.station_id = station_id
    
    def _make_request(self, endpoint, params=None):
        """Hacer una petición autenticada a la API"""
        if params is None:
            params = {}
        
        # Agregar api-key a los parámetros
        params['api-key'] = self.api_key
        
        # El API Secret va como header, NO como parámetro
        headers = {
            'X-Api-Secret': self.api_secret
        }
        
        # Hacer petición
        url = f"{self.BASE_URL}/{endpoint}"
        response = requests.get(url, params=params, headers=headers, timeout=20)
        
        if response.status_code == 200:
            return response.json()
        else:
            raise Exception(f"Error en API: {response.status_code} - {response.text}")
    
    def _calculate_vpd(self, temp_f, humidity):
        """Calcular DPV (Déficit de Presión de Vapor) en kPa"""
        if temp_f is None or humidity is None:
            return None
        
        # Convertir Fahrenheit a Celsius
        temp_c = (temp_f - 32) * 5 / 9
        
        # Calcular presión de vapor de saturación (VPsat) usando ecuación de Tetens
        vpsat = 0.6108 * (2.71828 ** ((17.27 * temp_c) / (temp_c + 237.3)))
        
        # Calcular presión de vapor actual (VPactual)
        vpactual = (humidity / 100) * vpsat
        
        # DPV = VPsat - VPactual
        vpd = vpsat - vpactual
        
        return round(vpd, 2)
    
    def _extract_rain_metrics(self, sensor_data):
        """Extrae de forma separada y precisa las diferentes métricas de lluvia de WeatherLink:
        - rain_daily_mm: Acumulado del día en mm
        - rain_rate_mm_h: Tasa o intensidad instantánea en mm/hora
        - rain_last_15_min_mm: Lluvia en últimos 15 min en mm
        - rain_last_60_min_mm: Lluvia en últimos 60 min en mm
        - is_raining: Booleano indicando si hay lluvia activa
        """
        # 1. Tasa / Intensidad instantánea (mm/h)
        rate_mm_keys = ["rain_rate_last_mm", "rain_rate_mm", "rain_rate_hi_mm"]
        rate_in_keys = ["rain_rate_last_in", "rain_rate_in", "rain_rate_last"]
        rain_rate_mm_h = None
        for k in rate_mm_keys:
            if k in sensor_data and sensor_data[k] is not None:
                rain_rate_mm_h = float(sensor_data[k])
                break
        if rain_rate_mm_h is None:
            for k in rate_in_keys:
                if k in sensor_data and sensor_data[k] is not None:
                    rain_rate_mm_h = float(sensor_data[k]) * 25.4
                    break
        if rain_rate_mm_h is None:
            rain_rate_mm_h = 0.0

        # 2. Acumulado diario (mm)
        daily_mm_keys = ["rainfall_daily_mm", "rain_day_mm", "rainfall_mm"]
        daily_in_keys = ["rainfall_daily_in", "rain_day_in", "rainfall_in"]
        rain_daily_mm = None
        for k in daily_mm_keys:
            if k in sensor_data and sensor_data[k] is not None:
                rain_daily_mm = float(sensor_data[k])
                break
        if rain_daily_mm is None:
            for k in daily_in_keys:
                if k in sensor_data and sensor_data[k] is not None:
                    rain_daily_mm = float(sensor_data[k]) * 25.4
                    break

        # 3. Lluvia últimos 15 min
        rain_15m_mm = None
        if "rainfall_last_15_min_mm" in sensor_data and sensor_data["rainfall_last_15_min_mm"] is not None:
            rain_15m_mm = float(sensor_data["rainfall_last_15_min_mm"])
        elif "rainfall_last_15_min_in" in sensor_data and sensor_data["rainfall_last_15_min_in"] is not None:
            rain_15m_mm = float(sensor_data["rainfall_last_15_min_in"]) * 25.4
        elif "rainfall_last_15_min" in sensor_data and sensor_data["rainfall_last_15_min"] is not None:
            rain_15m_mm = float(sensor_data["rainfall_last_15_min"])

        # 4. Lluvia últimos 60 min
        rain_60m_mm = None
        if "rainfall_last_60_min_mm" in sensor_data and sensor_data["rainfall_last_60_min_mm"] is not None:
            rain_60m_mm = float(sensor_data["rainfall_last_60_min_mm"])
        elif "rainfall_last_60_min_in" in sensor_data and sensor_data["rainfall_last_60_min_in"] is not None:
            rain_60m_mm = float(sensor_data["rainfall_last_60_min_in"]) * 25.4

        # 5. Flag is_raining
        is_raining = (rain_rate_mm_h > 0) or (rain_15m_mm is not None and rain_15m_mm > 0)

        return {
            'rain_daily_mm': rain_daily_mm,
            'rain_rate_mm_h': round(rain_rate_mm_h, 2) if rain_rate_mm_h is not None else 0.0,
            'rain_last_15_min_mm': round(rain_15m_mm, 2) if rain_15m_mm is not None else None,
            'rain_last_60_min_mm': round(rain_60m_mm, 2) if rain_60m_mm is not None else None,
            'is_raining': is_raining
        }

    def _rain_to_mm(self, sensor_data):
        """Devuelve lluvia en mm detectando automáticamente la unidad."""
        mm_keys = [
            "rainfall_daily_mm",
            "rainfall_mm",
            "rainfall_last_15_min_mm",
            "rain_day_mm",
            "rain_rate_mm",
        ]
        in_keys = [
            "rainfall_daily_in",
            "rainfall_in",
            "rain_rate_in",
            "rain_day_in",
            "rain_rate_last",  # valor suele venir en pulgadas
        ]

        # Priorizar campos explícitos en mm
        for key in mm_keys:
            if key in sensor_data and sensor_data[key] is not None:
                return sensor_data[key], key, "mm"

        # Si no hay mm, convertir desde pulgadas
        for key in in_keys:
            if key in sensor_data and sensor_data[key] is not None:
                return sensor_data[key] * 25.4, key, "in"

        # Intento final con campos genéricos
        if "rainfall_last_15_min" in sensor_data and sensor_data["rainfall_last_15_min"] is not None:
            return sensor_data["rainfall_last_15_min"], "rainfall_last_15_min", "mm"

        return None, None, None

    def get_current_conditions(self):
        """Obtener condiciones actuales de la estación"""
        endpoint = "current/" + self.station_id
        data = self._make_request(endpoint)
        
        # Buscar el sensor meteorológico principal (ISS)
        # Tipos de sensores comunes: 23 (ISS), 45, 53 (WeatherLink Live con ISS), 55 (WeatherLink Live), etc.
        weather_data = {}
        
        if 'sensors' in data:
            for sensor in data['sensors']:
                if 'data' in sensor and len(sensor['data']) > 0:
                    sensor_data = sensor['data'][0]
                    sensor_type = sensor.get('sensor_type')
                    
                    # Consolidar datos de múltiples sensores
                    # Sensor meteorológico exterior (temp, hum, viento, lluvia)
                    if sensor_type in [23, 45, 53, 55]:
                        # Manejar diferentes formatos de nombres de campos
                        temp = sensor_data.get('temp') or sensor_data.get('temp_out')
                        hum = sensor_data.get('hum') or sensor_data.get('hum_out')

                        # Extraer métricas detalladas de lluvia
                        rain_metrics = self._extract_rain_metrics(sensor_data)
                        rain_mm, rain_field, rain_unit = self._rain_to_mm(sensor_data)
                        
                        weather_data.update({
                            'timestamp': sensor_data.get('ts'),
                            'temperature': temp,
                            'humidity': hum,
                            'wind_speed': (sensor_data.get('wind_speed_last') or 
                                         sensor_data.get('wind_speed_avg_last_10_min') or
                                         sensor_data.get('wind_speed') or
                                         sensor_data.get('wind_speed_10_min')),
                            'wind_dir': sensor_data.get('wind_dir_last') or sensor_data.get('wind_dir'),
                            'rain_rate': rain_mm,
                            'rain_rate_mm': rain_mm,
                            'rain_rate_field': rain_field,
                            'rain_rate_unit': rain_unit,
                            'rain_daily_mm': rain_metrics['rain_daily_mm'],
                            'rain_rate_mm_h': rain_metrics['rain_rate_mm_h'],
                            'rain_last_15_min_mm': rain_metrics['rain_last_15_min_mm'],
                            'rain_last_60_min_mm': rain_metrics['rain_last_60_min_mm'],
                            'is_raining': rain_metrics['is_raining'],
                            'et_day_in': float(sensor_data['et_day']) if sensor_data.get('et_day') is not None else None,
                            'et_day_mm': round(float(sensor_data['et_day']) * 25.4, 2) if sensor_data.get('et_day') is not None else None,
                            'et_source': 'Davis' if sensor_data.get('et_day') is not None else None,
                            'solar_radiation': sensor_data.get('solar_rad'),
                            'uv_index': sensor_data.get('uv_index') or sensor_data.get('uv'),
                            'dew_point': sensor_data.get('dew_point'),
                            'heat_index': sensor_data.get('heat_index'),
                            'wind_chill': sensor_data.get('wind_chill'),
                            'thsw_index': sensor_data.get('thsw_index'),
                            'thw_index': sensor_data.get('thw_index'),
                            'wet_bulb': sensor_data.get('wet_bulb'),
                        })

                        # Calcular DPV si tenemos temp y humedad
                        if temp and hum:
                            weather_data['vpd'] = self._calculate_vpd(temp, hum)

                        # Calcular sensación térmica en °C (priorizando THSW nativo Davis que incluye Sol + Humedad + Viento)
                        sens_c, sens_src = self._calculate_feels_like_c(
                            temp_f=temp,
                            humidity=hum,
                            wind_mph=weather_data.get('wind_speed'),
                            solar_w_m2=weather_data.get('solar_radiation'),
                            thsw_f=sensor_data.get('thsw_index'),
                            thw_f=sensor_data.get('thw_index'),
                            heat_index_f=sensor_data.get('heat_index'),
                            wind_chill_f=sensor_data.get('wind_chill'),
                        )
                        weather_data['sensacion_termica_c'] = sens_c
                        weather_data['sensacion_termica_fuente'] = sens_src
                    
                    # Sensor de presión barométrica
                    if sensor_type in [242, 243]:
                        weather_data.update({
                            'pressure': sensor_data.get('bar_sea_level'),
                            'pressure_trend': sensor_data.get('bar_trend')
                        })
                    
                    # Si no hay timestamp aún, usar este
                    if 'timestamp' not in weather_data:
                        weather_data['timestamp'] = sensor_data.get('ts')
        
        # Si no se encontraron datos, devolver la respuesta completa
        if not weather_data:
            return {'raw_data': data, 'timestamp': None}
        
        return weather_data
    
    def _fetch_historic_chunk(self, current_start, current_end):
        """Obtiene y procesa un chunk de datos de 24 horas de la API de WeatherLink"""
        endpoint = "historic/" + self.station_id
        params = {
            'start-timestamp': current_start,
            'end-timestamp': current_end
        }
        chunk_records = []
        try:
            data = self._make_request(endpoint, params)
            if 'sensors' in data:
                for sensor in data['sensors']:
                    sensor_type = sensor.get('sensor_type')
                    if sensor_type in [23, 45, 53, 55] and 'data' in sensor:
                        for record in sensor['data']:
                            temp = (record.get('temp') or 
                                   record.get('temp_out') or 
                                   record.get('temp_last'))
                            hum = (record.get('hum') or 
                                  record.get('hum_out') or 
                                  record.get('hum_last'))
                            wind = (record.get('wind_speed_last') or 
                                   record.get('wind_speed_avg_last_10_min') or
                                   record.get('wind_speed') or
                                   record.get('wind_speed_10_min') or
                                   record.get('wind_speed_avg'))
                            
                            rain_mm = None
                            rain_field = None
                            for key in [
                                'rainfall_mm',
                                'rainfall_last_15_min_mm',
                                'rain_day_mm',
                                'rain_rate_mm',
                            ]:
                                if key in record and record[key] is not None:
                                    rain_mm = record[key]
                                    rain_field = key
                                    break

                            if rain_mm is None:
                                for key in [
                                    'rainfall_in',
                                    'rain_rate_in',
                                    'rain_day_in',
                                    'rain_rate_last',
                                    'rainfall_last_15_min',
                                ]:
                                    if key in record and record[key] is not None:
                                        rain_mm = record[key] * 25.4
                                        rain_field = key
                                        break
                            if rain_mm is None and 'rain_rate_last_mm' in record:
                                rain_mm = record['rain_rate_last_mm']
                                rain_field = 'rain_rate_last_mm'
                            
                            solar = (record.get('solar_rad') or
                                    record.get('solar_rad_avg'))
                            
                            chunk_records.append({
                                'timestamp': record.get('ts'),
                                'temperature': temp,
                                'humidity': hum,
                                'wind_speed': wind,
                                'wind_dir': record.get('wind_dir_last') or record.get('wind_dir'),
                                'rain': rain_mm,
                                'rain_mm': rain_mm,
                                'rain_field': rain_field,
                                'solar_radiation': solar,
                                'uv_index': record.get('uv_index') or record.get('uv'),
                                'dew_point': record.get('dew_point') or record.get('dew_point_last'),
                            })
                        break
        except Exception as e:
            print(f"Error obteniendo chunk de {current_start} a {current_end}: {str(e)}")
        return chunk_records

    def get_historic_data(self, start_timestamp, end_timestamp):
        """Obtener datos históricos de la estación con paralelización de chunks de 24h"""
        MAX_RANGE = 86400  # 24 horas en segundos
        chunks = []
        current_start = start_timestamp
        while current_start < end_timestamp:
            current_end = min(current_start + MAX_RANGE, end_timestamp)
            chunks.append((current_start, current_end))
            current_start = current_end

        all_records = []
        if len(chunks) == 1:
            all_records = self._fetch_historic_chunk(chunks[0][0], chunks[0][1])
        elif len(chunks) > 1:
            # Paralelizar peticiones HTTP para acelerar consultas de 7, 15 y 30 días (10-15x más rápido)
            from concurrent.futures import ThreadPoolExecutor
            max_workers = min(10, len(chunks))
            with ThreadPoolExecutor(max_workers=max_workers) as executor:
                results = list(executor.map(lambda c: self._fetch_historic_chunk(c[0], c[1]), chunks))
            for res in results:
                all_records.extend(res)

        # Ordenar cronológicamente por timestamp
        all_records.sort(key=lambda r: r.get('timestamp') or 0)

        return {
            'station_id': self.station_id,
            'start_timestamp': start_timestamp,
            'end_timestamp': end_timestamp,
            'records': all_records
        }

    def get_station_metadata(self):
        """Obtener información/metadatos de la estación"""
        endpoint = "stations/" + self.station_id
        return self._make_request(endpoint)

    def get_native_daily_clima(self, fecha_ec=None):
        """
        Obtiene desde WeatherLink API v2 (`/historic/`) el acumulado diario EXACTO
        nativo de Davis para la fecha local de Ecuador (UTC-5):
          - `et_mm`: suma de los valores horarios nativos `et` (pulgadas -> mm),
            idéntico al valor "ET Day" mostrado en la app oficial de WeatherLink.
          - `rain_mm`: acumulado de lluvia del día en mm.
        Usa caché en memoria (10 min para hoy, 12 h para días pasados).
        """
        now_ec = datetime.datetime.now(_TZ_EC)
        if fecha_ec is None:
            target_date = now_ec.date()
        elif isinstance(fecha_ec, datetime.datetime):
            target_date = fecha_ec.date()
        elif isinstance(fecha_ec, str):
            target_date = datetime.date.fromisoformat(fecha_ec[:10])
        else:
            target_date = fecha_ec

        es_hoy = (target_date == now_ec.date())
        ttl = 600 if es_hoy else 43200
        cache_key = (str(self.station_id), target_date.isoformat())
        cached = _NATIVE_CLIMA_CACHE.get(cache_key)
        if cached and (time.time() - cached['ts'] < ttl):
            return cached['data']

        start_dt = datetime.datetime(target_date.year, target_date.month, target_date.day, 0, 0, 0, tzinfo=_TZ_EC)
        if es_hoy:
            end_dt = now_ec
        else:
            end_dt = start_dt + datetime.timedelta(days=1) - datetime.timedelta(seconds=1)

        if end_dt <= start_dt:
            return {'date': target_date.isoformat(), 'et_mm': None, 'rain_mm': None, 'n_et': 0}

        try:
            data = self._make_request(
                f"historic/{self.station_id}",
                {'start-timestamp': int(start_dt.timestamp()), 'end-timestamp': int(end_dt.timestamp())},
            )
        except Exception:
            return {'date': target_date.isoformat(), 'et_mm': None, 'rain_mm': None, 'n_et': 0}

        et_vals_in = []
        rain_total_mm = 0.0
        rain_found = False

        for sens in (data.get('sensors') or []):
            if sens.get('sensor_type') not in (23, 45, 53, 55):
                continue
            for rec in (sens.get('data') or []):
                if rec.get('et') is not None:
                    try:
                        et_vals_in.append(float(rec['et']))
                    except (TypeError, ValueError):
                        pass
                r_mm = rec.get('rainfall_mm')
                if r_mm is None and rec.get('rainfall_in') is not None:
                    try:
                        r_mm = float(rec['rainfall_in']) * 25.4
                    except (TypeError, ValueError):
                        r_mm = None
                if r_mm is not None:
                    try:
                        rain_total_mm += max(0.0, float(r_mm))
                        rain_found = True
                    except (TypeError, ValueError):
                        pass

        result = {
            'date': target_date.isoformat(),
            'et_mm': round(sum(et_vals_in) * 25.4, 2) if et_vals_in else None,
            'rain_mm': round(rain_total_mm, 2) if rain_found else None,
            'n_et': len(et_vals_in),
        }
        _NATIVE_CLIMA_CACHE[cache_key] = {'ts': time.time(), 'data': result}
        return result

    def get_native_et_day_mm(self, fecha_ec=None):
        """Retorna únicamente el acumulado nativo Davis ETo del día en mm (o None)."""
        res = self.get_native_daily_clima(fecha_ec=fecha_ec)
        return res.get('et_mm')

    def _calculate_feels_like_c(
        self,
        temp_f,
        humidity=None,
        wind_mph=None,
        solar_w_m2=None,
        thsw_f=None,
        thw_f=None,
        heat_index_f=None,
        wind_chill_f=None,
    ):
        """
        Calcula la sensación térmica en °C priorizando el índice THSW nativo de Davis
        (Temperature-Humidity-Sun-Wind Index, que incorpora radiación solar directa).
        Si la estación no reporta THSW, aplica Apparent Temperature de Steadman (con sol/viento/humedad)
        o fallback a THW / Heat Index / Wind Chill.
        """
        import math

        if thsw_f is not None:
            try:
                return round((float(thsw_f) - 32.0) * 5.0 / 9.0, 1), 'THSW Davis'
            except (TypeError, ValueError):
                pass

        if temp_f is not None and humidity is not None:
            try:
                t_c = (float(temp_f) - 32.0) * 5.0 / 9.0
                rh = max(0.0, min(100.0, float(humidity)))
                ws_ms = max(0.0, float(wind_mph or 0.0) * 0.44704)
                q_rad = max(0.0, float(solar_w_m2 or 0.0))
                # Presión de vapor e en hPa (Steadman / Australian BOM)
                e_hpa = (rh / 100.0) * 6.105 * math.exp((17.27 * t_c) / (237.7 + t_c))
                # Radiación neta absorbida por persona ~0.25 * Q en la fórmula de Steadman (Q en W/m²)
                at_c = t_c + 0.348 * e_hpa - 0.70 * ws_ms + 0.70 * (q_rad / (ws_ms + 10.0)) - 4.25
                return round(at_c, 1), ('Steadman (Sol)' if q_rad > 20 else 'Steadman')
            except (TypeError, ValueError):
                pass

        for val_f, label in (
            (thw_f, 'THW Davis'),
            (heat_index_f, 'Heat Index'),
            (wind_chill_f, 'Wind Chill'),
        ):
            if val_f is not None:
                try:
                    return round((float(val_f) - 32.0) * 5.0 / 9.0, 1), label
                except (TypeError, ValueError):
                    pass

        return None, None
