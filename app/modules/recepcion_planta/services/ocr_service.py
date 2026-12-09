"""
Servicio de lectura óptica inteligente (OCR con Gemini Vision) para guías físicas
de recepción de planta (impresas o escritas a mano con esfero).
"""

import base64
import difflib
import json
import os
import re
import time
import urllib.request

from app.modules.recepcion_planta.services.catalog_service import (
    cargar_maestro_pros,
    obtener_mapa_alias_dinamicos,
)

MAPA_ALIAS_COMERCIALES = {
    # Códigos SN -> COD-S/N (HYPERICUM, NO Craspedia)
    'SN2': 'COD-S/N',
    'SN': 'COD-S/N',
    'S-N': 'COD-S/N',
    'S/N': 'COD-S/N',
    'SN 2': 'COD-S/N',
    'S-N 2': 'COD-S/N',
    'S/N 2': 'COD-S/N',
    'COD SN': 'COD-S/N',
    'COD-SN': 'COD-S/N',
    'COD S/N': 'COD-S/N',
    'COD-S/N': 'COD-S/N',
    # Variedad RED -> MAGICAL RED WINE (HYPERICUM)
    'RED': 'MAGICAL RED WINE',
    'HYP RED': 'MAGICAL RED WINE',
    'HYPERICUM RED': 'MAGICAL RED WINE',
    'MAGICAL RED': 'MAGICAL RED WINE',
    'RED WINE': 'MAGICAL RED WINE',
    # ROYAL RED (HYPERICUM)
    'ROYAL RED': 'ROYAL RED',
    'ROYAL': 'ROYAL RED',
    # RED SEWEL (HYPERICUM) - No confundir con SUNSET SEWET
    'RED SEWEL': 'RED SEWEL',
    'RED JEWEL': 'RED SEWEL',
    'RED SEWET': 'RED SEWEL',
    # SUNSET SEWET (HYPERICUM) - No confundir con RED SEWEL
    'SUNSET': 'SUNSET SEWET',
    'SUNSET SEWET': 'SUNSET SEWET',
    'SUNSET SEWEL': 'SUNSET SEWET',
    'SUNSET JEWEL': 'SUNSET SEWET',
    # GYPSOPHILA códigos cortos frecuentes en facturas
    'G5': 'G5',
    'G-5': 'G5',
    'G 5': 'G5',
    'G49': 'G49',
    'G-49': 'G49',
    'G 49': 'G49',
    'G3': 'G3',
    'G-3': 'G3',
    'G 3': 'G3',
}


