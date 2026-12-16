"""Smoke autenticado y de solo lectura para Analítica en staging."""
from __future__ import annotations

import json
import os
import urllib.error
import urllib.request


BASE = os.getenv("STAGING_API_URL", "http://127.0.0.1:58000/api").rstrip("/")


def request(path: str, token: str | None = None, body: dict | None = None):
    data = None if body is None else json.dumps(body).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    call = urllib.request.Request(
        f"{BASE}{path}", data=data, headers=headers,
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(call, timeout=30) as response:
        payload = response.read()
        return response.status, response.headers.get_content_type(), payload


def main():
    username = os.getenv("STAGING_ADMIN_USER", "")
    password = os.getenv("STAGING_ADMIN_PASSWORD", "")
    if not username or not password:
        raise SystemExit("Faltan STAGING_ADMIN_USER/STAGING_ADMIN_PASSWORD")
    _, _, raw = request("/auth/login", body={"username": username, "password": password})
    token = json.loads(raw)["access_token"]
    checks = [
        ("metadata", "/analytics/metadata", None),
        ("executive", "/analytics/executive", {}),
        ("ranking", "/analytics/ranking?dimension=producto&metric=sell_out&limit=10", {}),
        ("pareto", "/analytics/pareto?dimension=producto&metric=sell_out&target=75", {}),
        ("series", "/analytics/series?metric=sell_out_unidades&dimension=periodo", {}),
        ("comparison", "/analytics/comparison?metric=sell_out_unidades", {}),
        ("abc_xyz", "/analytics/abc-xyz?metric=sell_out_unidades", {}),
        ("heatmap", "/analytics/heatmap?metric=sell_out_unidades&rows=sku&columns=tienda&limit=10", {}),
        ("alerts", "/analytics/alerts", {}),
        ("purchases", "/analytics/purchases", None),
        ("maquila", "/analytics/maquila", None),
        ("forecast_versions", "/analytics/forecast-versions", None),
        ("views", "/analytics/views", None),
        ("rolling_forecast", "/sop/", None),
        ("next_pi", "/sop/siguiente-pi", None),
        ("purchase_orders", "/ordenes-compra/", None),
        ("maquila_recipes", "/maquila/recetas", None),
        ("matrix_sync_status", "/upload/task-status", None),
    ]
    report = []
    failed = False
    for name, path, body in checks:
        try:
            status, content_type, payload = request(path, token=token, body=body)
            report.append({"check": name, "status": status, "content_type": content_type,
                           "bytes": len(payload), "ok": 200 <= status < 300})
        except urllib.error.HTTPError as error:
            failed = True
            report.append({"check": name, "status": error.code, "ok": False,
                           "error": error.read(500).decode("utf-8", "replace")})
        except Exception as error:
            failed = True
            report.append({"check": name, "ok": False, "error": str(error)})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
