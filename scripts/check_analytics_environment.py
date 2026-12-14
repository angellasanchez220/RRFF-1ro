"""Comprueba el entorno reproducible de Analítica sin conectar a la base de datos."""
from __future__ import annotations

import importlib.metadata
import json
import platform
import sys

EXPECTED_PYTHON = (3, 11)
PACKAGES = ("fastapi", "httpx", "openpyxl", "pandas", "psycopg2-binary", "python-dotenv",
            "pytest", "SQLAlchemy", "statsmodels")


def environment_report() -> dict:
    packages = {}
    for name in PACKAGES:
        try:
            packages[name] = {"status": "PASS", "version": importlib.metadata.version(name)}
        except importlib.metadata.PackageNotFoundError:
            packages[name] = {"status": "FAIL", "version": None}
    python_ok = sys.version_info[:2] == EXPECTED_PYTHON
    return {
        "python": platform.python_version(),
        "python_expected": ".".join(map(str, EXPECTED_PYTHON)) + ".x",
        "python_status": "PASS" if python_ok else "FAIL",
        "packages": packages,
        "ok": python_ok and all(item["status"] == "PASS" for item in packages.values()),
    }


if __name__ == "__main__":
    report = environment_report()
    print(json.dumps(report, indent=2))
    raise SystemExit(0 if report["ok"] else 1)
