import os

import pandas as pd

os.environ.setdefault("DB_PASS", "test-only")

from api.routes.sop import _remove_shadow_product_rows


def test_sop_hides_only_empty_placeholder_when_real_sku_exists():
    rows = pd.DataFrame([
        {"sku": "7978170", "codigo_femaco": "F1056", "nombre_producto": "CR TIRAS ANTIDES BAÑOS", "stock_act": 1188, "total_4_sem_uds": 0},
        {"sku": "F1056", "codigo_femaco": "F1056", "nombre_producto": "PRODUCTO NUEVO", "stock_act": 0, "total_4_sem_uds": 0},
        {"sku": "F2000", "codigo_femaco": "F2000", "nombre_producto": "PRODUCTO NUEVO", "stock_act": 0, "total_4_sem_uds": 0},
        {"sku": "REAL3", "codigo_femaco": "F3000", "nombre_producto": "Producto real", "stock_act": 0, "total_4_sem_uds": 0},
        {"sku": "F3000", "codigo_femaco": "F3000", "nombre_producto": "PRODUCTO NUEVO", "stock_act": 2, "total_4_sem_uds": 0},
        {"sku": "REAL4", "codigo_femaco": "F4000", "nombre_producto": "Producto real", "stock_act": 0, "total_4_sem_uds": 0},
        {"sku": "F4000", "codigo_femaco": "F4000", "nombre_producto": "PRODUCTO NUEVO", "stock_act": 0, "total_4_sem_uds": 4},
    ])
    result = _remove_shadow_product_rows(rows)
    assert set(result.sku) == {"7978170", "F2000", "REAL3", "F3000", "REAL4", "F4000"}