def escanear_guia_manuscrita(archivo, pm_contexto: str = ''):
    """
    Analiza la foto de una guía física usando Gemini Vision si GEMINI_API_KEY está
    configurada en .env. Retorna (payload_dict, status_code).
    """
    pm_contexto = (pm_contexto or '').strip().upper()
    maestro_dict, _ = cargar_maestro_pros()
    alias_dinamicos = obtener_mapa_alias_dinamicos()

    gemini_key = (os.environ.get('GEMINI_API_KEY') or '').strip()
    if not gemini_key or gemini_key.startswith('tu_api_key'):
        return (
            {
                'ok': False,
                'requiere_api_key': True,
                'error': (
                    'La foto de la guía se cargó en pantalla para lectura asistida. '
                    'Para activar la extracción automática de letra escrita a mano con esfero, '
                    'agrega GEMINI_API_KEY=tu_api_key en tu archivo .env y reinicia el servidor.'
                ),
            },
            200,
        )

    try:
        img_bytes = archivo.read()
        img_b64 = base64.b64encode(img_bytes).decode('utf-8')
        mime_type = (getattr(archivo, 'mimetype', None) or getattr(archivo, 'content_type', None) or '').strip().lower()
        if not mime_type or not mime_type.startswith('image/'):
            ext = os.path.splitext(getattr(archivo, 'filename', '') or '')[1].lower()
            if ext == '.png':
                mime_type = 'image/png'
            elif ext == '.webp':
                mime_type = 'image/webp'
            elif ext == '.gif':
                mime_type = 'image/gif'
            else:
                mime_type = 'image/jpeg'

        mapa_var_a_pm = {}
        todas_las_variedades = []
        for pm_k, lista_v in maestro_dict.items():
            for v_nom in lista_v:
                mapa_var_a_pm[v_nom.upper()] = pm_k.upper()
                todas_las_variedades.append(v_nom.upper())

        catalogo_info = (
            f"Producto Maestro preseleccionado: {pm_contexto}. Variedades de {pm_contexto}: {maestro_dict.get(pm_contexto, [])}\n"
            f"Catálogo completo (Producto Maestro -> Variedades): {json.dumps(maestro_dict, ensure_ascii=False)}"
            if pm_contexto and pm_contexto in maestro_dict
            else f"Catálogo completo (Producto Maestro -> Variedades): {json.dumps(maestro_dict, ensure_ascii=False)}"
        )

        prompt_vision = (
            'Eres un auditor experto en leer facturas y guías físicas de recepción de plantas '
            '(impresas o escritas a mano con esfero/bolígrafo).\n'
            'REGLAS ESTRICTAS DE LECTURA TABULAR (MUY IMPORTANTE — NO DESFASES FILAS):\n'
            '0. Lee la tabla ESTRICTAMENTE FILA POR FILA de arriba hacia abajo, trazando una línea horizontal '
            'exacta entre el nombre de cada variedad y el número escrito EN ESA MISMA LÍNEA. '
            'NUNCA copies ni desplaces la cantidad de la fila de arriba o de abajo hacia otra variedad. '
            'Si una misma variedad aparece escrita en 2 o más filas distintas (por ejemplo G5 dos veces), '
            'DEVUELVE AMBAS FILAS POR SEPARADO como elementos distintos dentro de la lista "variedades" con su propia cantidad exacta; NO las fusiones ni omitas ninguna.\n'
            "1. Extrae 'numero_factura': el número COMPLETO de factura o guía que aparece en el documento (todos los dígitos, ej: '001-002-0004512' o '4512', nunca lo trunques en '000').\n"
            "2. Extrae 'fecha_factura': la fecha de emisión/envío que aparece escrita o impresa en la factura/guía física (normalízala al formato DD/MM/YYYY, por ejemplo '12/11/2026'). Si no hay fecha visible, devuelve ''.\n"
            "3. En la tabla de la guía/factura, la columna 'CANTIDAD' (o Total Plantas / Cant.) corresponde al número de PLANTAS ('plantas'). Si hay columna de bandejas/gavetas, ponla en 'contenedores'; si NO existe esa columna en el papel, devuelve 0.\n"
            "4. Extrae TODAS las filas escritas en la guía dentro de la lista 'variedades' ESTRICTAMENTE en el MISMO orden vertical de arriba hacia abajo del papel. "
            "PROHIBIDO ordenar alfabéticamente o agrupar por Producto Maestro: si la factura mezcla productos o repite variedades en distintas filas, respeta SIEMPRE el orden visual exacto desde la fila superior (fila_num: 1) hasta la fila inferior (fila_num: N). Para cada fila devuelve:\n"
            "   - 'fila_num': número de orden vertical de la fila (1, 2, 3...).\n"
            "   - 'texto_leido': lo que dice literalmente el papel en la columna de variedad/descripción.\n"
            "   - 'texto_cantidad_leido': el texto exacto leído en la columna de cantidad de ESA MISMA fila (ej. '2.500').\n"
            "   - 'variedad': el nombre EXACTO del catálogo oficial.\n"
            '     EQUIVALENCIAS COMERCIALES OFICIALES EN FINCA:\n'
            "     * Si en la guía dice 'SN2', 'SN', 'S-N', 'S/N' o 'COD S/N' -> mapea 'variedad': 'COD-S/N' (HYPERICUM). NO es Craspedia, es Hypericum COD-S/N.\n"
            "     * Si en la guía dice 'RED', 'HYPERICUM RED', 'HYP RED' o 'RED WINE' -> mapea 'variedad': 'MAGICAL RED WINE' (HYPERICUM).\n"
            "     * Si en la guía dice 'ROYAL RED' -> mapea 'variedad': 'ROYAL RED' (HYPERICUM).\n"
            "     * Si en la guía dice 'RED SEWEL' o 'RED JEWEL' -> mapea 'variedad': 'RED SEWEL' (HYPERICUM).\n"
            "     * Si en la guía dice 'SUNSET' o 'SUNSET SEWET' -> mapea 'variedad': 'SUNSET SEWET' (HYPERICUM). OJO: NO confundir SUNSET SEWET con RED SEWEL.\n"
            "     * Si en la guía dice 'G5', 'G-5', 'G49', 'G3' -> pertenecen a GYPSOPHILA.\n"
            "   - 'producto_maestro': el Producto Maestro del catálogo al que pertenece.\n"
            "   - 'plantas': número entero tomado de la columna CANTIDAD de ESA MISMA FILA (si dice 1.200 o 1,200 devuelve 1200).\n"
            "   - 'contenedores': número entero de bandejas o gavetas SI aparece explícitamente en ESA MISMA FILA; si no aparece, devuelve 0.\n"
            "   - 'tipo_contenedor': 'BANDEJA' o 'GAVETA' (por defecto 'BANDEJA').\n"
            "   - 'requiere_revision': false si coincide con el catálogo oficial, o true si fue mapeado por equivalencia abreviada (como 'SN2' o 'RED') o si la letra con esfero es dudosa.\n"
            f'Catálogo oficial:\n{catalogo_info}\n'
            'Responde ÚNICAMENTE con un objeto JSON válido.'
        )

        body = {
            'contents': [
                {
                    'parts': [
                        {'text': prompt_vision},
                        {'inline_data': {'mime_type': mime_type, 'data': img_b64}},
                    ]
                }
            ],
            'generationConfig': {
                'responseMimeType': 'application/json',
                'temperature': 0.0,
            },
        }

        modelos_vision = [
            'gemini-2.5-flash',
            'gemini-flash-lite-latest',
            'gemini-2.0-flash',
        ]
        resp_data = None
        ultimo_error = None

        for intento in range(2):
            for modelo in modelos_vision:
                url = f'https://generativelanguage.googleapis.com/v1beta/models/{modelo}:generateContent?key={gemini_key}'
                try:
                    req = urllib.request.Request(
                        url,
                        data=json.dumps(body).encode('utf-8'),
                        headers={'Content-Type': 'application/json'},
                        method='POST',
                    )
                    with urllib.request.urlopen(req, timeout=25) as resp:
                        resp_data = json.loads(resp.read().decode('utf-8'))
                        if resp_data.get('candidates'):
                            break
                except Exception as err_m:
                    ultimo_error = err_m
                    continue
            if resp_data and resp_data.get('candidates'):
                break
            if intento == 0:
                time.sleep(2.0)

        if not resp_data or not resp_data.get('candidates'):
            raise RuntimeError(f"{ultimo_error or 'Servicio de visión temporalmente ocupado'}")

        candidatos_ia = resp_data.get('candidates') or []
        partes = candidatos_ia[0].get('content', {}).get('parts', [])
        bloques_texto = [p.get('text', '') for p in partes if isinstance(p, dict) and p.get('text')]
        texto_json = '\n'.join(bloques_texto).strip()

        if '```' in texto_json:
            m = re.search(r'```(?:json)?\s*([\s\S]*?)\s*```', texto_json)
            texto_json = m.group(1).strip() if m else texto_json.replace('```json', '').replace('```', '').strip()

        datos_brutos = json.loads(texto_json)

        filas_procesadas = []
        conteo_pm = {}
        identificadas_count = 0
        revision_count = 0

        raw_variedades = [
            it for it in (datos_brutos.get('variedades') or [])
            if isinstance(it, dict)
        ]
        # Respetar el orden exacto de la factura física (arriba hacia abajo):
        # si la IA devolvió fila_num únicos y válidos (>= 1) para todas las filas,
        # ordenamos de forma estable por fila_num para evitar cualquier desfase.
        try:
            nums_fila = [int(it.get('fila_num')) for it in raw_variedades]
            if (
                len(nums_fila) == len(raw_variedades)
                and all(n >= 1 for n in nums_fila)
                and len(set(nums_fila)) == len(nums_fila)
            ):
                raw_variedades = [
                    it for _, it in sorted(
                        enumerate(raw_variedades),
                        key=lambda par: (int(par[1].get('fila_num')), par[0]),
                    )
                ]
        except (TypeError, ValueError):
            pass

        for item in raw_variedades:
            texto_leido = str(item.get('texto_leido') or item.get('variedad') or '').strip().upper()
            var_ia = str(item.get('variedad') or '').strip().upper()
            req_rev_ia = bool(item.get('requiere_revision', False))

            raw_plantas = str(item.get('plantas') or '0').replace('.', '').replace(',', '').strip()
            try:
                plantas_val = max(0, int(float(raw_plantas)))
            except ValueError:
                plantas_val = 0

            try:
                cont_val = max(0, int(item.get('contenedores') or 0))
            except (ValueError, TypeError):
                cont_val = 0

            t_cont = str(item.get('tipo_contenedor') or 'BANDEJA').strip().upper()
            if t_cont not in ('BANDEJA', 'GAVETA'):
                t_cont = 'BANDEJA'

            var_final = ''
            pm_final = ''
            requiere_revision = req_rev_ia
            sugerencias = []

            candidatos = (
                maestro_dict.get(pm_contexto, [])
                if pm_contexto and pm_contexto in maestro_dict
                else todas_las_variedades
            )

            texto_limpio = (
                texto_leido.replace('-', '')
                .replace('/', '')
                .replace('.', '')
                .replace(' ', '')
            )
            es_codigo_sn = (
                texto_limpio in ('SN', 'SN2', 'CODSN', 'CODSN2')
                or texto_leido in ('SN', 'SN2', 'S-N', 'S/N', 'S-N 2', 'S/N 2', 'COD-SN', 'COD-S/N', 'COD S/N')
                or (texto_limpio.startswith('SN') and len(texto_limpio) <= 4 and not texto_limpio.startswith('SNO'))
            )

            alias_din_hit = alias_dinamicos.get(texto_leido) or alias_dinamicos.get(texto_limpio) or alias_dinamicos.get(var_ia)
            alias_match = MAPA_ALIAS_COMERCIALES.get(texto_leido) or MAPA_ALIAS_COMERCIALES.get(texto_limpio)

            es_sewel_ambiguo = (
                texto_leido in ('SEWEL', 'SEWET', 'JEWEL')
                or (('SEWEL' in texto_leido or 'SEWET' in texto_leido) and 'RED' not in texto_leido and 'SUNSET' not in texto_leido)
            )

            coincidencias_subcadena = []
            if texto_leido and len(texto_leido) >= 2:
                palabras_busq = [
                    p for p in texto_leido.replace('-', ' ').replace('/', ' ').split() if len(p) >= 2
                ]
                for cand in candidatos:
                    if texto_leido in cand:
                        coincidencias_subcadena.append(cand)
                    elif palabras_busq and all(p in cand for p in palabras_busq):
                        coincidencias_subcadena.append(cand)

            if alias_din_hit and alias_din_hit['variedad'] in mapa_var_a_pm:
                # Match verde directo usando alias oficial guardado tras fusión de variedad provisional
                var_final = alias_din_hit['variedad']
                pm_final = alias_din_hit['producto_maestro'] or mapa_var_a_pm[var_final]
                sugerencias.append(var_final)
                requiere_revision = False
            elif es_sewel_ambiguo:
                for cand_sw in ('RED SEWEL', 'SUNSET SEWET'):
                    if cand_sw in mapa_var_a_pm and cand_sw not in sugerencias:
                        sugerencias.append(cand_sw)
                var_final = 'RED SEWEL'
                pm_final = 'HYPERICUM'
                requiere_revision = True
            elif es_codigo_sn:
                var_final = 'COD-S/N'
                pm_final = 'HYPERICUM'
                sugerencias.append('COD-S/N')
                if texto_leido != var_final:
                    requiere_revision = True
            elif alias_match and alias_match in mapa_var_a_pm:
                var_final = alias_match
                pm_final = mapa_var_a_pm[var_final]
                sugerencias.append(var_final)
                if texto_leido != var_final:
                    requiere_revision = True
            elif texto_leido in mapa_var_a_pm:
                var_final = texto_leido
                pm_final = mapa_var_a_pm[texto_leido]
            elif var_ia in mapa_var_a_pm:
                var_final = var_ia
                pm_final = mapa_var_a_pm[var_ia]
                if len(coincidencias_subcadena) > 1 and texto_leido != var_ia:
                    requiere_revision = True
            else:
                if coincidencias_subcadena:
                    var_final = coincidencias_subcadena[0].upper()
                    pm_final = mapa_var_a_pm.get(var_final, pm_contexto)
                    if len(coincidencias_subcadena) > 1 or texto_leido != var_final:
                        requiere_revision = True
                else:
                    busqueda = var_ia or texto_leido
                    coincidencias = difflib.get_close_matches(busqueda, candidatos, n=3, cutoff=0.72)
                    if coincidencias:
                        var_final = coincidencias[0].upper()
                        pm_final = mapa_var_a_pm.get(var_final, pm_contexto)
                        sugerencias.extend(c.upper() for c in coincidencias if c.upper() not in sugerencias)
                        if texto_leido != var_final:
                            requiere_revision = True
                    else:
                        coincidencias_bajas = difflib.get_close_matches(busqueda, candidatos, n=4, cutoff=0.38)
                        var_final = coincidencias_bajas[0].upper() if coincidencias_bajas else ''
                        pm_final = mapa_var_a_pm.get(var_final, pm_contexto)
                        sugerencias.extend(c.upper() for c in coincidencias_bajas if c.upper() not in sugerencias)
                        requiere_revision = True

            for c_sub in coincidencias_subcadena[:5]:
                if c_sub.upper() not in sugerencias:
                    sugerencias.append(c_sub.upper())
            if var_final and var_final not in sugerencias:
                sugerencias.insert(0, var_final)

            if not var_final:
                requiere_revision = True

            if pm_final:
                conteo_pm[pm_final] = conteo_pm.get(pm_final, 0) + 1

            if requiere_revision:
                revision_count += 1
            else:
                identificadas_count += 1

            filas_procesadas.append(
                {
                    'fila_num': len(filas_procesadas) + 1,
                    'texto_leido': texto_leido or var_final or 'Fila sin nombre claro',
                    'texto_cantidad_leido': str(item.get('texto_cantidad_leido') or item.get('plantas') or '').strip(),
                    'variedad': var_final,
                    'producto_maestro': pm_final,
                    'sugerencias': sugerencias[:5],
                    'plantas': plantas_val,
                    'contenedores': cont_val,
                    'tipo_contenedor': t_cont,
                    'requiere_revision': requiere_revision,
                }
            )

        pm_principal = (datos_brutos.get('producto_maestro') or '').strip().upper()
        if pm_principal not in maestro_dict:
            if conteo_pm:
                pm_principal = max(conteo_pm, key=conteo_pm.get)
            else:
                pm_principal = pm_contexto

        datos_extraidos = {
            'numero_factura': str(datos_brutos.get('numero_factura') or '').strip(),
            'fecha_factura': str(datos_brutos.get('fecha_factura') or '').strip(),
            'producto_maestro': pm_principal,
            'identificadas_count': identificadas_count,
            'revision_count': revision_count,
            'variedades': filas_procesadas,
        }

        return (
            {
                'ok': True,
                'mensaje': (
                    f"Factura leída: {identificadas_count} variedad(es) identificada(s)"
                    + (f" y {revision_count} marcada(s) para revisión manual." if revision_count > 0 else '.')
                ),
                'datos': datos_extraidos,
            },
            200,
        )
    except Exception as e:
        err_str = str(e)
        if '503' in err_str or 'UNAVAILABLE' in err_str or 'demand' in err_str.lower():
            mensaje_amigable = (
                'Google Gemini está experimentando alta demanda momentánea en sus servidores (Error 503). '
                'Espera 5 segundos y vuelve a pulsar el botón para escanear.'
            )
        elif '429' in err_str or 'RESOURCE_EXHAUSTED' in err_str or 'quota' in err_str.lower():
            mensaje_amigable = (
                'Límite de consultas por minuto alcanzado temporalmente en Google Gemini (Error 429). '
                'Espera unos segundos y reintenta.'
            )
        elif 'timed out' in err_str.lower() or 'timeout' in err_str.lower():
            mensaje_amigable = (
                'Tiempo de espera agotado al conectar con Google Gemini. '
                'Verifica tu conexión y vuelve a pulsar para reintentar.'
            )
        else:
            mensaje_amigable = f'No se pudo extraer el texto de la guía física: {err_str}'

        return ({'ok': False, 'error': mensaje_amigable}, 500)
