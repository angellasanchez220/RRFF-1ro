import io
import os
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from api.services.costing_engine import (
    calculate_costs,
    consume_fifo,
    inventory_valuation,
    inspect_workbook,
    inspect_costing_profile,
    line_validation_issues,
    normalize_costing_line,
    normalize_line_correction,
    optional_decimal,
    payment_reconciliation,
    prepare_calculation_lines,
    reconcile_documents,
    select_block,
    weighted_exchange_rate,
)


def test_combined_invoice_and_container_workbook_uses_only_correct_sheets():
    workbook = Workbook()
    invoice = workbook.active
    invoice.title = "Invoice"
    invoice.append(["Item No.", "Description", "Quantity", "Unit", "Unit Price (USD)", "Amount (USD)"])
    invoice.append(["A1", "Product A", 10, "SETS", 2, 20])
    invoice.append(["TOTAL FOB", None, 10, None, None, 20])
    packing = workbook.create_sheet("Container Details")
    packing.append(["CONTAINER ABCD1234567"])
    packing.append(["Item No.", "Description", "Quantity", "Cartons", "CBM"])
    packing.append(["A1", "Product A", 6, 1, 0.6])
    packing.append(["SUBTOTAL", None, 6, 1, 0.6])
    packing.append(["CONTAINER EFGH1234567"])
    packing.append(["Item No.", "Description", "Quantity", "Cartons", "CBM"])
    packing.append(["A1", "Product A", 4, 1, 0.4])
    stream = io.BytesIO(); workbook.save(stream)
    pl = select_block(inspect_workbook(stream.getvalue(), "combined.xlsx", "PL"))
    inv = select_block(inspect_workbook(stream.getvalue(), "combined.xlsx", "INVOICE"))
    assert pl["id"] == "Container Details:all-containers"
    assert [(row["container"], row["quantity"]) for row in pl["lines"]] == [
        ("ABCD1234567", 6), ("EFGH1234567", 4)]
    assert pl["volume_total"] == Decimal("1.0")
    assert len(inv["lines"]) == 1
    assert inv["lines"][0]["unit_price"] == Decimal("2")
    assert inv["lines"][0]["total_value"] == Decimal("20")
    assert reconcile_documents(pl["lines"], inv["lines"]) == []


def test_user_supplied_ch261128_workbooks_are_reconciled_without_double_counting():
    folder = Path(os.environ.get("COSTEO_SAMPLE_CH261128_DIR", ""))
    pl_path = folder / "CH261128__Packing_List_EN_ES.xlsx"
    inv_path = folder / "CH261128_Invoice_Packing_List_EN_ES.xlsx"
    if not pl_path.is_file() or not inv_path.is_file():
        pytest.skip("Archivos reales CH261128 no disponibles en este entorno")
    pl = inspect_workbook(pl_path.read_bytes(), pl_path.name, "PL")
    inv = inspect_workbook(inv_path.read_bytes(), inv_path.name, "INVOICE")
    pl_block, inv_block = select_block(pl), select_block(inv)
    assert pl["metadata"]["invoice"] == "CH261128"
    assert pl_block["id"] == "Container Details:all-containers"
    assert pl_block["line_count"] == 36
    assert pl_block["container_count"] == 5
    assert pl_block["quantity_total"] == inv_block["quantity_total"] == Decimal("111624")
    assert pl_block["volume_total"] == Decimal("319.157056")
    assert inv_block["line_count"] == 18
    assert not pl_block["validation_issues"] and not inv_block["validation_issues"]
    assert sum((line["total_value"] for line in inv_block["lines"]), Decimal(0)) == Decimal("134768.64")
    assert reconcile_documents(pl_block["lines"], inv_block["lines"]) == []
    mixed = [line for line in pl_block["lines"] if line.get("mix_group") == "MIX-01"]
    assert {line["sku"] for line in mixed} == {"C9404", "C9434", "C9433"}
    assert sum((line["volume_total"] for line in mixed), Decimal(0)) == Decimal("1.344")
    freight = next(item for item in inspect_costing_profile(inv_path.read_bytes(), inv_path.name, "INVOICE")["expenses"]
                   if item["catalogo_id"] == "catalog_flete_internacional")
    assert freight["monto"] == Decimal("26000")
    assert freight["source_cell"] == "G29"


