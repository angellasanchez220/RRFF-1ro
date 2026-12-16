import io
import os
from decimal import Decimal
from pathlib import Path

import pytest
from openpyxl import Workbook

from api.services.costing_engine import (
    calculate_costs,
    consume_fifo,
    inspect_workbook,
    reconcile_documents,
    select_block,
    weighted_exchange_rate,
)


def test_weighted_exchange_rate_uses_effective_clp_paid():
    payments = [
        {"amount_usd": 500, "exchange_rate": 920},
        {"amount_usd": 300, "exchange_rate": 945},
        {"amount_usd": 200, "exchange_rate": 960},
    ]
    assert weighted_exchange_rate(payments) == Decimal("935.50000000")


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
