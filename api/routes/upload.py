"""
api/routes/upload.py — Endpoints de carga de archivos y gestión de OCs
=======================================================================
- POST /api/upload/maestro        → reemplaza dim_productos (col T = ump)
- POST /api/upload/inventario     → reemplaza stock en dim_productos (truncate+insert)
- POST /api/upload/transito       → agrega OCs al control_embarques
- GET  /api/upload/embarques      → lista todas las OCs
- POST /api/upload/embarques/{id}/aforo   → marcar en aforo (+7d, luego +14d total)
- POST /api/upload/embarques/{id}/eta     → cambiar ETA (atraso)
- POST /api/upload/embarques/{id}/llegada → confirmar llegada (sale del tránsito)
- POST /api/upload/reprocess      → reprocesar pipeline completo
"""
import io
import json
import subprocess
import sys
import unicodedata
from datetime import date, timedelta
from pathlib import Path

import pandas as pd
from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, UploadFile, BackgroundTasks
from fastapi.responses import StreamingResponse
from sqlalchemy import text

ROOT      = Path(__file__).resolve().parent.parent.parent
RAW_DIR   = ROOT / "data" / "raw"
MANUAL_DIR = ROOT / "data" / "manual_uploads"
OC_DIR    = ROOT / "data" / "manual_uploads" / "ordenes_compra"

router = APIRouter()


def _normalizar_cabecera_excel(value) -> str:
    """Normaliza una cabecera Excel para comparaciones estables."""
    if value is None or (not isinstance(value, (list, dict, tuple, set)) and pd.isna(value)):
        value = ""
    normalized = unicodedata.normalize("NFD", str(value).strip().upper())
    without_accents = "".join(
        char for char in normalized if unicodedata.category(char) != "Mn"
    )
    return " ".join(without_accents.split())