def test_weighted_exchange_rate_uses_effective_clp_paid():
    payments = [
        {"amount_usd": 500, "exchange_rate": 920},
        {"amount_usd": 300, "exchange_rate": 945},
        {"amount_usd": 200, "exchange_rate": 960},
    ]
    assert weighted_exchange_rate(payments) == Decimal("935.50000000")


def test_payment_reconciliation_uses_invoice_total_and_weighted_exchange_rate():
    summary = payment_reconciliation(Decimal("79340.30"), [
        {"monto_usd": Decimal("39670.15"), "porcentaje": 50, "tipo_cambio": 980},
        {"monto_usd": Decimal("39670.15"), "porcentaje": 50, "tipo_cambio": 992},
    ])
    assert summary["paid_total_usd"] == Decimal("79340.30")
    assert summary["paid_percentage"] == Decimal("100")
    assert summary["effective_exchange_rate"] == Decimal("986")
    assert summary["paid_total_clp"] == Decimal("78229535.80")
    assert summary["pending_usd"] == 0
    assert summary["excess_usd"] == 0
    assert summary["is_balanced"] is True


def test_mandatory_volumetric_example_allocates_exactly_one_hundred_percent():
    result = calculate_costs(
        [
            {"id": "A", "sku": "A", "quantity": 200, "volume_total": 2, "total_value": 100000},
            {"id": "B", "sku": "B", "quantity": 5, "volume_total": 3, "total_value": 5000},
        ],
        [{"id": "freight", "name": "Gasto común", "amount": 1000, "currency": "CLP", "capitalizable": True}],
        1,
    )
    by_sku = {row["sku"]: row for row in result["results"]}
    assert by_sku["A"]["volume_share"] == Decimal("0.4")
    assert by_sku["A"]["expenses_total_clp"] == Decimal("400.00")
    assert by_sku["A"]["final_unit_cost_clp"] == Decimal("502.00")
    assert by_sku["B"]["volume_share"] == Decimal("0.6")
    assert by_sku["B"]["expenses_total_clp"] == Decimal("600.00")
    assert by_sku["B"]["final_unit_cost_clp"] == Decimal("1120.00")
    assert result["allocated_total_clp"] == Decimal("1000.00")


def test_femaco_real_combines_fob_pl_volume_and_invoice_purchase_value():
    # Dos productos con proporciones opuestas de volumen y FOB permiten
    # detectar si alguna de las dos fuentes se distribuye con la base errónea.
    result = calculate_costs(
        [
            {"id": "a", "document_id": "pl-1", "sku": "A", "quantity": 10,
             "volume_total": 3, "total_value": 12},
            {"id": "b", "document_id": "pl-1", "sku": "B", "quantity": 10,
             "volume_total": 1, "total_value": 36},
        ],
        [
            {"id": "pl", "name": "Traer desde China", "amount": 40,
             "currency": "USD", "scope": {"document_ids": ["pl-1"],
             "allocation_basis": "VOLUME", "source_document": "PL"}},
            {"id": "invoice", "name": "Desaduanar", "amount": 400,
             "currency": "CLP", "scope": {"allocation_basis": "PURCHASE_VALUE",
             "source_document": "INVOICE"}},
        ],
        Decimal("997.5"),
    )
    rows = {row["sku"]: row for row in result["results"]}
    assert rows["A"]["base_unit_cost_clp"] == Decimal("1197")
    assert rows["A"]["expense_allocations"]["pl"] == Decimal("29925.00")
    assert rows["A"]["expense_allocations"]["invoice"] == Decimal("100.00")
    assert rows["A"]["final_unit_cost_clp"] == Decimal("4199.50")
    assert rows["B"]["expense_allocations"]["invoice"] == Decimal("300.00")
    assert result["pending_allocation_clp"] == 0
    assert result["expenses"]["invoice"]["source_document"] == "INVOICE"


