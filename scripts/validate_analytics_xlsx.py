"""Genera e inspecciona un XLSX de Analítica con datos de prueba aislados."""
from __future__ import annotations

import argparse
import json
import sys
import zipfile
from pathlib import Path

from openpyxl import load_workbook

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from api.services.analytics_service import AnalyticsService


def validate_xlsx(output: Path) -> dict:
    service = object.__new__(AnalyticsService)
    service.ranked = lambda *args, **kwargs: {
        "items": [
            {"id": "SKU-001", "descripcion": "Producto de control", "valor": 1250.5,
             "participacion_pct": 62.5},
            {"id": "SKU-002", "descripcion": "Segundo producto", "valor": 750,
             "participacion_pct": 37.5},
        ],
        "source": {"source": "fixture_fase_5", "available": True},
    }
    stream = service.export_xlsx("sell_out_clp", "producto", {"familia": ["CR"]}, "ranking")
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_bytes(stream.read())

    with zipfile.ZipFile(output) as archive:
        corrupt = archive.testzip()
        parts = set(archive.namelist())
    workbook = load_workbook(output, data_only=False, read_only=True)
    data = workbook["Datos"]
    metadata = workbook["Metadata"]
    checks = {
        "zip_integrity": corrupt is None,
        "required_parts": {"xl/workbook.xml", "[Content_Types].xml"}.issubset(parts),
        "sheets": workbook.sheetnames == ["Datos", "Metadata"],
        "numeric_type": isinstance(data["C2"].value, (int, float)) and data["C2"].value == 1250.5,
        "metadata_metric": metadata["B2"].value == "sell_out_clp",
        "metadata_filters": "familia" in str(metadata["B5"].value),
        "rows": data.max_row == 3,
    }
    workbook.close()
    return {"file": str(output), "bytes": output.stat().st_size, "checks": checks,
            "ok": all(checks.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    report = validate_xlsx(args.output)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 1)