def _parsear_numero_maestra(value):
    """Convierte importes CLP de Excel sin confundir miles y decimales."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return None
    text_value = str(value).strip().replace("$", "").replace(" ", "")
    if not text_value or text_value.lower() in {"nan", "none"}:
        return None
    if "," in text_value and "." in text_value:
        text_value = text_value.replace(".", "").replace(",", ".") if text_value.rfind(",") > text_value.rfind(".") else text_value.replace(",", "")
    elif "," in text_value:
        text_value = text_value.replace(".", "").replace(",", ".")
    elif text_value.count(".") == 1 and len(text_value.rsplit(".", 1)[1]) == 3:
        text_value = text_value.replace(".", "")
    try:
        return float(text_value)
    except ValueError:
        return None


def _columna_maestra(df: pd.DataFrame, aliases: list[str]):
    normalized = {_normalizar_cabecera_excel(column): column for column in df.columns}
    for alias in aliases:
        column = normalized.get(_normalizar_cabecera_excel(alias))
        if column is not None:
            return df[column].map(_parsear_numero_maestra)
    return pd.Series([None] * len(df), index=df.index, dtype="object")


def _buscar_fila_cabecera_inventario(df_raw: pd.DataFrame) -> int:
    """Busca la fila que contiene la cabecera exacta STOCK UN."""
    for row_index in range(min(len(df_raw), 25)):
        headers = {
            _normalizar_cabecera_excel(value)
            for value in df_raw.iloc[row_index].tolist()
        }
        if "STOCK UN" in headers:
            return row_index
    raise ValueError(
        "No se encontró la cabecera exacta 'STOCK UN' en las primeras 25 filas "
        "de la hoja 'INVENTARIO ACTUAL'."
    )


def _crear_respaldo_inventario_excel(rows) -> io.BytesIO:
    """Genera un Excel que puede volver a cargarse como inventario."""
    columns = ["SKU", "COD INTERNO", "PRODUCTO", "STOCK UN"]
    df = pd.DataFrame(list(rows), columns=columns)
    if not df.empty:
        df["SKU"] = df["SKU"].fillna("").astype(str)
        df["COD INTERNO"] = df["COD INTERNO"].fillna("").astype(str)
        df["PRODUCTO"] = df["PRODUCTO"].fillna("").astype(str)
        df["STOCK UN"] = pd.to_numeric(df["STOCK UN"], errors="coerce").fillna(0)

    output = io.BytesIO()
    with pd.ExcelWriter(output, engine="openpyxl") as writer:
        df.to_excel(writer, sheet_name="INVENTARIO ACTUAL", index=False)
        ws = writer.book["INVENTARIO ACTUAL"]
        ws.freeze_panes = "A2"
        ws.auto_filter.ref = ws.dimensions

        from openpyxl.styles import Alignment, Font, PatternFill

        header_fill = PatternFill("solid", fgColor="1F4E78")
        for cell in ws[1]:
            cell.fill = header_fill
            cell.font = Font(color="FFFFFF", bold=True)
            cell.alignment = Alignment(horizontal="center")

        ws.column_dimensions["A"].width = 18
        ws.column_dimensions["B"].width = 18
        ws.column_dimensions["C"].width = 55
        ws.column_dimensions["D"].width = 16
        for cell in ws["D"][1:]:
            cell.number_format = "#,##0.###"

    output.seek(0)
    return output

# ── Auth helpers (importados de auth.py) ──────────────────────────────────────
from api.routes.auth import decode_token, _get_auth_header, require_admin, require_permission

# ── Columnas Maestra ──────────────────────────────────────────────────────────
# Fila 2 como header, columnas (0-based): B=1, C=2, E=4, F=5, G=6, M=12, T=19
MAESTRO_COL_IDX = [1, 2, 4, 5, 6, 12, 19]
MAESTRO_COL_NAMES = ["codigo_femaco", "sku", "categoria", "subcategoria", "formato", "condicion", "ump"]


# ─────────────────────────────────────────────────────────────────────────────
# UPLOAD MAESTRA
# ─────────────────────────────────────────────────────────────────────────────

def _run_planner_task():
    try:
        subprocess.run([sys.executable, str(ROOT / "src" / "planner.py")], check=True, timeout=120)
    except Exception as e:
        print(f"Error lanzando planner.py en segundo plano: {e}")

@router.post("/maestro")
async def upload_maestro(
    background_tasks: BackgroundTasks,
    file: UploadFile = File(...),
    authorization: str = Header(None),
):
    """Sube la Maestra, incluyendo U/E y valores de venta CLP."""
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_upload_maestro"):
        raise HTTPException(403, "Sin permiso para subir Maestra")

    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Solo se aceptan archivos Excel (.xlsx, .xls)")

    contents = await file.read()
    MANUAL_DIR.mkdir(parents=True, exist_ok=True)
    try:
        (MANUAL_DIR / file.filename).write_bytes(contents)
    except PermissionError:
        raise HTTPException(400, "El archivo está bloqueado. Ciérralo en Excel antes de subirlo.")
    except Exception as e:
        raise HTTPException(500, f"Error al guardar el archivo: {e}")

    try:
        df_raw = pd.read_excel(io.BytesIO(contents), header=None, dtype=str)
        header_row = 0
        if len(df_raw) > 1:
            row0_str = " ".join([str(x).upper() for x in df_raw.iloc[0].values])
            row1_str = " ".join([str(x).upper() for x in df_raw.iloc[1].values])
            if "PRODUCTO" not in row0_str and "SKU" not in row0_str and ("PRODUCTO" in row1_str or "SKU" in row1_str):
                header_row = 1
        df = pd.read_excel(io.BytesIO(contents), header=header_row, dtype=str)
    except Exception as e:
        raise HTTPException(400, f"Error al leer el Excel: {e}")

    n_cols = len(df.columns)

    # Columnas requeridas (0-based): B=1, C=2, E=4, F=5, G=6, M=12
    REQUIRED_IDX = [1, 2, 4, 5, 6, 12]
    if n_cols < 13:
        raise HTTPException(400, f"El archivo tiene solo {n_cols} columnas. Se necesitan al menos 13 (hasta M).")

    try:
        sub = df.iloc[:, REQUIRED_IDX].copy()
    except Exception as e:
        raise HTTPException(400, f"Error al extraer columnas: {e}")

    sub.columns = ["codigo_femaco", "sku", "categoria", "subcategoria", "formato", "condicion"]

    # Columna T (índice 19) = ump — opcional
    if n_cols > 19:
        try:
            sub["ump"] = pd.to_numeric(
                df.iloc[:, 19].astype(str).str.replace(",", "."), errors="coerce"
            )
        except Exception:
            sub["ump"] = None
    else:
        sub["ump"] = None

    # La maestra de FEMACO identifica el valor unitario vendido a tienda como
    # "Costo Neto en Tienda". Se conserva también la lista por CasePack.
    sub["precio_venta_unitario"] = _columna_maestra(
        df, ["Costo Neto en Tienda", "Costo Unitario", "Costo 0"]
    )
    sub["precio_venta_casepack"] = _columna_maestra(
        df, ["Lista de precio por CasePack", "Lista Precio CasePack"]
    )

    sub = sub.fillna("")
    sub["sku"]          = sub["sku"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    sub["codigo_femaco"] = sub["codigo_femaco"].astype(str).str.strip()
    
    # Normalizar condición a las 3 categorías canónicas de la maestra
    def _norm_cond(val):
        s = str(val or "").strip().upper()
        if "BLOQUEAD" in s:
            return "BLOQUEADOS"
        if "DESCONTINUAD" in s or "INACTIV" in s:
            return "DESCONTINUADOS"
        if s in ("ACTIVO", "ACTIVOS", "MIX", "NUEVO", "LANZAMIENTO"):
            return "ACTIVOS"
        return s or "ACTIVOS"

    sub["condicion"]    = sub["condicion"].apply(_norm_cond)
    sub["es_nuevo"]     = sub["sku"].apply(lambda x: x in ("", "nan", "None"))
    sub = sub[sub["codigo_femaco"].notna() & (sub["codigo_femaco"] != "") & (sub["codigo_femaco"] != "nan")]
    sub = sub.reset_index(drop=True)
    real_codes_in_upload = {
        code.upper() for code, sku in zip(sub["codigo_femaco"], sub["sku"])
        if sku not in ("", "nan", "None") and sku.upper() != code.upper()
    }

    from api.db import engine
    updated = inserted = 0
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE IF NOT EXISTS dim_productos (
                    sku TEXT PRIMARY KEY,
                    codigo_femaco TEXT,
                    stock_act FLOAT DEFAULT 0,
                    nombre_producto TEXT,
                    categoria TEXT,
                    subcategoria TEXT,
                    formato TEXT,
                    estado TEXT,
                    departamento TEXT,
                    familia TEXT,
                    subfamilia TEXT,
                    grupo TEXT,
                    conjunto TEXT,
                    gancheras FLOAT,
                    condicion TEXT,
                    ump FLOAT
                )
            """))
            conn.execute(text("ALTER TABLE dim_productos ADD COLUMN IF NOT EXISTS condicion TEXT"))
            conn.execute(text("ALTER TABLE dim_productos ADD COLUMN IF NOT EXISTS ump FLOAT"))
            conn.execute(text("ALTER TABLE dim_productos ADD COLUMN IF NOT EXISTS precio_venta_unitario NUMERIC(18,4)"))
            conn.execute(text("ALTER TABLE dim_productos ADD COLUMN IF NOT EXISTS precio_venta_casepack NUMERIC(18,4)"))

            for _, row in sub.iterrows():
                sku_val = row["sku"] if not row["es_nuevo"] else None
                ump_val = float(row["ump"]) if pd.notna(row.get("ump")) and row.get("ump") != "" else None
                sale_unit = _parsear_numero_maestra(row.get("precio_venta_unitario"))
                sale_case = _parsear_numero_maestra(row.get("precio_venta_casepack"))

                if sku_val:
                    r = conn.execute(text("SELECT 1 FROM dim_productos WHERE sku=:s"), {"s": sku_val})
                    if r.fetchone():
                        conn.execute(text("""
                            UPDATE dim_productos
                            SET codigo_femaco=:cf, categoria=:cat, subcategoria=:sub,
                                formato=:fmt, estado=:cond, condicion=:cond, ump=COALESCE(:ump, ump),
                                precio_venta_unitario=COALESCE(:sale_unit, precio_venta_unitario),
                                precio_venta_casepack=COALESCE(:sale_case, precio_venta_casepack)
                            WHERE sku=:sku
                        """), {
                            "cf": row["codigo_femaco"], "cat": row["categoria"],
                            "sub": row["subcategoria"], "fmt": row["formato"],
                            "cond": row["condicion"], 
                            "ump": ump_val, "sale_unit": sale_unit,
                            "sale_case": sale_case, "sku": sku_val
                        })
                        updated += 1
                        continue

                if row["codigo_femaco"]:
                    # Una fila sin SKU no debe crear un segundo producto si el
                    # código FEMACO ya está asociado a un SKU real en la maestra.
                    if not sku_val and row["codigo_femaco"].upper() in real_codes_in_upload:
                        continue
                    if not sku_val and conn.execute(text("""
                        SELECT 1 FROM dim_productos
                        WHERE UPPER(TRIM(codigo_femaco))=:code
                          AND UPPER(TRIM(sku))<>:code LIMIT 1
                    """), {"code": row["codigo_femaco"].upper()}).fetchone():
                        continue
                    conn.execute(text("""
                        INSERT INTO dim_productos
                            (sku, codigo_femaco, nombre_producto, categoria,
                             subcategoria, formato, estado, condicion, ump,
                             precio_venta_unitario, precio_venta_casepack)
                        VALUES (:sku, :cf, 'PRODUCTO NUEVO', :cat, :sub, :fmt, :cond, :cond, :ump, :sale_unit, :sale_case)
                        ON CONFLICT (sku) DO UPDATE SET
                            codigo_femaco=EXCLUDED.codigo_femaco,
                            categoria=EXCLUDED.categoria,
                            subcategoria=EXCLUDED.subcategoria,
                            formato=EXCLUDED.formato,
                            estado=EXCLUDED.estado,
                            condicion=EXCLUDED.condicion,
                            ump=COALESCE(EXCLUDED.ump, dim_productos.ump),
                            precio_venta_unitario=COALESCE(EXCLUDED.precio_venta_unitario, dim_productos.precio_venta_unitario),
                            precio_venta_casepack=COALESCE(EXCLUDED.precio_venta_casepack, dim_productos.precio_venta_casepack)
                    """), {
                        "sku": sku_val or row["codigo_femaco"],
                        "cf": row["codigo_femaco"], "cat": row["categoria"],
                        "sub": row["subcategoria"], "fmt": row["formato"],
                        "cond": row["condicion"], "ump": ump_val,
                        "sale_unit": sale_unit,
                        "sale_case": sale_case,
                    })
                    inserted += 1

    except Exception as db_err:
        raise HTTPException(500, f"Error en la base de datos: {db_err}")

    # Lanzar recálculo de planificación de forma asincrónica (sin bloquear la petición HTTP)
    background_tasks.add_task(_run_planner_task)

    preview = sub.head(20).replace({float("nan"): None}).to_dict(orient="records")
    return {
        "ok": True, "actualizados": updated, "insertados": inserted,
        "total_filas": len(sub), "preview": preview,
    }