def test_manual_costeo_still_uses_volume_by_default():
    result = calculate_costs(
        [
            {"id": "a", "sku": "A", "quantity": 1, "volume_total": 3, "total_value": 1},
            {"id": "b", "sku": "B", "quantity": 1, "volume_total": 1, "total_value": 3},
        ],
        [{"id": "common", "name": "Gasto común", "amount": 400, "currency": "CLP"}],
        1,
    )
    rows = {row["sku"]: row for row in result["results"]}
    assert rows["A"]["expense_allocations"]["common"] == Decimal("300.00")
    assert rows["B"]["expense_allocations"]["common"] == Decimal("100.00")


def test_femaco_real_pl_document_amounts_take_priority_over_base_values():
    wb = Workbook()
    ws = wb.active
    ws["M3"], ws["N3"], ws["O3"] = 950, 1.05, 997.5
    ws["B8"], ws["E8"], ws["G8"], ws["K8"] = "Item no.", "Qty", "CTN.", "Volume"
    ws["M8"], ws["N8"] = "Seguro", "Flete internacional"
    ws["M7"], ws["N7"] = 700, 5100
    ws["B9"], ws["E9"], ws["G9"], ws["K9"] = "A", 10, 2, 1
    stream = io.BytesIO()
    wb.save(stream)
    result = inspect_costing_profile(stream.getvalue(), "pl.xlsx", "PL")
    by_id = {item["catalogo_id"]: item for item in result["expenses"]}
    assert len(by_id) == 4
    assert by_id["catalog_seguro_internacional"]["monto"] == 700
    assert by_id["catalog_flete_internacional"]["monto"] == 5100
    assert "standard" not in by_id["catalog_seguro_internacional"]
    assert by_id["catalog_flete_nacional"]["monto"] == Decimal("400")
    assert by_id["catalog_flete_nacional"]["moneda"] == "USD"
    assert by_id["catalog_seguro_carga"]["monto"] == Decimal("300000") / Decimal("950")
    assert by_id["catalog_seguro_carga"]["moneda"] == "USD"
    assert by_id["catalog_flete_nacional"]["standard"] is True


def test_femaco_real_pl_cost_in_clp_changes_with_dollar():
    line = [{"id": "a", "sku": "A", "quantity": 10, "volume_total": 1, "total_value": 10}]
    expense = [{"id": "freight", "name": "Flete nacional PL", "amount": 400,
                "currency": "USD", "scope": {"allocation_basis": "VOLUME"}}]
    low = calculate_costs(line, expense, Decimal("950") * Decimal("1.05"))
    high = calculate_costs(line, expense, Decimal("1000") * Decimal("1.05"))
    assert low["expenses"]["freight"]["allocated_clp"] == Decimal("399000.00")
    assert high["expenses"]["freight"]["allocated_clp"] == Decimal("420000.00")
    assert high["results"][0]["final_unit_cost_clp"] > low["results"][0]["final_unit_cost_clp"]


def test_femaco_real_marks_missing_invoice_amounts_as_base_values():
    wb = Workbook()
    stream = io.BytesIO()
    wb.save(stream)
    result = inspect_costing_profile(stream.getvalue(), "invoice.xlsx", "INVOICE")
    assert len(result["expenses"]) == 5
    assert all(item["standard"] and item["needs_review"] for item in result["expenses"])
    agency = next(item for item in result["expenses"] if item["catalogo_id"] == "catalog_agencia_aduanas")
    assert agency["monto"] == Decimal("235980")
    assert agency["allocation_basis"] == "PURCHASE_VALUE"


def test_container_scope_only_allocates_to_eligible_lines():
    result = calculate_costs(
        [
            {"id": "a", "sku": "A", "container": "C1", "quantity": 10, "volume_total": 2, "total_value": 10},
            {"id": "b", "sku": "B", "container": "C2", "quantity": 10, "volume_total": 8, "total_value": 10},
        ],
        [{"id": "storage", "name": "Almacenaje C1", "amount": 500, "currency": "CLP", "scope": {"containers": ["C1"]}, "capitalizable": True}],
        1,
    )
    by_sku = {row["sku"]: row for row in result["results"]}
    assert by_sku["A"]["expenses_total_clp"] == Decimal("500.00")
    assert by_sku["B"]["expenses_total_clp"] == Decimal("0")


