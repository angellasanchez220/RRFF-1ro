"""
api/routes/sop.py — v2.4
=========================
LÓGICA CORRECTA:
- Calendario: SIEMPRE Enero→Diciembre (año fijo).
  * Ene-Abr 2026 = datos reales 2026 (si existen en la DB)
  * May-Dic 2026  = proyección 2025 base (columnas sellout_may_2026…sellout_dic_2026)
  * NO usar 2027
- Semanas: leer de fact_ventas, excluir la semana actual (incompleta).
  sem1 = semana más reciente COMPLETADA
  sem2, sem3, sem4 = semanas anteriores
- Alertas: basadas en stock_act (Femaco), NO stock HC
- Objetivo = (sellout_mes_anterior_estimado + total_4_sem) / 2
- Observaciones: fix del body parsing (usar Body(...))
"""
import math
import re
import json
from functools import lru_cache
from pathlib import Path
from datetime import date, timedelta
from fastapi import APIRouter, Header, HTTPException, Body
from sqlalchemy import text
import pandas as pd

from api.db import engine
from api.routes.auth import decode_token, _get_auth_header
from api.routes.kardex import registrar_movimiento_kardex
from src.services.maquila_service import (
    build_maquila_families,
    build_product_lookup_by_internal_code,
    is_discontinued,
)

router = APIRouter()

PI_PREFIX = "19CL"
PI_START_SEQUENCE = 9067
ENGLISH_DESCRIPTIONS_PATH = (
    Path(__file__).resolve().parents[2] / "src" / "product_descriptions_en.json"
)


def _format_pi_number(sequence: int) -> str:
    """Formatea el correlativo operativo de PI (ej. 19CL09066)."""
    return f"{PI_PREFIX}{int(sequence):05d}"


def _next_pi_number(existing_codes) -> str:
    """Calcula el siguiente PI sin bajar nunca del correlativo inicial 09067."""
    highest = PI_START_SEQUENCE - 1
    pattern = re.compile(rf"^{re.escape(PI_PREFIX)}(\d{{5}})$", re.IGNORECASE)
    for code in existing_codes or []:
        match = pattern.match(str(code or "").strip())
        if match:
            highest = max(highest, int(match.group(1)))
    return _format_pi_number(highest + 1)


def _normalize_internal_code(value) -> str:
    if value is None or pd.isna(value):
        return ""
    return str(value).strip().upper()


def _remove_shadow_product_rows(df: pd.DataFrame) -> pd.DataFrame:
    """Oculta el SKU provisional sólo si ya existe su SKU real sin perder stock."""
    required = {"sku", "codigo_femaco", "nombre_producto", "stock_act"}
    if df.empty or not required.issubset(df.columns):
        return df
    sku = df["sku"].fillna("").astype(str).str.strip().str.upper()
    code = df["codigo_femaco"].fillna("").astype(str).str.strip().str.upper()
    real_codes = set(code[(code != "") & (sku != code)])
    placeholder = df["nombre_producto"].fillna("").astype(str).str.strip().str.upper().eq("PRODUCTO NUEVO")
    empty_stock = pd.to_numeric(df["stock_act"], errors="coerce").fillna(0).eq(0)
    sales = pd.to_numeric(df["total_4_sem_uds"], errors="coerce").fillna(0) if "total_4_sem_uds" in df else 0
    shadow = placeholder & empty_stock & (sales == 0) & sku.eq(code) & code.isin(real_codes)
    return df.loc[~shadow].copy()