# ─────────────────────────────────────────────────────────────────────────────
# UPLOAD INVENTARIO — reemplazo total de stock
# ─────────────────────────────────────────────────────────────────────────────


@router.get("/inventario/respaldo")
async def download_inventario_backup(authorization: str = Header(None)):
    """Descarga el inventario vigente en un Excel reutilizable por el cargador."""
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_upload_inventario"):
        raise HTTPException(403, "Sin permiso para respaldar Inventario")

    from api.db import engine

    try:
        with engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT
                    sku AS "SKU",
                    COALESCE(codigo_femaco, '') AS "COD INTERNO",
                    COALESCE(nombre_producto, '') AS "PRODUCTO",
                    COALESCE(stock_act, 0) AS "STOCK UN"
                FROM dim_productos
                WHERE sku IS NOT NULL AND TRIM(sku) <> ''
                ORDER BY sku
            """)).mappings().all()
        output = _crear_respaldo_inventario_excel(rows)
    except Exception as exc:
        raise HTTPException(500, f"Error generando el respaldo de inventario: {exc}")

    filename = f"Respaldo_Inventario_{date.today().isoformat()}.xlsx"
    return StreamingResponse(
        output,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.post("/inventario")
async def upload_inventario(
    file: UploadFile = File(...),
    authorization: str = Header(None),
):
    """Sube el inventario semanal. Reemplaza stock_act en dim_productos."""
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_upload_inventario"):
        raise HTTPException(403, "Sin permiso para subir Inventario")

    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Solo se aceptan archivos Excel (.xlsx, .xls)")

    contents = await file.read()
    MANUAL_DIR.mkdir(parents=True, exist_ok=True)
    try:
        (MANUAL_DIR / file.filename).write_bytes(contents)
    except PermissionError:
        raise HTTPException(400, "El archivo esta bloqueado. Cierralo en Excel antes de subirlo.")
    except Exception as e:
        raise HTTPException(500, f"Error al guardar el archivo: {e}")

    # Buscar la hoja INVENTARIO ACTUAL y la cabecera dinámica STOCK UN.
    df = None
    try:
        xl = pd.ExcelFile(io.BytesIO(contents))
        target_sheet = next(
            (
                sheet
                for sheet in xl.sheet_names
                if _normalizar_cabecera_excel(sheet) == "INVENTARIO ACTUAL"
            ),
            None,
        )
        if not target_sheet:
            raise ValueError(
                "No se encontró la hoja 'INVENTARIO ACTUAL'. "
                f"Hojas disponibles: {xl.sheet_names}"
            )

        df_raw = xl.parse(sheet_name=target_sheet, header=None)
        header_row = _buscar_fila_cabecera_inventario(df_raw)
        df = xl.parse(sheet_name=target_sheet, header=header_row)
    except Exception as e:
        raise HTTPException(400, f"Error leyendo Excel: {e}")

    if df is None:
        raise HTTPException(400, "No se pudo leer el archivo de inventario.")

    # Extraer columnas. STOCK UN se exige por nombre; ya no depende de FA.
    try:
        normalized_columns = {
            column: _normalizar_cabecera_excel(column)
            for column in df.columns
        }
        sku_cols = [
            column
            for column, normalized in normalized_columns.items()
            if normalized == "SKU"
        ]
        if not sku_cols:
            sku_cols = [
                column
                for column, normalized in normalized_columns.items()
                if "SKU" in normalized
            ]
        if not sku_cols:
            sku_cols = [
                column
                for column, normalized in normalized_columns.items()
                if normalized in {"COD", "CODIGO"}
            ]
        if not sku_cols:
            sku_cols = [
                column
                for column, normalized in normalized_columns.items()
                if normalized.startswith("COD") and "CAJA" not in normalized
            ]
        col_sku = df[sku_cols[0]] if sku_cols else df.iloc[:, 1]

        stock_cols = [
            column
            for column, normalized in normalized_columns.items()
            if normalized == "STOCK UN"
        ]
        if not stock_cols:
            raise ValueError(
                "No se encontró la cabecera exacta 'STOCK UN' en la hoja "
                "'INVENTARIO ACTUAL'."
            )
        col_stock = df[stock_cols[0]]

        sub = pd.DataFrame({"sku": col_sku, "stock_act": col_stock})
    except Exception as e:
        raise HTTPException(400, f"Error extrayendo columnas: {e}")

    sub["sku"]       = sub["sku"].astype(str).str.strip().str.replace(r"\.0$", "", regex=True)
    sub["stock_act"] = pd.to_numeric(sub["stock_act"], errors="coerce").fillna(0)
    sub = sub[sub["sku"].notna() & (sub["sku"] != "") & (sub["sku"] != "nan") & (sub["sku"] != "None") & (sub["sku"] != "0")]

    if sub.empty:
        raise HTTPException(400, "No se encontraron filas validas con SKU (Revisando columna B).")

    from api.db import engine
    updated = 0
    no_match = []
    try:
        with engine.begin() as conn:
            # Asegurar columna stock_act existe
            conn.execute(text("ALTER TABLE dim_productos ADD COLUMN IF NOT EXISTS stock_act FLOAT DEFAULT 0"))
            # Limpiar NULLs previos
            conn.execute(text("UPDATE dim_productos SET stock_act = 0 WHERE stock_act IS NULL"))
            # Resetear todo a 0 (reemplazo total del inventario)
            conn.execute(text("UPDATE dim_productos SET stock_act = 0"))
            # Actualizar con los valores del archivo
            for _, row in sub.iterrows():
                r = conn.execute(
                    text("UPDATE dim_productos SET stock_act=:s WHERE sku=:u RETURNING sku"),
                    {"s": float(row["stock_act"]), "u": row["sku"]}
                )
                if r.fetchone():
                    updated += 1
                else:
                    no_match.append(row["sku"])
            # El snapshot se confirma en la misma transacción que el stock.
            # Repetir exactamente el mismo archivo no crea otra conciliación.
            from api.services.costing_inventory import create_inventory_snapshot
            snapshot = create_inventory_snapshot(
                conn,
                content=contents,
                filename=file.filename,
                rows=[{"sku": str(row["sku"]), "quantity": row["stock_act"]} for _, row in sub.iterrows()],
                user=str(payload.get("sub") or ""),
                source="EXCEL_INVENTARIO",
                partial=False,
            )
    except Exception as db_err:
        raise HTTPException(500, f"Error actualizando el inventario: {db_err}")

    # Ejecutar planner.py de forma sincrónica para que los datos estén listos en el dashboard
    try:
        subprocess.run([sys.executable, str(ROOT / "src" / "planner.py")], check=True, capture_output=True)
    except Exception as e:
        print(f"Error lanzando planner.py: {e}")

    preview = sub.head(20).to_dict(orient="records")
    return {
        "ok": True,
        "actualizados": updated,
        "total_filas": len(sub),
        "sin_match": len(no_match),
        "sin_match_skus": no_match[:10],
        "preview": preview,
        "snapshot": snapshot,
        "aviso": (
            f"ATENCION: {len(no_match)} SKUs del archivo no existen en la Maestra. "
            "Sube primero la Maestra y luego el Inventario."
        ) if no_match else None,
    }


# ─────────────────────────────────────────────────────────────────────────────
# UPLOAD TRÁNSITO / OC → control_embarques
# ─────────────────────────────────────────────────────────────────────────────

@router.post("/transito")
async def upload_transito(
    file: UploadFile = File(...),
    nombre_pedido: str = Form(default=""),
    eta_fecha:     str = Form(default=""),
    authorization: str = Header(None),
):
    """
    Sube una OC Excel. Detecta columnas CODIGO_FEMACO + CANTIDAD_OC + ETA.
    Acepta nombre_pedido y eta_fecha como campos del formulario (obligatorio nombre_pedido).
    Inserta en control_embarques (acumulativo — las anteriores se mantienen).
    """
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_upload_transito"):
        raise HTTPException(403, "Sin permiso para subir OC")

    if not file.filename.lower().endswith((".xlsx", ".xls")):
        raise HTTPException(400, "Solo se aceptan archivos Excel (.xlsx, .xls)")

    contents = await file.read()
    OC_DIR.mkdir(parents=True, exist_ok=True)
    dest = OC_DIR / file.filename
    try:
        dest.write_bytes(contents)
    except PermissionError:
        raise HTTPException(400, "El archivo de la OC está bloqueado. Ciérralo en Excel antes de subirlo.")
    except Exception as e:
        raise HTTPException(500, f"Error al guardar la OC: {e}")

    # ── Leer Excel (Primeras 2 columnas) ──────────────────────────────────────
    try:
        # Se asume fila 0 como header. Si el usuario envía la info desde la fila 1,
        # pandas lo leerá bien. Tomamos las columnas 0 y 1.
        df = pd.read_excel(io.BytesIO(contents), sheet_name=0)
    except Exception as e:
        raise HTTPException(400, f"Error al leer el Excel de OC: {e}")

    if len(df.columns) < 2:
        raise HTTPException(400, "El archivo debe tener al menos 2 columnas (Código y Cantidad).")

    df = df.iloc[:, [0, 1]].copy()
    df.columns = ["uploaded_code", "cantidad"]

    df["uploaded_code"] = df["uploaded_code"].astype(str).str.strip()
    df["cantidad"]      = pd.to_numeric(df["cantidad"], errors="coerce")
    df = df.dropna(subset=["uploaded_code", "cantidad"])
    df = df[df["cantidad"] > 0]

    # Agrupar repeticiones del mismo producto en la misma OC
    df = df.groupby("uploaded_code", as_index=False).agg({"cantidad": "sum"})

    if df.empty:
        raise HTTPException(400, "No se encontraron filas válidas con cantidad > 0")

    # Cruzar con dim_productos para obtener SKU y Nombre permitiendo SKU o Código Femaco
    from api.db import engine
    dim = pd.read_sql("SELECT sku, codigo_femaco, nombre_producto FROM dim_productos", engine)
    
    mapping = {}
    for _, row in dim.iterrows():
        s = str(row["sku"]).strip()
        c = str(row["codigo_femaco"]).strip()
        data = {"sku": s, "codigo_femaco": c, "nombre_producto": row["nombre_producto"]}
        if s and s != "None" and s != "nan":
            mapping[s] = data
        if c and c != "None" and c != "nan":
            mapping[c] = data

    def map_row(code):
        return mapping.get(code, {"sku": None, "codigo_femaco": code, "nombre_producto": None})

    mapped = df["uploaded_code"].apply(map_row)
    df["sku"] = [x["sku"] for x in mapped]
    df["codigo_femaco"] = [x["codigo_femaco"] for x in mapped]
    df["nombre_producto"] = [x["nombre_producto"] for x in mapped]

    # Parsear ETA: priorizar eta_fecha del formulario sobre la del Excel
    def _parse_eta(v):
        try:
            return pd.Timestamp(str(v)).date() if pd.notna(v) else None
        except Exception:
            return None

    # ETA del formulario tiene prioridad
    eta_form = _parse_eta(eta_fecha) if eta_fecha else None

    if "fecha_eta_raw" in df.columns:
        df["fecha_eta"] = df["fecha_eta_raw"].apply(_parse_eta)
    else:
        df["fecha_eta"] = None

    # Si viene eta del form, aplicarla a todas las filas
    if eta_form:
        df["fecha_eta"] = eta_form

    df["fecha_disponibilidad_real"] = df["fecha_eta"].apply(
        lambda e: (e + timedelta(days=7)) if e else None
    )

    # Asegurar columna nombre_pedido en la tabla
    with engine.begin() as conn:
        conn.execute(text(
            "ALTER TABLE control_embarques ADD COLUMN IF NOT EXISTS nombre_pedido TEXT"
        ))

    inserted = 0
    with engine.begin() as conn:
        for _, row in df.iterrows():
            # codigo_envio y nombre_pedido SIEMPRE vienen del formulario (nombre_pedido)
            oc_ref = nombre_pedido.strip() if nombre_pedido else file.filename
            sku_val = str(row.get("sku", "")) if pd.notna(row.get("sku")) else None
            nom_val = str(row.get("nombre_producto", "")) if pd.notna(row.get("nombre_producto")) else ""
            conn.execute(text("""
                INSERT INTO control_embarques
                    (codigo_envio, nombre_pedido, sku, codigo_femaco, nombre_producto,
                     cantidad, fecha_eta, fecha_disponibilidad_real,
                     origen_eta, nombre_archivo, estado)
                VALUES
                    (:oc, :pedido, :sku, :cf, :nom, :qty, :eta, :disp,
                     'excel_oc', :arch, 'EN_TRANSITO')
            """), {
                "oc":    oc_ref,
                "pedido": oc_ref,
                "sku":   sku_val if sku_val and sku_val not in ("", "None", "nan") else None,
                "cf":    row["codigo_femaco"],
                "nom":   nom_val,
                "qty":   int(row["cantidad"]),
                "eta":   row["fecha_eta"],
                "disp":  row["fecha_disponibilidad_real"],
                "arch":  file.filename,
            })
            inserted += 1

    return {"ok": True, "insertadas": inserted, "archivo": file.filename,
            "nombre_pedido": oc_ref, "sin_sku": int(df["sku"].isna().sum())}


# ─────────────────────────────────────────────────────────────────────────────
# GESTIÓN DE EMBARQUES
# ─────────────────────────────────────────────────────────────────────────────

@router.get("/embarques")
def get_embarques(authorization: str = Header(None)):
    """Lista todas las OCs almacenadas en control_embarques."""
    token = _get_auth_header(authorization)
    decode_token(token)  # solo verifica autenticación

    from api.db import engine
    with engine.connect() as conn:
        df = pd.read_sql(text("""
            SELECT id, codigo_envio, sku, codigo_femaco, nombre_producto,
                   cantidad, fecha_eta, fecha_disponibilidad_real,
                   COALESCE(eta_ajustada, fecha_disponibilidad_real) AS eta_efectiva,
                   origen_eta, nombre_archivo, estado,
                   en_aforo, fecha_marcado_aforo, eta_ajustada,
                   fecha_llegada_real, observacion, creado_en
            FROM control_embarques
            ORDER BY
                CASE estado
                    WHEN 'EN_TRANSITO' THEN 1
                    WHEN 'EN_AFORO'    THEN 2
                    WHEN 'RETRASADO'   THEN 3
                    WHEN 'LLEGADO'     THEN 4
                    ELSE 5
                END,
                fecha_eta NULLS LAST
        """), conn)

    records = []
    for _, row in df.iterrows():
        r = {}
        for c in df.columns:
            v = row[c]
            if pd.isna(v) if not isinstance(v, (str, bool)) else (v is None):
                r[c] = None
            elif hasattr(v, "isoformat"):
                r[c] = str(v)[:10]
            elif hasattr(v, "item"):
                r[c] = v.item()
            else:
                r[c] = v
        records.append(r)
    return {"embarques": records, "total": len(records)}


@router.post("/embarques/{emb_id}/aforo")
def marcar_aforo(emb_id: int, authorization: str = Header(None)):
    """
    Marca una OC en aforo.
    - 1ª vez: ETA_disponible = fecha_ETA_original + 7 días
    - Si ya pasó la semana de aforo y no llegó: ETA_disponible = fecha_ETA_original + 14 días
      (y se alerta para contactar al proveedor si tampoco llega)
    """
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_manage_oc"):
        raise HTTPException(403, "Sin permiso para gestionar OCs")

    from api.db import engine
    today = date.today()

    with engine.connect() as conn:
        row = conn.execute(
            text("SELECT * FROM control_embarques WHERE id=:i"), {"i": emb_id}
        ).fetchone()

    if not row:
        raise HTTPException(404, "OC no encontrada")

    eta_orig = row.fecha_eta
    ya_en_aforo = row.en_aforo
    fecha_aforo = row.fecha_marcado_aforo

    if not ya_en_aforo:
        # Primera vez: +7 días
        nueva_disp = (eta_orig + timedelta(days=7)) if eta_orig else (today + timedelta(days=7))
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE control_embarques
                SET en_aforo=TRUE, estado='EN_AFORO',
                    fecha_marcado_aforo=:hoy,
                    fecha_disponibilidad_real=:disp,
                    actualizado_en=NOW()
                WHERE id=:i
            """), {"hoy": today, "disp": nueva_disp, "i": emb_id})
        return {"ok": True, "msg": "Aforo marcado (+7 días). Disponible: " + str(nueva_disp), "alerta": False}

    else:
        # Segunda vez: +14 días total → alerta proveedor
        nueva_disp = (eta_orig + timedelta(days=14)) if eta_orig else (today + timedelta(days=7))
        with engine.begin() as conn:
            conn.execute(text("""
                UPDATE control_embarques
                SET estado='EN_AFORO',
                    fecha_disponibilidad_real=:disp,
                    actualizado_en=NOW()
                WHERE id=:i
            """), {"disp": nueva_disp, "i": emb_id})
        return {
            "ok": True,
            "msg": f"Aforo extendido (+14 días total). Disponible: {nueva_disp}",
            "alerta": True,
            "alerta_msg": "⚠️ Han pasado más de 14 días desde el ETA original. Contactar al vendedor.",
        }