def test_document_scope_only_allocates_to_selected_packing_list():
    result = calculate_costs(
        [
            {"id": "a", "document_id": "pl-1", "sku": "A", "quantity": 10, "volume_total": 2, "total_value": 10},
            {"id": "b", "document_id": "pl-2", "sku": "B", "quantity": 10, "volume_total": 8, "total_value": 10},
        ],
        [{"id": "freight", "name": "Flete PL 1", "amount": 500, "currency": "CLP", "scope": {"document_ids": ["pl-1"]}, "capitalizable": True}],
        1,
    )
    by_sku = {row["sku"]: row for row in result["results"]}
    assert by_sku["A"]["expenses_total_clp"] == Decimal("500.00")
    assert by_sku["B"]["expenses_total_clp"] == Decimal("0")


def test_percentage_and_foreign_currency_expenses():
    result = calculate_costs(
        [{"id": "a", "sku": "A", "quantity": 10, "volume_total": 1, "total_value": 100}],
        [
            {"id": "commission", "name": "Comisión", "percentage": 1.5, "percentage_base": 100000, "currency": "CLP", "capitalizable": True},
            {"id": "freight", "name": "Flete", "amount": 10, "currency": "USD", "exchange_rate": 900, "capitalizable": True},
        ],
        900,
    )
    assert result["allocated_total_clp"] == Decimal("10500.00")
    assert result["incorporable_input_clp"] == Decimal("10500.0")
    assert result["pending_allocation_clp"] == Decimal("0.00")
    assert result["reconciliation_difference_clp"] == Decimal("0.00")


def test_non_incorporable_expense_changes_disbursement_not_product_cost():
    result = calculate_costs(
        [{"id": "a", "sku": "A", "quantity": 10, "volume_total": 1, "total_value": 100}],
        [{"id": "tax", "name": "IVA", "amount": 19000, "currency": "CLP", "capitalizable": False}],
        900,
    )
    assert result["total_cost_clp"] == Decimal("90000.00000000")
    assert result["non_incorporable_total_clp"] == Decimal("19000")
    assert result["total_disbursement_clp"] == Decimal("109000.00000000")


def test_repeated_sku_is_consolidated_without_dropping_lines():
    result = calculate_costs(
        [
            {"id": "a1", "sku": "A", "quantity": 5, "volume_total": 1, "total_value": 10},
            {"id": "a2", "sku": "A", "quantity": 15, "volume_total": 3, "total_value": 45},
        ], [], 1,
    )
    assert len(result["lines"]) == 2
    assert result["results"][0]["quantity"] == Decimal("20")
    assert result["results"][0]["base_unit_cost_clp"] == Decimal("2.75")


def test_fifo_example_distinguishes_output_cost_and_remaining_average():
    result = consume_fifo([
        {"id": "A", "received_at": "2026-01-01", "remaining_quantity": 1000, "unit_cost": 300},
        {"id": "B", "received_at": "2026-02-01", "remaining_quantity": 500, "unit_cost": 350},
        {"id": "C", "received_at": "2026-03-01", "remaining_quantity": 2000, "unit_cost": 280},
    ], 1200)
    assert result.consumed_cost == Decimal("370000")
    assert result.shortage == 0
    remaining_quantity = Decimal("300") + Decimal("2000")
    remaining_value = Decimal("300") * Decimal("350") + Decimal("2000") * Decimal("280")
    assert remaining_quantity == Decimal("2300")
    assert remaining_value == Decimal("665000")
    assert remaining_value / remaining_quantity == Decimal("289.1304347826086956521739130")


def test_fifo_reports_shortage_without_fictitious_lot():
    result = consume_fifo([{"id": "A", "received_at": "2026-01-01", "remaining_quantity": 3, "unit_cost": 10}], 5)
    assert result.consumed_quantity == 3
    assert result.shortage == 2
    assert len(result.lots) == 1


