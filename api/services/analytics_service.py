"""Motor analítico sobre las fuentes reales consolidadas por RRFF.

Las funciones puras de ranking y Pareto se mantienen separadas del acceso a BD
para poder verificar sus reglas sin una base disponible.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
import math
import pandas as pd
from sqlalchemy import text


FIELD_CANDIDATES = {
    "sku": ["sku"],
    "codigo": ["codigo_femaco"],
    "producto": ["nombre_producto", "producto"],
    "familia": ["familia", "categoria", "subcategoria"],
    "formato": ["formato", "tipo_producto"],
    "sell_out": ["total_4_sem_verificado", "ritmo_4_semanas_30d", "sellout_mes_anterior_estimado"],
    "sell_in": ["sellin_mes_anterior", "sellin_mes_anterior_estimado"],
    "inventario": ["stock_act"],
    "transito": ["cantidad_transito", "transito"],
    "cobertura": ["duracion_actual", "meses_stock", "cobertura_actual"],
    "forecast": ["sugerencia_compra_inmediata_uds", "sugerencia_final"],
}


def _finite(value: Any) -> float:
    try:
        number = float(value)
        return number if math.isfinite(number) else 0.0
    except (TypeError, ValueError):
        return 0.0


def resolve_fields(columns) -> dict[str, str | None]:
    available = set(columns)
    return {key: next((c for c in choices if c in available), None)
            for key, choices in FIELD_CANDIDATES.items()}


def apply_filters(df: pd.DataFrame, filters: dict[str, Any], fields: dict) -> pd.DataFrame:
    result = df.copy()
    for key in ("sku", "codigo", "familia", "formato"):
        values, column = filters.get(key), fields.get(key)
        if values and column:
            if not isinstance(values, list):
                values = [values]
            wanted = {str(v).strip() for v in values}
            result = result[result[column].fillna("").astype(str).str.strip().isin(wanted)]
    return result


def aggregate_dimension(df: pd.DataFrame, dimension: str, metric: str, fields: dict) -> list[dict]:
    dim_col, metric_col = fields.get(dimension), fields.get(metric)
    if not dim_col or not metric_col or df.empty:
        return []
    work = df[[dim_col, metric_col]].copy()
    work[dim_col] = work[dim_col].fillna("Sin clasificación").astype(str)
    work[metric_col] = pd.to_numeric(work[metric_col], errors="coerce").fillna(0)
    grouped = work.groupby(dim_col, dropna=False)[metric_col].sum().sort_values(ascending=False)
    return [{"id": str(k), "descripcion": str(k), "valor": _finite(v)} for k, v in grouped.items()]


def ranking(rows: list[dict], limit: int = 20, bottom: bool = False) -> list[dict]:
    ordered = sorted(rows, key=lambda r: (_finite(r["valor"]), r["id"]), reverse=not bottom)
    universe = sum(_finite(r["valor"]) for r in rows)
    visible = ordered if limit <= 0 else ordered[:limit]
    cumulative = 0.0
    out = []
    for pos, row in enumerate(visible, 1):
        value = _finite(row["valor"])
        share = value / universe * 100 if universe > 0 else None
        cumulative += share or 0
        out.append({**row, "posicion": pos, "participacion_pct": share,
                    "participacion_acumulada_pct": cumulative if share is not None else None})
    return out


def pareto(rows: list[dict], target: float = 75) -> dict:
    target = min(100.0, max(0.0, _finite(target)))
    positives = sorted((r for r in rows if _finite(r["valor"]) > 0),
                       key=lambda r: _finite(r["valor"]), reverse=True)
    universe = sum(_finite(r["valor"]) for r in positives)
    selected, cumulative = [], 0.0
    if universe > 0:
        for row in positives:
            share = _finite(row["valor"]) / universe * 100
            cumulative += share
            selected.append({**row, "participacion_pct": share,
                             "participacion_acumulada_pct": cumulative})
            if cumulative >= target:
                break
    return {"objetivo_pct": target, "alcanzado_pct": cumulative,
            "elementos_incluidos": len(selected), "elementos_totales": len(rows),
            "valor_seleccionado": sum(_finite(r["valor"]) for r in selected),
            "valor_universo": universe, "items": selected}


class AnalyticsService:
    def __init__(self, engine):
        self.engine = engine

    def dataset(self):
        with self.engine.connect() as conn:
            df = pd.read_sql(text("SELECT * FROM planificacion_sop"), conn)
        return df, resolve_fields(df.columns)

    def context(self, filters=None):
        df, fields = self.dataset()
        filtered = apply_filters(df, filters or {}, fields)
        return filtered, fields

    def metadata(self):
        df, fields = self.dataset()
        options = {}
        for key in ("familia", "formato", "sku", "codigo"):
            col = fields.get(key)
            options[key] = sorted(df[col].dropna().astype(str).unique().tolist()) if col else []
        enabled = {k: bool(v) for k, v in fields.items()}
        return {"fields": fields, "metrics_available": enabled, "options": options,
                "rows": len(df), "updated_at": datetime.now(timezone.utc).isoformat()}

    def overview(self, filters=None):
        df, fields = self.context(filters)
        total = lambda metric: _finite(pd.to_numeric(df[fields[metric]], errors="coerce").sum()) if fields.get(metric) else None
        stock = total("inventario")
        sales = total("sell_out")
        coverage = stock / (sales / 4.33) if stock is not None and sales and sales > 0 else None
        return {"kpis": {"sell_out_unidades": sales, "sell_in_unidades": total("sell_in"),
                         "inventario_unidades": stock, "transito_unidades": total("transito"),
                         "sku_activos": int(df[fields["sku"]].nunique()) if fields.get("sku") else len(df),
                         "cobertura_semanas": coverage},
                "availability": {"sell_out_clp": "Datos monetarios no disponibles en la fuente consolidada",
                                 "sell_in_clp": "Datos monetarios no disponibles en la fuente consolidada",
                                 "margen": "Costo y precio de venta aún no están integrados"},
                "rows": len(df)}

    def ranked(self, dimension, metric, filters=None, limit=20, bottom=False):
        df, fields = self.context(filters)
        return {"items": ranking(aggregate_dimension(df, dimension, metric, fields), limit, bottom),
                "dimension": dimension, "metric": metric}

    def pareto(self, dimension, metric, filters=None, target=75):
        df, fields = self.context(filters)
        return pareto(aggregate_dimension(df, dimension, metric, fields), target)

    def quality(self):
        df, fields = self.dataset()
        sku = fields.get("sku")
        return {"source": "planificacion_sop", "records": len(df),
                "duplicate_sku": int(df.duplicated(sku).sum()) if sku else None,
                "missing_sku": int(df[sku].isna().sum()) if sku else None,
                "columns": len(df.columns), "fields": fields,
                "warnings": [f"{key}: dato no disponible" for key, value in fields.items() if not value],
                "updated_at": datetime.now(timezone.utc).isoformat()}