@router.post("/embarques/{emb_id}/eta")
def cambiar_eta(emb_id: int, body: dict = Body(...), authorization: str = Header(None)):
    """
    Cambia la ETA por atraso. La OC sigue en tránsito (RETRASADO).
    body: { "nueva_eta": "2026-06-15", "motivo": "texto opcional" }
    """
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_manage_oc"):
        raise HTTPException(403, "Sin permiso para gestionar OCs")

    nueva_eta_str = body.get("nueva_eta")
    if not nueva_eta_str:
        raise HTTPException(400, "Se requiere nueva_eta (YYYY-MM-DD)")

    try:
        nueva_eta = date.fromisoformat(str(nueva_eta_str)[:10])
    except ValueError:
        raise HTTPException(400, "Formato de fecha inválido. Use YYYY-MM-DD")

    # Buffer aforo desde nueva ETA
    nueva_disp = nueva_eta + timedelta(days=7)
    motivo = body.get("motivo", "")

    from api.db import engine
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE control_embarques
            SET eta_ajustada=:eta, fecha_disponibilidad_real=:disp,
                estado='RETRASADO', observacion=CONCAT(COALESCE(observacion,''), :mot),
                actualizado_en=NOW()
            WHERE id=:i
        """), {
            "eta":  nueva_eta,
            "disp": nueva_disp,
            "mot":  f"\n[ATRASO] Nueva ETA: {nueva_eta}. {motivo}".strip(),
            "i":    emb_id
        })
    return {"ok": True, "nueva_eta": str(nueva_eta), "disponible": str(nueva_disp)}


@router.post("/embarques/{emb_id}/llegada")
def confirmar_llegada(emb_id: int, body: dict = Body(default={}), authorization: str = Header(None)):
    """
    Confirma que la OC llegó. Estado → LLEGADO. Sale del tránsito activo.
    body: { "fecha_llegada": "2026-06-10" }  (opcional, default = hoy)
    """
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_manage_oc"):
        raise HTTPException(403, "Sin permiso para gestionar OCs")

    fecha_str = body.get("fecha_llegada")
    if fecha_str:
        try:
            fecha = date.fromisoformat(str(fecha_str)[:10])
        except ValueError:
            fecha = date.today()
    else:
        fecha = date.today()

    from api.db import engine
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE control_embarques
            SET estado='LLEGADO', fecha_llegada_real=:f,
                actualizado_en=NOW()
            WHERE id=:i
        """), {"f": fecha, "i": emb_id})
    return {"ok": True, "fecha_llegada": str(fecha)}

