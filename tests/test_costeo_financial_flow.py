import io
import os
from contextlib import contextmanager
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

os.environ.setdefault("DB_PASS", "test-only")

from fastapi import HTTPException
from sqlalchemy import create_engine, text

from api.routes import costeo
from api.routes.costeo import _build_operation_workbook, _operation_deletion_impact, _validate_definitive_closure
from api.routes.upload import _columna_maestra, _parsear_numero_maestra
from api.services.costing_schema import costing_schema_migrations


def test_old_agency_storage_expense_without_container_saves_as_operation(monkeypatch):
    connection = Mock()

    @contextmanager
    def transaction():
        yield connection

    monkeypatch.setattr(costeo, "engine", SimpleNamespace(begin=transaction))
    expense = costeo.ExpenseInput(
        catalogo_id="catalog_almacenamiento", nombre="Almacenamiento agencia",
        monto=Decimal("235980"), moneda="CLP",
        alcance={"type": "container", "containers": [], "allocation_basis": "PURCHASE_VALUE"},
    )

    assert costeo.save_expenses("cost_existing", [expense], {"sub": "test-user"}) == {"ok": True}
    inserted = next(call for call in connection.execute.call_args_list
                    if str(call.args[0]).strip().startswith("INSERT INTO costeo_gastos"))
    assert inserted.args[1]["amount"] == Decimal("235980")
    assert '"type": "operation"' in inserted.args[1]["scope"]
    assert '"allocation_basis": "PURCHASE_VALUE"' in inserted.args[1]["scope"]


def test_container_expense_without_container_still_requires_selection(monkeypatch):
    connection = Mock()

    @contextmanager
    def transaction():
        yield connection

    monkeypatch.setattr(costeo, "engine", SimpleNamespace(begin=transaction))
    expense = costeo.ExpenseInput(nombre="Almacenaje contenedor específico", monto=Decimal("100"), alcance={"type": "container", "containers": []})
    with pytest.raises(HTTPException, match="selecciona al menos un contenedor"):
        costeo.save_expenses("cost_existing", [expense], {"sub": "test-user"})


def test_costeo_deletion_reports_inventory_impact_without_blocking():
    assert _operation_deletion_impact(2, 4, 1) == {
        "recepciones_eliminadas": 2,
        "lotes_eliminados": 4,
        "lotes_con_consumo": 1,
    }


def test_delete_definitive_costeo_reads_and_removes_stored_document(monkeypatch, tmp_path):
    operation_id = "cost_duplicate"
    document = tmp_path / operation_id / "invoice.xlsx"
    document.parent.mkdir()
    document.write_bytes(b"document fixture")

    # Check the document query against the storage column in the schema.
    # The rest of the transaction uses PostgreSQL-specific SQL.
    document_db = create_engine("sqlite://")
    connection = Mock()
    with document_db.begin() as documents:
        documents.execute(text(
            "CREATE TABLE costeo_documentos (operacion_id TEXT, ruta_almacenamiento TEXT NOT NULL)"
        ))
        documents.execute(text(
            "INSERT INTO costeo_documentos VALUES (:id, :path)"
        ), {"id": operation_id, "path": str(document)})

        def execute(statement, parameters):
            query = str(statement).strip()
            if "FROM costeo_documentos" in query:
                return documents.execute(statement, parameters)
            if query.endswith("FOR UPDATE"):
                return Mock(fetchone=Mock(return_value=SimpleNamespace(
                    _mapping={"estado": "DEFINITIVO", "referencia": "19CL09053B"},
                )))
            if query.startswith("SELECT COUNT(*)"):
                return Mock(scalar=Mock(return_value=0))
            return Mock(fetchall=Mock(return_value=[]))

        @contextmanager
        def transaction():
            yield connection
            assert document.is_file()

        connection.execute.side_effect = execute
        monkeypatch.setattr(costeo, "engine", SimpleNamespace(begin=transaction))
        monkeypatch.setattr(costeo, "DOCUMENT_ROOT", tmp_path)

        result = costeo.delete_operation(operation_id, {"sub": "test-user"})

    assert result["ok"] is True
    assert result["estado"] == "DEFINITIVO"
    assert not document.exists()
    assert any(
        str(call.args[0]).startswith("DELETE FROM costeo_operaciones")
        for call in connection.execute.call_args_list
    )


def test_provisional_femaco_expense_defaults_are_seeded_without_overwriting_user_configuration():
    ddl = "\n".join(costing_schema_migrations())

    assert "catalog_flete_internacional" in ddl
    assert "'monto',9000" in ddl
    assert "catalog_seguro_internacional" in ddl
    assert "'monto',2400" in ddl
    assert "catalog_recargo_importacion" in ddl
    assert "'porcentaje',1" in ddl
    assert "Importación FEMACO provisional" in ddl
    assert "WHERE costeo_gasto_catalogo.configuracion='{}'::jsonb" in ddl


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
