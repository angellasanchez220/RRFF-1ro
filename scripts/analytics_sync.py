"""Sincronización explícita y acotada de fuentes reales hacia Analítica.

Por defecto solo inspecciona y transforma. La escritura requiere ``--apply`` y
una confirmación literal; el código solo conoce las tres tablas analíticas
permitidas y reutiliza su UPSERT idempotente por claves naturales.
"""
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
from src.loader import ANALYTICS_TABLES, _build_engine, _upsert_analytics_rows


APPLY_CONFIRMATION = "ANALYTICS_ONLY"
SOURCES = (
    ("analytics_sellout_mensual.csv", "sellout_historico.csv", transform_sellout),
    ("analytics_sellin_mensual.csv", "sellin_historico.csv", transform_sellin),
    ("analytics_inventario_tienda_mensual.csv", "estado_inventario_hc.csv", transform_inventory),
)


def _frame_summary(df: pd.DataFrame) -> dict:
    periods = pd.to_datetime(df.get("periodo"), errors="coerce")
    return {
        "rows": int(len(df)),
        "distinct_skus": int(df["sku"].nunique()) if "sku" in df else None,
        "period_from": str(periods.min().date()) if periods.notna().any() else None,
        "period_to": str(periods.max().date()) if periods.notna().any() else None,
    }


def sync_analytics(raw_dir: Path, apply: bool = False, confirmation: str | None = None,
                   engine_factory=_build_engine) -> dict:
    if apply and confirmation != APPLY_CONFIRMATION:
        raise RuntimeError(
            f"La escritura requiere --confirm {APPLY_CONFIRMATION}; "
            "no se modificó ninguna tabla."
        )

    engine = engine_factory() if apply else None
    report = {"mode": "apply" if apply else "dry-run", "target": None, "sources": []}
    try:
        if engine is not None:
            with engine.connect() as conn:
                report["target"] = conn.execute(
                    text("SELECT current_database()")
                ).scalar()
        for output_name, raw_name, builder in SOURCES:
            raw_path = raw_dir / raw_name
            if not raw_path.exists():
                report["sources"].append({
                    "source": raw_name,
                    "table": ANALYTICS_TABLES[output_name],
                    "status": "missing",
                })
                continue
            df = builder(raw_dir)
            if df is None:
                report["sources"].append({
                    "source": raw_name,
                    "table": ANALYTICS_TABLES[output_name],
                    "status": "unreadable",
                })
                continue
            table = ANALYTICS_TABLES[output_name]
            summary = _frame_summary(df)
            upsert = _upsert_analytics_rows(df, table, engine, dry_run=not apply)
            report["sources"].append({
                "source": raw_name,
                "source_bytes": raw_path.stat().st_size,
                "table": table,
                "status": "applied" if apply else "ready",
                **summary,
                "duplicates_resolved": upsert["duplicates_resolved"],
                "table_rows_after": upsert.get("table_rows_after"),
            })
            del df
    finally:
        if engine is not None:
            engine.dispose()
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw-dir", type=Path, default=ROOT / "data" / "raw")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--confirm")
    args = parser.parse_args()
    report = sync_analytics(args.raw_dir, args.apply, args.confirm)
    print(json.dumps(report, ensure_ascii=False, indent=2, default=str))
    if any(source["status"] in {"missing", "unreadable"} for source in report["sources"]):
        raise SystemExit(2)


if __name__ == "__main__":
    main()