@router.post("/embarques/oc/{nombre_pedido:path}/aforo")
def marcar_aforo_oc(nombre_pedido: str, authorization: str = Header(None)):
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_manage_oc"):
        raise HTTPException(403, "Sin permiso para gestionar OCs")

    from api.db import engine
    today = date.today()
    updated = 0
    with engine.begin() as conn:
        items = conn.execute(
            text("SELECT id, fecha_eta, en_aforo FROM control_embarques WHERE nombre_pedido=:np AND estado != 'LLEGADO'"),
            {"np": nombre_pedido}
        ).fetchall()
        
        if not items:
            raise HTTPException(404, "OC no encontrada o todos sus ítems ya llegaron")

        for row in items:
            eta_orig = row.fecha_eta
            ya_en_aforo = row.en_aforo
            if not ya_en_aforo:
                nueva_disp = (eta_orig + timedelta(days=7)) if eta_orig else (today + timedelta(days=7))
                conn.execute(text("""
                    UPDATE control_embarques
                    SET en_aforo=TRUE, estado='EN_AFORO',
                        fecha_marcado_aforo=:hoy,
                        fecha_disponibilidad_real=:disp,
                        actualizado_en=NOW()
                    WHERE id=:i
                """), {"hoy": today, "disp": nueva_disp, "i": row.id})
            else:
                nueva_disp = (eta_orig + timedelta(days=14)) if eta_orig else (today + timedelta(days=7))
                conn.execute(text("""
                    UPDATE control_embarques
                    SET estado='EN_AFORO',
                        fecha_disponibilidad_real=:disp,
                        actualizado_en=NOW()
                    WHERE id=:i
                """), {"disp": nueva_disp, "i": row.id})
            updated += 1

    return {"ok": True, "msg": f"Aforo marcado para {updated} ítems de la OC {nombre_pedido}", "alerta": False}

