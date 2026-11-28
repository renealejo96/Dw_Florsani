import pandas as pd
from difflib import get_close_matches
from datetime import datetime


# ============================
# PARAMETROS EDITABLES
# ============================
ARCHIVO_EXCEL = "ec edades y separaciones.xlsx"
HOJA_EXCEL = "Hoja1"

# Nombre del archivo de salida solicitado.
NOMBRE_ARCHIVO_SALIDA = "solidos.xlsx"

# Configura una o varias solicitudes.
# segmento_objetivo siempre se construye con edades.
# descripcion es libre: MOSHE, ALCAPLANT, EDAFICOS, etc.
# actividad controla si se separa por actividad:
# - "SIEMBRA" o "PODA": filtra por esa actividad
# - None: no filtra actividad (combina todas)
SOLICITUDES = [
    {"variedad": "VERONICA", "edades": [2, 4, 6, 8, 10], "descripcion": "ALCAPLANT", "actividad": None},
    {"variedad": "HYPERICUM", "edades": [1, 3, 5], "descripcion": "ALCAPLANT", "actividad": None},
    {"variedad": "BILLION LIGHTS", "edades": [2], "descripcion": "ALCAPLANT", "actividad": None},
    {"variedad": "VERONICA", "edades": [2, 4], "descripcion": "MOSHE", "actividad": "SIEMBRA"},
    {"variedad": "VERONICA", "edades": [1, 3], "descripcion": "MOSHE", "actividad": "PODA"},
    {"variedad": "HYPERICUM", "edades": [2, 4], "descripcion": "MOSHE", "actividad": "SIEMBRA"},
    {"variedad": "HYPERICUM", "edades": [2, 4], "descripcion": "MOSHE", "actividad": "PODA"},
    {"variedad": "SOLIDAGO", "edades": [2, 4], "descripcion": "MOSHE", "actividad": "SIEMBRA"},
    {"variedad": "SOLIDAGO", "edades": [2, 4], "descripcion": "MOSHE", "actividad": "PODA"},
    {"variedad": "BILLION LIGHTS", "edades": [2,4,5,6,7], "descripcion": "MOSHE", "actividad": "PODA"},
    {"variedad": "BILLION LIGHTS", "edades": [2,4,5,6,7], "descripcion": "MOSHE", "actividad": "SIEMBRA"},
    # {"variedad": "SOLIDAGO", "edades": [2, 4], "descripcion": "EDAFICOS", "actividad": None},
]

# Si quieres todos los bloques, deja None.
# Si quieres solo algunos, usa una lista, por ejemplo: [76, 89]
BLOQUES_OBJETIVO = None


# Alias para unificar nombres de variedad y evitar fallos por cambios solicitados.
ALIASES_VARIEDAD = {
    "SMALL BLOOM": "BILLION LIGHTS",
    "BILLION LIGTHS": "BILLION LIGHTS",
    # Homologaciones adicionales solicitadas: mapear variantes de 'g49' y 'g5' a BILLION LIGHTS
    "G49": "BILLION LIGHTS",
    "G-49": "BILLION LIGHTS",
    "G 49": "BILLION LIGHTS",
    "G5": "BILLION LIGHTS",
    "G-5": "BILLION LIGHTS",
    "G 5": "BILLION LIGHTS",
}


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


def normalizar_variedad(valor):
    variedad = str(valor).upper().strip()
    return ALIASES_VARIEDAD.get(variedad, variedad)

def crear_grupos_consecutivos(group):
    group = group.sort_values(["n_cama", "sufijo"]).reset_index(drop=True)

    group["nuevo_grupo"] = False
    cama_anterior = None

    for i in range(len(group)):
        cama = group.loc[i, "n_cama"]

        if i == 0:
            group.loc[i, "nuevo_grupo"] = True
        elif cama_anterior is not None and cama - cama_anterior > 1:
            group.loc[i, "nuevo_grupo"] = True

        cama_anterior = cama

    group["grupo_id"] = group["nuevo_grupo"].cumsum()
    return group


