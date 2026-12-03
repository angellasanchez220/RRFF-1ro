import pandas as pd
from sqlalchemy import create_engine, text

from src.loader import _refresh_table_rows


TRANSITO_COLUMNS = [
    "nombre_archivo",
    "codigo_femaco",
    "sku",
    "nombre_producto",
    "cantidad_transito",
    "codigo_envio",
    "fecha_eta",
    "fecha_disponibilidad_real",
    "origen_eta",
]


def _engine_with_transito():
    engine = create_engine("sqlite:///:memory:")
    pd.DataFrame(
        [["anterior.xlsx", "A1", "100", "Producto", 12, "OC-1", None, None, "excel"]],
        columns=TRANSITO_COLUMNS,
    ).to_sql("fact_transito", engine, index=False)
    return engine


def test_refresh_transito_accepts_empty_source():
    engine = _engine_with_transito()
    empty = pd.DataFrame(columns=TRANSITO_COLUMNS)

    count = _refresh_table_rows(empty, "fact_transito", engine)

    assert count == 0
    with engine.connect() as conn:
        assert conn.execute(text("SELECT COUNT(*) FROM fact_transito")).scalar() == 0


def test_refresh_transito_replaces_existing_rows():
    engine = _engine_with_transito()
    nuevo = pd.DataFrame(
        [["nuevo.xlsx", "B2", "200", "Nuevo", 25, "OC-2", None, None, "control"]],
        columns=TRANSITO_COLUMNS,
    )

    count = _refresh_table_rows(nuevo, "fact_transito", engine)

    assert count == 1
    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT sku, cantidad_transito FROM fact_transito")
        ).one()
    assert row.sku == "200"
    assert row.cantidad_transito == 25