@router.post("/embarques/oc/{nombre_pedido:path}/eta")
def cambiar_eta_oc(nombre_pedido: str, body: dict = Body(...), authorization: str = Header(None)):
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_manage_oc"):
        raise HTTPException(403, "Sin permiso para gestionar OCs")

    nueva_eta_str = body.get("nueva_eta")
    if not nueva_eta_str:
        raise HTTPException(400, "Se requiere nueva_eta")

    try:
        nueva_eta = date.fromisoformat(str(nueva_eta_str)[:10])
    except ValueError:
        raise HTTPException(400, "Formato inválido. Use YYYY-MM-DD")

    nueva_disp = nueva_eta + timedelta(days=7)
    motivo = body.get("motivo", "")
    
    from api.db import engine
    with engine.begin() as conn:
        res = conn.execute(text("""
            UPDATE control_embarques
            SET eta_ajustada=:eta, fecha_disponibilidad_real=:disp,
                estado='RETRASADO', observacion=CONCAT(COALESCE(observacion,''), :mot),
                actualizado_en=NOW()
            WHERE nombre_pedido=:np AND estado != 'LLEGADO'
            RETURNING id
        """), {
            "eta": nueva_eta,
            "disp": nueva_disp,
            "mot": f"\n[ATRASO OC] Nueva ETA: {nueva_eta}. {motivo}".strip(),
            "np": nombre_pedido
        }).fetchall()
        
    if not res:
        raise HTTPException(404, "OC no encontrada o ya llegó completamente")

    return {"ok": True, "msg": f"ETA actualizada para {len(res)} ítems de la OC {nombre_pedido}"}

