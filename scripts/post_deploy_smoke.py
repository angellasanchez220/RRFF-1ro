"""Smoke de solo lectura para módulos existentes y Analítica después del deploy."""
from __future__ import annotations

import getpass
import json
import os
import urllib.error
import urllib.request


BASE = os.getenv("RRFF_SMOKE_API_URL", "http://127.0.0.1:8000/api").rstrip("/")


def call(path: str, token: str | None = None, body: dict | None = None):
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    data = json.dumps(body).encode() if body is not None else None
    request = urllib.request.Request(
        f"{BASE}{path}", headers=headers, data=data,
        method="POST" if body is not None else "GET",
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        payload = response.read()
        return response.status, response.headers.get_content_type(), len(payload)


def main():
    username = os.getenv("RRFF_SMOKE_USER") or input("Usuario RRFF para smoke: ").strip()
    password = os.getenv("RRFF_SMOKE_PASSWORD") or getpass.getpass("Clave RRFF (no se registra): ")
    login_request = urllib.request.Request(
        f"{BASE}/auth/login",
        headers={"Content-Type": "application/json"},
        data=json.dumps({"username": username, "password": password}).encode(),
        method="POST",
    )
    with urllib.request.urlopen(login_request, timeout=30) as response:
        token = json.loads(response.read())["access_token"]
    password = ""

    checks = [
        ("health", "/health", None, False),
        ("auth", "/auth/me", None, True),
        ("sop", "/sop/", None, True),
        ("sop_categories", "/sop/categories", None, True),
        ("embarques", "/upload/embarques", None, True),
        ("compras", "/ordenes-compra/", None, True),
        ("maquila", "/maquila/recetas", None, True),
        ("materiales", "/materiales-maquila", None, True),
        ("analytics_metadata", "/analytics/metadata", None, True),
        ("analytics_overview", "/analytics/overview", {}, True),
        ("analytics_executive", "/analytics/executive", {}, True),
        ("analytics_views", "/analytics/views", None, True),
    ]
    report = []
    failed = False
    for name, path, body, authenticated in checks:
        try:
            status, content_type, size = call(path, token if authenticated else None, body)
            passed = 200 <= status < 300
            failed = failed or not passed
            report.append({"check": name, "status": status, "content_type": content_type,
                           "bytes": size, "ok": passed})
        except urllib.error.HTTPError as error:
            failed = True
            report.append({"check": name, "status": error.code, "ok": False})
        except Exception as error:
            failed = True
            report.append({"check": name, "ok": False, "error": str(error)})
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(1 if failed else 0)


if __name__ == "__main__":
    main()
