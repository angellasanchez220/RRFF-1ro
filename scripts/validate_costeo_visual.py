"""Validación visual aislada de Costeo; intercepta la API y no usa PostgreSQL."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from playwright.sync_api import sync_playwright
from api.services.costing_engine import inspect_workbook, reconcile_documents, select_block


OPERATIONS = [{
    "id": "cost_fixture_19CL09049", "referencia": "19CL09049", "proveedor": "SHANGHAI CHINGWAY",
    "pi_referencias": ["19CL09049"], "estado": "BORRADOR", "discrepancias_pendientes": 1,
    "actualizado_en": "2026-12-16T12:30:00-03:00",
}, {
    "id": "cost_fixture_definitive", "referencia": "19CL09021", "proveedor": "NINGBO SUPPLIER",
    "pi_referencias": ["19CL09021"], "estado": "DEFINITIVO", "discrepancias_pendientes": 0,
    "actualizado_en": "2026-11-28T09:10:00-03:00",
}]


def run(base_url: str, output: Path, executable: str, pl: Path, invoice: Path) -> dict:
    output.mkdir(parents=True, exist_ok=True)
    errors, artifacts = [], {}
    pl_inspection = inspect_workbook(pl.read_bytes(), pl.name, "PL")
    invoice_inspection = inspect_workbook(invoice.read_bytes(), invoice.name, "INVOICE")
    pl_block, invoice_block = select_block(pl_inspection), select_block(invoice_inspection)
    stored_lines = [
        {"id": f"pl_{index}", "tipo_fuente": "PL", "fila_origen": line["source_row"], "hoja": line["sheet"],
         "documento_origen": pl.name, "sku": line["sku"], "descripcion_es": line.get("description_es"),
         "descripcion_en": line.get("description_en"), "cantidad": float(line["quantity"]), "cajas": float(line.get("boxes") or 0),
         "volumen_caja": float(line.get("volume_per_box") or 0), "volumen_total": float(line["volume_total"]),
         "contenedor": line.get("container"), "datos_originales": line}
        for index, line in enumerate(pl_block["lines"])
    ] + [
        {"id": f"inv_{index}", "tipo_fuente": "INVOICE", "fila_origen": line["source_row"], "hoja": line["sheet"],
         "documento_origen": invoice.name, "sku": line["sku"], "descripcion_es": line.get("description_es"),
         "descripcion_en": line.get("description_en"), "cantidad": float(line["quantity"]), "cajas": float(line.get("boxes") or 0),
         "precio_unitario": float(line["unit_price"]), "valor_total": float(line["total_value"]),
         "datos_originales": line}
        for index, line in enumerate(invoice_block["lines"])
    ]
    with sync_playwright() as runtime:
        browser = runtime.chromium.launch(headless=True, executable_path=executable)
        context = browser.new_context(viewport={"width": 1440, "height": 900})
        page = context.new_page()
        page.on("console", lambda message: errors.append(f"console:{message.type}:{message.text}") if message.type == "error" else None)
        page.on("pageerror", lambda error: errors.append(f"page:{error}"))

        def api(route):
            path = route.request.url.split("/api", 1)[-1].split("?", 1)[0]
            method = route.request.method
            if path == "/auth/me": payload = {"username": "controller", "role": "admin", "permisos": {"can_manage_costeo": True}}
            elif path == "/costeo/summary": payload = {"abiertas": 2, "definitivas": 7, "discrepancias": 1, "sku_valorizados": 86, "valor_inventario": 184_650_300}
            elif path == "/costeo/operations" and method == "GET": payload = OPERATIONS
            elif path == "/costeo/preview": payload = {"packing_list": pl_inspection, "invoice": invoice_inspection,
                "suggested": {"pl_block_id": pl_block["id"], "invoice_block_id": invoice_block["id"]},
                "validation_issues": [], "discrepancies": reconcile_documents(pl_block["lines"], invoice_block["lines"])}
            elif path == "/costeo/operations" and method == "POST": payload = {"id": "cost_fixture_19CL09049", "estado": "BORRADOR"}
            elif path.endswith("/lines") and method == "GET": payload = stored_lines
            elif "/lines/" in path and method == "PATCH": payload = {"ok": True}
            elif "/documents" in path: payload = {"id": "doc_fixture", "duplicate": False, "imported_lines": [{"id": row["id"], "fila_origen": row["fila_origen"]} for row in stored_lines]}
            elif path.endswith("/payments"): payload = {"ok": True, "effective_exchange_rate": 935.5}
            elif path.endswith("/expenses"): payload = {"ok": True}
            elif path.endswith("/calculate"): payload = {"exchange_rate": 935.5, "base_total_clp": 102_342_614.82, "allocated_total_clp": 4_250_000, "total_cost_clp": 106_592_614.82, "results": [
                {"sku": "F7510", "quantity": 21852, "volume_total": 25.9535, "volume_share": .41, "base_unit_cost_clp": 224.52, "expenses_unit_clp": 84.16, "final_unit_cost_clp": 308.68, "final_total_clp": 6_745_875},
                {"sku": "F7498", "quantity": 6240, "volume_total": 3.276, "volume_share": .052, "base_unit_cost_clp": 402.27, "expenses_unit_clp": 37.80, "final_unit_cost_clp": 440.07, "final_total_clp": 2_746_037},
                {"sku": "E1002", "quantity": 16200, "volume_total": 2.6418, "volume_share": .042, "base_unit_cost_clp": 177.75, "expenses_unit_clp": 16.04, "final_unit_cost_clp": 193.79, "final_total_clp": 3_139_398},
            ]}
            elif path == "/costeo/costs": payload = [{"sku": "F7510", "codigo_femaco": "6309983", "cantidad_inventario": 15000, "cantidad_valorizada": 14850, "cantidad_pendiente_valorizar": 150, "estado_valorizacion": "PARCIAL", "costo_vigente": 312.42, "ultimo_costo_compra": 308.68, "valor_inventario": 4_639_437, "lotes_activos": 3}]
            elif path == "/costeo/lots": payload = [{"id": "lot_001_fixture", "sku": "F7510", "tipo_origen": "IMPORTACION", "fecha_recepcion": "2026-11-28", "cantidad_original": 10000, "cantidad_consumida": 2150, "cantidad_remanente": 7850, "costo_unitario_clp": 308.68, "valor_remanente_clp": 2_423_138}]
            elif path.endswith("/receivable"): payload = {"version_id": "ver_fixture", "version": 1, "lines": [{"sku": "F7510", "codigo_femaco": "6309983", "cantidad": 21852, "cantidad_recibida": 10000, "cantidad_pendiente": 11852, "costo_unitario_clp": 308.68}, {"sku": "F7498", "codigo_femaco": "6309914", "cantidad": 6240, "cantidad_recibida": 0, "cantidad_pendiente": 6240, "costo_unitario_clp": 440.07}]}
            else: payload = {"ok": True}
            route.fulfill(status=200, content_type="application/json", body=json.dumps(payload, default=str))

        page.route("**/api/**", api)
        page.goto(base_url, wait_until="domcontentloaded")
        page.evaluate("""localStorage.setItem('rrff_token','fixture');localStorage.setItem('rrff_role','admin');localStorage.setItem('rrff_user','controller');localStorage.setItem('rrff_permisos','{"can_manage_costeo":true}');sessionStorage.setItem('femacoSessionAuthenticated','true');""")
        page.reload(wait_until="networkidle")
        page.get_by_role("button", name="Costeo").click()
        page.locator(".cost-page").wait_for()

        def shot(name: str):
            target = output / f"costeo_{name}.png"
            page.screenshot(path=str(target), full_page=True)
            artifacts[name] = {"file": str(target), "bytes": target.stat().st_size, "overflow": page.evaluate("document.documentElement.scrollWidth > document.documentElement.clientWidth")}

        shot("resumen")
        page.set_viewport_size({"width": 1280, "height": 720}); shot("resumen_notebook")
        page.set_viewport_size({"width": 390, "height": 844}); shot("resumen_mobile")
        page.set_viewport_size({"width": 1440, "height": 900})
        page.get_by_role("button", name="Nuevo costeo").first.click()
        inputs = page.locator("input[type=file]")
        inputs.nth(0).set_input_files(str(pl)); inputs.nth(1).set_input_files(str(invoice))
        page.get_by_label("Proveedor").fill("SHANGHAI CHINGWAY INTERNATIONAL TRADING CO., LTD")
        page.get_by_label("Referencia interna").fill("19CL09049")
        shot("carga_documentos")
        page.get_by_role("button", name="Analizar documentos").click(); page.get_by_text("Revisar cruce documental").wait_for(); shot("cruce_documental")
        page.get_by_role("button", name="Guardar correcciones y continuar").click(); page.get_by_text("Pagos y tipo de cambio").wait_for()
        page.get_by_label("Fecha").fill("2026-04-25"); page.get_by_label("Monto USD").fill("109398.84"); page.get_by_label("Dólar efectivo", exact=True).fill("935.5"); shot("pagos")
        page.get_by_role("button", name="Guardar pagos").click(); page.get_by_role("heading", name="Gastos adicionales").wait_for()
        page.get_by_role("spinbutton", name="Monto fijo", exact=True).fill("7000"); shot("gastos")
        page.get_by_role("button", name="Guardar gastos y calcular").click(); page.get_by_text("Resultado del costeo").wait_for(); shot("resultados")
        page.get_by_role("button", name="Costos por SKU").click(); page.get_by_text("F7510").wait_for(); shot("costos_sku")
        page.get_by_role("button", name="Lotes e inventario").click(); page.get_by_text("IMPORTACION").wait_for(); shot("lotes")
        page.get_by_role("button", name="Confirmar recepción").click()
        page.get_by_label("Costeo definitivo").select_option("cost_fixture_definitive")
        page.get_by_text("Recibir ahora").wait_for(); shot("recepcion_parcial")
        browser.close()
    ok = not errors and all(item["bytes"] > 5_000 for item in artifacts.values()) and not any(item["overflow"] for item in artifacts.values())
    return {"ok": ok, "errors": errors, "artifacts": artifacts}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:5188")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--pl", type=Path, required=True)
    parser.add_argument("--invoice", type=Path, required=True)
    parser.add_argument("--executable", default=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe")
    args = parser.parse_args()
    report = run(args.base_url, args.output, args.executable, args.pl, args.invoice)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    raise SystemExit(0 if report["ok"] else 1)