def test_document_reconciliation_aggregates_before_comparing():
    pl = [{"sku": "A", "quantity": 4}, {"sku": "A", "quantity": 6}, {"sku": "B", "quantity": 1}]
    invoice = [{"sku": "A", "quantity": 10}, {"sku": "C", "quantity": 1}]
    discrepancies = reconcile_documents(pl, invoice)
    assert {(row["sku"], row["type"]) for row in discrepancies} == {("B", "ONLY_PL"), ("C", "ONLY_INVOICE")}


def _synthetic_pl() -> bytes:
    wb = Workbook(); ws = wb.active
    ws.append(["PACKING LIST"]); ws.append([])
    ws.append(["Item no.", "Description", "Description", "Qty", "UNIT", "CTN", "G.W.-kgs", "N.W.-kgs", None, "Volume", "Container No."])
    ws.append(["A", "English A", "Español A", 10, "PCS", 2, 5, 4, 0.5, 1, "C1"])
    ws.append(["A", "English A", "Español A", 20, "PCS", 4, 10, 8, 0.5, 2, "C2"])
    ws.append([]); ws.append([])
    ws.append(["A", "English A", "Español A", 30, "PCS", 6, 15, 12, 0.5, 3, None])
    output = io.BytesIO(); wb.save(output); return output.getvalue()


def test_importer_separates_container_detail_from_consolidated_block():
    inspection = inspect_workbook(_synthetic_pl(), "pl.xlsx", "PL")
    blocks = inspection["sheets"][0]["blocks"]
    assert [(block["kind"], block["line_count"]) for block in blocks] == [("detail", 2), ("consolidated", 1)]
    selected = select_block(inspection)
    assert selected["quantity_total"] == 30
    assert selected["volume_total"] == 3


def test_importer_evaluates_simple_formulas_without_cached_results():
    wb = Workbook(); ws = wb.active
    ws.append(["Item no.", "Description", "Description", "Qty", "UNIT", "CTN", None, "Volume"])
    ws.append(["A", "English", "Español", 10, "PCS", 2, "=0.5", "=G2*F2"])
    output = io.BytesIO(); wb.save(output)
    block = select_block(inspect_workbook(output.getvalue(), "formula.xlsx", "PL"))
    assert block["lines"][0]["volume_per_box"] == Decimal("0.5")
    assert block["lines"][0]["volume_total"] == Decimal("1.0")
    assert block["lines"][0]["source_cells"]["volume_total"]["value_source"] == "calculated_formula"


def test_importer_recovers_supplier_pi_invoice_and_date_when_present():
    wb = Workbook(); ws = wb.active
    ws.append(["Supplier", "Proveedor de prueba"])
    ws.append(["PI No.", "19CL09053B", "Invoice No.", "INV-9053"])
    ws.append(["Date", "2026-12-17"])
    ws.append(["Item no.", "Description", "Description", "Qty", "UNIT", "CTN", None, "Volume"])
    ws.append(["T1001", "English", "Producto", 1100, "PCS", 50, Decimal("0.0242535"), Decimal("1.212675")])
    output = io.BytesIO(); wb.save(output)
    inspection = inspect_workbook(output.getvalue(), "documento.xlsx", "PL")
    assert inspection["metadata"]["supplier"] == "Proveedor de prueba"
    assert inspection["metadata"]["pi"] == "19CL09053B"
    assert inspection["metadata"]["invoice"] == "INV-9053"
    assert inspection["metadata"]["document_date"] == "2026-12-17"


def test_invalid_document_line_is_retained_and_identified_for_review():
    wb = Workbook(); ws = wb.active
    ws.append(["Item no.", "Description", "Description", "Qty", "UNIT", "CTN", None, "Volume", "Container No."])
    ws.append(["SKU-X", "English", "Producto X", 10, "PCS", 2, None, None, "CONT-1"])
    output = io.BytesIO(); wb.save(output)
    block = select_block(inspect_workbook(output.getvalue(), "packing-list.xlsx", "PL"))
    assert block["line_count"] == 1
    assert block["lines"][0]["volume_total"] is None
    assert block["validation_issues"][0] == {
        "sku": "SKU-X", "description": "Producto X", "container": "CONT-1", "source_row": 2,
        "sheet": "Sheet", "document": "packing-list.xlsx", "document_type": "PL",
        "fields": ["volumen total"], "message": "Faltan datos válidos: volumen total",
    }


