import asyncio
import io
import json
import os
import zipfile
from contextlib import contextmanager
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import Workbook
from fastapi import UploadFile
from starlette.requests import Request

os.environ.setdefault("DB_PASS", "test-only")

from api.routes import costeo
from api.services.costing_batch import read_archive_member, scan_costing_archive
from api.services.costing_schema import costing_schema_migrations
from api.services.costing_engine import calculate_costs, inspect_workbook, prepare_calculation_lines, select_block


def make_workbook(kind: str) -> bytes:
    book = Workbook()
    sheet = book.active
    sheet.title = "Packing List" if kind == "PL" else "Invoice"
    if kind == "PL":
        sheet.append(["Item No.", "Description", "Quantity", "Cartons", "CBM"])
        sheet.append(["C9434", "Product A", 10, 2, 1.25])
    else:
        sheet.append(["Item No.", "Description", "Quantity", "Unit Price (USD)", "Amount (USD)"])
        sheet.append(["C9434", "Product A", 10, 2, 20])
    output = io.BytesIO(); book.save(output)
    return output.getvalue()


def make_zip() -> bytes:
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("export/19CL09066/packing_list.xlsx", make_workbook("PL"))
        archive.writestr("export/19CL09066/commercial_invoice.xlsx", make_workbook("INVOICE"))
    return output.getvalue()


def test_zip_scan_classifies_shipments_and_rejects_unsafe_paths():
    scanned = scan_costing_archive(make_zip())
    assert len(scanned) == 1
    assert scanned[0]["reference"] == "19CL09066"
    assert {item["role"] for item in scanned[0]["files"]} == {"PL", "INVOICE"}
    assert scanned[0]["errors"] == []
    unsafe = io.BytesIO()
    with zipfile.ZipFile(unsafe, "w") as archive:
        archive.writestr("../19CL09066/packing.xlsx", b"bad")
    with pytest.raises(ValueError, match="Ruta insegura"):
        scan_costing_archive(unsafe.getvalue())
    assert "CREATE UNIQUE INDEX IF NOT EXISTS idx_costeo_operaciones_batch_key" in "\n".join(costing_schema_migrations())


def test_zip_scan_infers_role_from_excel_headers_when_names_are_generic():
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("CL09066/documento_a.xlsx", make_workbook("PL"))
        archive.writestr("CL09066/documento_b.xlsx", make_workbook("INVOICE"))
    shipment = scan_costing_archive(output.getvalue())[0]
    assert [item["role"] for item in shipment["files"]] == ["PL", "INVOICE"]
    assert shipment["errors"] == []


def test_pl_pkg_and_total_cbm_headers_keep_product_volume_and_skip_fob_footer():
    book = Workbook()
    sheet = book.active
    sheet.append(["Item no.", "Description", "Qty", "PKG.", "CBM/CTN", "Ttl CBM"])
    sheet.append(["F7484", "Producto", 1200, 150, 0.008, "=D2*E2"])
    sheet.append([None, "FOB SHANGHAI", None, None, None, 1.2])
    output = io.BytesIO(); book.save(output)
    block = select_block(inspect_workbook(output.getvalue(), "pl.xlsx", "PL"))
    assert len(block["lines"]) == 1
    assert block["lines"][0]["boxes"] == Decimal("150")
    assert block["lines"][0]["volume_total"] == Decimal("1.2")


def test_pl_cbm_followed_by_total_cbm_uses_second_column_as_total():
    book = Workbook()
    sheet = book.active
    sheet.append(["Item no.", "Description", "Qty", "CTN", "cbm", "Total cbm"])
    sheet.append(["F7501", "Producto", 4160, 260, 0.0075, "=D2*E2"])
    output = io.BytesIO(); book.save(output)
    block = select_block(inspect_workbook(output.getvalue(), "pl.xlsx", "PL"))
    assert block["lines"][0]["volume_per_box"] == Decimal("0.0075")
    assert block["lines"][0]["volume_total"] == Decimal("1.95")


def test_real_costing_zip_recognizes_legacy_xls_and_shipment_headers():
    path = os.environ.get("COSTEO_SAMPLE_INVOICES_ZIP")
    if not path:
        pytest.skip("ZIP comercial disponible solo en el entorno de prueba local")
    pytest.importorskip("xlrd")
    content = Path(path).read_bytes()
    shipments = {row["reference"]: row for row in scan_costing_archive(content)}
    for reference, expected in (("19CL09057B", 20), ("19CL09058B", 24), ("19CL09060A", 16)):
        shipment = shipments[reference]
        assert shipment["errors"] == []
        file = next(row for row in shipment["files"] if row["role"] == "PL")
        block = select_block(inspect_workbook(read_archive_member(content, file["path"]), file["name"], "PL"))
        assert len(block["lines"]) == expected
        assert all(line["quantity"] > 0 and line["volume_total"] > 0 for line in block["lines"])
    from api.services.costing_engine import inspect_costing_profile
    invoice = next(row for row in shipments["19CL09060A"]["files"] if row["role"] == "INVOICE")
    hints = inspect_costing_profile(read_archive_member(content, invoice["path"]), invoice["name"], "INVOICE")
    freight = next(row for row in hints["expenses"] if row["catalogo_id"] == "catalog_flete_internacional")
    assert freight["monto"] == Decimal("4800")
    assert freight["includes_insurance"] is True


