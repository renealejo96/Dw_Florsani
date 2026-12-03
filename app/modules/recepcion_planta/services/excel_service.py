"""
Generación de reportes CSV y Excel (.xlsx) para el Módulo de Recepción y Calidad de Planta.
Replica al 100% las 2 hojas profesionales (Informe Semanal Consolidado + Detalle Técnico Parámetros).
"""

import csv
import io
import openpyxl
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from sqlalchemy.orm import selectinload

from app.modules.recepcion_planta.models import (
    RecepcionEvaluacionVariedad,
    RecepcionGuia,
    fecha_actual_local,
)
from app.modules.recepcion_planta.services.catalog_service import obtener_parametros_activos


def generar_csv_recepciones() -> tuple[bytes, str]:
    parametros_todos = obtener_parametros_activos()
    out = io.StringIO()
    out.write('\ufeff')
    writer = csv.writer(out, delimiter=';')

    encabezados = [
        'Semana (YYWW)',
        'Fecha Recepcion',
        'Codigo Guia',
        'Estado Flujo',
        'Asegurador Responsable',
        'Producto Maestro',
        '% Calidad Producto Maestro',
        'Calificacion Producto Maestro (/3.00)',
        'Variedad',
        'Tipo Contenedor',
        'Plantas Recibidas',
        'Contenedores Recibidos',
        'Plantas por Contenedor (1ra Revision)',
        'Contenedores a Revisar (10%)',
        'Total Plantas a Calificar (15 c/u: 5-5-5)',
        '% Calidad Variedad',
        'Calificacion Variedad (/3.00)',
        'Estado Variedad',
    ]
    for p in parametros_todos:
        encabezados.append(f"{p['nombre_corto']} (1-3)")
        encabezados.append(f"{p['nombre_corto']} Observacion")

    writer.writerow(encabezados)

    guias = (
        RecepcionGuia.query
        .options(selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros))
        .order_by(RecepcionGuia.fecha_recepcion.desc(), RecepcionGuia.id.desc())
        .all()
    )

    for g in guias:
        fecha_fmt = g.fecha_recepcion.strftime('%Y-%m-%d') if g.fecha_recepcion else ''
        for v in g.variedades:
            mapa_p = {p.codigo_parametro: p for p in v.parametros}
            fila = [
                g.semana,
                fecha_fmt,
                g.codigo_guia,
                g.estado_flujo,
                g.responsable,
                g.producto_maestro,
                f"{g.porcentaje_calidad_maestro:.1f}%",
                f"{g.calificacion_producto_maestro:.2f}",
                v.variedad,
                v.tipo_contenedor,
                v.plantas_recibidas,
                v.contenedores_recibidos,
                f"{v.plantas_por_contenedor:.2f}",
                v.contenedores_a_revisar,
                v.total_plantas_a_revisar,
                f"{v.porcentaje_calidad:.1f}%",
                f"{v.calificacion_variedad:.2f}",
                v.estado_calidad,
            ]
            for p_def in parametros_todos:
                obj_p = mapa_p.get(p_def['codigo'])
                fila.append(obj_p.puntaje if obj_p else '')
                fila.append(obj_p.observacion if obj_p else '')
            writer.writerow(fila)

    fecha_archivo = fecha_actual_local().strftime('%Y%m%d')
    filename = f'recepcion_calidad_planta_{fecha_archivo}.csv'
    return out.getvalue().encode('utf-8'), filename


