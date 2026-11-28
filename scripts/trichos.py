import os
import pandas as pd
from difflib import get_close_matches
from datetime import datetime

# ==============================================================================
# PARAMETROS EDITABLES
# ==============================================================================
ARCHIVO_EXCEL = "ec edades y separaciones.xlsx"
HOJA_EXCEL = "Hoja1"

# Nombre del archivo de salida solicitado
NOMBRE_ARCHIVO_SALIDA = "trichos.xlsx"

# ------------------------------------------------------------------------------
# CONTROL DE ACTIVIDAD GLOBAL (SIEMBRA / PODA):
# - None o "TODAS": no filtra por actividad a nivel global; procesa tanto SIEMBRA
#                   como PODA identificando la actividad exacta de cada bloque/cama.
# - "SIEMBRA": filtra todo el reporte únicamente para camas de SIEMBRA.
# - "PODA": filtra todo el reporte únicamente para camas de PODA.
# ------------------------------------------------------------------------------
FILTRO_ACTIVIDAD_GLOBAL = None

# Si quieres todos los bloques, deja None.
# Si quieres solo algunos, usa una lista, por ejemplo: ['BL  11', 'BL  12']
BLOQUES_OBJETIVO = None

# Mapeo de nombres de cultivo a los valores en 'producto maestro' de ec edades y separaciones.xlsx
ALIAS_CULTIVO = {
    "GYPSOPHILA": ["BILLION LIGHTS", "G49", "G5", "GYPSOPHILA", "SMALL BLOOM", "BILLION LIGTHS"],
    "BILLION LIGHTS": ["BILLION LIGHTS", "G49", "G5", "GYPSOPHILA"],
    "HYPERICUM": ["HYPERICUM"],
    "VERONICA": ["VERONICA"],
    "SOLIDAGO": ["SOLIDAGO"],
}