def main():
    df = pd.read_excel(ARCHIVO_EXCEL, sheet_name=HOJA_EXCEL)

    col_producto = buscar_columna(df, "producto maestro")
    col_edad = buscar_columna(df, "edad_real")
    col_actividad = buscar_columna(df, "actividad")

    faltantes = []
    if col_producto is None:
        faltantes.append("producto maestro")
    if col_edad is None:
        faltantes.append("edad_real")
    if col_actividad is None:
        faltantes.append("actividad")

    if faltantes:
        print(f"Faltan columnas requeridas en el Excel: {faltantes}")
        print(f"Columnas detectadas: {df.columns.tolist()}")
        return

    # Estandarizar para evitar problemas por mayusculas/minusculas o espacios.
    df[col_producto] = df[col_producto].apply(normalizar_variedad)
    df[col_actividad] = df[col_actividad].astype(str).str.upper().str.strip()
    df[col_edad] = pd.to_numeric(df[col_edad], errors="coerce")

    productos_disponibles = sorted(df[col_producto].dropna().unique().tolist())
    actividades_disponibles = sorted(df[col_actividad].dropna().unique().tolist())
    productos_set = set(productos_disponibles)
    actividades_set = set(actividades_disponibles)

    piezas_filtradas = []

    for solicitud in SOLICITUDES:
        variedad = normalizar_variedad(solicitud.get("variedad", ""))
        edades_objetivo = solicitud.get("edades", [])
        descripcion_raw = solicitud.get("descripcion", None)
        descripcion = str(descripcion_raw).upper().strip() if descripcion_raw is not None else "GENERAL"
        actividad_raw = solicitud.get("actividad", None)
        actividad = str(actividad_raw).upper().strip() if actividad_raw is not None else None

        if not variedad or not edades_objetivo:
            continue

        if variedad not in productos_set:
            sugeridas = get_close_matches(variedad, productos_disponibles, n=3, cutoff=0.75)
            print(f"Aviso: la variedad '{variedad}' no existe en producto maestro.")
            if sugeridas:
                print(f"Sugerencias: {sugeridas}")
            continue

        if actividad is not None and actividad not in actividades_set:
            sugeridas_act = get_close_matches(actividad, actividades_disponibles, n=3, cutoff=0.75)
            print(f"Aviso: la actividad '{actividad}' no existe en actividad.")
            if sugeridas_act:
                print(f"Sugerencias actividad: {sugeridas_act}")
            continue

        df_item = df.copy()
        df_item = df_item[df_item[col_producto] == variedad]
        if actividad is not None:
            df_item = df_item[df_item[col_actividad] == actividad]
        df_item = df_item[df_item[col_edad].isin(edades_objetivo)]

        if BLOQUES_OBJETIVO is not None:
            df_item = df_item[df_item["blq"].isin(BLOQUES_OBJETIVO)]

        segmento_objetivo = "edades_" + "_".join(
            str(int(e)) for e in sorted(set(edades_objetivo))
        )

        df_item["segmento_objetivo"] = segmento_objetivo
        df_item["descripcion"] = descripcion
        df_item["actividad_filtro"] = actividad if actividad is not None else "TODAS"

        if df_item.empty:
            base_msg = f"Aviso: sin datos para variedad '{variedad}'"
            base_msg += f", descripcion '{descripcion}', actividad '{actividad if actividad is not None else 'TODAS'}'"

            df_edades = df[df[col_producto] == variedad]
            if actividad is not None:
                df_edades = df_edades[df_edades[col_actividad] == actividad]

            edades_disponibles = df_edades[col_edad].dropna().astype(int).unique().tolist()
            edades_disponibles = sorted(edades_disponibles)
            print(
                f"{base_msg} con edades {edades_objetivo}. "
                f"Edades disponibles: {edades_disponibles[:30]}"
            )

        if not df_item.empty:
            piezas_filtradas.append(df_item)

    if not piezas_filtradas:
        print("No se encontraron datos con los parametros seleccionados.")
        print(f"Solicitudes: {SOLICITUDES}")
        print(f"Bloques: {BLOQUES_OBJETIVO}")
        return

    df_valid = pd.concat(piezas_filtradas, ignore_index=True)

    df_valid = df_valid.sort_values(
        by=["blq", col_producto, "descripcion", "actividad_filtro", "segmento_objetivo", "n_cama", "sufijo"]
    )

    # Calcular grupos consecutivos sin usar groupby.apply (más robusto)
    groupers = ["blq", col_producto, "descripcion", "actividad_filtro", "segmento_objetivo"]

    # Asegurar que 'n_cama' es numérico
    df_valid["n_cama"] = pd.to_numeric(df_valid["n_cama"], errors="coerce")

    df_valid = df_valid.sort_values(by=groupers + ["n_cama", "sufijo"])

    # Calcular la cama previa por grupo y determinar inicio de nuevo grupo
    df_valid["_prev_n_cama"] = df_valid.groupby(groupers)["n_cama"].shift(1)
    df_valid["nuevo_grupo"] = df_valid["_prev_n_cama"].isna() | ((df_valid["n_cama"] - df_valid["_prev_n_cama"]) > 1)
    df_valid["grupo_id"] = df_valid.groupby(groupers)["nuevo_grupo"].cumsum()

    df_grouped = df_valid
    # limpiar columna auxiliar
    df_grouped = df_grouped.drop(columns=["_prev_n_cama"])

    resultado = (
        df_grouped.groupby(["blq", col_producto, "descripcion", "actividad_filtro", "segmento_objetivo", "grupo_id"])
        .agg(
            cama_estandar_sum=("cama estandar", "sum"),
            promedio_edad_real=(col_edad, "mean"),
            cama_inicial=("n_cama", "min"),
            cama_final=("n_cama", "max"),
            cantidad_camas=("n_cama", "nunique"),
        )
        .reset_index()
    )

    # Usar dtype entero con soporte a NA para evitar errores si hay grupos sin valores
    resultado["promedio_edad_real"] = resultado["promedio_edad_real"].round().astype("Int64")
    resultado = resultado.sort_values(
        by=["blq", col_producto, "descripcion", "actividad_filtro", "segmento_objetivo", "cama_inicial"]
    )

    columnas_ordenadas = [
        "grupo_id",
        "segmento_objetivo",
        "descripcion",
        "actividad_filtro",
        "blq",
        col_producto,
        "cama_inicial",
        "cama_final",
        "cama_estandar_sum",
        "promedio_edad_real",
        "cantidad_camas",
    ]
    resultado_final = resultado[columnas_ordenadas]

    salida = NOMBRE_ARCHIVO_SALIDA

    combinaciones = (
        resultado_final[["descripcion", "actividad_filtro", "segmento_objetivo"]]
        .drop_duplicates()
        .sort_values(["descripcion", "actividad_filtro", "segmento_objetivo"])
    )

    # Exportar consolidado y una hoja por descripcion+actividad+segmento para evitar mezcla entre aplicaciones.
    def exportar_excel(ruta_salida):
        # Intentar usar openpyxl si está disponible; si no, dejar que pandas seleccione el motor.
        try:
            import openpyxl  # noqa: F401
            writer = pd.ExcelWriter(ruta_salida, engine="openpyxl")
        except Exception:
            writer = pd.ExcelWriter(ruta_salida)

        with writer as writer:
            resultado_final.to_excel(writer, sheet_name="consolidado", index=False)

            for _, fila in combinaciones.iterrows():
                descripcion = fila["descripcion"]
                actividad_filtro = fila["actividad_filtro"]
                segmento = fila["segmento_objetivo"]
                df_seg = resultado_final[
                    (resultado_final["descripcion"] == descripcion)
                    & (resultado_final["actividad_filtro"] == actividad_filtro)
                    & (resultado_final["segmento_objetivo"] == segmento)
                ]
                hoja = limpiar_nombre_hoja(f"{descripcion}_{actividad_filtro}_{segmento}")
                df_seg.to_excel(writer, sheet_name=hoja, index=False)

    try:
        exportar_excel(salida)
    except PermissionError:
        marca_tiempo = datetime.now().strftime("%Y%m%d_%H%M%S")
        salida = f"solidos_{marca_tiempo}.xlsx"
        print(
            "Aviso: no se pudo sobrescribir 'solidos.xlsx' (archivo abierto). "
            f"Se exporta en: {salida}"
        )
        exportar_excel(salida)

    # Resumen por variedad, descripcion, actividad y segmento para apoyar analisis rapido.
    resumen_segmentos = (
        resultado_final.groupby([col_producto, "descripcion", "actividad_filtro", "segmento_objetivo"])
        .agg(
            grupos=("grupo_id", "count"),
            camas_totales=("cantidad_camas", "sum"),
            edad_promedio_segmento=("promedio_edad_real", "mean"),
        )
        .reset_index()
    )
    resumen_segmentos["edad_promedio_segmento"] = (
        resumen_segmentos["edad_promedio_segmento"].round(1)
    )

    print("\nParametros usados:")
    print(f"Solicitudes: {SOLICITUDES}")
    print(f"Bloques objetivo: {BLOQUES_OBJETIVO if BLOQUES_OBJETIVO is not None else 'TODOS'}")
    print("\nResultado agrupado:")
    print(resultado_final)
    print("\nResumen por segmento de edad:")
    print(resumen_segmentos)
    print(f"\nArchivo generado: {salida}")


if __name__ == "__main__":
    main()