@lru_cache(maxsize=1)
def _load_english_descriptions() -> dict:
    """Carga el catálogo inglés entregado por FEMACO, indexado por código interno."""
    try:
        data = json.loads(ENGLISH_DESCRIPTIONS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return {
        _normalize_internal_code(code): str(description).strip()
        for code, description in data.items()
        if _normalize_internal_code(code) and str(description).strip()
    }

def _is_blocked(value):
    if not value or pd.isna(value):
        return False
    return "BLOQUEAD" in str(value).strip().upper()

def _is_discontinued(value):
    if not value or pd.isna(value):
        return False
    val = str(value).strip().upper()
    return "DESCONTINUAD" in val or "INACTIV" in val


# Calendario fijo: Enero a Diciembre
MESES = [
    (1,  "Enero",      "ene"),
    (2,  "Febrero",    "feb"),
    (3,  "Marzo",      "mar"),
    (4,  "Abril",      "abr"),
    (5,  "Mayo",       "may"),
    (6,  "Junio",      "jun"),
    (7,  "Julio",      "jul"),
    (8,  "Agosto",     "ago"),
    (9,  "Septiembre", "sep"),
    (10, "Octubre",    "oct"),
    (11, "Noviembre",  "nov"),
    (12, "Diciembre",  "dic"),
]


def _safe(v, default=0):
    if v is None:
        return default
    try:
        if isinstance(v, float) and math.isnan(v):
            return default
        return int(round(float(v)))
    except Exception:
        return default


"""
MAPEO REAL DE COLUMNAS EN LA DB:
  sellout_may_2026 .. sellout_dic_2026  →  datos reales Mayo-Dic 2025
  sellout_ene_2027 .. sellout_abr_2027  →  datos reales Ene-Abr 2026
  (el planner los nombró con el año siguiente como "proyección base")

TABLA FIJA Enero→Diciembre:
  Ene-Abr (pasados en 2026): columnas _2027 → mostrar como "Ene 2026".."Abr 2026"
  May-Dic (no cerrados 2026): columnas _2026 → mostrar como "May 2025".."Dic 2025"
  Mayo 2026 actual (aún no cerrado): usa columna may_2026 = dato real Mayo 2025

GRÁFICO: 12 meses cronológicos más recientes, sin proyecciones.
  May 2025 → Jun 2025 → … → Dic 2025 → Ene 2026 → … → Abr 2026
"""

# Mapeo: mes_num → (abrev_db, año_db, label_display, año_display)
# Para hoy = Mayo 2026: Ene-Abr usan _2027 (dato real 2026), May-Dic usan _2026 (dato real 2025)
def _get_mes_map():
    """Devuelve lista de 12 entradas: (mes_num, nombre, abrev_db, año_db, año_label)."""
    today = date.today()
    mes_actual = today.month   # 5
    yr = today.year            # 2026

    result = []
    for mes_num, nombre, abrev in MESES:
        if mes_num < mes_actual:
            # Meses pasados del año actual -> en BD tienen año yr+1, etiqueta yr
            result.append((mes_num, nombre, abrev, yr + 1, yr))
        elif mes_num == mes_actual:
            # Mes actual -> en BD tiene año yr, etiqueta yr
            # El mes en curso aun representa el ultimo cierre comparable del
            # anio anterior; la etiqueta debe informar ese periodo real.
            result.append((mes_num, nombre, abrev, yr, yr - 1))
        else:
            # Meses del año pasado -> en BD tienen año yr, etiqueta yr-1
            result.append((mes_num, nombre, abrev, yr, yr - 1))
    return result


def _build_month_calendar(cols: list, row: dict, chart_24m: list) -> list:
    """
    Tabla FIJA Enero→Diciembre.
    Usa los últimos 12 meses del chart_24m para mantener la consistencia del crecimiento.
    """
    # Obtenemos los ultimos 12 meses del grafico (que ya están en orden cronologico)
    last_12 = chart_24m[-12:] if len(chart_24m) >= 12 else chart_24m
    
    # Ordenamos de Enero a Diciembre para la tabla del frontend
    cal_sorted = sorted(last_12, key=lambda x: x["mes_num"])
    
    result = []
    for item in cal_sorted:
        result.append({
            "mes":       item["mes"],
            "label":     item["label"],
            "mes_num":   item["mes_num"],
            "yr_label":  item["yr_label"],
            "sell_out":  item["Sell Out"],
            "sell_in":   item["Sell In"],
            "growth_pct": item.get("growth_pct"),
            "growth_so_pct": item.get("growth_so_pct"),
            "growth_si_pct": item.get("growth_si_pct"),
            "mom_growth_si_pct": item.get("mom_growth_si_pct"),
            "hist_val":  item.get("Sell Out Año Anterior", 0),
            "hist_si_val": item.get("hist_si_val", 0)
        })
    return result


def _build_chart_24m(cols: list, row: dict) -> list:
    """
    Gráfico continuo de 24 meses de historia.
    Orden cronológico.
    """
    mes_map = _get_mes_map()
    today = date.today()
    mes_actual = today.month
    pasados  = [m for m in mes_map if m[0] <= mes_actual]
    recientes = [m for m in mes_map if m[0] > mes_actual]

    chart = []
    
    recientes_prev = [(m[0], m[1], m[2], m[3]-1, m[4]-1) for m in recientes]
    pasados_prev = [(m[0], m[1], m[2], m[3]-1, m[4]-1) for m in pasados]
    
    if pasados_prev:
        uno_mas_atras = (pasados_prev[-1][0], pasados_prev[-1][1], pasados_prev[-1][2], pasados_prev[-1][3] - 1, pasados_prev[-1][4] - 1)
    else:
        uno_mas_atras = (recientes_prev[-1][0], recientes_prev[-1][1], recientes_prev[-1][2], recientes_prev[-1][3] - 1, recientes_prev[-1][4] - 1)
        
    historial = [uno_mas_atras] + recientes_prev + pasados_prev + recientes + pasados

    prev_so = None
    prev_si = None
    for mes_num, nombre, abrev, yr_db, yr_label in historial:
        col_so = f"sellout_{abrev}_{yr_db}"
        col_si = f"sellin_{abrev}_{yr_db}"
        
        anio_hist = str(int(yr_label) - 1)
        col_hist = f"hist_{nombre.lower()}_{anio_hist}"
        
        # Para meses pasados que no tienen columna sellout_ (porque estaban fuera de los 12 meses proy.),
        # usamos su columna hist_ que contiene el dato real de ese año
        if col_so not in cols:
            col_so_fallback = f"hist_{nombre.lower()}_{yr_label}"
            so_val = _safe(row.get(col_so_fallback)) if col_so_fallback in cols else 0
        else:
            so_val = _safe(row.get(col_so))
            
            # NUEVO: Para el mes en curso, queremos mostrar el dato REAL PARCIAL en vez de la proyeccion.
            if mes_num == mes_actual and int(yr_label) == today.year:
                col_hist_actual = f"hist_{nombre.lower()}_{yr_label}"
                if col_hist_actual in cols:
                    actual_partial = _safe(row.get(col_hist_actual))
                    if actual_partial is not None and actual_partial > 0:
                        so_val = actual_partial
            
        si_val = _safe(row.get(col_si)) if col_si in cols else 0
        
        # NUEVO: Para el mes en curso de Sell-In, mostramos dato real parcial
        if mes_num == mes_actual and int(yr_label) == today.year:
            col_si_hist_actual = f"hist_sellin_{nombre.lower()}_{yr_label}"
            if col_si_hist_actual in cols:
                actual_partial_si = _safe(row.get(col_si_hist_actual))
                if actual_partial_si is not None and actual_partial_si > 0:
                    si_val = actual_partial_si
        hist_val = _safe(row.get(col_hist)) if col_hist in cols else 0

        mom_growth = None
        if prev_so is not None and prev_so > 0:
            mom_growth = round(((so_val - prev_so) / prev_so) * 100, 1)

        mom_growth_si = None
        if prev_si is not None and prev_si > 0:
            mom_growth_si = round(((si_val - prev_si) / prev_si) * 100, 1)

        yoy_growth = None
        if hist_val is not None and hist_val > 0:
            yoy_growth = round(((so_val - hist_val) / hist_val) * 100, 1)

        col_hist_si = f"hist_sellin_{nombre.lower()}_{anio_hist}"
        prev_si_hist = _safe(row.get(col_hist_si)) if col_hist_si in cols else 0
        yoy_growth_si = None
        if prev_si_hist is not None and prev_si_hist > 0:
            yoy_growth_si = round(((si_val - prev_si_hist) / prev_si_hist) * 100, 1)
            
        col_hist_stock_actual = f"hist_stock_{nombre.lower()}_{yr_label}"
        stock_historico = _safe(row.get(col_hist_stock_actual)) if col_hist_stock_actual in cols else 0

        chart.append({
            "name": f"{nombre[:3]} {yr_label}",
            "mes": nombre,
            "label": f"{nombre} {yr_label}",
            "mes_num": mes_num,
            "yr_label": yr_label,
            "Sell Out": so_val,
            "Sell In": si_val,
            "Stock Tienda": stock_historico,
            "Sell Out Año Anterior": hist_val,
            "mom_growth_pct": mom_growth,
            "yoy_growth_pct": yoy_growth,
            "growth_pct": yoy_growth, # keep for compatibility with the small calendar label
            "growth_so_pct": yoy_growth,
            "growth_si_pct": yoy_growth_si,
            "mom_growth_si_pct": mom_growth_si,
            "hist_si_val": prev_si_hist
        })
        prev_so = so_val
        prev_si = si_val

    # Trim leading months where Sell Out == 0, but ALWAYS keep at least 12 months
    first_non_zero_idx = -1
    for i, data in enumerate(chart):
        if data["Sell Out"] > 0:
            first_non_zero_idx = i
            break
            
    if first_non_zero_idx > 0:
        if len(chart) - first_non_zero_idx < 12:
            first_non_zero_idx = max(0, len(chart) - 12)
        chart = chart[first_non_zero_idx:]
    elif first_non_zero_idx == -1:
        chart = chart[-12:]

    return chart




# Mes abreviado → número
_MON = {'jan':1,'feb':2,'mar':3,'apr':4,'may':5,'jun':6,
        'jul':7,'aug':8,'sep':9,'oct':10,'nov':11,'dec':12,
        'ene':1,'abr':4,'ago':8,'dic':12}

def _col_sort_key(col: str) -> tuple:
    """Ordena columnas unidades{DD}_{mon}... cronológicamente por fecha inicio."""
    m = re.search(r'unidades(\d+)_([a-z]+)', col)
    if m:
        return (_MON.get(m.group(2), 0), int(m.group(1)))
    return (99, 99)


def _get_semanas_fact_ventas(conn) -> dict:
    """
    Lee fact_ventas. Ordena columnas CRONOLÓGICAMENTE (no alfabéticamente).
    sem1 = semana más reciente COMPLETA, sem2, sem3, sem4 = anteriores en orden.
    Excluye la semana actual si está incompleta (0 o < 20% del promedio).
    """
    try:
        df = pd.read_sql(text("SELECT * FROM fact_ventas"), conn)
    except Exception:
        return {}
    if df.empty:
        return {}

    df["sku"] = df["sku"].astype(str).str.strip()

    # Ordenar columnas CRONOLÓGICAMENTE por fecha de inicio de semana
    sem_cols = sorted(
        [c for c in df.columns if c.startswith("unidades")
         and c not in ("unidades_semana_actual",)],
        key=_col_sort_key
    )
    if len(sem_cols) < 2:
        return {}

    result = {}
    for _, row in df.iterrows():
        sku = row["sku"]
        vals = []
        for c in sem_cols:
            v = pd.to_numeric(row.get(c), errors="coerce")
            vals.append(0 if pd.isna(v) else int(v))

        # vals ahora en orden cronológico: [oldest, ..., newest]
        semana_excluida = False
        fecha_ultima = sem_cols[-1] if sem_cols else "N/A"
        
        # Siempre descartar la última columna porque es la semana actual (incompleta)
        if len(vals) >= 2:
            completed = vals[:-1]   # descartar semana en curso siempre
            semana_excluida = True
            fecha_ultima = sem_cols[-2] if len(sem_cols) >= 2 else sem_cols[0]
        else:
            completed = vals

        # Las 4 semanas más recientes (completed ya es oldest→newest = [125,128,94,154])
        recent4 = completed[-4:] if len(completed) >= 4 else completed
        
        sem1 = recent4[0] if len(recent4) >= 1 else 0
        sem2 = recent4[1] if len(recent4) >= 2 else 0
        sem3 = recent4[2] if len(recent4) >= 3 else 0
        sem4 = recent4[3] if len(recent4) >= 4 else 0
        
        total_validas = sum(recent4)
        cantidad_validas = len(recent4) if len(recent4) > 0 else 1
        ritmo_semanal = total_validas / cantidad_validas
        ritmo_mensual = ritmo_semanal * 4.33

        result[sku] = {
            "sem1_uds": sem1,
            "sem2_uds": sem2,
            "sem3_uds": sem3,
            "sem4_uds": sem4,
            "total_4_sem_verificado": total_validas,
            "cantidad_semanas_validas": cantidad_validas,
            "semana_excluida_por_incompleta": semana_excluida,
            "fecha_ultima_semana_valida": fecha_ultima,
            "ritmo_semanal_verificado": ritmo_semanal,
            "ritmo_mensual_verificado": ritmo_mensual,
            "stock_fisico_matrix": _safe(row.get("stock_fsico")),
        }
    return result


# ── GET /api/sop/ ─────────────────────────────────────────────────────────────
@router.get("/")
def get_sop(include_discontinued: bool = False):
    """Retorna S&OP; los descontinuados solo se incluyen bajo petición explícita."""
    with engine.connect() as conn:
        try:
            df_sop = pd.read_sql(text("""
                SELECT p.*,
                       COALESCE(NULLIF(TRIM(d.condicion), ''), NULLIF(TRIM(d.estado), ''), p.estado) AS estado_maestra,
                       COALESCE(NULLIF(TRIM(d.condicion), ''), NULLIF(TRIM(d.estado), ''), p.estado) AS condicion_maestra
                FROM planificacion_sop p
                LEFT JOIN dim_productos d ON p.sku = d.sku
                ORDER BY p.sku
            """), conn)
            if "estado_maestra" in df_sop.columns:
                df_sop["estado"] = df_sop["estado_maestra"].fillna(df_sop["estado"])
                df_sop["condicion"] = df_sop["condicion_maestra"].fillna(df_sop["estado"])
                df_sop = df_sop.drop(columns=["estado_maestra", "condicion_maestra"])
        except Exception:
            try:
                df_sop = pd.read_sql(text("SELECT * FROM planificacion_sop ORDER BY sku"), conn)
            except Exception:
                return {"data": [], "total": 0}  # Base de datos vacia

        df_sop = _remove_shadow_product_rows(df_sop)

        # Semanas correctas desde fact_ventas
        try:
            sem_map = _get_semanas_fact_ventas(conn)
        except Exception:
            sem_map = {}

        # Tránsito activo
        try:
            df_tr = pd.read_sql(text("""
                SELECT sku,
                       SUM(cantidad) AS cantidad_transito,
                       MIN(COALESCE(eta_ajustada, fecha_disponibilidad_real)) AS eta_proxima
                FROM control_embarques
                WHERE estado IN ('EN_TRANSITO','EN_AFORO','RETRASADO')
                GROUP BY sku
            """), conn)
        except Exception:
            df_tr = pd.DataFrame(columns=["sku", "cantidad_transito", "eta_proxima"])

        # Observaciones
        try:
            df_obs = pd.read_sql(
                text("SELECT sku, observacion, usuario AS obs_usuario, "
                     "fecha_modificacion AS obs_fecha FROM sku_observaciones"),
                conn
            )
        except Exception:
            df_obs = pd.DataFrame(columns=["sku", "observacion", "obs_usuario", "obs_fecha"])

        # Maquila activa
        try:
            df_maq = pd.read_sql(text("""
                SELECT sku, True AS es_maquilable FROM (
                    SELECT sku_maquilable AS sku FROM recetas_maquila WHERE activa = True
                    UNION
                    SELECT c.sku_componente AS sku FROM recetas_maquila r JOIN receta_maquila_componentes c ON c.receta_id = r.id WHERE r.activa = True
                ) as mq
            """), conn)
        except Exception:
            df_maq = pd.DataFrame(columns=["sku", "es_maquilable"])

    # Merge principal
    df = df_sop.copy()
    cols_to_drop = [c for c in ["cantidad_transito", "eta_proxima"] if c in df.columns]
    if cols_to_drop:
        df = df.drop(columns=cols_to_drop) # Evita collision _x _y con df_tr
        
    df["sku"] = df["sku"].astype(str).str.strip()
    for d in (df_tr, df_obs, df_maq):
        if not d.empty:
            d["sku"] = d["sku"].astype(str).str.strip()
    df = df.merge(df_tr,  on="sku", how="left")
    df = df.merge(df_obs, on="sku", how="left")
    df = df.merge(df_maq, on="sku", how="left")
    df["es_maquilable"] = df["es_maquilable"].fillna(False)

    english_descriptions = _load_english_descriptions()
    if "codigo_femaco" in df.columns:
        df["descripcion_ingles"] = df["codigo_femaco"].map(
            lambda code: english_descriptions.get(_normalize_internal_code(code), "")
        )
    else:
        df["descripcion_ingles"] = ""

    # Aplicar semanas correctas desde fact_ventas
    for col in ("sem1_uds", "sem2_uds", "sem3_uds", "sem4_uds",
                "total_4_sem_verificado", "stock_fisico_matrix",
                "cantidad_semanas_validas", "semana_excluida_por_incompleta",
                "fecha_ultima_semana_valida", "ritmo_semanal_verificado",
                "ritmo_mensual_verificado"):
        df[col] = df["sku"].map(lambda s: sem_map.get(s, {}).get(col, 0 if "fecha" not in col else "N/A"))

    # Numéricos
    for col in ("stock_act", "cantidad_transito", "ump",
                "ritmo_semanal_uds", "sem1_uds", "sem2_uds",
                "sem3_uds", "sem4_uds", "total_4_sem_verificado",
                "stock_fisico_matrix", "sellout_mes_anterior_estimado",
                 "ritmo_4_semanas_30d", "ritmo_mensual_4_meses",
                 "ritmo_mensual_5_meses", "ritmo_duracion_mensual",
                 "demanda_mensual_compra", "sug_ritmo_mensual",
                "meses_cobertura_objetivo", "stock_objetivo",
                "sugerencia_bruta", "sugerencia_final",
                "sugerencia_compra_inmediata_uds",
                "cantidad_transito_confirmado_4m",
                "demanda_espera_4_meses", "maquila_recibida_4_meses",
                "maquila_destinada_4_meses", "stock_estimado_llegada",
                "deficit_espera_4_meses", "familia_compra_total"):
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce").fillna(0)
        else:
            df[col] = 0.0

    if "cantidad_transito" not in df.columns:
        df["cantidad_transito"] = 0.0
    else:
        df["cantidad_transito"] = pd.to_numeric(
            df["cantidad_transito"], errors="coerce"
        ).fillna(0.0)

    if "eta_proxima" not in df.columns:
        df["eta_proxima"] = pd.NaT
    else:
        df["eta_proxima"] = pd.to_datetime(
            df["eta_proxima"], errors="coerce"
        )

    # Objetivo operativo: unidades requeridas para la cobertura configurada.
    df["objetivo"] = df["stock_objetivo"].round(0).astype(int)

    # Duracion: mayor entre promedio 5 meses y 4 semanas mensualizadas a 30 dias.
    ritmo_mensual = df["ritmo_duracion_mensual"].where(
        df["ritmo_duracion_mensual"] > 0,
        df["total_4_sem_verificado"] * (30.0 / 28.0),
    ).replace(0, float("nan"))

    # Cálculos de duración
    dur_solo_stock = (df["stock_act"] / ritmo_mensual).fillna(999)
    dur_total      = ((df["stock_act"] + df["cantidad_transito"]) / ritmo_mensual).fillna(999)

    df["duracion_fisica_solo"] = dur_solo_stock

    def _calc_alerta(row):
        dur = row["duracion_fisica_solo"]
        al = "VERDE"
        if dur > 10: al = "AZUL"
        elif dur < 4: al = "AMARILLO"
        if dur < 2.5: al = "NARANJA"
        if dur < 1.0: al = "ROJO"
        
        cantidad_transito = row.get("cantidad_transito", 0) or 0
        eta_proxima = row.get("eta_proxima", pd.NaT)
        
        if cantidad_transito > 0 and pd.notna(eta_proxima):
            al = "MORADO"
        return al

    df["nivel_alerta"] = df.apply(_calc_alerta, axis=1)

    # Duración a mostrar en el dashboard
    df["duracion_meses"] = df["duracion_fisica_solo"]
    df.loc[df["nivel_alerta"] == "MORADO", "duracion_meses"] = dur_total

    # Diccionario de explicaciones de excepciones
    EXPLICACIONES = {
        "DATOS_INCOMPLETOS": "Faltan datos críticos (ej. nombre) o producto mal definido. Sugerencia de compra bloqueada.",
        "STOCK_NEGATIVO": "Stock físico negativo. Validar inventario físico antes de emitir compra.",
        "PRODUCTO_DESCONTINUADO": "Producto descontinuado. Compra automática bloqueada.",
        "PRODUCTO_BLOQUEADO": "Producto bloqueado en maestra (se evalúa sugerencia de compra operativa).",
        "SIN_UMP": "Existe necesidad de compra, pero falta Unidad Mínima de Pedido.",
        "SIN_ETA_TRANSITO": "Tránsito sin ETA: no se considera como mitigación de quiebre inmediato.",
        "SIN_VENTAS_SUFICIENTES": "Sin historial suficiente para proyectar demanda de manera confiable.",
        "PRODUCTO_NUEVO": "Producto nuevo. Requiere revisión de demanda antes de comprar.",
        "QUIEBRE_SELLIN": "Quiebre de Sell-In detectado (Sell-In ~ 0). Se incrementó el cupo de compra proyectado para restablecer disponibilidad en tiendas."
    }
    EXPLICACIONES["QUIEBRE_SELLIN"] = "Quiebre de Sell-In detectado (alerta informativa)."
    EXPLICACIONES["AMBIGUEDAD_MAQUILA"] = (
        "Hay mas de un origen posible sin prioridad configurada; "
        "no se asigno stock de forma arbitraria."
    )

    # (Las variables sug_*, excepciones, requiere_revision, bloquea_compra_automatica
    # y nivel_alerta vienen ya calculadas desde el motor principal en planner.py)

    # Serializar
    all_cols = df.columns.tolist()
    
    lookup_df = build_product_lookup_by_internal_code(
        df,
        ritmo_col="total_4_sem_verificado",
    )

    # Obtenemos las familias de maquila procesadas (DFS + Detección de ciclos)
    with engine.connect() as conn:
        familias_map = build_maquila_families(conn, lookup_df)

    records = []
    for _, row in df.iterrows():
        d = {}
        for c in all_cols:
            v = row[c]
            try:
                if isinstance(v, float) and math.isnan(v):
                    d[c] = None
                elif pd.isna(v):
                    d[c] = None
                elif isinstance(v, (pd.Timestamp, __import__('datetime').datetime, __import__('datetime').date)):
                    d[c] = v.isoformat()
                elif hasattr(v, "item"):
                    d[c] = v.item()
                else:
                    d[c] = v
            except Exception:
                d[c] = str(v) if v is not None else None

        row_dict = row.to_dict()
        chart_24m = _build_chart_24m(all_cols, row_dict)
        cal = _build_month_calendar(all_cols, row_dict, chart_24m)
        d["calendario"]  = cal
        d["chart_24m"]   = chart_24m

        # Parsear excepciones
        import json
        try:
            excs = json.loads(d.get("excepciones", "[]"))
        except:
            excs = []
        d["excepciones"] = excs
        d["explicacion_excepcion"] = [EXPLICACIONES.get(code, code) for code in excs]

        for json_field, fallback in (
            ("detalle_maquila_proyectada", []),
            ("familia_resumen_compras", {}),
        ):
            try:
                raw_value = d.get(json_field)
                d[json_field] = json.loads(raw_value) if isinstance(raw_value, str) else (raw_value or fallback)
            except Exception:
                d[json_field] = fallback
        
        # Familia (Reemplazo Simétrico)
        sku_str = str(row["sku"]).strip()
        codigo_value = row.get("codigo_femaco")
        codigo_str = "" if pd.isna(codigo_value) else str(codigo_value).strip().upper()
        
        if codigo_str in familias_map:
            familia = familias_map[codigo_str]
        elif sku_str in familias_map:
            familia = familias_map[sku_str]
        
        if (codigo_str in familias_map) or (sku_str in familias_map):

            # En el modelo actual los registros FAM-* son nodos internos y los
            # códigos internos viven en receta_maquila_componentes. Por eso no basta
            # con cruzar planificacion_sop contra recetas_maquila.sku_maquilable:
            # todo miembro de una familia activa debe marcarse como maquila.
            d["es_maquilable"] = True
            d["familia_skus"] = familia["familia_skus"]
            d["stock_bruto_familia"] = familia["stock_bruto_familia"]
            d["reemplazos_validos"] = familia["reemplazos_validos"]
            d["stock_reemplazable_adicional"] = familia["stock_reemplazable_adicional"]
            d["familia_ids"] = familia["familia_ids"]
            d["nombre_familia_maquila"] = familia["nombre_familia"]
            d["cantidad_componentes_receta"] = familia["cantidad_miembros"]
            d["conversiones_autorizadas"] = familia.get("conversiones_autorizadas", [])
            d["ambiguedades_conversion"] = familia.get("ambiguedades_conversion", [])
            if familia["familia_ids"]:
                d["receta_maquila_id"] = familia["familia_ids"][0]
        else:
            d["familia_skus"] = [{
                "sku": sku_str,
                "codigo_femaco": codigo_str,
                "nombre_producto": str(row.get("nombre_producto", "Desconocido")),
                "stock_act": float(row.get("stock_act") or 0),
                "ritmo_mensual": float(row.get("total_4_sem_verificado") or 0),
                "no_transformable": False
            }]
            d["stock_bruto_familia"] = float(row.get("stock_act") or 0)
            d["reemplazos_validos"] = []
            d["stock_reemplazable_adicional"] = 0.0
            d["familia_ids"] = []
            d["nombre_familia_maquila"] = None
        
        records.append(d)

    if not include_discontinued:
        records = [
            record for record in records
            if not _is_discontinued(record.get("estado"))
            and "PRODUCTO_DESCONTINUADO" not in (record.get("excepciones") or [])
        ]

    return {"data": records, "total": len(records)}


@router.get("/categories")
def get_categories():
    with engine.connect() as conn:
        try:
            df = pd.read_sql(
                text("""
                    SELECT DISTINCT p.categoria, p.subcategoria, p.formato
                    FROM planificacion_sop p
                    LEFT JOIN dim_productos d ON p.sku = d.sku
                    WHERE UPPER(TRIM(COALESCE(d.condicion, p.estado, '')))
                          NOT IN ('DESCONTINUADO', 'DESCONTINUADOS', 'INACTIVO')
                    ORDER BY p.categoria, p.subcategoria, p.formato NULLS LAST
                """),
                conn
            )
        except Exception:
            try:
                df = pd.read_sql(
                    text("""
                        SELECT DISTINCT categoria, subcategoria, formato
                        FROM planificacion_sop
                        WHERE UPPER(TRIM(COALESCE(estado, '')))
                              NOT IN ('DESCONTINUADO', 'DESCONTINUADOS', 'INACTIVO')
                        ORDER BY categoria, subcategoria, formato NULLS LAST
                    """),
                    conn
                )
            except Exception:
                df = pd.DataFrame(columns=["categoria", "subcategoria", "formato"])
    tree = {}
    for _, row in df.iterrows():
        cat = row["categoria"] or "SIN CATEGORÍA"
        sub = row["subcategoria"] or "SIN SUBCATEGORÍA"
        fmt = row["formato"] or ""
        tree.setdefault(cat, {}).setdefault(sub, set())
        if fmt:
            tree[cat][sub].add(fmt)
    return {
        cat: {sub: sorted(list(fmts)) for sub, fmts in subs.items()}
        for cat, subs in sorted(tree.items())
    }


@router.get("/transito/{sku}")
def get_transito_sku(sku: str):
    try:
        with engine.connect() as conn:
            df = pd.read_sql(text("""
                SELECT id, codigo_envio, nombre_pedido, cantidad,
                       fecha_eta,
                       COALESCE(eta_ajustada, fecha_disponibilidad_real) AS disp,
                       origen_eta, nombre_archivo, estado,
                       en_aforo, fecha_marcado_aforo, eta_ajustada
                FROM control_embarques
                WHERE sku = :s
                ORDER BY fecha_eta NULLS LAST
            """), conn, params={"s": sku})
    except Exception:
        return {"sku": sku, "ordenes": []}

    records = []
    for _, row in df.iterrows():
        records.append({
            "id":          int(row.get("id") or 0),
            "oc":          str(row.get("codigo_envio") or "—"),
            "nombre":      str(row.get("nombre_pedido") or "—"),
            "cantidad":    int(row.get("cantidad") or 0),
            "eta":         str(row.get("fecha_eta") or "")[:10] or "—",
            "disponible":  str(row.get("disp") or "")[:10] or "—",
            "origen":      str(row.get("origen_eta") or "—"),
            "estado":      str(row.get("estado") or "EN_TRANSITO"),
            "en_aforo":    bool(row.get("en_aforo")),
            "eta_ajustada": str(row.get("eta_ajustada") or "")[:10],
        })
    return {"sku": sku, "ordenes": records}


# ── Observaciones ─────────────────────────────────────────────────────────────
@router.get("/observacion/{sku}")
def get_observacion(sku: str):
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text("SELECT observacion, usuario, fecha_modificacion "
                     "FROM sku_observaciones WHERE sku=:s"),
                {"s": sku}
            ).fetchone()
    except Exception:
        return {"sku": sku, "observacion": "", "usuario": None, "fecha": None}
    if not row:
        return {"sku": sku, "observacion": "", "usuario": None, "fecha": None}
    return {
        "sku":         sku,
        "observacion": row.observacion or "",
        "usuario":     row.usuario,
        "fecha":       str(row.fecha_modificacion)[:16] if row.fecha_modificacion else None,
    }