def test_batch_preflight_uses_pl_and_invoice_without_duplicate_lines():
    content = make_zip()
    shipment = scan_costing_archive(content)[0]
    data = costeo._batch_shipment_data(content, shipment, {"C9434"})
    assert data["invoice_total_usd"] == Decimal("20")
    assert data["sku_count"] == 1
    assert data["line_count"] == 1
    assert data["issues"] == []
    assert data["discrepancies"] == []
    assert data["blocks"]["PL"]["volume_total"] == Decimal("1.25")
    assert len(data["expenses"]) >= 1  # Perfil FEMACO real, todos editables.
    lines = prepare_calculation_lines(data["blocks"]["PL"]["lines"], data["blocks"]["INVOICE"]["lines"])
    base = calculate_costs(lines, [], Decimal("950") * Decimal("1.05"))
    assert base["results"][0]["base_unit_cost_clp"] == Decimal("1995")


def test_batch_preview_stages_zip_and_reports_financial_inputs(monkeypatch, tmp_path):
    monkeypatch.setattr(costeo, "DOCUMENT_ROOT", tmp_path)
    connection = Mock()
    connection.execute.side_effect = lambda statement, params=None: (
        Mock(__iter__=lambda _: iter([("C9434", "C9434")])) if "dim_productos" in str(statement)
        else Mock(fetchone=Mock(return_value=None))
    )

    @contextmanager
    def connect():
        yield connection

    monkeypatch.setattr(costeo, "engine", SimpleNamespace(connect=connect))
    response = asyncio.run(costeo.preview_costing_batch(
        UploadFile(file=io.BytesIO(make_zip()), filename="envios.zip"), {"sub": "controller"}))
    row = costeo.inspect_costing_batch_shipment(response["token"], "19CL09066", {"sub": "controller"})
    assert row["reference"] == "19CL09066"
    assert row["inspected"] is True
    assert row["invoice_total_usd"] == Decimal("20")
    assert row["issues"] == [] and row["discrepancies"] == []
    assert (tmp_path / "_batch" / f"{response['token']}.zip").is_file()


def test_chunked_zip_upload_accepts_archive_larger_than_proxy_request_limit(monkeypatch, tmp_path):
    monkeypatch.setattr(costeo, "DOCUMENT_ROOT", tmp_path)
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w") as archive:
        archive.writestr("19CL09066/packing_list.xlsx", make_workbook("PL"))
        archive.writestr("19CL09066/commercial_invoice.xlsx", make_workbook("INVOICE"))
        archive.writestr("19CL09066/support.bin", os.urandom(1200000))
    content = output.getvalue()
    assert len(content) > 1024 * 1024
    size = costeo.BATCH_CHUNK_BYTES
    total = (len(content) + size - 1) // size
    token = "c" * 32
    for index in range(total):
        chunk = content[index * size:(index + 1) * size]

        async def receive(data=chunk):
            return {"type": "http.request", "body": data, "more_body": False}

        request = Request({"type": "http", "method": "POST", "path": "/"}, receive=receive)
        result = asyncio.run(costeo.upload_costing_batch_chunk(token, index, total, request, {"sub": "controller"}))
        assert result["part"] == index + 1
    preview = costeo.complete_costing_batch_chunks(token, {"sub": "controller"})
    assert preview["shipments"][0]["reference"] == "19CL09066"
    assert (tmp_path / "_batch" / f"{preview['token']}.zip").read_bytes() == content
    assert not (tmp_path / "_batch" / "parts" / token).exists()