def test_product_row_without_sku_is_not_silently_discarded():
    wb = Workbook(); ws = wb.active
    ws.append(["Item no.", "Description", "Description", "Qty", "UNIT", "CTN", None, "Volume"])
    ws.append([None, "English", "Producto sin código", 10, "PCS", 2, 0.5, 1])
    output = io.BytesIO(); wb.save(output)
    block = select_block(inspect_workbook(output.getvalue(), "missing-sku.xlsx", "PL"))
    assert block["line_count"] == 1
    assert block["lines"][0]["sku"] is None
    assert block["validation_issues"][0]["fields"] == ["SKU"]


def test_calculation_error_uses_human_document_context():
    with pytest.raises(ValueError) as error:
        calculate_costs([{"id": "line_internal", "sku": "SKU-X", "description": "Producto X",
                          "container": "CONT-1", "source_row": 22, "document": "PL real.xlsx",
                          "quantity": 10, "volume_total": None, "total_value": 5}], [], 900)
    message = str(error.value)
    assert "line_internal" not in message
    assert "SKU SKU-X" in message and "Producto X" in message
    assert "contenedor CONT-1" in message and "fila 22" in message and "documento PL real.xlsx" in message


def test_decimal_formats_preserve_missing_and_chilean_decimals():
    assert optional_decimal(None, "volume_total") is None
    assert optional_decimal("1,234", "volume_total") == Decimal("1.234")
    assert optional_decimal("1,234", "quantity") == Decimal("1234")


def test_t1001_legacy_draft_uses_same_effective_values_for_validation_reconciliation_and_calculation():
    # Forma exacta recuperada desde costeo_lineas por un borrador creado antes
    # de la normalización: columnas persistidas en español y decimales chilenos.
    legacy_pl = {
        "id": "line_t1001", "sku": "T1001", "descripcion_es": "Producto T1001",
        "cantidad": "1100", "cajas": "50", "volumen_total": "1,212675",
        "contenedor": "19CL09053B", "fila_origen": 9,
        "documento_origen": "19CL09053B PL.xlsx",
        "datos_originales": {"quantity": 1100, "boxes": 50, "volume_total": "1,212675"},
        "datos_corregidos": {"volumen_total": "1,212675"},
    }
    legacy_invoice = {
        "sku": "T1001", "cantidad": "1100", "precio_unitario": "1,48",
        "valor_total": "1628", "fila_origen": 9,
        "documento_origen": "19CL09053B Invoice.xlsx",
    }

    effective = normalize_costing_line(legacy_pl)
    assert effective["quantity"] == Decimal("1100")
    assert effective["boxes"] == Decimal("50")
    assert effective["volume_total"] == Decimal("1.212675")
    stale_legacy_pl = {**legacy_pl, "volumen_total": None}
    assert normalize_costing_line(stale_legacy_pl)["volume_total"] == Decimal("1.212675")
    original_only_pl = {**legacy_pl, "volumen_total": None, "datos_corregidos": {}}
    assert normalize_costing_line(original_only_pl)["volume_total"] == Decimal("1.212675")
    assert line_validation_issues([legacy_pl], "PL") == []
    assert reconcile_documents([legacy_pl], [legacy_invoice]) == []

    prepared = prepare_calculation_lines([legacy_pl], [legacy_invoice])
    assert prepared[0]["total_value"] == Decimal("1628")
    result = calculate_costs(prepared, [], "935,5")
    assert result["lines"][0]["volume_total"] == Decimal("1.212675")
    assert result["results"][0]["quantity"] == Decimal("1100")
    assert result["base_total_clp"] == Decimal("1522994.00000000")