# ==============================================================================
# SOLICITUDES CONFIGURADAS
# Cada solicitud agrupa respetando la edad exacta de cada cama.
# Si en un bloque hay camas consecutivas pero una de ellas tiene una edad diferente
# (o falta), se corta el tramo generando los grupos separados exactos.
# ==============================================================================
SOLICITUDES = [
    # 1. Edad 5 gypsophila (turbo root, humi, trichoeb, glioceb) drench
    {
        "cultivo": "GYPSOPHILA",
        "edades": [5],
        "bomba": "TURBO ROOT, HUMI, TRICHOEB, GLIOCEB",
        "clasificacion": "DRENCH",
        "actividad": None,
    },
    # 2. edad 2 hypericum (raizal, trichoeb, k-tionic, glioceb) trichos
    {
        "cultivo": "HYPERICUM",
        "edades": [2],
        "bomba": "RAIZAL, TRICHOEB, K-TIONIC, GLIOCEB",
        "clasificacion": "TRICHOS",
        "actividad": None,
    },
    # 3. veronica edad 2,3,4 (pilatus, raizal, turbo root, k-tionic) enraizante
    {
        "cultivo": "VERONICA",
        "edades": [2, 3, 4],
        "bomba": "PILATUS, RAIZAL, TURBO ROOT, K-TIONIC",
        "clasificacion": "ENRAIZANTE",
        "actividad": None,
    },
    # 4. gypsophila edad 3 (nemateb fulminante, pilatus, turbo root, arthtroeb) drench
    {
        "cultivo": "GYPSOPHILA",
        "edades": [3],
        "bomba": "NEMATEB FULMINANTE, PILATUS, TURBO ROOT, ARTHROEB",
        "clasificacion": "DRENCH",
        "actividad": None,
    },
    # 5. hypericum y gypsophila edad 4, veronica edad 5 (trichoeb, arthroeb, ktionic) 
    {
        "cultivo": "HYPERICUM",
        "edades": [4],
        "bomba": "TRICHOEB, ARTHROEB, K-TIONIC",
        "clasificacion": "TRICHOS",
        "actividad": None,
    },
    {
        "cultivo": "VERONICA",
        "edades": [5],
        "bomba": "TRICHOEB, ARTHROEB, K-TIONIC",
        "clasificacion": "TRICHOS",
        "actividad": None,
    },
    {
        "cultivo": "GYPSOPHILA",
        "edades": [4],
        "bomba": "TRICHOEB, ARTHROEB, K-TIONIC",
        "clasificacion": "TRICHOS",
        "actividad": None,
    },
    # 6. solidago edad 4 (trichoeb, k-tionic) trichos
    {
        "cultivo": "SOLIDAGO",
        "edades": [4],
        "bomba": "TRICHOEB, K-TIONIC",
        "clasificacion": "TRICHOS",
        "actividad": None,
    },
    # 7. hypericum, veronica, edad 6 (glioceb, nemateb, pilatus) biologicos
    {
        "cultivo": "HYPERICUM",
        "edades": [6],
        "bomba": "GLIOCEB, NEMATEB, PILATUS",
        "clasificacion": "BIOLOGICOS",
        "actividad": None,
    },
    {
        "cultivo": "VERONICA",
        "edades": [6],
        "bomba": "GLIOCEB, NEMATEB, PILATUS",
        "clasificacion": "BIOLOGICOS",
        "actividad": None,
    },
    # 8. gypsophila edad 6 (glioceb, trichoeb, fulminante) biologicos
    {
        "cultivo": "GYPSOPHILA",
        "edades": [6],
        "bomba": "GLIOCEB, TRICHOEB, FULMINANTE",
        "clasificacion": "BIOLOGICOS",
        "actividad": None,
    },
    # 9. solidago edad 6 (glioceb, pilatus) trichos
    {
        "cultivo": "SOLIDAGO",
        "edades": [6],
        "bomba": "GLIOCEB, PILATUS",
        "clasificacion": "TRICHOS",
        "actividad": None,
    },
    # 10. gypsophila edad 8 y 10 (sulfato de potasio) drench
    {
        "cultivo": "GYPSOPHILA",
        "edades": [8, 10],
        "bomba": "SULFATO DE POTASIO",
        "clasificacion": "DRENCH",
        "actividad": None,
    },
    # 11. solidago edad 3,5,6,7,8 (tradecorp hierro, nitrato de calcio imp) drench hierro
    {
        "cultivo": "SOLIDAGO",
        "edades": [3, 5, 6, 7, 8],
        "bomba": "TRADECORP HIERRO, NITRATO DE CALCIO IMP",
        "clasificacion": "DRENCH HIERRO",
        "actividad": None,
    },
    # 12. solidago edad 2,4 (tradecorp) drench hierro
    {
        "cultivo": "SOLIDAGO",
        "edades": [2, 4],
        "bomba": "TRADECORP",
        "clasificacion": "DRENCH HIERRO",
        "actividad": None,
    },
    # 13. veronica edad 5,7,9 (SULFATO MAGNESIO TECNICO F) drench hierro
    {
        "cultivo": "VERONICA",
        "edades": [5, 7, 9],
        "bomba": "SULFATO MAGNESIO TECNICO F",
        "clasificacion": "DRENCH HIERRO",
        "actividad": None,
    },
    # 13. veronica edad 3 solo siembra (SULFATO MAGNESIO TECNICO F)solo poda drench hierro
    {
        "cultivo": "VERONICA",
        "edades": [3],
        "bomba": "SULFATO MAGNESIO TECNICO F",
        "clasificacion": "DRENCH HIERRO",
        "actividad": "Siembra",
    },
]


def limpiar_nombre_hoja(texto, largo_max=31):
    inval = ['\\', '/', '*', '?', ':', '[', ']']
    nombre = str(texto)
    for c in inval:
        nombre = nombre.replace(c, "_")
    return nombre[:largo_max]


def buscar_columna(df, nombre_objetivo):
    nombre_norm = nombre_objetivo.strip().lower()
    for col in df.columns:
        if str(col).strip().lower() == nombre_norm:
            return col
    return None


def obtener_productos_maestros(cultivo):
    cultivo_norm = str(cultivo).upper().strip()
    return ALIAS_CULTIVO.get(cultivo_norm, [cultivo_norm])


