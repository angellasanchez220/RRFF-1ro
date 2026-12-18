import io
import os
from decimal import Decimal

from openpyxl import load_workbook

os.environ.setdefault("DB_PASS", "test-only")

from fastapi import HTTPException

from api.routes.costeo import _build_operation_workbook, _validate_definitive_closure, _validate_operation_deletion
from api.routes.upload import _columna_maestra, _parsear_numero_maestra


def test_costeo_can_be_deleted_before_affecting_inventory():
    _validate_operation_deletion(0, 0)


def test_costeo_with_inventory_impact_requires_rectification():
    for receipts, lots in ((1, 0), (0, 1), (1, 1)):
        try:
            _validate_operation_deletion(receipts, lots)
        except HTTPException as exc:
            assert exc.status_code == 409
            assert "inventario" in exc.detail
            assert "rectificación" in exc.detail
        else:
            raise AssertionError("Debe bloquear la eliminación si ya existe impacto en inventario")


def test_costeo_xlsx_identifies_currencies_units_and_dynamic_expenses():
    calculation = {
        "exchange_rate": Decimal("986"), "invoice_total_usd": Decimal("79340.30"),
        "base_total_clp": Decimal("78229535.80"), "incorporable_input_clp": Decimal("1000000"),
        "non_incorporable_total_clp": Decimal("190000"), "total_cost_clp": Decimal("79229535.80"),
        "total_disbursement_clp": Decimal("79419535.80"), "total_units": Decimal("1100"),
        "total_boxes": Decimal("50"), "total_volume": Decimal("1.212675"),
        "reconciliation_difference_clp": Decimal("0"), "reconciliation_status": "CONCILIADO",
        "expenses": {"freight": {"name": "Flete internacional", "capitalizable": True, "total_clp": Decimal("1000000")}},
        "results": [{
            "internal_code": "10001", "sku": "T1001", "description": "Producto T1001",
            "quantity": Decimal("1100"), "boxes": Decimal("50"), "volume_total": Decimal("1.212675"),
            "volume_unit": Decimal("0.0011024318"), "volume_share": Decimal("1"),
            "unit_price_original_usd": Decimal("1.48"), "total_value_usd": Decimal("1628"),
            "base_unit_cost_clp": Decimal("1459.28"), "base_total_clp": Decimal("1605208"),
            "expense_allocations": {"freight": Decimal("1000000")},
            "expenses_unit_clp": Decimal("909.09090909"), "expenses_total_clp": Decimal("1000000"),
            "final_unit_cost_clp": Decimal("2368.37090909"), "final_total_clp": Decimal("2605208"),
            "last_definitive_unit_cost_clp": None, "cost_variation_clp": None,
            "cost_variation_percentage": None,
        }],
    }
    details = {
        "operation": {"id": "cost-test", "proveedor": "Proveedor", "pi_referencias": ["19CL09053B"],
                      "referencia": "19CL09053B", "estado": "BORRADOR", "creado_en": "2026-12-17"},
        "payments": [{"fecha": "2026-01-01", "porcentaje": Decimal("100"), "monto_usd": Decimal("79340.30"),
                      "tipo_cambio": Decimal("986"), "monto_clp": Decimal("78229535.80"),
                      "es_estimacion": False, "observaciones": "", "documento_id": None}],
        "expenses": [{"id": "freight", "nombre": "Flete internacional", "categoria": "Logística",
                      "monto": Decimal("1000000"), "porcentaje": Decimal("0"), "base_porcentaje": Decimal("0"),
                      "moneda": "CLP", "tipo_cambio": None, "alcance": {"type": "operation"},
                      "incorporable": True, "observaciones": "", "documento_id": None}],
        "discrepancies": [],
    }
    workbook = _build_operation_workbook(calculation, details)
    stream = io.BytesIO(); workbook.save(stream); stream.seek(0)
    reopened = load_workbook(stream, data_only=False)

    assert reopened.sheetnames == ["Resumen", "Pagos", "Gastos", "Discrepancias", "Costos por SKU"]
    result = reopened["Costos por SKU"]
    headers = [cell.value for cell in result[1]]
    assert "Precio original (USD/un)" in headers
    assert "Costo final (CLP/un)" in headers
    assert "Flete internacional asignado (CLP)" in headers
    assert result.cell(2, headers.index("Adquisición total (USD)") + 1).data_type == "n"
    assert reopened["Resumen"]["A8"].value == "Valor de adquisición (USD)"


def test_unbalanced_or_estimated_payment_is_warning_not_closure_blocker():
    calculation = {
        "pending_allocation_clp": Decimal("0"),
        "payment_summary": {
            "is_balanced": False,
            "invoice_total_usd": Decimal("79340.30"),
            "paid_total_usd": Decimal("79340.29"),
        },
    }

    _validate_definitive_closure(calculation, 0)


def test_unallocated_expenses_still_block_definitive_closure():
    calculation = {"pending_allocation_clp": Decimal("0.02"), "payment_summary": {"is_balanced": True}}

    try:
        _validate_definitive_closure(calculation, 0)
    except HTTPException as exc:
        assert exc.status_code == 409
        assert "gastos incorporables" in exc.detail
    else:
        raise AssertionError("Los gastos sin asignar deben continuar bloqueando el cierre")


def test_master_sale_values_are_detected_by_header_and_chilean_format():
    import pandas as pd

    master = pd.DataFrame({
        "Costo Neto en Tienda": ["3.500", "1.885"],
        "Lista de precio por CasePack": ["77.000", "90.480"],
    })

    assert _columna_maestra(master, ["Costo Neto en Tienda"]).tolist() == [3500.0, 1885.0]
    assert _columna_maestra(master, ["Lista de precio por CasePack"]).tolist() == [77000.0, 90480.0]
    assert _parsear_numero_maestra("1.234,50") == 1234.5