def test_batch_import_uses_per_shipment_rate_and_leaves_estimated_version(monkeypatch, tmp_path):
    content = make_zip()
    shipment = scan_costing_archive(content)[0]
    token = "a" * 32
    archive = tmp_path / f"{token}.zip"
    archive.write_bytes(content)
    archive.with_suffix(".json").write_text(json.dumps({"user": "controller", "shipments": [shipment]}), encoding="utf-8")
    monkeypatch.setattr(costeo, "_batch_stage_path", lambda _: archive)
    connection = Mock()
    connection.execute.side_effect = lambda statement, params=None: (
        Mock(__iter__=lambda _: iter([("C9434", "C9434")])) if "dim_productos" in str(statement)
        else Mock(fetchone=Mock(return_value=None))
    )

    @contextmanager
    def connect():
        yield connection

    monkeypatch.setattr(costeo, "engine", SimpleNamespace(connect=connect))
    calls = {}
    monkeypatch.setattr(costeo, "create_operation", lambda body, user: calls.setdefault("operation", body) and {"id": "cost_batch"})

    async def upload(operation_id, role, document, block_id, user):
        assert operation_id == "cost_batch"
        assert len(await document.read()) > 0
        return {"id": f"doc_{role.lower()}"}

    monkeypatch.setattr(costeo, "upload_document", upload)
    monkeypatch.setattr(costeo, "save_payments", lambda op, rows, user: calls.setdefault("payments", rows))
    monkeypatch.setattr(costeo, "save_expenses", lambda op, rows, user: calls.setdefault("expenses", rows))
    monkeypatch.setattr(costeo, "calculate_operation", lambda op, body, user: {"total_cost_clp": Decimal("25000")})
    monkeypatch.setattr(costeo, "close_operation", lambda op, body, user: calls.setdefault("close", body))
    result = asyncio.run(costeo.import_costing_batch_shipment(token,
        costeo.BatchImportInput(reference="19CL09066", base_rate=Decimal("950"), fecha_recepcion="2026-12-03"), {"sub": "controller"}))
    assert result["status"] == "ESTIMADO"
    assert calls["payments"][0].tipo_cambio_base == Decimal("950")
    assert calls["payments"][0].factor_margen == Decimal("1.05")
    assert calls["payments"][0].porcentaje == Decimal("100")
    assert calls["close"].estado == "ESTIMADO"
    assert calls["operation"].metadata["costing_profile"] == "FEMACO_REAL"
    assert calls["operation"].metadata["fecha_recepcion_sugerida"] == "2026-12-03"
    assert calls["expenses"]


def test_batch_import_does_not_duplicate_existing_documents(monkeypatch, tmp_path):
    content = make_zip()
    token = "b" * 32
    archive = tmp_path / f"{token}.zip"
    archive.write_bytes(content)
    archive.with_suffix(".json").write_text(json.dumps({"user": "controller", "shipments": scan_costing_archive(content)}), encoding="utf-8")
    monkeypatch.setattr(costeo, "_batch_stage_path", lambda _: archive)
    connection = Mock()
    connection.execute.side_effect = lambda statement, params=None: (
        Mock(__iter__=lambda _: iter([("C9434", "C9434")])) if "dim_productos" in str(statement)
        else Mock(fetchone=Mock(return_value=SimpleNamespace(id="existing", estado="ESTIMADO")))
    )

    @contextmanager
    def connect():
        yield connection

    monkeypatch.setattr(costeo, "engine", SimpleNamespace(connect=connect))
    monkeypatch.setattr(costeo, "create_operation", Mock(side_effect=AssertionError("No debe duplicar")))
    response = asyncio.run(costeo.import_costing_batch_shipment(token,
        costeo.BatchImportInput(reference="19CL09066", base_rate=Decimal("950"), fecha_recepcion="2026-12-03"), {"sub": "controller"}))
    assert response["status"] == "EXISTENTE"
    assert response["operation_id"] == "existing"


def test_receivable_prefills_batch_receipt_date_without_creating_lots(monkeypatch):
    connection = Mock()
    def query(statement, params=None):
        sql = str(statement)
        if "fecha_recepcion_sugerida" in sql:
            return Mock(fetchone=Mock(return_value=SimpleNamespace(fecha_recepcion_sugerida="2026-12-03")))
        if "FROM costeo_versiones" in sql:
            return Mock(fetchone=Mock(return_value=SimpleNamespace(id="version_1", numero=1)))
        return Mock(fetchall=Mock(return_value=[]))
    connection.execute.side_effect = query

    @contextmanager
    def connect():
        yield connection

    monkeypatch.setattr(costeo, "engine", SimpleNamespace(connect=connect))
    response = costeo.get_receivable("cost_batch", {"sub": "controller"})
    assert response["fecha_recepcion_sugerida"] == "2026-12-03"
    assert response["lines"] == []


def test_bulk_finalization_closes_selected_once_and_reports_individual_failures(monkeypatch):
    operations = {
        "a": SimpleNamespace(referencia="19CL09057B", estado="ESTIMADO", batch_key="key_a"),
        "b": SimpleNamespace(referencia="19CL09061A", estado="BORRADOR", batch_key="key_b"),
        "c": SimpleNamespace(referencia="manual", estado="BORRADOR", batch_key=None),
    }
    connection = Mock()
    connection.execute.side_effect = lambda statement, params: Mock(fetchone=Mock(return_value=operations.get(params["id"])))

    @contextmanager
    def connect():
        yield connection

    monkeypatch.setattr(costeo, "engine", SimpleNamespace(connect=connect))
    closed = []
    def close(operation_id, body, user):
        closed.append(operation_id)
        assert body.estado == "DEFINITIVO"
        if operation_id == "b":
            raise costeo.HTTPException(409, "Datos del PL por corregir")
        return {"version_id": "version_a"}
    monkeypatch.setattr(costeo, "close_operation", close)
    response = costeo.finalize_costing_batch(
        costeo.BatchFinalizeInput(operation_ids=["a", "a", "b", "c"]), {"sub": "controller"})
    assert closed == ["a", "b"]
    assert response["completed"] == 1
    assert response["failed"] == 2
    assert [row["status"] for row in response["results"]] == ["DEFINITIVO", "ERROR", "ERROR"]
