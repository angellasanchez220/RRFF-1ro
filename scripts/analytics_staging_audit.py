"""Auditoría de solo lectura de una copia PostgreSQL acreditada como staging."""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from sqlalchemy import inspect, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))

from scripts.analytics_staging_guard import require_isolated_database
from src.loader import _build_engine

KEY_TABLES = [
    "dim_productos", "fact_ventas", "fact_transito", "control_embarques",
    "analytics_sellout_mensual", "analytics_sellin_mensual",
    "analytics_inventario_tienda_mensual", "analytics_vistas",
    "ordenes_compra_registro", "ordenes_compra_detalle", "recetas_maquila",
    "receta_maquila_componentes", "materiales_maquila", "ordenes_maquila",
]

ANALYTICS_KEYS = {
    "analytics_sellout_mensual": ["periodo", "sku", "tienda_id", "canal"],
    "analytics_sellin_mensual": ["periodo", "oc", "sku", "tienda_id"],
    "analytics_inventario_tienda_mensual": ["periodo", "sku", "tienda_id"],
}


def audit() -> dict:
    engine = _build_engine()
    try:
        target = require_isolated_database(engine)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names(schema="public"))
        with engine.connect() as connection:
            version = connection.execute(text("SHOW server_version")).scalar_one()
            extensions = [row[0] for row in connection.execute(
                text("SELECT extname FROM pg_extension ORDER BY extname")
            )]
            counts = {}
            for table in KEY_TABLES:
                if table in tables:
                    counts[table] = int(connection.execute(
                        text(f'SELECT COUNT(*) FROM "{table}"')
                    ).scalar_one())
                else:
                    counts[table] = None

            integrity = {}
            for table, keys in ANALYTICS_KEYS.items():
                if table not in tables:
                    continue
                grouped = ", ".join(f'"{key}"' for key in keys)
                integrity[f"{table}_duplicate_keys"] = int(connection.execute(text(
                    f'SELECT COUNT(*) FROM (SELECT 1 FROM "{table}" '
                    f'GROUP BY {grouped} HAVING COUNT(*) > 1) duplicates'
                )).scalar_one())
                integrity[f"{table}_invalid_periods"] = int(connection.execute(text(
                    f'SELECT COUNT(*) FROM "{table}" WHERE periodo IS NULL '
                    "OR periodo <> date_trunc('month', periodo)"
                )).scalar_one())
            if {"dim_productos", "analytics_sellout_mensual"} <= tables:
                integrity["sellout_orphan_skus"] = int(connection.execute(text("""
                    SELECT COUNT(*) FROM analytics_sellout_mensual a
                    LEFT JOIN dim_productos d ON d.sku = a.sku
                    WHERE d.sku IS NULL
                """)).scalar_one())
            if {"dim_productos", "analytics_sellin_mensual"} <= tables:
                integrity["sellin_orphan_skus"] = int(connection.execute(text("""
                    SELECT COUNT(*) FROM analytics_sellin_mensual a
                    LEFT JOIN dim_productos d ON d.sku = a.sku
                    WHERE d.sku IS NULL
                """)).scalar_one())
            if {"dim_productos", "analytics_inventario_tienda_mensual"} <= tables:
                integrity["inventory_orphan_skus"] = int(connection.execute(text("""
                    SELECT COUNT(*) FROM analytics_inventario_tienda_mensual a
                    LEFT JOIN dim_productos d ON d.sku = a.sku
                    WHERE d.sku IS NULL
                """)).scalar_one())
            if {"dim_productos", "control_embarques"} <= tables:
                integrity["pi_transit_orphan_skus"] = int(connection.execute(text("""
                    SELECT COUNT(*) FROM control_embarques a
                    LEFT JOIN dim_productos d ON d.sku = a.sku
                    WHERE NULLIF(TRIM(a.sku), '') IS NOT NULL AND d.sku IS NULL
                """)).scalar_one())
            if {"dim_productos", "ordenes_compra_detalle"} <= tables:
                integrity["purchase_orphan_skus"] = int(connection.execute(text("""
                    SELECT COUNT(*) FROM ordenes_compra_detalle a
                    LEFT JOIN dim_productos d ON d.sku = a.sku
                    WHERE NULLIF(TRIM(a.sku), '') IS NOT NULL AND d.sku IS NULL
                """)).scalar_one())
            if {"dim_productos", "receta_maquila_componentes"} <= tables:
                integrity["maquila_product_component_orphans"] = int(connection.execute(text("""
                    SELECT COUNT(*) FROM receta_maquila_componentes a
                    LEFT JOIN dim_productos d ON d.sku = a.sku_componente
                    WHERE COALESCE(a.tipo_componente, 'PRODUCTO') = 'PRODUCTO'
                      AND d.sku IS NULL
                """)).scalar_one())
        return {
            "target": target.__dict__, "postgres_version": version,
            "schemas": inspector.get_schema_names(), "extensions": extensions,
            "table_counts": counts, "integrity": integrity,
        }
    finally:
        engine.dispose()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    report = audit()
    payload = json.dumps(report, ensure_ascii=False, indent=2, default=str)
    print(payload)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(payload, encoding="utf-8")


if __name__ == "__main__":
    main()