def formatear_estilo_excel(writer, nombre_hoja, df_datos):
    """Aplica encabezados institucionales, autofiltros y ajuste de columnas."""
    try:
        from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
        from openpyxl.utils import get_column_letter

        ws = writer.sheets[nombre_hoja]

        # Estilo de encabezado institucional
        fill_header = PatternFill(start_color="1F4E78", end_color="1F4E78", fill_type="solid")
        font_header = Font(name="Segoe UI", size=10, bold=True, color="FFFFFF")
        font_data = Font(name="Segoe UI", size=10)
        border_thin = Border(
            left=Side(style='thin', color='D9D9D9'),
            right=Side(style='thin', color='D9D9D9'),
            top=Side(style='thin', color='D9D9D9'),
            bottom=Side(style='thin', color='D9D9D9')
        )

        for col_idx in range(1, len(df_datos.columns) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.fill = fill_header
            cell.font = font_header
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)

        for row in ws.iter_rows(min_row=2, max_row=ws.max_row, min_col=1, max_col=ws.max_column):
            for cell in row:
                cell.font = font_data
                cell.border = border_thin

        # Habilitar autofiltro en la fila de encabezados
        ws.auto_filter.ref = ws.dimensions
        ws.freeze_panes = "A2"

        # Ajuste automático del ancho de columnas
        for col in ws.columns:
            max_len = max(len(str(cell.value or '')) for cell in col)
            col_letter = get_column_letter(col[0].column)
            ws.column_dimensions[col_letter].width = max(max_len + 3, 11)

    except Exception as e:
        print(f"Nota: Formato en hoja '{nombre_hoja}' no aplicado ({e})")