@router.post("/embarques/oc/{nombre_pedido:path}/llegada")
def confirmar_llegada_oc(nombre_pedido: str, body: dict = Body(default={}), authorization: str = Header(None)):
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    if payload.get("role") != "admin" and not permisos.get("can_manage_oc"):
        raise HTTPException(403, "Sin permiso para gestionar OCs")

    fecha_str = body.get("fecha_llegada")
    if fecha_str:
        try:
            fecha = date.fromisoformat(str(fecha_str)[:10])
        except ValueError:
            fecha = date.today()
    else:
        fecha = date.today()

    from api.db import engine
    with engine.begin() as conn:
        res = conn.execute(text("""
            UPDATE control_embarques
            SET estado='LLEGADO', fecha_llegada_real=:f,
                actualizado_en=NOW()
            WHERE nombre_pedido=:np AND estado != 'LLEGADO'
            RETURNING id
        """), {"f": fecha, "np": nombre_pedido}).fetchall()
        
    if not res:
        raise HTTPException(404, "OC no encontrada o ya llegó completamente")

    return {"ok": True, "msg": f"Llegada confirmada para {len(res)} ítems de la OC {nombre_pedido}"}

@router.delete("/embarques/oc/{nombre_pedido:path}")
def delete_embarque_oc(nombre_pedido: str, authorization: str = Header(None)):
    """Borra una OC por nombre de pedido o por su código de envío.

    Los usuarios con permiso de gestión pueden borrar cualquier OC. Quien haya
    emitido una compra desde el sistema también puede deshacer su propio
    tránsito, aunque no tenga el permiso global ``can_manage_oc``.
    """
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    permisos = payload.get("permisos", {})
    can_manage_all = payload.get("role") == "admin" or permisos.get("can_manage_oc")
    current_user = str(payload.get("sub") or "").strip()
    oc_reference = str(nombre_pedido or "").strip()

    if not oc_reference:
        raise HTTPException(400, "Se requiere el nombre o código de la OC")

    from api.db import engine
    with engine.begin() as conn:
        items = conn.execute(text("""
            SELECT id, origen_creacion, usuario_creacion
            FROM control_embarques
            WHERE UPPER(TRIM(COALESCE(nombre_pedido, ''))) = UPPER(:ref)
               OR UPPER(TRIM(COALESCE(codigo_envio, ''))) = UPPER(:ref)
            FOR UPDATE
        """), {"ref": oc_reference}).fetchall()

        if not items:
            raise HTTPException(404, "OC no encontrada o ya fue borrada")

        if not can_manage_all:
            owns_system_purchase = current_user and all(
                str(row.origen_creacion or "").strip().upper() == "SISTEMA_COMPRAS"
                and str(row.usuario_creacion or "").strip() == current_user
                for row in items
            )
            if not owns_system_purchase:
                raise HTTPException(
                    403,
                    "Solo puedes borrar tránsitos que hayas generado desde Compras",
                )

        res = conn.execute(
            text("""
                DELETE FROM control_embarques
                WHERE UPPER(TRIM(COALESCE(nombre_pedido, ''))) = UPPER(:ref)
                   OR UPPER(TRIM(COALESCE(codigo_envio, ''))) = UPPER(:ref)
                RETURNING id
            """),
            {"ref": oc_reference}
        ).fetchall()

    return {"ok": True, "msg": f"OC {oc_reference} borrada ({len(res)} SKUs eliminados)."}


# ─────────────────────────────────────────────────────────────────────────────
from fastapi import APIRouter, Body, Depends, File, Form, Header, HTTPException, UploadFile, BackgroundTasks