def generar_excel_recepciones(pk=None, ids_param: str = '', semana_param: str = '') -> tuple[bytes, str]:
    parametros_todos = obtener_parametros_activos()
    wb = openpyxl.Workbook()

    ws1 = wb.active
    ws1.title = 'Informe Semanal Consolidado'
    ws1.views.sheetView[0].showGridLines = True

    ws2 = wb.create_sheet('Detalle Técnico Parámetros')
    ws2.views.sheetView[0].showGridLines = True

    fill_header_dark = PatternFill(start_color='112218', end_color='112218', fill_type='solid')
    fill_header_table = PatternFill(start_color='15803D', end_color='15803D', fill_type='solid')
    font_title = Font(color='FFFFFF', bold=True, size=13)
    font_sub = Font(color='D1FAE5', size=9.5, italic=True)
    font_meta = Font(color='FFFFFF', size=9, bold=True)
    font_header_table = Font(color='FFFFFF', bold=True, size=9.5)

    fill_totals = PatternFill(start_color='F1F5F9', end_color='F1F5F9', fill_type='solid')
    font_totals = Font(color='0F172A', bold=True, size=10)

    fill_optimo = PatternFill(start_color='DCFCE7', end_color='DCFCE7', fill_type='solid')
    font_optimo = Font(color='166534', bold=True)
    fill_regular = PatternFill(start_color='FEF9C3', end_color='FEF9C3', fill_type='solid')
    font_regular = Font(color='854D0E', bold=True)
    fill_grave = PatternFill(start_color='FEE2E2', end_color='FEE2E2', fill_type='solid')
    font_grave = Font(color='991B1B', bold=True)

    fill_warn_diff = PatternFill(start_color='FEF3C7', end_color='FEF3C7', fill_type='solid')
    font_warn_diff = Font(color='B45309', bold=True)

    thin_border = Border(
        left=Side(style='thin', color='CBD5E1'),
        right=Side(style='thin', color='CBD5E1'),
        top=Side(style='thin', color='CBD5E1'),
        bottom=Side(style='thin', color='CBD5E1'),
    )
    totals_border = Border(
        left=Side(style='thin', color='94A3B8'),
        right=Side(style='thin', color='94A3B8'),
        top=Side(style='thin', color='0F172A'),
        bottom=Side(style='double', color='0F172A'),
    )

    q = RecepcionGuia.query.options(
        selectinload(RecepcionGuia.variedades).selectinload(RecepcionEvaluacionVariedad.parametros),
        selectinload(RecepcionGuia.fotos),
    )

    if pk:
        guias = q.filter(RecepcionGuia.id == pk).all()
    elif ids_param:
        ids_list = [int(x) for x in ids_param.split(',') if x.strip().isdigit()]
        guias = (
            q.filter(RecepcionGuia.id.in_(ids_list))
            .order_by(RecepcionGuia.fecha_recepcion.asc(), RecepcionGuia.id.asc())
            .all()
            if ids_list else []
        )
    elif semana_param:
        guias = (
            q.filter(RecepcionGuia.semana == semana_param)
            .order_by(RecepcionGuia.fecha_recepcion.asc(), RecepcionGuia.id.asc())
            .all()
        )
    else:
        guias = (
            q.order_by(RecepcionGuia.semana.desc(), RecepcionGuia.fecha_recepcion.asc(), RecepcionGuia.id.asc())
            .all()
        )

    semanas_set = sorted(list({g.semana for g in guias if g.semana}), reverse=True)
    semana_label = semana_param if semana_param else (', '.join(semanas_set) if semanas_set else 'General')
    fecha_hoy_fmt = fecha_actual_local().strftime('%d/%m/%Y')

    # =========================================================================
    # HOJA 1: INFORME SEMANAL CONSOLIDADO
    # =========================================================================
    ws1.merge_cells('A1:X1')
    c_title = ws1.cell(row=1, column=1, value='INFORME GENERAL SEMANAL DE RECEPCIÓN Y CONTROL DE CALIDAD DE PLANTA')
    c_title.fill = fill_header_dark
    c_title.font = font_title
    c_title.alignment = Alignment(horizontal='center', vertical='center')
    ws1.row_dimensions[1].height = 28

    ws1.merge_cells('A2:X2')
    c_sub = ws1.cell(row=2, column=1, value='Consolidado General de Entregas · Novedades de Envío, Descargue Físico y Auditoría Fitosanitaria')
    c_sub.fill = fill_header_dark
    c_sub.font = font_sub
    c_sub.alignment = Alignment(horizontal='center', vertical='center')
    ws1.row_dimensions[2].height = 20

    ws1.merge_cells('A3:X3')
    c_meta = ws1.cell(
        row=3,
        column=1,
        value=f'Semana: {semana_label}  |  Fecha de Emisión: {fecha_hoy_fmt}  |  Total Recepciones: {len(guias)}  |  Estado: Reporte Oficial de Auditoría',
    )
    c_meta.fill = fill_header_dark
    c_meta.font = font_meta
    c_meta.alignment = Alignment(horizontal='center', vertical='center')
    ws1.row_dimensions[3].height = 22

    encabezados_semanal = [
        'Semana (YYWW)',
        'Fecha Recepción',
        'N° Factura(s) / Guía(s)',
        'Código Recepción',
        'Producto Maestro',
        'Variedad Evaluada',
        'Tipo Contenedor',
        'Plantas Factura',
        'Plantas Físicas Recibidas',
        'Diferencia Plantas (+/-)',
        'Bandejas/Gavetas Factura',
        'Bandejas/Gavetas Recibidas',
        'Diferencia Bandejas/Gavetas (+/-)',
        '¿Novedades en Descargue?',
        'Responsable de Descargue',
        'Observaciones de Descargue Físico',
        '% Calidad Variedad',
        'Calificación (/3.00)',
        'Estado Calidad',
        '¿Alerta Empaque Crítica?',
        'Muestreo 10% (Unidades)',
        'Plantas Calificadas (15 c/u: 5-5-5)',
        'Asegurador de Calidad',
        'Novedades y Hallazgos Calidad de Planta',
    ]
    ws1.append([''] * len(encabezados_semanal))
    ws1.append(encabezados_semanal)
    ws1.row_dimensions[5].height = 28

    for col_idx in range(1, len(encabezados_semanal) + 1):
        c = ws1.cell(row=5, column=col_idx)
        c.fill = fill_header_table
        c.font = font_header_table
        c.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

    row_num1 = 6
    tot_pl_fac = tot_pl_rec = tot_pl_dif = 0
    tot_cont_fac = tot_cont_rec = tot_cont_dif = 0
    suma_ponderada_calidad = 0.0
    suma_plantas_calidad = 0
    conteo_guias_novedad = 0

    novedades_envio = []
    novedades_descargue = []
    novedades_calidad = []

    for g in guias:
        fecha_fmt = g.fecha_recepcion.strftime('%d/%m/%Y') if g.fecha_recepcion else ''
        if g.tiene_novedades_descargue:
            conteo_guias_novedad += 1
            novedades_descargue.append(
                f"Guía {g.codigo_guia} ({g.producto_maestro} - {g.responsable_descargue or g.responsable}): "
                + (g.observaciones_descargue or 'Novedades físicas reportadas en descargue.')
            )

        for v in g.variedades:
            mapa_p = {p.codigo_parametro: p for p in v.parametros}

            resumen_obs_calidad = []
            for p_def in parametros_todos:
                obj_p = mapa_p.get(p_def['codigo'])
                if obj_p:
                    etiq = 'Óptimo' if obj_p.puntaje == 3 else ('Regular' if obj_p.puntaje == 2 else 'Grave')
                    if obj_p.observacion:
                        resumen_obs_calidad.append(f"{p_def['nombre_corto']} ({obj_p.puntaje}/3 {etiq}): {obj_p.observacion}")
                    elif obj_p.puntaje < 3:
                        resumen_obs_calidad.append(f"{p_def['nombre_corto']} ({obj_p.puntaje}/3 {etiq})")

            obs_calidad_texto = ' | '.join(resumen_obs_calidad) if resumen_obs_calidad else 'Conforme (100% Óptimo)'
            estado_legible = 'ÓPTIMO' if v.estado_calidad == 'MUY_BUENO' else ('REGULAR' if v.estado_calidad == 'REGULAR' else 'GRAVE')

            plantas_fac = v.plantas_factura or v.plantas_recibidas
            plantas_rec = v.plantas_recibidas
            dif_pl = plantas_rec - plantas_fac

            cont_fac = v.contenedores_factura or v.contenedores_recibidos
            cont_rec = v.contenedores_recibidos
            dif_cont = cont_rec - cont_fac

            tot_pl_fac += plantas_fac
            tot_pl_rec += plantas_rec
            tot_pl_dif += dif_pl
            tot_cont_fac += cont_fac
            tot_cont_rec += cont_rec
            tot_cont_dif += dif_cont

            if v.porcentaje_calidad > 0 and plantas_rec > 0:
                suma_ponderada_calidad += (v.porcentaje_calidad * plantas_rec)
                suma_plantas_calidad += plantas_rec

            if dif_pl != 0 or dif_cont != 0:
                novedades_envio.append(
                    f"{g.producto_maestro} - {v.variedad} (Factura {g.numero_factura or g.codigo_guia}): "
                    f"Diferencia de {dif_pl:+d} plantas y {dif_cont:+d} {v.tipo_contenedor.lower()}s."
                )

            if v.estado_calidad != 'MUY_BUENO' or v.alerta_empaque:
                novedades_calidad.append(
                    f"{g.producto_maestro} - {v.variedad}: Estado {estado_legible} ({v.porcentaje_calidad:.1f}%). {obs_calidad_texto}"
                )

            dif_pl_str = f'{dif_pl:+d}' if dif_pl != 0 else '0 (Exacto)'
            dif_cont_str = f'{dif_cont:+d}' if dif_cont != 0 else '0 (Exacto)'
            nov_descargue_str = 'SÍ (Con Novedad)' if (g.tiene_novedades_descargue or dif_pl != 0 or dif_cont != 0) else 'NO'
            alerta_empaque_str = 'SÍ (¡Crítica!)' if (v.alerta_empaque or g.alerta_empaque_critica) else 'NO'

            fila_semanal = [
                g.semana,
                fecha_fmt,
                g.numero_factura or 'S/N',
                g.codigo_guia,
                g.producto_maestro,
                v.variedad,
                v.tipo_contenedor,
                plantas_fac,
                plantas_rec,
                dif_pl_str,
                cont_fac,
                cont_rec,
                dif_cont_str,
                nov_descargue_str,
                g.responsable_descargue or g.responsable,
                g.observaciones_descargue or 'Sin novedades reportadas',
                round(v.porcentaje_calidad, 1),
                round(v.calificacion_variedad, 2),
                estado_legible,
                alerta_empaque_str,
                v.contenedores_a_revisar,
                v.total_plantas_a_revisar,
                g.responsable,
                obs_calidad_texto,
            ]
            ws1.append(fila_semanal)

            for c_i in range(1, len(fila_semanal) + 1):
                cell_item = ws1.cell(row=row_num1, column=c_i)
                cell_item.border = thin_border
                cell_item.alignment = Alignment(vertical='center', wrap_text=(c_i in (16, 24)))

            for c_center in (1, 2, 4, 7, 10, 13, 14, 17, 18, 19, 20, 21, 22):
                ws1.cell(row=row_num1, column=c_center).alignment = Alignment(horizontal='center', vertical='center')

            if dif_pl != 0:
                ws1.cell(row=row_num1, column=10).fill = fill_warn_diff
                ws1.cell(row=row_num1, column=10).font = font_warn_diff

            if dif_cont != 0:
                ws1.cell(row=row_num1, column=13).fill = fill_warn_diff
                ws1.cell(row=row_num1, column=13).font = font_warn_diff

            if nov_descargue_str.startswith('SÍ'):
                ws1.cell(row=row_num1, column=14).fill = fill_grave
                ws1.cell(row=row_num1, column=14).font = font_grave

            cell_est = ws1.cell(row=row_num1, column=19)
            if estado_legible == 'ÓPTIMO':
                cell_est.fill = fill_optimo
                cell_est.font = font_optimo
            elif estado_legible == 'REGULAR':
                cell_est.fill = fill_regular
                cell_est.font = font_regular
            else:
                cell_est.fill = fill_grave
                cell_est.font = font_grave

            if alerta_empaque_str.startswith('SÍ'):
                ws1.cell(row=row_num1, column=20).fill = fill_grave
                ws1.cell(row=row_num1, column=20).font = font_grave

            row_num1 += 1

    # Fila de Totales Consolidados
    prom_ponderado_sem = (suma_ponderada_calidad / suma_plantas_calidad) if suma_plantas_calidad > 0 else 0.0
    dif_pl_tot_str = f'{tot_pl_dif:+d} pl' if tot_pl_dif != 0 else '0 pl (Exacto)'
    dif_cont_tot_str = f'{tot_cont_dif:+d}' if tot_cont_dif != 0 else '0 (Exacto)'

    ws1.merge_cells(f'A{row_num1}:G{row_num1}')
    c_tot_label = ws1.cell(row=row_num1, column=1, value='TOTALES CONSOLIDADOS DE LA SEMANA')
    c_tot_label.font = font_totals
    c_tot_label.alignment = Alignment(horizontal='right', vertical='center')

    ws1.cell(row=row_num1, column=8, value=tot_pl_fac).font = font_totals
    ws1.cell(row=row_num1, column=9, value=tot_pl_rec).font = font_totals
    c_tot_dif_pl = ws1.cell(row=row_num1, column=10, value=dif_pl_tot_str)
    c_tot_dif_pl.font = font_totals
    c_tot_dif_pl.alignment = Alignment(horizontal='center', vertical='center')
    if tot_pl_dif != 0:
        c_tot_dif_pl.fill = fill_warn_diff

    ws1.cell(row=row_num1, column=11, value=tot_cont_fac).font = font_totals
    ws1.cell(row=row_num1, column=12, value=tot_cont_rec).font = font_totals
    c_tot_dif_cont = ws1.cell(row=row_num1, column=13, value=dif_cont_tot_str)
    c_tot_dif_cont.font = font_totals
    c_tot_dif_cont.alignment = Alignment(horizontal='center', vertical='center')
    if tot_cont_dif != 0:
        c_tot_dif_cont.fill = fill_warn_diff

    c_tot_nov = ws1.cell(
        row=row_num1,
        column=14,
        value=f'{conteo_guias_novedad} con novedad' if conteo_guias_novedad > 0 else 'Conforme',
    )
    c_tot_nov.font = font_totals
    c_tot_nov.alignment = Alignment(horizontal='center', vertical='center')

    ws1.cell(row=row_num1, column=15, value='')
    ws1.cell(row=row_num1, column=16, value='')

    c_tot_pct = ws1.cell(row=row_num1, column=17, value=round(prom_ponderado_sem, 1))
    c_tot_pct.font = font_totals
    c_tot_pct.alignment = Alignment(horizontal='center', vertical='center')
    if prom_ponderado_sem >= 86.7:
        c_tot_pct.fill = fill_optimo
    elif prom_ponderado_sem >= 61.7:
        c_tot_pct.fill = fill_regular
    else:
        c_tot_pct.fill = fill_grave

    c_tot_calif = ws1.cell(row=row_num1, column=18, value=round((prom_ponderado_sem / 100.0) * 3.0, 2))
    c_tot_calif.font = font_totals
    c_tot_calif.alignment = Alignment(horizontal='center', vertical='center')

    for c_rest in range(19, 25):
        ws1.cell(row=row_num1, column=c_rest, value='')

    for c_i in range(1, 25):
        cell_t = ws1.cell(row=row_num1, column=c_i)
        cell_t.border = totals_border
        if not cell_t.fill.start_color or cell_t.fill.start_color.rgb == '00000000':
            cell_t.fill = fill_totals

    ws1.row_dimensions[row_num1].height = 24

    # Resumen Ejecutivo de Novedades
    sec_row = row_num1 + 2
    ws1.merge_cells(f'A{sec_row}:X{sec_row}')
    c_sec_tit = ws1.cell(row=sec_row, column=1, value='RESUMEN EJECUTIVO DE NOVEDADES Y DICTAMEN DE LA SEMANA')
    c_sec_tit.fill = PatternFill(start_color='1E293B', end_color='1E293B', fill_type='solid')
    c_sec_tit.font = Font(color='FFFFFF', bold=True, size=11)
    c_sec_tit.alignment = Alignment(horizontal='left', vertical='center', indent=1)
    ws1.row_dimensions[sec_row].height = 24

    sec_row += 1
    ws1.merge_cells(f'A{sec_row}:X{sec_row}')
    ws1.cell(row=sec_row, column=1, value='1. Novedades de Envío y Facturación (Diferencias Factura vs Conteo Físico):').font = Font(bold=True, color='0F172A', size=10)
    sec_row += 1

    if novedades_envio:
        for item_nov in novedades_envio:
            ws1.merge_cells(f'A{sec_row}:X{sec_row}')
            ws1.cell(row=sec_row, column=1, value=f'  • {item_nov}').font = font_warn_diff
            sec_row += 1
    else:
        ws1.merge_cells(f'A{sec_row}:X{sec_row}')
        ws1.cell(row=sec_row, column=1, value='  ✓ Conforme: Cantidades físicas recibidas coinciden exactamente con la factura / guía.').font = font_optimo
        sec_row += 1

    ws1.merge_cells(f'A{sec_row}:X{sec_row}')
    ws1.cell(row=sec_row, column=1, value='2. Novedades en Descargue Físico (Estado de Furgón, Estiba e Incidencias en Finca):').font = Font(bold=True, color='0F172A', size=10)
    sec_row += 1

    if novedades_descargue:
        for item_nov in novedades_descargue:
            ws1.merge_cells(f'A{sec_row}:X{sec_row}')
            ws1.cell(row=sec_row, column=1, value=f'  • {item_nov}').font = font_grave
            sec_row += 1
    else:
        ws1.merge_cells(f'A{sec_row}:X{sec_row}')
        ws1.cell(row=sec_row, column=1, value='  ✓ Conforme: Descargue físico realizado sin novedades de estiba, roturas ni faltantes.').font = font_optimo
        sec_row += 1

    ws1.merge_cells(f'A{sec_row}:X{sec_row}')
    ws1.cell(row=sec_row, column=1, value='3. Novedades y Dictamen de Calidad de Planta (Alertas Fitosanitarias, Raíz, Follaje y Empaque):').font = Font(bold=True, color='0F172A', size=10)
    sec_row += 1

    if novedades_calidad:
        for item_nov in novedades_calidad:
            ws1.merge_cells(f'A{sec_row}:X{sec_row}')
            ws1.cell(row=sec_row, column=1, value=f'  • {item_nov}').font = font_grave
            sec_row += 1
    else:
        ws1.merge_cells(f'A{sec_row}:X{sec_row}')
        ws1.cell(row=sec_row, column=1, value='  ✓ Conforme: Todos los lotes y variedades cumplen con el estándar óptimo de calidad vegetal.').font = font_optimo
        sec_row += 1

    anchos_ws1 = {
        'A': 15, 'B': 14, 'C': 20, 'D': 18, 'E': 18, 'F': 22, 'G': 16,
        'H': 16, 'I': 16, 'J': 18, 'K': 16, 'L': 16, 'M': 18, 'N': 18,
        'O': 22, 'P': 32, 'Q': 16, 'R': 14, 'S': 16, 'T': 16, 'U': 16,
        'V': 18, 'W': 22, 'X': 45,
    }
    for col_letter, ancho in anchos_ws1.items():
        ws1.column_dimensions[col_letter].width = ancho

    # =========================================================================
    # HOJA 2: DETALLE TÉCNICO Y PARÁMETROS DE CALIDAD
    # =========================================================================
    encabezados_tecnicos = [
        'Semana', 'Fecha', 'Código Recepción', 'N° Factura', 'Producto Maestro',
        'Variedad', 'Tipo Contenedor', 'Plantas Recibidas', 'Contenedores',
        '% Calidad Variedad', 'Calificación (/3.00)', 'Estado Variedad',
        '¿Alerta Empaque?', 'Resumen Observaciones',
    ]
    for p in parametros_todos:
        encabezados_tecnicos.append(f"{p['nombre_corto']} (1-3)")
        encabezados_tecnicos.append(f"{p['nombre_corto']} Obs")

    ws2.append(encabezados_tecnicos)
    ws2.row_dimensions[1].height = 28
    for col_idx in range(1, len(encabezados_tecnicos) + 1):
        c2 = ws2.cell(row=1, column=col_idx)
        c2.fill = fill_header_table
        c2.font = font_header_table
        c2.alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

    row_num2 = 2
    for g in guias:
        fecha_fmt = g.fecha_recepcion.strftime('%d/%m/%Y') if g.fecha_recepcion else ''
        for v in g.variedades:
            mapa_p = {p.codigo_parametro: p for p in v.parametros}
            resumen_obs_partes = []
            for p_def in parametros_todos:
                obj_p = mapa_p.get(p_def['codigo'])
                if obj_p and obj_p.observacion:
                    resumen_obs_partes.append(f"{p_def['nombre_corto']} ({obj_p.puntaje}/3): {obj_p.observacion}")

            resumen_obs_texto = ' | '.join(resumen_obs_partes) if resumen_obs_partes else '100% Conforme'
            estado_legible = 'ÓPTIMO' if v.estado_calidad == 'MUY_BUENO' else ('REGULAR' if v.estado_calidad == 'REGULAR' else 'GRAVE')

            fila_tec = [
                g.semana,
                fecha_fmt,
                g.codigo_guia,
                g.numero_factura or 'S/N',
                g.producto_maestro,
                v.variedad,
                v.tipo_contenedor,
                v.plantas_recibidas,
                v.contenedores_recibidos,
                round(v.porcentaje_calidad, 1),
                round(v.calificacion_variedad, 2),
                estado_legible,
                'SÍ' if (v.alerta_empaque or g.alerta_empaque_critica) else 'NO',
                resumen_obs_texto,
            ]
            for p_def in parametros_todos:
                obj_p = mapa_p.get(p_def['codigo'])
                fila_tec.append(obj_p.puntaje if obj_p else 3)
                fila_tec.append(obj_p.observacion if obj_p else '')

            ws2.append(fila_tec)

            for c_i in range(1, len(fila_tec) + 1):
                c = ws2.cell(row=row_num2, column=c_i)
                c.border = thin_border
                c.alignment = Alignment(vertical='center', wrap_text=(c_i == 14 or (c_i >= 15 and c_i % 2 == 0)))

            c_est2 = ws2.cell(row=row_num2, column=12)
            if estado_legible == 'ÓPTIMO':
                c_est2.fill = fill_optimo
                c_est2.font = font_optimo
            elif estado_legible == 'REGULAR':
                c_est2.fill = fill_regular
                c_est2.font = font_regular
            else:
                c_est2.fill = fill_grave
                c_est2.font = font_grave

            for idx_p in range(len(parametros_todos)):
                col_pts = 15 + (idx_p * 2)
                c_pts = ws2.cell(row=row_num2, column=col_pts)
                c_pts.alignment = Alignment(horizontal='center', vertical='center')
                if c_pts.value == 3:
                    c_pts.fill = fill_optimo
                    c_pts.font = font_optimo
                elif c_pts.value == 2:
                    c_pts.fill = fill_regular
                    c_pts.font = font_regular
                elif c_pts.value == 1:
                    c_pts.fill = fill_grave
                    c_pts.font = font_grave

            row_num2 += 1

    for col in ws2.columns:
        max_len = max(len(str(cell.value or '')) for cell in col)
        col_letter = get_column_letter(col[0].column)
        ws2.column_dimensions[col_letter].width = min(max(max_len + 3, 11), 45)

    buffer = io.BytesIO()
    wb.save(buffer)
    buffer.seek(0)

    fecha_archivo = fecha_actual_local().strftime('%Y%m%d')
    if semana_param:
        nombre_archivo = f'informe_general_calidad_semana_{semana_param}_{fecha_archivo}.xlsx'
    elif pk and guias:
        nombre_archivo = f'informe_calidad_{guias[0].codigo_guia}_{fecha_archivo}.xlsx'
    else:
        nombre_archivo = f'informe_general_semanal_calidad_{fecha_archivo}.xlsx'

    return buffer.getvalue(), nombre_archivo
