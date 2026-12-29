import asyncio
import io
import os

from fastapi import UploadFile
from openpyxl import Workbook
from sqlalchemy import create_engine, text

os.environ.setdefault("DB_PASS", "test-only")
from api.routes import costeo


def _document(kind):
    wb = Workbook()
    ws = wb.active
    ws["B8"], ws["E8"], ws["G8"] = "Item no.", "Qty", "CTN."
    if kind == "PL":
        ws["K8"] = "Volume"
    else:
        ws["J8"], ws["K8"] = "Price", "Total"
    for row, sku, qty in [(9, "A", 10), (10, "OTRA", 5), (11, None, 1)]:
        ws[f"B{row}"], ws[f"E{row}"], ws[f"G{row}"] = sku, qty, 1
        ws[f"D{row}"] = "Producto" if sku else "Material otra bodega"
        if kind == "PL":
            ws[f"K{row}"] = 1
        else:
            ws[f"J{row}"], ws[f"K{row}"] = 2, qty * 2
    stream = io.BytesIO()
    wb.save(stream)
    return UploadFile(file=io.BytesIO(stream.getvalue()), filename=f"{kind}.xlsx")


def test_preview_marks_other_warehouse_rows_without_blocking_valid_sku(monkeypatch):
    database = create_engine("sqlite://")
    with database.begin() as conn:
        conn.execute(text("CREATE TABLE dim_productos (sku TEXT, codigo_femaco TEXT)"))
        conn.execute(text("INSERT INTO dim_productos VALUES ('A', 'F-A')"))
    monkeypatch.setattr(costeo, "engine", database)
    result = asyncio.run(costeo.preview_documents(_document("PL"), _document("INVOICE"), {}))
    pl = costeo.select_block(result["packing_list"])["lines"]
    invoice = costeo.select_block(result["invoice"])["lines"]
    assert [row["en_maestra"] for row in pl] == [True, False, False]
    assert [row["en_maestra"] for row in invoice] == [True, False, False]
    assert result["discrepancies"] == []


def test_payment_base_excludes_skus_outside_master():
    database = create_engine("sqlite://")
    with database.begin() as conn:
        conn.execute(text("CREATE TABLE dim_productos (sku TEXT, codigo_femaco TEXT)"))
        conn.execute(text("INSERT INTO dim_productos VALUES ('A', 'F-A')"))
        conn.execute(text("CREATE TABLE costeo_lineas (operacion_id TEXT, tipo_fuente TEXT, activa BOOLEAN, sku TEXT, valor_total NUMERIC)"))
        conn.execute(text("INSERT INTO costeo_lineas VALUES ('op','INVOICE',1,'A',20),('op','INVOICE',1,'OTRA',10),('op','INVOICE',1,NULL,2)"))
        assert costeo._invoice_total(conn, "op") == 20