def main():
    if not os.path.exists(ARCHIVO_EXCEL):
        print(f"Error: no se encontró el archivo de entrada '{ARCHIVO_EXCEL}'.")
        return

    df = pd.read_excel(ARCHIVO_EXCEL, sheet_name=HOJA_EXCEL)

    col_producto = buscar_columna(df, "producto maestro")
    col_edad = buscar_columna(df, "edad_real")
    col_actividad = buscar_columna(df, "actividad")
    col_cama = buscar_columna(df, "n_cama")
    col_bloque = buscar_columna(df, "blq")
    col_cama_estandar = buscar_columna(df, "cama estandar")
    col_sufijo = buscar_columna(df, "sufijo")

    faltantes = []
    if col_producto is None:
        faltantes.append("producto maestro")
    if col_edad is None:
        faltantes.append("edad_real")
    if col_cama is None:
        faltantes.append("n_cama")
    if col_bloque is None:
        faltantes.append("blq")
    if col_cama_estandar is None:
        faltantes.append("cama estandar")
    if col_actividad is None:
        faltantes.append("actividad")

    if faltantes:
        print(f"Faltan columnas requeridas en el Excel: {faltantes}")
        print(f"Columnas detectadas: {df.columns.tolist()}")
        return

    # Normalizaciones de datos
    df[col_producto] = df[col_producto].astype(str).str.upper().str.strip()
    df[col_actividad] = df[col_actividad].astype(str).str.upper().str.strip()
    df[col_edad] = pd.to_numeric(df[col_edad], errors="coerce")
    df[col_cama] = pd.to_numeric(df[col_cama], errors="coerce")
    if col_sufijo:
        df[col_sufijo] = df[col_sufijo].fillna("").astype(str).str.strip()
    else:
        df["_sufijo_tmp"] = ""
        col_sufijo = "_sufijo_tmp"

    piezas_filtradas = []
    productos_disponibles = sorted(df[col_producto].dropna().unique().tolist())

    # Determinar filtro global de actividad si aplica
    filtro_global_norm = None
    if FILTRO_ACTIVIDAD_GLOBAL is not None:
        val = str(FILTRO_ACTIVIDAD_GLOBAL).upper().strip()
        if val not in ["TODAS", "NONE", "ALL", ""]:
            filtro_global_norm = val

    print(f"Iniciando procesamiento de {len(SOLICITUDES)} solicitudes...")
    if filtro_global_norm:
        print(f"--> Filtro global de actividad ACTIVO: {filtro_global_norm}")
    else:
        print("--> Filtro global de actividad: TODAS (Siembra y Poda identificadas por bloque)")

    for i, solicitud in enumerate(SOLICITUDES, start=1):
        cultivo = str(solicitud.get("cultivo", "")).upper().strip()
        edades_objetivo = solicitud.get("edades", [])
        bomba = str(solicitud.get("bomba", "")).upper().strip()
        clasificacion = str(solicitud.get("clasificacion", "")).upper().strip()
        actividad_sol = solicitud.get("actividad", None)

        if not cultivo or not edades_objetivo:
            continue

        if filtro_global_norm:
            actividad_filtro = filtro_global_norm
        elif actividad_sol is not None:
            act_val = str(actividad_sol).upper().strip()
            actividad_filtro = act_val if act_val not in ["TODAS", "NONE", "ALL", ""] else None
        else:
            actividad_filtro = None

        prods_maestros = obtener_productos_maestros(cultivo)
        prods_encontrados = [p for p in prods_maestros if p in productos_disponibles]

        if not prods_encontrados:
            sugeridas = get_close_matches(cultivo, productos_disponibles, n=3, cutoff=0.6)
            print(f"[{i}] Aviso: el cultivo '{cultivo}' (alias: {prods_maestros}) no existe en 'producto maestro'.")
            if sugeridas:
                print(f"    Sugerencias disponibles: {sugeridas}")
            continue

        df_item = df.copy()
        df_item = df_item[df_item[col_producto].isin(prods_encontrados)]

        if actividad_filtro is not None:
            df_item = df_item[df_item[col_actividad] == actividad_filtro]

        df_item = df_item[df_item[col_edad].isin(edades_objetivo)]

        if BLOQUES_OBJETIVO is not None:
            df_item = df_item[df_item[col_bloque].isin(BLOQUES_OBJETIVO)]

        segmento_edades = "edades_" + "_".join(str(int(e)) for e in sorted(set(edades_objetivo)))

        df_item["cultivo"] = cultivo
        df_item["clasificacion"] = clasificacion
        df_item["bomba"] = bomba
        df_item["segmento_edades"] = segmento_edades
        df_item["actividad"] = df_item[col_actividad]

        if df_item.empty:
            act_info = f" | Actividad: {actividad_filtro}" if actividad_filtro else " | Actividades: TODAS"
            print(f"[{i}] Sin registros para: {clasificacion} | {cultivo} | Edades {edades_objetivo}{act_info} | Bomba: {bomba}")
        else:
            piezas_filtradas.append(df_item)
            act_info = f"[{actividad_filtro}]" if actividad_filtro else "[SIEMBRA + PODA]"
            print(f"[{i}] OK: {clasificacion:<14} | {cultivo:<11} | Edades: {str(edades_objetivo):<15} | {act_info:<16} | Filas: {len(df_item)}")

    if not piezas_filtradas:
        print("No se encontraron registros con los parámetros configurados.")
        return

    df_valid = pd.concat(piezas_filtradas, ignore_index=True)

    # Agrupación estricta por edad exacta, bloque y actividad:
    # Esto asegura que si entre camas de edad 5 hay una cama de edad 6 (o vacía),
    # el agrupamiento se corta y genera los tramos exactos (ej: camas 1-3 y 5-10).
    groupers = ["clasificacion", "cultivo", "bomba", "segmento_edades", col_bloque, "actividad", col_edad]

    # Ordenar por grupo, cama y sufijo
    df_valid = df_valid.sort_values(by=groupers + [col_cama, col_sufijo])

    # Detección de camas consecutivas
    df_valid["_prev_cama"] = df_valid.groupby(groupers)[col_cama].shift(1)
    df_valid["nuevo_grupo"] = df_valid["_prev_cama"].isna() | ((df_valid[col_cama] - df_valid["_prev_cama"]) > 1)
    df_valid["grupo_id"] = df_valid.groupby(groupers)["nuevo_grupo"].cumsum()

    # Agregación por tramo consecutivo
    resultado = (
        df_valid.groupby(groupers + ["grupo_id"])
        .agg(
            cama_inicial=(col_cama, "min"),
            cama_final=(col_cama, "max"),
            cantidad_camas=(col_cama, "nunique"),
            cama_estandar=(col_cama_estandar, "sum"),
        )
        .reset_index()
    )

    resultado["cama_estandar"] = resultado["cama_estandar"].round(2)
    resultado["cama_inicial"] = resultado["cama_inicial"].astype("Int64")
    resultado["cama_final"] = resultado["cama_final"].astype("Int64")
    resultado["edad"] = resultado[col_edad].astype("Int64")
    resultado["bloque"] = resultado[col_bloque]

    # Ordenamiento solicitado:
    # Por clasificacion, cultivo, edad, actividad, bomba, bloque, cama_inicial
    resultado = resultado.sort_values(
        by=["clasificacion", "cultivo", "edad", "actividad", "bomba", "bloque", "cama_inicial"]
    )

    # Orden exacto de columnas solicitado por el usuario:
    # A partir de la columna 'bomba' a la derecha: bloque, cultivo, cama_inicial, cama_final, cama_estandar, edad, cantidad_camas
    columnas_ordenadas = [
        "clasificacion",
        "actividad",
        "bomba",
        "bloque",
        "cultivo",
        "cama_inicial",
        "cama_final",
        "cama_estandar",
        "edad",
        "cantidad_camas",
        "grupo_id",
        "segmento_edades",
    ]

    resultado_final = resultado[columnas_ordenadas].reset_index(drop=True)

    # Resumen consolidado para análisis y planificación de bombas
    resumen_bombas = (
        resultado_final.groupby(["clasificacion", "actividad", "bomba", "cultivo", "edad"])
        .agg(
            bloques=("bloque", "nunique"),
            grupos_consecutivos=("grupo_id", "count"),
            total_camas=("cantidad_camas", "sum"),
            total_cama_estandar=("cama_estandar", "sum"),
        )
        .reset_index()
    )
    resumen_bombas["total_cama_estandar"] = resumen_bombas["total_cama_estandar"].round(2)
    resumen_bombas = resumen_bombas.sort_values(by=["clasificacion", "actividad", "bomba", "cultivo", "edad"])

    salida = NOMBRE_ARCHIVO_SALIDA

    def exportar_archivo(ruta):
        try:
            import openpyxl  # noqa: F401
            writer = pd.ExcelWriter(ruta, engine="openpyxl")
        except Exception:
            writer = pd.ExcelWriter(ruta)

        with writer as writer:
            # 1. Hoja Consolidada Completa
            resultado_final.to_excel(writer, sheet_name="Consolidado", index=False)
            formatear_estilo_excel(writer, "Consolidado", resultado_final)

            # 2. Hoja de Resumen de Bombas
            resumen_bombas.to_excel(writer, sheet_name="Resumen", index=False)
            formatear_estilo_excel(writer, "Resumen", resumen_bombas)

            # 3. Una hoja por cada Clasificación para acceso directo
            clasificaciones = resultado_final["clasificacion"].unique()
            for clasif in sorted(clasificaciones):
                df_clasif = resultado_final[resultado_final["clasificacion"] == clasif]
                hoja_nombre = limpiar_nombre_hoja(clasif)
                df_clasif.to_excel(writer, sheet_name=hoja_nombre, index=False)
                formatear_estilo_excel(writer, hoja_nombre, df_clasif)

    try:
        exportar_archivo(salida)
    except PermissionError:
        marca_tiempo = datetime.now().strftime("%Y%m%d_%H%M%S")
        salida = f"trichos_{marca_tiempo}.xlsx"
        print(f"\nAviso: no se pudo sobrescribir 'trichos.xlsx' (archivo abierto). Se guardó como: {salida}")
        exportar_archivo(salida)

    print("\n" + "=" * 80)
    print("PROCESAMIENTO COMPLETADO EXITOSAMENTE")
    print("=" * 80)
    print(f"Archivo generado: {salida}")
    print(f"Total registros agrupados: {len(resultado_final)}")
    print(f"Desglose por actividad: {dict(resultado_final['actividad'].value_counts())}")
    print("\nColumnas del Excel generado:")
    print(" -> ".join(columnas_ordenadas))
    print("\nPrimeras filas del resultado ordenado:")
    print(resultado_final.head(10).to_string(index=False))


if __name__ == "__main__":
    main()