# ─────────────────────────────────────────────────────────────────────────────
# EXTRACCIÓN FEMACO SHINYAPPS (BACKGROUND TASK)
# ─────────────────────────────────────────────────────────────────────────────

import json
import os
import time
from datetime import datetime

TASK_STATUS_FILE = ROOT / "data" / "task_status.json"


def _timeout_from_env(name: str, default: int) -> int:
    """Lee timeouts positivos sin impedir el arranque por una variable inválida."""
    try:
        value = int(os.getenv(name, str(default)))
        return value if value > 0 else default
    except (TypeError, ValueError):
        return default


PIPELINE_TIMEOUTS = {
    "extractor": _timeout_from_env("MATRIX_EXTRACT_TIMEOUT", 1200),
    "transformer": _timeout_from_env("MATRIX_TRANSFORM_TIMEOUT", 300),
    "loader": _timeout_from_env("MATRIX_LOADER_TIMEOUT", 900),
    "planner": _timeout_from_env("MATRIX_PLANNER_TIMEOUT", 600),
}

def set_task_status(task_name, status, msg=""):
    try:
        TASK_STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
        data = {}
        if TASK_STATUS_FILE.exists():
            data = json.loads(TASK_STATUS_FILE.read_text())
        data[task_name] = {
            "status": status,
            "msg": msg,
            "updated_at": datetime.now().isoformat()
        }
        TASK_STATUS_FILE.write_text(json.dumps(data))
    except Exception as e:
        print(f"Error guardando estado de tarea: {e}")


def _run_pipeline_stage(task_name: str, stage: str, script: str, message: str):
    """Ejecuta una etapa, valida su salida y conserva diagnóstico suficiente."""
    timeout = PIPELINE_TIMEOUTS[stage]
    set_task_status(task_name, "running", f"{message} (límite {timeout // 60} min)...")
    started = time.monotonic()
    try:
        result = subprocess.run(
            [sys.executable, script],
            cwd=str(ROOT),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        elapsed = int(time.monotonic() - started)
        output = (exc.stderr or exc.stdout or "")
        if isinstance(output, bytes):
            output = output.decode(errors="replace")
        detail = output[-2000:] if output else "La etapa no alcanzó a entregar salida final."
        raise RuntimeError(
            f"La etapa {stage} excedió {timeout} segundos (transcurrieron {elapsed}s). "
            f"El proceso fue detenido para evitar una ejecución huérfana.\n\n"
            f"[ÚLTIMA SALIDA]:\n{detail}"
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "Sin salida de error.")[-2000:]
        raise RuntimeError(
            f"La etapa {stage} terminó con código {result.returncode}.\n\n"
            f"[DETALLES DEL ERROR]:\n{detail}"
        )
    elapsed = int(time.monotonic() - started)
    return {"stage": stage, "elapsed_seconds": elapsed, "stdout": (result.stdout or "")[-2000:]}

def _run_extract_task():
    """Tarea larga en segundo plano para evitar timeout de 100s de Render."""
    set_task_status("extract", "running", "Extrayendo datos de Matrix...")
    try:
        timings = [
            _run_pipeline_stage("extract", "extractor", "src/extractor.py", "Extrayendo datos de Matrix"),
            _run_pipeline_stage("extract", "transformer", "src/transformer.py", "Transformando datos"),
            _run_pipeline_stage("extract", "loader", "src/loader.py", "Cargando en BD"),
            _run_pipeline_stage("extract", "planner", "src/planner.py", "Calculando S&OP"),
        ]
        
        total = sum(item["elapsed_seconds"] for item in timings)
        set_task_status("extract", "done", f"Sincronización de Matrix completada con éxito en {total}s.")
    except Exception as e:
        msg = f"Error crítico en pipeline (fail-fast): {e}"
        print(msg)
        set_task_status("extract", "error", msg)

@router.post("/extract")
async def run_extract(background_tasks: BackgroundTasks, authorization: str = Header(None)):
    """Inicia la extracción en segundo plano y responde inmediatamente."""
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    if payload.get("role") != "admin":
        raise HTTPException(403, "Solo el admin puede extraer datos")

    background_tasks.add_task(_run_extract_task)
    return {
        "ok": True,
        "msg": "El robot de extracción ha iniciado en segundo plano. Los datos se actualizarán en un par de minutos."
    }


# ─────────────────────────────────────────────────────────────────────────────
# REPROCESAR PIPELINE
# ─────────────────────────────────────────────────────────────────────────────

def _run_reprocess_task():
    set_task_status("reprocess", "running", "Transformando datos...")
    try:
        timings = [
            _run_pipeline_stage("reprocess", "transformer", "src/transformer.py", "Transformando datos"),
            _run_pipeline_stage("reprocess", "loader", "src/loader.py", "Cargando en BD"),
            _run_pipeline_stage("reprocess", "planner", "src/planner.py", "Calculando S&OP"),
        ]
        total = sum(item["elapsed_seconds"] for item in timings)
        set_task_status("reprocess", "done", f"Reprocesamiento completado con éxito en {total}s.")
    except Exception as e:
        msg = f"Error en tarea de reprocesamiento: {e}"
        print(msg)
        set_task_status("reprocess", "error", msg)

@router.post("/reprocess")
async def reprocess(background_tasks: BackgroundTasks, authorization: str = Header(None)):
    """Ejecuta transformer → planner en segundo plano."""
    token = _get_auth_header(authorization)
    payload = decode_token(token)
    if payload.get("role") != "admin":
        raise HTTPException(403, "Solo el admin puede reprocesar")

    background_tasks.add_task(_run_reprocess_task)
    return {
        "ok": True, 
        "msg": "El pipeline de reprocesamiento ha iniciado en segundo plano. Los datos se actualizarán pronto."
    }

@router.get("/task-status")
def get_task_status():
    """Retorna el estado actual de las tareas en segundo plano."""
    try:
        if TASK_STATUS_FILE.exists():
            return json.loads(TASK_STATUS_FILE.read_text())
    except Exception:
        pass
    return {}