@router.post("/observacion/{sku}")
def save_observacion(
    sku: str,
    body: dict = Body(...),
    authorization: str = Header(None)
):
    """Guarda/actualiza observación de un SKU."""
    token   = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    # Admin siempre puede; custom necesita can_edit_obs
    if payload.get("role") != "admin" and not permisos.get("can_edit_obs"):
        raise HTTPException(403, "Sin permiso para editar observaciones")

    obs     = body.get("observacion", "")
    usuario = payload.get("sub", "sistema")

    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO sku_observaciones (sku, observacion, usuario, fecha_modificacion)
            VALUES (:s, :o, :u, NOW())
            ON CONFLICT (sku) DO UPDATE
                SET observacion=EXCLUDED.observacion,
                    usuario=EXCLUDED.usuario,
                    fecha_modificacion=NOW()
        """), {"s": sku, "o": obs, "u": usuario})
    return {"ok": True, "sku": sku}


# ── RESUMEN EJECUTIVO / TORRE DE CONTROL FINANCIERA ───────────────────────────
@router.get("/resumen-ejecutivo")
def get_resumen_ejecutivo():
    """
    Torre de Control Financiera & Matriz de Riesgos S&OP:
    - Capital Total en Bodega ($) y en Unidades.
    - Distribución por nivel de alerta (Rojo, Naranja, Amarillo, Azul, Morado, Verde).
    - Capital en Sobre-Stock (Morado/Verde).
    - Capital en Riesgo de Quiebre (Rojo/Naranja).
    - Venta Perdida Proyectada a 30 días ($) por quiebres en SKUs ROJO.
    - DOH (Days on Hand / Días de Cobertura Global).
    - Fill Rate / Disponibilidad de Catálogo (% SKUs activos con stock).
    """
    with engine.connect() as conn:
        try:
            df = pd.read_sql(text("""
                SELECT p.sku, p.codigo_femaco, p.nombre_producto, p.categoria, p.stock_act, 
                       p.nivel_alerta, p.total_4_sem_verificado, p.ritmo_mensual_verificado,
                       COALESCE(d.costo_compra, 0) AS costo_compra,
                       COALESCE(d.condicion, p.estado) AS estado
                FROM planificacion_sop p
                LEFT JOIN dim_productos d ON d.sku = p.sku
                WHERE UPPER(TRIM(COALESCE(d.condicion, p.estado, ''))) NOT IN ('DESCONTINUADO', 'DESCONTINUADOS', 'INACTIVO')
            """), conn)
        except Exception:
            try:
                df = pd.read_sql(text("""
                    SELECT sku, codigo_femaco, nombre_producto, categoria, stock_act, 
                           nivel_alerta, total_4_sem_verificado, ritmo_mensual_verificado,
                           0 AS costo_compra, estado
                    FROM planificacion_sop
                    WHERE UPPER(TRIM(COALESCE(estado, ''))) NOT IN ('DESCONTINUADO', 'DESCONTINUADOS', 'INACTIVO')
                """), conn)
            except Exception as e:
                return {"ok": False, "error": str(e)}

    if df.empty:
        return {"ok": True, "resumen": {}}

    total_skus = len(df)
    stock_total_uds = float(df["stock_act"].fillna(0).sum())
    
    # Niveles de alerta
    niveles_count = {
        "ROJO": int((df["nivel_alerta"] == "ROJO").sum()),
        "NARANJA": int((df["nivel_alerta"] == "NARANJA").sum()),
        "AMARILLO": int((df["nivel_alerta"] == "AMARILLO").sum()),
        "AZUL": int((df["nivel_alerta"] == "AZUL").sum()),
        "MORADO": int((df["nivel_alerta"] == "MORADO").sum()),
        "VERDE": int((df["nivel_alerta"] == "VERDE").sum()),
    }

    # Sobre-stock y riesgo de quiebre
    uds_sobrestock = float(df[df["nivel_alerta"].isin(["AZUL", "MORADO", "VERDE"])]["stock_act"].fillna(0).sum())
    uds_riesgo_quiebre = float(df[df["nivel_alerta"].isin(["ROJO", "NARANJA"])]["stock_act"].fillna(0).sum())

    # Ritmo mensual total y venta perdida
    ritmo_col = "total_4_sem_verificado" if "total_4_sem_verificado" in df.columns else "ritmo_mensual_verificado"
    ritmo_mensual_total = float(df[ritmo_col].fillna(0).sum())
    ritmo_diario_total = ritmo_mensual_total / 30.0 if ritmo_mensual_total > 0 else 1.0

    doh_global = round(stock_total_uds / ritmo_diario_total, 1) if ritmo_diario_total > 0 else 0.0

    # Venta perdida estimada a 30 días (SKUs en ROJO)
    df_rojos = df[df["nivel_alerta"] == "ROJO"]
    venta_perdida_uds = float(df_rojos[ritmo_col].fillna(0).sum())

    # Tasa de disponibilidad
    skus_con_stock = int((df["stock_act"].fillna(0) > 0).sum())
    disponibilidad_pct = round((skus_con_stock / total_skus) * 100, 1) if total_skus > 0 else 0.0

    valor_total_costo = float((df["stock_act"].fillna(0) * df["costo_compra"].fillna(0)).sum())

    return {
        "ok": True,
        "resumen": {
            "total_skus_activos": total_skus,
            "stock_total_unidades": round(stock_total_uds, 0),
            "valor_inventario_costo": round(valor_total_costo, 2),
            "niveles_count": niveles_count,
            "unidades_sobrestock": round(uds_sobrestock, 0),
            "unidades_riesgo_quiebre": round(uds_riesgo_quiebre, 0),
            "pct_sobrestock": round((uds_sobrestock / stock_total_uds * 100), 1) if stock_total_uds > 0 else 0.0,
            "pct_riesgo_quiebre": round((uds_riesgo_quiebre / stock_total_uds * 100), 1) if stock_total_uds > 0 else 0.0,
            "doh_global_dias": doh_global,
            "cobertura_meses_promedio": round(doh_global / 30.0, 1),
            "venta_perdida_proyectada_uds": round(venta_perdida_uds, 0),
            "tasa_disponibilidad_pct": disponibilidad_pct,
            "skus_quebrados_count": niveles_count["ROJO"]
        }
    }


# ── GENERADOR DIRECTO DE ÓRDENES DE COMPRA A PROVEEDOR ───────────────────────
@router.get("/siguiente-pi")
def obtener_siguiente_numero_pi(authorization: str = Header(None)):
    """Retorna el siguiente correlativo PI disponible (19CL09067, 19CL09068...)."""
    token = _get_auth_header(authorization)
    decode_token(token)
    with engine.connect() as conn:
        codes = conn.execute(text("""
            SELECT DISTINCT codigo_envio
            FROM control_embarques
            WHERE UPPER(TRIM(COALESCE(codigo_envio, ''))) ~ '^19CL[0-9]{5}$'
        """)).scalars().all()
    return {"ok": True, "numero_pi": _next_pi_number(codes)}


@router.post("/generar-pi")
@router.post("/generar-po", include_in_schema=False)
def generar_pi_proveedor(
    body: dict = Body(...),
    authorization: str = Header(None)
):
    """
    Genera una PI formal al proveedor desde la pantalla de Compras:
    - Inserta los ítems seleccionados directamente en 'control_embarques'.
    - Quedan en estado 'EN_TRANSITO' y con origen 'SISTEMA_COMPRAS'.
    - Registra el movimiento proyectado en Kardex.
    - Se refleja inmediatamente en el S&OP y en la gestión de Embarques.
    """
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    user = payload.get("sub", "compras")

    proveedor = str(body.get("proveedor") or "").strip()
    numero_pi = str(body.get("numero_pi") or body.get("numero_oc") or "").strip().upper()
    fecha_pedido = str(body.get("fecha_pedido") or date.today().isoformat()).strip()
    fecha_eta = str(body.get("fecha_eta") or "").strip()
    lead_time_dias = int(body.get("lead_time_dias") or 120)
    observacion = str(body.get("observacion") or "").strip()
    items = body.get("items") or []

    if not numero_pi:
        raise HTTPException(400, "El número de PI es obligatorio")
    if not items:
        raise HTTPException(400, "Debes seleccionar al menos un SKU para generar la orden")
    if not fecha_eta:
        try:
            f_ped = date.fromisoformat(fecha_pedido[:10])
            fecha_eta = (f_ped + timedelta(days=lead_time_dias)).isoformat()
        except:
            fecha_eta = (date.today() + timedelta(days=120)).isoformat()

    from decimal import Decimal
    with engine.begin() as conn:
        exists = conn.execute(
            text("SELECT 1 FROM control_embarques WHERE codigo_envio = :c LIMIT 1"),
            {"c": numero_pi}
        ).fetchone()
        if exists:
            raise HTTPException(400, f"Ya existe una PI o envío registrado con el código '{numero_pi}'")

        total_unidades = 0
        total_monto = Decimal('0.0')
        nombre_ped = f"{proveedor} - {numero_pi}" if proveedor else numero_pi

        for it in items:
            sku = str(it.get("sku") or "").strip()
            if not sku:
                continue
            cant = int(round(float(it.get("cantidad") or 0)))
            if cant <= 0:
                continue
            
            costo_u = Decimal(str(it.get("costo_unitario") or 0))
            subtotal = Decimal(str(cant)) * costo_u
            cod_fem = str(it.get("codigo_femaco") or "").strip()
            nom_prod = str(it.get("nombre_producto") or "").strip()

            total_unidades += cant
            total_monto += subtotal

            conn.execute(text("""
                INSERT INTO control_embarques (
                    codigo_envio, nombre_pedido, sku, codigo_femaco, nombre_producto,
                    cantidad, fecha_eta, fecha_disponibilidad_real, origen_eta,
                    nombre_archivo, estado, observacion, proveedor,
                    precio_unitario_compra, total_compra, origen_creacion, usuario_creacion
                ) VALUES (
                    :oc, :nped, :sku, :fem, :nom,
                    :cant, :eta, :eta, 'SISTEMA_COMPRAS',
                    'EMISION_DIRECTA', 'EN_TRANSITO', :obs, :prov,
                    :pu, :tot, 'SISTEMA_COMPRAS', :user
                )
            """), {
                "oc": numero_pi, "nped": nombre_ped, "sku": sku, "fem": cod_fem, "nom": nom_prod,
                "cant": cant, "eta": fecha_eta[:10], "obs": observacion, "prov": proveedor,
                "pu": float(costo_u), "tot": float(subtotal), "user": user
            })

            registrar_movimiento_kardex(
                conn=conn,
                tipo_entidad="PRODUCTO",
                sku=sku,
                nombre=nom_prod,
                tipo_movimiento="ENTRADA_COMPRA",
                referencia_doc=f"PI-{numero_pi}",
                cantidad=cant,
                saldo_anterior=0,
                saldo_nuevo=cant,
                costo_unitario=float(costo_u),
                motivo=f"PI de compra a proveedor {proveedor} (ETA: {fecha_eta[:10]})",
                usuario=user
            )

    return {
        "ok": True,
        "numero_pi": numero_pi,
        "proveedor": proveedor,
        "fecha_eta": fecha_eta[:10],
        "items_count": len(items),
        "total_unidades": total_unidades,
        "total_monto": float(total_monto),
        "mensaje": f"PI {numero_pi} generada con éxito e inyectada a Tránsito ({total_unidades} uds)."
    }