def test_line_corrections_accept_comma_or_point_without_serializing_zero_or_null():
    assert normalize_line_correction("volumen_total", "1,212675") == Decimal("1.212675")
    assert normalize_line_correction("precio_unitario", "1.48") == Decimal("1.48")
    with pytest.raises(ValueError):
        normalize_line_correction("volumen_total", "dato inválido")


def test_inventory_without_lots_uses_last_definitive_cost_and_master_sale_price():
    result = inventory_valuation(8470, 0, 0, 2500, 3500)

    assert result["cantidad_valorizada"] == Decimal("8470")
    assert result["valor_inventario_costo"] == Decimal("21175000")
    assert result["valor_inventario_venta"] == Decimal("29645000")
    assert result["margen_potencial_clp"] == Decimal("8470000")
    assert result["fuente_costo"] == "ULTIMO_COSTO_DEFINITIVO"
    assert result["estado_valorizacion"] == "COMPLETO"


def test_partial_lots_are_completed_with_latest_cost_without_overwriting_fifo_value():
    result = inventory_valuation(1000, 400, 100000, 300, 500)

    assert result["valor_inventario_costo"] == Decimal("280000")
    assert result["costo_vigente"] == Decimal("280")
    assert result["valor_inventario_venta"] == Decimal("500000")
    assert result["fuente_costo"] == "LOTES_Y_ULTIMO_COSTO"


def test_missing_cost_is_not_presented_as_zero():
    result = inventory_valuation(100, 0, 0, None, 500)

    assert result["valor_inventario_costo"] is None
    assert result["cantidad_pendiente_valorizar"] == Decimal("100")
    assert result["valor_inventario_venta"] == Decimal("50000")
    assert result["margen_potencial_clp"] is None
    assert result["estado_valorizacion"] == "SIN_COSTO"


@pytest.mark.skipif(not os.getenv("COSTEO_REAL_PL") or not os.getenv("COSTEO_REAL_INVOICE"), reason="Archivos comerciales reales no disponibles en CI")
def test_real_reference_workbooks_are_compatible():
    pl = inspect_workbook(Path(os.environ["COSTEO_REAL_PL"]).read_bytes(), "pl.xlsx", "PL")
    invoice = inspect_workbook(Path(os.environ["COSTEO_REAL_INVOICE"]).read_bytes(), "invoice.xlsx", "INVOICE")
    pl_block, invoice_block = select_block(pl), select_block(invoice)
    assert pl_block["line_count"] == 20
    assert pl_block["container_count"] == 5
    assert pl_block["quantity_total"] == Decimal("156528")
    assert invoice_block["line_count"] == 20
    assert invoice_block["quantity_total"] == Decimal("156500")
    assert len(reconcile_documents(pl_block["lines"], invoice_block["lines"])) == 1
    assert not line_validation_issues(pl_block["lines"], "PL", "pl.xlsx")
    assert not line_validation_issues(invoice_block["lines"], "INVOICE", "invoice.xlsx")

    invoice_by_sku = {}
    pl_by_sku = {}
    for line in invoice_block["lines"]:
        bucket = invoice_by_sku.setdefault(line["sku"], Decimal("0"))
        invoice_by_sku[line["sku"]] = bucket + line["total_value"]
    for line in pl_block["lines"]:
        pl_by_sku[line["sku"]] = pl_by_sku.get(line["sku"], Decimal("0")) + line["quantity"]
    costing_lines = [{**line, "id": f"real-{index}",
                      "total_value": invoice_by_sku[line["sku"]] * line["quantity"] / pl_by_sku[line["sku"]]}
                     for index, line in enumerate(pl_block["lines"])]
    result = calculate_costs(costing_lines, [{"name": "Flete", "amount": 1000000, "currency": "CLP"}], Decimal("935.5"))
    assert len(result["lines"]) == 20
    assert result["allocated_total_clp"] == Decimal("1000000.00")
    expected_base = sum(invoice_by_sku.values(), Decimal("0")) * Decimal("935.5")
    assert abs(result["base_total_clp"] - expected_base) <= Decimal("0.00000020")
    assert result["total_cost_clp"] == result["base_total_clp"] + Decimal("1000000.00")
