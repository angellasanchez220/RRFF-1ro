"""Conciliación de solo lectura entre archivos históricos y PostgreSQL."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import pandas as pd
from sqlalchemy import text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from src.analytics_transformer import transform_inventory, transform_sellin, transform_sellout
from src.loader import _build_engine


SOURCES = {
    "analytics_sellout_mensual": (transform_sellout, ["periodo", "sku", "tienda_id", "canal"], ["unidades", "venta_neta"]),
    "analytics_sellin_mensual": (transform_sellin, ["periodo", "oc", "sku", "tienda_id"], ["unidades", "monto_neto"]),
    "analytics_inventario_tienda_mensual": (transform_inventory, ["periodo", "sku", "tienda_id"], ["stock_fisico", "valor_stock"]),
}

BREAKDOWNS = {
    "analytics_sellout_mensual": ["periodo", "sku", "tienda_id", "canal"],
    "analytics_sellin_mensual": ["periodo", "sku", "tienda_id"],
    "analytics_inventario_tienda_mensual": ["periodo", "sku", "tienda_id"],
}


def compare_breakdowns(expected: pd.DataFrame, actual: pd.DataFrame, dimensions: list[str],
                       values: list[str], tolerance: float = .01) -> dict:
    """Concilia cada dimensión sin ocultar diferencias dentro del total global."""
    result = {}
    for dimension in dimensions:
        if dimension not in expected or dimension not in actual:
            result[dimension] = {"ok": False, "status": "dimension_unavailable"}
            continue
        available = [value for value in values if value in expected and value in actual]
        source = expected.groupby(dimension, dropna=False)[available].sum(min_count=1)
        database = actual.groupby(dimension, dropna=False)[available].sum(min_count=1)
        joined = source.join(database, how="outer", lsuffix="_source", rsuffix="_database")
        mismatches = []
        for index, row in joined.iterrows():
            differences = {}
            for value in available:
                source_value = row.get(f"{value}_source")
                database_value = row.get(f"{value}_database")
                if pd.isna(source_value) or pd.isna(database_value):
                    differences[value] = None
                else:
                    differences[value] = float(database_value - source_value)
            if any(diff is None or abs(diff) > tolerance for diff in differences.values()):
                mismatches.append({"key": str(index), "differences": differences})
        result[dimension] = {
            "source_groups": int(len(source)),
            "database_groups": int(len(database)),
            "mismatch_count": len(mismatches),
            "mismatch_samples": mismatches[:20],
            "ok": not mismatches,
        }
    return result


def compare_frames(expected: pd.DataFrame, actual: pd.DataFrame, keys: list[str],
                   values: list[str], tolerance: float = .01) -> dict:
    """Compara granularidad, llaves y totales sin tratar ausente como cero."""
    expected = expected.copy()
    actual = actual.copy()
    available_values = [c for c in values if c in expected and c in actual]
    expected_keys = expected[keys].fillna("").astype(str).agg("|".join, axis=1)
    actual_keys = actual[keys].fillna("").astype(str).agg("|".join, axis=1)
    totals = {}
    for column in values:
        source_total = pd.to_numeric(expected[column], errors="coerce").sum(min_count=1) if column in expected else None
        db_total = pd.to_numeric(actual[column], errors="coerce").sum(min_count=1) if column in actual else None
        difference = None if source_total is None or db_total is None else float(db_total - source_total)
        totals[column] = {"source": None if source_total is None else float(source_total),
                          "database": None if db_total is None else float(db_total),
                          "difference": difference,
                          "ok": difference is not None and abs(difference) <= tolerance}
    duplicate_expected = int(expected_keys.duplicated().sum())
    duplicate_actual = int(actual_keys.duplicated().sum())
    missing_in_db = sorted(set(expected_keys) - set(actual_keys))
    extra_in_db = sorted(set(actual_keys) - set(expected_keys))
    return {
        "source_rows": len(expected), "database_rows": len(actual),
        "duplicate_keys_source": duplicate_expected, "duplicate_keys_database": duplicate_actual,
        "missing_keys_in_database": len(missing_in_db), "extra_keys_in_database": len(extra_in_db),
        "missing_key_samples": missing_in_db[:20], "extra_key_samples": extra_in_db[:20],
        "totals": totals, "values_compared": available_values,
        "ok": duplicate_expected == duplicate_actual == 0 and not missing_in_db and not extra_in_db
              and all(item["ok"] for item in totals.values()),
    }


def reconcile(raw_dir: Path, tolerance: float = .01) -> list[dict]:
    engine = _build_engine()
    report = []
    try:
        with engine.connect() as conn:
            for table, (builder, keys, values) in SOURCES.items():
                expected = builder(raw_dir)
                if expected is None:
                    report.append({"table": table, "ok": False, "status": "source_missing"})
                    continue
                try:
                    actual = pd.read_sql(text(f"SELECT * FROM {table}"), conn)
                except Exception as error:
                    report.append({"table": table, "ok": False, "status": "table_unavailable", "error": str(error)})
                    continue
                comparison = compare_frames(expected, actual, keys, values, tolerance)
                breakdowns = compare_breakdowns(
                    expected, actual, BREAKDOWNS[table], values, tolerance
                )
                comparison["breakdowns"] = breakdowns
                comparison["ok"] = comparison["ok"] and all(
                    item["ok"] for item in breakdowns.values()
                )
                report.append({"table": table, "status": "compared", **comparison})
    finally:
        engine.dispose()
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--tolerance", type=float, default=.01)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = reconcile(args.raw_dir, args.tolerance)
    payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    print(payload)
    if args.output:
        args.output.write_text(payload, encoding="utf-8")
    raise SystemExit(0 if all(item.get("ok") for item in report) else 1)


if __name__ == "__main__":
    main()
