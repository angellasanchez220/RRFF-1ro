"""Verificación de solo lectura del esquema mínimo para el despliegue de Analítica."""
from __future__ import annotations

import json
import sys
from pathlib import Path

from sqlalchemy import inspect, text

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

REQUIRED_TABLES = {
    "dim_productos": {"sku"},
    "planificacion_sop": {"sku"},
    "usuarios": {"username"},
    "analytics_vistas": {"id", "username", "configuracion", "schema_version"},
}
OPTIONAL_ANALYTICS = (
    "analytics_sellout_mensual",
    "analytics_sellin_mensual",
    "analytics_inventario_tienda_mensual",
    "forecast_versiones",
    "forecast_version_detalle",
)


def check_schema(engine) -> dict:
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    required = {}
    ok = True
    with engine.connect() as connection:
        for table, expected_columns in REQUIRED_TABLES.items():
            if table not in tables:
                required[table] = {"available": False, "missing_columns": sorted(expected_columns)}
                ok = False
                continue
            columns = {column["name"] for column in inspector.get_columns(table)}
            missing = sorted(expected_columns - columns)
            count = int(connection.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one())
            required[table] = {"available": True, "missing_columns": missing, "rows": count}
            ok = ok and not missing
        optional = {}
        for table in OPTIONAL_ANALYTICS:
            optional[table] = {
                "available": table in tables,
                "rows": int(connection.execute(text(f'SELECT COUNT(*) FROM "{table}"')).scalar_one())
                if table in tables else None,
            }
    return {"ok": ok, "required": required, "optional": optional}


def main():
    from api.db import engine
    report = check_schema(engine)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 1)


if __name__ == "__main__":
    main()
