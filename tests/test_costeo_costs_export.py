import io
import os
from decimal import Decimal

from openpyxl import load_workbook

os.environ.setdefault("DB_PASS", "test-only")

from api.routes.costeo import _costs_workbook


def test_costs_export_keeps_amounts_numeric_and_unknown_costs_blank():
    rows = [
        {
            "sku": "7978170", "nombre_producto": "CR TIRAS", "codigo_femaco": "F1056",
            "cantidad_inventario": 1188, "cantidad_valorizada": 1188,
            "cantidad_pendiente_valorizar": 0, "estado_valorizacion": "COMPLETO",
            "fuente_costo": "ULTIMO_COSTO_DEFINITIVO", "costo_vigente": Decimal("1295.50"),
            "valor_inventario_costo": Decimal("1539054"), "precio_venta_unitario": Decimal("3100"),
            "valor_inventario_venta": Decimal("3682800"),
            "margen_potencial_clp": Decimal("2143746"), "margen_potencial_pct": Decimal("58.2097"),
            "lotes_activos": 0,
        },
        {
            "sku": "=1+1", "nombre_producto": "Sin costo", "codigo_femaco": "T1001",
            "cantidad_inventario": 1100, "cantidad_valorizada": 0,
            "cantidad_pendiente_valorizar": 1100, "estado_valorizacion": "SIN_COSTO",
            "fuente_costo": "NO_DISPONIBLE", "costo_vigente": None,
            "valor_inventario_costo": None, "precio_venta_unitario": Decimal("3500"),
            "valor_inventario_venta": Decimal("3850000"),
            "margen_potencial_clp": None, "margen_potencial_pct": None,
            "lotes_activos": 0,
        },
    ]
    output = io.BytesIO()
    _costs_workbook(rows).save(output)
    output.seek(0)
    sheet = load_workbook(output, data_only=False).active
    assert sheet["A2"].value == "7978170"
    assert sheet["I2"].value == 1295.5
    assert sheet["I2"].data_type == "n"
    assert sheet["M2"].value == 2143746
    assert sheet["I3"].value is None
    assert sheet["M3"].value is None
    assert sheet["A3"].value == "=1+1" and sheet["A3"].data_type == "s"
