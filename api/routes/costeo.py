"""API del módulo Costeo, lotes y valorización de inventario."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from openpyxl import Workbook
from pydantic import BaseModel, Field
from sqlalchemy import text

from api.db import engine
from api.routes.auth import require_authenticated, require_permission
from api.services.costing_engine import (
    calculate_costs,
    inspect_workbook,
    line_validation_issues,
    reconcile_documents,
    select_block,
    weighted_exchange_rate,
)
from api.services.costing_inventory import receive_costed_inventory

router = APIRouter()
ROOT = Path(__file__).resolve().parent.parent.parent
DOCUMENT_ROOT = Path(os.getenv("COSTEO_DOCUMENT_DIR", ROOT / "data" / "costeo" / "documentos"))
ALLOWED_EXTENSIONS = {".xlsx", ".xls", ".pdf", ".png", ".jpg", ".jpeg", ".doc", ".docx"}
MAX_FILE_BYTES = int(os.getenv("COSTEO_MAX_FILE_BYTES", str(30 * 1024 * 1024)))


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _safe_name(filename: str) -> str:
    name = Path(filename or "documento").name
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", name)[:180]


def _store(content: bytes, filename: str, operation_id: str) -> tuple[Path, str]:
    if len(content) > MAX_FILE_BYTES:
        raise HTTPException(413, "El documento supera el tamaño permitido")
    suffix = Path(filename).suffix.lower()
    if suffix not in ALLOWED_EXTENSIONS:
        raise HTTPException(400, f"Tipo de archivo no permitido: {suffix or 'sin extensión'}")
    digest = hashlib.sha256(content).hexdigest()
    destination = DOCUMENT_ROOT / operation_id / f"{digest[:16]}_{_safe_name(filename)}"
    destination.parent.mkdir(parents=True, exist_ok=True)
    if not destination.exists():
        destination.write_bytes(content)
    return destination, digest


def _rowdict(row) -> dict:
    return dict(row._mapping)


def _invoice_total(conn, operation_id: str) -> Decimal:
    value = conn.execute(text("SELECT COALESCE(SUM(valor_total),0) FROM costeo_lineas WHERE operacion_id=:op AND tipo_fuente='INVOICE' AND activa"), {"op": operation_id}).scalar()
    return Decimal(str(value or 0))


def _audit(conn, entity: str, entity_id: str, action: str, user: str, detail: Any = None):
    conn.execute(text("""
        INSERT INTO costeo_auditoria(id, entidad, entidad_id, accion, usuario, detalle)
        VALUES (:id, :entity, :entity_id, :action, :user, CAST(:detail AS JSONB))
    """), {"id": _id("audit"), "entity": entity, "entity_id": entity_id, "action": action, "user": user, "detail": _json(detail or {})})


class OperationCreate(BaseModel):
    proveedor: str = ""
    referencia: str = ""
    moneda_compra: str = "USD"
    pi_referencias: list[str] = Field(default_factory=list)
    metadata: dict = Field(default_factory=dict)


class PaymentInput(BaseModel):
    id: str | None = None
    fecha: date | None = None
    monto_usd: Decimal = Decimal("0")
    porcentaje: Decimal | None = None
    tipo_cambio: Decimal | None = None
    monto_clp: Decimal | None = None
    es_estimacion: bool = False
    observaciones: str = ""


class ExpenseInput(BaseModel):
    id: str | None = None
    catalogo_id: str | None = None
    nombre: str
    categoria: str = "Otros gastos"
    monto: Decimal = Decimal("0")
    porcentaje: Decimal = Decimal("0")
    base_porcentaje: Decimal = Decimal("0")
    base_descripcion: str = ""
    moneda: str = "CLP"
    tipo_cambio: Decimal | None = None
    alcance: dict = Field(default_factory=dict)
    incorporable: bool = True
    observaciones: str = ""
    documento_id: str | None = None


class CalculateInput(BaseModel):
    exchange_rate: Decimal | None = None


class CloseInput(BaseModel):
    estado: str = "DEFINITIVO"
    motivo: str = ""


class ReceiptLine(BaseModel):
    sku: str
    codigo_femaco: str | None = None
    cantidad: Decimal


class ReceiptInput(BaseModel):
    fecha_recepcion: date
    version_id: str | None = None
    packing_list_ref: str = ""
    pi_ref: str = ""
    contenedor: str = ""
    referencia_externa: str
    lineas: list[ReceiptLine]


class CorrectionInput(BaseModel):
    campo: str
    valor: Any
    motivo: str


class ResolutionInput(BaseModel):
    resolucion: str


class CatalogInput(BaseModel):
    nombre: str
    categoria: str = "Otros gastos"
    activo: bool = True
    configuracion: dict = Field(default_factory=dict)


class OpeningLine(BaseModel):
    sku: str
    codigo_femaco: str | None = None
    cantidad: Decimal
    costo_unitario_clp: Decimal
    es_estimado: bool = False


class OpeningInput(BaseModel):
    fecha: date
    referencia: str
    respaldo: str
    lineas: list[OpeningLine]


@router.get("/summary")
def summary(_: dict = Depends(require_authenticated)):
    with engine.connect() as conn:
        op = conn.execute(text("""
            SELECT COUNT(*) FILTER (WHERE estado IN ('BORRADOR','ESTIMADO')) AS abiertas,
                   COUNT(*) FILTER (WHERE estado='DEFINITIVO') AS definitivas,
                   COALESCE(SUM((SELECT COUNT(*) FROM costeo_discrepancias d WHERE d.operacion_id=o.id AND d.bloqueante AND NOT d.resuelta)),0) AS discrepancias
            FROM costeo_operaciones o
        """)).one()
        inventory = conn.execute(text("""
            SELECT COUNT(DISTINCT sku) FILTER (WHERE cantidad_remanente>0) AS sku_valorizados,
                   COALESCE(SUM(valor_remanente_clp) FILTER (WHERE cantidad_remanente>0),0) AS valor_inventario
            FROM inventario_lotes_valorizados
        """)).one()
    return {**_rowdict(op), **_rowdict(inventory)}


@router.post("/preview")
async def preview_documents(
    packing_list: UploadFile = File(...),
    invoice: UploadFile = File(...),
    _: dict = Depends(require_permission("can_manage_costeo")),
):
    pl_content, invoice_content = await packing_list.read(), await invoice.read()
    pl = inspect_workbook(pl_content, packing_list.filename or "packing-list.xlsx", "PL")
    inv = inspect_workbook(invoice_content, invoice.filename or "invoice.xlsx", "INVOICE")
    pl_block, invoice_block = select_block(pl), select_block(inv)
    return {"packing_list": pl, "invoice": inv,
            "suggested": {"pl_block_id": pl_block["id"], "invoice_block_id": invoice_block["id"]},
            "validation_issues": pl_block.get("validation_issues", []) + invoice_block.get("validation_issues", []),
            "discrepancies": reconcile_documents(pl_block["lines"], invoice_block["lines"])}


@router.post("/operations")
def create_operation(body: OperationCreate, payload: dict = Depends(require_permission("can_manage_costeo"))):
    operation_id = _id("cost")
    user = payload.get("sub", "")
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO costeo_operaciones(id, proveedor, referencia, moneda_compra, pi_referencias, metadata, creado_por)
            VALUES (:id,:supplier,:reference,:currency,CAST(:pis AS JSONB),CAST(:metadata AS JSONB),:user)
        """), {"id": operation_id, "supplier": body.proveedor, "reference": body.referencia, "currency": body.moneda_compra.upper(), "pis": _json(body.pi_referencias), "metadata": _json(body.metadata), "user": user})
        _audit(conn, "OPERACION", operation_id, "CREAR", user, body.model_dump())
    return {"id": operation_id, "estado": "BORRADOR"}


@router.post("/operations/{operation_id}/documents")
async def upload_document(
    operation_id: str,
    tipo: str = Form(...),
    file: UploadFile = File(...),
    block_id: str | None = Form(None),
    payload: dict = Depends(require_permission("can_manage_costeo")),
):
    content = await file.read()
    with engine.connect() as conn:
        if not conn.execute(text("SELECT 1 FROM costeo_operaciones WHERE id=:id AND estado IN ('BORRADOR','ESTIMADO')"), {"id": operation_id}).fetchone():
            raise HTTPException(409, "La operación no existe o ya no admite modificaciones")
    path, digest = _store(content, file.filename or "documento", operation_id)
    document_id = _id("doc")
    inspection = None
    selected = None
    if tipo.upper() in {"PL", "INVOICE"}:
        inspection = inspect_workbook(content, file.filename or "documento.xlsx", tipo)
        selected = select_block(inspection, block_id)
    user = payload.get("sub", "")
    with engine.begin() as conn:
        existing = conn.execute(text("SELECT id FROM costeo_documentos WHERE operacion_id=:op AND tipo=:type AND sha256=:hash"), {"op": operation_id, "type": tipo.upper(), "hash": digest}).fetchone()
        if existing:
            imported = conn.execute(text("""
                SELECT l.id,l.fila_origen,l.sku,l.cantidad,l.cajas,l.volumen_caja,l.volumen_total,l.contenedor,
                       d.nombre_original AS documento_origen
                FROM costeo_lineas l JOIN costeo_documentos d ON d.id=l.documento_id
                WHERE l.documento_id=:doc AND l.activa ORDER BY l.fila_origen,l.id
            """), {"doc": existing.id}).fetchall()
            return {"id": existing.id, "duplicate": True, "inspection": inspection,
                    "selected_block": selected, "imported_lines": [_rowdict(row) for row in imported]}
        conn.execute(text("""
            INSERT INTO costeo_documentos(id,operacion_id,tipo,nombre_original,ruta_almacenamiento,sha256,mime_type,tamano_bytes,metadata,cargado_por)
            VALUES (:id,:op,:type,:name,:path,:hash,:mime,:size,CAST(:metadata AS JSONB),:user)
        """), {"id": document_id, "op": operation_id, "type": tipo.upper(), "name": file.filename, "path": str(path), "hash": digest, "mime": file.content_type, "size": len(content), "metadata": _json({"inspection": inspection, "selected_block": selected["id"] if selected else None}), "user": user})
        if selected:
            for source in selected["lines"]:
                line_id = _id("line")
                conn.execute(text("""
                    INSERT INTO costeo_lineas(id,operacion_id,documento_id,tipo_fuente,hoja,fila_origen,bloque_id,bloque_tipo,
                        sku,descripcion_en,descripcion_es,cantidad,unidad,cajas,peso_bruto,peso_neto,volumen_caja,volumen_total,
                        contenedor,sello,precio_unitario,valor_total,moneda,datos_originales)
                    VALUES (:id,:op,:doc,:source,:sheet,:row,:block,:kind,:sku,:en,:es,:qty,:unit,:boxes,:gross,:net,:box_volume,
                        :volume,:container,:seal,:price,:total,:currency,CAST(:original AS JSONB))
                """), {"id": line_id, "op": operation_id, "doc": document_id, "source": tipo.upper(), "sheet": selected["sheet"], "row": source["source_row"], "block": selected["id"], "kind": selected["kind"], "sku": source.get("sku"), "en": source.get("description_en"), "es": source.get("description_es"), "qty": source.get("quantity"), "unit": source.get("unit"), "boxes": source.get("boxes"), "gross": source.get("gross_weight"), "net": source.get("net_weight"), "box_volume": source.get("volume_per_box"), "volume": source.get("volume_total"), "container": source.get("container"), "seal": source.get("seal"), "price": source.get("unit_price"), "total": source.get("total_value"), "currency": "USD", "original": _json(source)})
        _audit(conn, "DOCUMENTO", document_id, "CARGAR", user, {"tipo": tipo, "nombre": file.filename, "sha256": digest})
    _refresh_discrepancies(operation_id)
    imported_lines = []
    if selected:
        with engine.connect() as conn:
            imported_lines = [_rowdict(row) for row in conn.execute(text("""
                SELECT l.id,l.fila_origen,l.sku,l.cantidad,l.cajas,l.volumen_caja,l.volumen_total,l.contenedor,
                       d.nombre_original AS documento_origen
                FROM costeo_lineas l JOIN costeo_documentos d ON d.id=l.documento_id
                WHERE l.documento_id=:doc AND l.activa ORDER BY l.fila_origen,l.id
            """), {"doc": document_id}).fetchall()]
    return {"id": document_id, "duplicate": False, "inspection": inspection,
            "selected_block": selected, "imported_lines": imported_lines}


def _refresh_discrepancies(operation_id: str):
    with engine.begin() as conn:
        conn.execute(text("""
            UPDATE costeo_lineas l SET codigo_femaco=COALESCE(l.codigo_femaco,p.codigo_femaco),
                descripcion_es=COALESCE(NULLIF(l.descripcion_es,''),p.nombre_producto)
            FROM dim_productos p WHERE l.operacion_id=:op AND (p.sku=l.sku OR p.codigo_femaco=l.sku)
        """), {"op": operation_id})
        rows = conn.execute(text("SELECT tipo_fuente,sku,codigo_femaco,cantidad,valor_total,volumen_total FROM costeo_lineas WHERE operacion_id=:op AND activa"), {"op": operation_id}).fetchall()
        pl = [_rowdict(row) for row in rows if row.tipo_fuente == "PL"]
        inv = [_rowdict(row) for row in rows if row.tipo_fuente == "INVOICE"]
        discrepancies = reconcile_documents(pl, inv) if pl and inv else []
        master_checked = set()
        for item in pl:
            if item["sku"] not in master_checked and not item.get("codigo_femaco"):
                discrepancies.append({"sku": item["sku"], "type": "NOT_IN_MASTER", "pl": item, "invoice": {}, "blocking": True})
            master_checked.add(item["sku"])
        conn.execute(text("DELETE FROM costeo_discrepancias WHERE operacion_id=:op AND NOT resuelta"), {"op": operation_id})
        for item in discrepancies:
            conn.execute(text("INSERT INTO costeo_discrepancias(id,operacion_id,sku,tipo,detalle,bloqueante) VALUES (:id,:op,:sku,:type,CAST(:detail AS JSONB),TRUE)"), {"id": _id("disc"), "op": operation_id, "sku": item["sku"], "type": item["type"], "detail": _json(item)})


@router.get("/operations")
def list_operations(status: str | None = None, q: str | None = None, _: dict = Depends(require_authenticated)):
    clauses, params = [], {}
    if status:
        clauses.append("o.estado=:status")
        params["status"] = status.upper()
    if q:
        clauses.append("(o.referencia ILIKE :q OR o.proveedor ILIKE :q OR CAST(o.pi_referencias AS TEXT) ILIKE :q)")
        params["q"] = f"%{q}%"
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT o.*, (SELECT COUNT(*) FROM costeo_discrepancias d WHERE d.operacion_id=o.id AND d.bloqueante AND NOT d.resuelta) AS discrepancias_pendientes
            FROM costeo_operaciones o {where} ORDER BY o.actualizado_en DESC
        """), params).fetchall()
    return [_rowdict(row) for row in rows]


@router.get("/operations/{operation_id}")
def get_operation(operation_id: str, _: dict = Depends(require_authenticated)):
    with engine.connect() as conn:
        operation = conn.execute(text("SELECT * FROM costeo_operaciones WHERE id=:id"), {"id": operation_id}).fetchone()
        if not operation:
            raise HTTPException(404, "Operación no encontrada")
        documents = conn.execute(text("SELECT id,tipo,nombre_original,sha256,tamano_bytes,cargado_por,cargado_en,metadata FROM costeo_documentos WHERE operacion_id=:id ORDER BY cargado_en"), {"id": operation_id}).fetchall()
        discrepancies = conn.execute(text("SELECT * FROM costeo_discrepancias WHERE operacion_id=:id ORDER BY creado_en"), {"id": operation_id}).fetchall()
        payments = conn.execute(text("SELECT * FROM costeo_pagos WHERE operacion_id=:id ORDER BY fecha NULLS LAST,creado_en"), {"id": operation_id}).fetchall()
        expenses = conn.execute(text("SELECT * FROM costeo_gastos WHERE operacion_id=:id ORDER BY creado_en"), {"id": operation_id}).fetchall()
    payment_data = [_rowdict(row) for row in payments]
    return {"operation": _rowdict(operation), "documents": [_rowdict(row) for row in documents], "discrepancies": [_rowdict(row) for row in discrepancies], "payments": payment_data, "expenses": [_rowdict(row) for row in expenses], "effective_exchange_rate": weighted_exchange_rate(payment_data)}


@router.get("/operations/{operation_id}/lines")
def list_operation_lines(operation_id: str, source: str | None = None, _: dict = Depends(require_authenticated)):
    params = {"op": operation_id}
    clause = " AND tipo_fuente=:source" if source else ""
    if source:
        params["source"] = source.upper()
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT l.*,d.nombre_original AS documento_origen
            FROM costeo_lineas l LEFT JOIN costeo_documentos d ON d.id=l.documento_id
            WHERE l.operacion_id=:op AND l.activa{clause}
            ORDER BY l.tipo_fuente,l.hoja,l.fila_origen,l.id
        """), params).fetchall()
    return [_rowdict(row) for row in rows]


@router.patch("/operations/{operation_id}/lines/{line_id}")
def correct_line(operation_id: str, line_id: str, body: CorrectionInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    allowed = {"sku", "codigo_femaco", "cantidad", "cajas", "peso_bruto", "peso_neto", "volumen_caja", "volumen_total", "precio_unitario", "valor_total", "contenedor", "descripcion_es"}
    if body.campo not in allowed:
        raise HTTPException(400, "El campo no admite corrección manual")
    if not body.motivo.strip():
        raise HTTPException(400, "La corrección requiere un motivo")
    user = payload.get("sub", "")
    with engine.begin() as conn:
        operation = conn.execute(text("SELECT estado FROM costeo_operaciones WHERE id=:op FOR UPDATE"), {"op": operation_id}).fetchone()
        if not operation or operation.estado not in {"BORRADOR", "ESTIMADO", "RECTIFICADO"}:
            raise HTTPException(409, "La operación no admite correcciones")
        line = conn.execute(text(f"SELECT {body.campo} AS value FROM costeo_lineas WHERE id=:line AND operacion_id=:op"), {"line": line_id, "op": operation_id}).fetchone()
        if not line:
            raise HTTPException(404, "Línea no encontrada")
        conn.execute(text(f"""
            UPDATE costeo_lineas SET {body.campo}=:value,
                datos_corregidos=datos_corregidos || CAST(:change AS JSONB)
            WHERE id=:line AND operacion_id=:op
        """), {"value": body.valor, "change": _json({body.campo: body.valor}), "line": line_id, "op": operation_id})
        conn.execute(text("""
            INSERT INTO costeo_correcciones(id,operacion_id,linea_id,campo,valor_original,valor_corregido,motivo,usuario)
            VALUES (:id,:op,:line,:field,CAST(:original AS JSONB),CAST(:corrected AS JSONB),:reason,:user)
        """), {"id": _id("correction"), "op": operation_id, "line": line_id, "field": body.campo, "original": _json(line.value), "corrected": _json(body.valor), "reason": body.motivo, "user": user})
        _audit(conn, "LINEA", line_id, "CORREGIR", user, {"campo": body.campo, "original": line.value, "corregido": body.valor, "motivo": body.motivo})
    _refresh_discrepancies(operation_id)
    return {"ok": True}


@router.post("/discrepancies/{discrepancy_id}/resolve")
def resolve_discrepancy(discrepancy_id: str, body: ResolutionInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    if not body.resolucion.strip():
        raise HTTPException(400, "La resolución es obligatoria")
    user = payload.get("sub", "")
    with engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE costeo_discrepancias SET resuelta=TRUE,resolucion=:resolution,resuelta_por=:user,resuelta_en=NOW()
            WHERE id=:id AND NOT resuelta RETURNING operacion_id
        """), {"resolution": body.resolucion, "user": user, "id": discrepancy_id}).fetchone()
        if not row:
            raise HTTPException(404, "Discrepancia no encontrada o ya resuelta")
        _audit(conn, "DISCREPANCIA", discrepancy_id, "RESOLVER", user, {"resolucion": body.resolucion})
    return {"ok": True}


@router.get("/documents/{document_id}/download")
def download_document(document_id: str, _: dict = Depends(require_authenticated)):
    with engine.connect() as conn:
        row = conn.execute(text("SELECT nombre_original,ruta_almacenamiento,mime_type FROM costeo_documentos WHERE id=:id"), {"id": document_id}).fetchone()
    if not row or not Path(row.ruta_almacenamiento).is_file():
        raise HTTPException(404, "Documento no encontrado")
    return FileResponse(row.ruta_almacenamiento, filename=row.nombre_original, media_type=row.mime_type)


@router.put("/operations/{operation_id}/payments")
def save_payments(operation_id: str, payments: list[PaymentInput], payload: dict = Depends(require_permission("can_manage_costeo"))):
    user = payload.get("sub", "")
    with engine.begin() as conn:
        invoice_total = _invoice_total(conn, operation_id)
        normalized_payments = []
        for payment in payments:
            values = payment.model_dump()
            amount, percentage = Decimal(str(values["monto_usd"] or 0)), values["porcentaje"]
            if percentage is not None and Decimal(str(percentage)) > 0:
                derived = invoice_total * Decimal(str(percentage)) / Decimal("100")
                if amount > 0 and abs(amount - derived) > Decimal("0.01"):
                    raise HTTPException(409, "El monto USD y el porcentaje del pago no son consistentes")
                values["monto_usd"] = amount or derived
            rate, clp = values["tipo_cambio"], values["monto_clp"]
            if rate and clp and abs(Decimal(str(clp)) - Decimal(str(values["monto_usd"])) * Decimal(str(rate))) > Decimal("1"):
                raise HTTPException(409, "El monto CLP no coincide con USD × tipo de cambio")
            normalized_payments.append(values)
        conn.execute(text("DELETE FROM costeo_pagos WHERE operacion_id=:op"), {"op": operation_id})
        for values in normalized_payments:
            conn.execute(text("""
                INSERT INTO costeo_pagos(id,operacion_id,fecha,monto_usd,porcentaje,tipo_cambio,monto_clp,es_estimacion,observaciones,creado_por)
                VALUES (:id,:op,:date,:usd,:percent,:rate,:clp,:estimate,:notes,:user)
            """), {"id": values["id"] or _id("pay"), "op": operation_id, "date": values["fecha"], "usd": values["monto_usd"], "percent": values["porcentaje"], "rate": values["tipo_cambio"], "clp": values["monto_clp"], "estimate": values["es_estimacion"], "notes": values["observaciones"], "user": user})
        _audit(conn, "OPERACION", operation_id, "MODIFICAR_PAGOS", user, {"cantidad": len(payments)})
    return {"ok": True, "effective_exchange_rate": weighted_exchange_rate([{"amount_usd": item["monto_usd"], "amount_clp": item["monto_clp"], "exchange_rate": item["tipo_cambio"]} for item in normalized_payments])}


@router.put("/operations/{operation_id}/expenses")
def save_expenses(operation_id: str, expenses: list[ExpenseInput], payload: dict = Depends(require_permission("can_manage_costeo"))):
    user = payload.get("sub", "")
    with engine.begin() as conn:
        conn.execute(text("DELETE FROM costeo_gastos WHERE operacion_id=:op"), {"op": operation_id})
        for expense in expenses:
            values = expense.model_dump()
            fixed = Decimal(str(values["monto"] or 0))
            percentage = Decimal(str(values["porcentaje"] or 0))
            if fixed > 0 and percentage > 0:
                raise HTTPException(409, f"{values['nombre']}: selecciona monto fijo o porcentaje, no ambos")
            if fixed <= 0 and percentage <= 0:
                raise HTTPException(409, f"{values['nombre']}: ingresa un monto fijo o porcentaje válido")
            if percentage > 0 and Decimal(str(values["base_porcentaje"] or 0)) <= 0:
                raise HTTPException(409, f"{values['nombre']}: el porcentaje requiere una base monetaria válida")
            scope = values["alcance"] or {}
            scope_type = str(scope.get("type") or "operation")
            if scope_type not in {"operation", "pl", "container", "sku"}:
                raise HTTPException(409, f"{values['nombre']}: alcance no válido")
            if scope_type == "container" and not scope.get("containers"):
                raise HTTPException(409, f"{values['nombre']}: selecciona al menos un contenedor")
            if scope_type == "sku" and not scope.get("skus"):
                raise HTTPException(409, f"{values['nombre']}: selecciona al menos un SKU")
            if scope_type == "pl" and not scope.get("document_ids"):
                raise HTTPException(409, f"{values['nombre']}: selecciona el Packing List aplicable")
            scoped_documents = [str(item) for item in scope.get("document_ids", [])]
            if scoped_documents:
                valid_documents = conn.execute(text("""
                    SELECT COUNT(*) FROM costeo_documentos
                    WHERE operacion_id=:op AND tipo='PL'
                      AND id IN (
                          SELECT jsonb_array_elements_text(CAST(:ids AS JSONB))
                      )
                """), {"op": operation_id, "ids": _json(scoped_documents)}).scalar()
                if int(valid_documents or 0) != len(set(scoped_documents)):
                    raise HTTPException(409, f"{values['nombre']}: el alcance contiene un Packing List ajeno a la operación")
            if values["documento_id"] and not conn.execute(text("SELECT 1 FROM costeo_documentos WHERE id=:id AND operacion_id=:op"), {"id": values["documento_id"], "op": operation_id}).fetchone():
                raise HTTPException(409, f"{values['nombre']}: el respaldo no pertenece a esta operación")
            conn.execute(text("""
                INSERT INTO costeo_gastos(id,operacion_id,catalogo_id,nombre,categoria,monto,porcentaje,base_porcentaje,base_descripcion,moneda,tipo_cambio,alcance,incorporable,observaciones,documento_id,creado_por)
                VALUES (:id,:op,:catalog,:name,:category,:amount,:percent,:base,:base_desc,:currency,:rate,CAST(:scope AS JSONB),:capitalizable,:notes,:document,:user)
            """), {"id": values["id"] or _id("exp"), "op": operation_id, "catalog": values["catalogo_id"], "name": values["nombre"], "category": values["categoria"], "amount": values["monto"], "percent": values["porcentaje"], "base": values["base_porcentaje"], "base_desc": values["base_descripcion"], "currency": values["moneda"].upper(), "rate": values["tipo_cambio"], "scope": _json(values["alcance"]), "capitalizable": values["incorporable"], "notes": values["observaciones"], "document": values["documento_id"], "user": user})
        _audit(conn, "OPERACION", operation_id, "MODIFICAR_GASTOS", user, {"cantidad": len(expenses)})
    return {"ok": True}


def _calculation_data(operation_id: str, explicit_rate: Decimal | None = None) -> dict:
    with engine.connect() as conn:
        rows = conn.execute(text("""
            WITH pl_totals AS (
                SELECT operacion_id,sku,SUM(cantidad) AS cantidad
                FROM costeo_lineas WHERE tipo_fuente='PL' AND activa GROUP BY operacion_id,sku
            )
            SELECT p.id,p.sku,p.descripcion_es AS description,p.cantidad AS quantity,p.cajas AS boxes,
                   p.volumen_caja AS volume_per_box,p.volumen_total,p.contenedor AS container,
                   p.documento_id,p.fila_origen AS source_row,d.nombre_original AS document,
                   CASE WHEN pt.cantidad>0 THEN COALESCE(i.valor_total,0)*p.cantidad/pt.cantidad ELSE 0 END AS total_value
            FROM costeo_lineas p
            LEFT JOIN costeo_documentos d ON d.id=p.documento_id
            LEFT JOIN (
                SELECT operacion_id,sku,SUM(valor_total) AS valor_total,
                       CASE WHEN SUM(cantidad)>0 THEN SUM(valor_total)/SUM(cantidad) ELSE 0 END AS precio_unitario
                FROM costeo_lineas WHERE tipo_fuente='INVOICE' AND activa GROUP BY operacion_id,sku
            ) i ON i.operacion_id=p.operacion_id AND i.sku=p.sku
            JOIN pl_totals pt ON pt.operacion_id=p.operacion_id AND pt.sku=p.sku
            WHERE p.operacion_id=:op AND p.tipo_fuente='PL' AND p.activa ORDER BY p.fila_origen,p.id
        """), {"op": operation_id}).fetchall()
        payments = [_rowdict(row) for row in conn.execute(text("SELECT monto_usd AS amount_usd,monto_clp AS amount_clp,tipo_cambio AS exchange_rate FROM costeo_pagos WHERE operacion_id=:op"), {"op": operation_id}).fetchall()]
        expenses = [_rowdict(row) for row in conn.execute(text("SELECT id,nombre AS name,monto AS amount,porcentaje AS percentage,base_porcentaje AS percentage_base,moneda AS currency,tipo_cambio AS exchange_rate,alcance AS scope,incorporable AS capitalizable FROM costeo_gastos WHERE operacion_id=:op"), {"op": operation_id}).fetchall()]
    calculation_lines = [_rowdict(row) for row in rows]
    invalid = line_validation_issues(calculation_lines, "PL")
    if invalid:
        issue = invalid[0]
        context = [f"SKU {issue.get('sku') or 'sin SKU'}"]
        if issue.get("description"): context.append(issue["description"])
        if issue.get("container"): context.append(f"contenedor {issue['container']}")
        if issue.get("source_row"): context.append(f"fila {issue['source_row']}")
        if issue.get("document"): context.append(f"documento {issue['document']}")
        raise HTTPException(409, f"{', '.join(context)}: {issue['message']}. Vuelve a Cruce para corregirla.")
    rate = explicit_rate or weighted_exchange_rate(payments)
    if not rate:
        raise HTTPException(409, "Falta un tipo de cambio efectivo o estimado")
    return calculate_costs(calculation_lines, expenses, rate)


@router.post("/operations/{operation_id}/calculate")
def calculate_operation(operation_id: str, body: CalculateInput, _: dict = Depends(require_authenticated)):
    try:
        return _calculation_data(operation_id, body.exchange_rate)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


@router.post("/operations/{operation_id}/close")
def close_operation(operation_id: str, body: CloseInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    target = body.estado.upper()
    if target not in {"ESTIMADO", "DEFINITIVO"}:
        raise HTTPException(400, "Estado de cierre inválido")
    calculation = _calculation_data(operation_id)
    user = payload.get("sub", "")
    with engine.begin() as conn:
        operation = conn.execute(text("SELECT * FROM costeo_operaciones WHERE id=:op FOR UPDATE"), {"op": operation_id}).fetchone()
        if not operation or operation.estado not in {"BORRADOR", "ESTIMADO"}:
            raise HTTPException(409, "La operación no admite cierre")
        if target == "DEFINITIVO":
            blocking = conn.execute(text("SELECT COUNT(*) FROM costeo_discrepancias WHERE operacion_id=:op AND bloqueante AND NOT resuelta"), {"op": operation_id}).scalar()
            if blocking:
                raise HTTPException(409, f"Existen {blocking} discrepancias bloqueantes sin resolver")
            estimated = conn.execute(text("SELECT COUNT(*) FROM costeo_pagos WHERE operacion_id=:op AND es_estimacion"), {"op": operation_id}).scalar()
            if estimated:
                raise HTTPException(409, "Un costeo definitivo no puede contener pagos estimados")
            invoice_total = _invoice_total(conn, operation_id)
            paid_total = Decimal(str(conn.execute(text("SELECT COALESCE(SUM(monto_usd),0) FROM costeo_pagos WHERE operacion_id=:op"), {"op": operation_id}).scalar() or 0))
            if invoice_total <= 0 or abs(invoice_total - paid_total) > Decimal("0.01"):
                raise HTTPException(409, f"Los pagos USD ({paid_total}) no concilian con el Invoice ({invoice_total})")
        version_number = int(operation.version_actual or 0) + 1
        version_id = _id("ver")
        snapshot = {"operation": _rowdict(operation), "calculation": calculation}
        conn.execute(text("INSERT INTO costeo_versiones(id,operacion_id,numero,estado,snapshot,motivo,creado_por) VALUES (:id,:op,:number,:status,CAST(:snapshot AS JSONB),:reason,:user)"), {"id": version_id, "op": operation_id, "number": version_number, "status": target, "snapshot": _json(snapshot), "reason": body.motivo, "user": user})
        for result in calculation["results"]:
            conn.execute(text("""
                INSERT INTO costeo_resultados(id,version_id,sku,cantidad,cajas,volumen_total,participacion_volumen,costo_base_total_clp,gastos_total_clp,costo_total_clp,costo_unitario_clp,desglose_gastos)
                VALUES (:id,:version,:sku,:qty,:boxes,:volume,:share,:base,:expenses,:total,:unit,CAST(:breakdown AS JSONB))
            """), {"id": _id("result"), "version": version_id, "sku": result["sku"], "qty": result["quantity"], "boxes": result["boxes"], "volume": result["volume_total"], "share": result["volume_share"], "base": result["base_total_clp"], "expenses": result["expenses_total_clp"], "total": result["final_total_clp"], "unit": result["final_unit_cost_clp"], "breakdown": _json(result["expense_allocations"])})
        conn.execute(text("UPDATE costeo_operaciones SET estado=:status,version_actual=:version,actualizado_en=NOW() WHERE id=:op"), {"status": target, "version": version_number, "op": operation_id})
        _audit(conn, "OPERACION", operation_id, "CERRAR", user, {"estado": target, "version_id": version_id})
    return {"ok": True, "version_id": version_id, "numero": version_number, "estado": target}


@router.post("/operations/{operation_id}/receipts")
def create_receipt(operation_id: str, body: ReceiptInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    if not body.referencia_externa.strip():
        raise HTTPException(400, "La recepción requiere una referencia externa única")
    if len({line.sku for line in body.lineas}) != len(body.lineas):
        raise HTTPException(400, "Un SKU no puede repetirse dentro de la misma recepción")
    user = payload.get("sub", "")
    receipt_id = _id("receipt")
    with engine.begin() as conn:
        version_id = body.version_id
        if not version_id:
            version = conn.execute(text("SELECT id FROM costeo_versiones WHERE operacion_id=:op AND estado='DEFINITIVO' ORDER BY numero DESC LIMIT 1"), {"op": operation_id}).fetchone()
            if not version:
                raise HTTPException(409, "La recepción requiere un costeo definitivo")
            version_id = version.id
        try:
            result = receive_costed_inventory(conn, operation_id=operation_id, version_id=version_id, receipt_id=receipt_id,
                received_at=body.fecha_recepcion, reference=body.referencia_externa, packing_list_ref=body.packing_list_ref,
                pi_ref=body.pi_ref, container=body.contenedor, lines=[line.model_dump() for line in body.lineas], user=user)
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc
        _audit(conn, "RECEPCION", result["id"], "CONFIRMAR", user, {"operacion_id": operation_id, "lotes": result["lots"]})
    return result


@router.get("/operations/{operation_id}/receivable")
def get_receivable(operation_id: str, _: dict = Depends(require_authenticated)):
    with engine.connect() as conn:
        version = conn.execute(text("SELECT id,numero FROM costeo_versiones WHERE operacion_id=:op AND estado='DEFINITIVO' ORDER BY numero DESC LIMIT 1"), {"op": operation_id}).fetchone()
        if not version:
            raise HTTPException(409, "La operación todavía no tiene un costeo definitivo")
        rows = conn.execute(text("""
            SELECT r.sku,r.codigo_femaco,r.cantidad,r.costo_unitario_clp,
                   COALESCE(SUM(d.cantidad) FILTER (WHERE h.estado='CONFIRMADA'),0) AS cantidad_recibida,
                   r.cantidad-COALESCE(SUM(d.cantidad) FILTER (WHERE h.estado='CONFIRMADA'),0) AS cantidad_pendiente
            FROM costeo_resultados r
            LEFT JOIN costeo_recepcion_detalle d ON d.sku=r.sku
            LEFT JOIN costeo_recepciones h ON h.id=d.recepcion_id AND h.version_id=r.version_id
            WHERE r.version_id=:version GROUP BY r.sku,r.codigo_femaco,r.cantidad,r.costo_unitario_clp ORDER BY r.sku
        """), {"version": version.id}).fetchall()
    return {"version_id": version.id, "version": version.numero, "lines": [_rowdict(row) for row in rows]}


@router.post("/operations/{operation_id}/rectify")
def rectify_operation(operation_id: str, body: CloseInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    user = payload.get("sub", "")
    with engine.begin() as conn:
        row = conn.execute(text("SELECT estado FROM costeo_operaciones WHERE id=:op FOR UPDATE"), {"op": operation_id}).fetchone()
        if not row or row.estado != "DEFINITIVO":
            raise HTTPException(409, "Sólo un costeo definitivo puede rectificarse")
        consumed = conn.execute(text("SELECT COUNT(*) FROM inventario_lotes_valorizados WHERE operacion_id=:op AND cantidad_consumida>0"), {"op": operation_id}).scalar()
        conn.execute(text("UPDATE costeo_operaciones SET estado='RECTIFICADO',actualizado_en=NOW(),metadata=metadata || CAST(:meta AS JSONB) WHERE id=:op"), {"op": operation_id, "meta": _json({"rectification_reason": body.motivo, "consumed_lots": int(consumed or 0)})})
        _audit(conn, "OPERACION", operation_id, "RECTIFICAR", user, {"motivo": body.motivo, "lotes_consumidos": int(consumed or 0)})
    return {"ok": True, "estado": "RECTIFICADO", "requiere_ajuste_historico_explicito": bool(consumed)}


@router.get("/operations/{operation_id}/export.xlsx")
def export_operation(operation_id: str, _: dict = Depends(require_authenticated)):
    calculation = _calculation_data(operation_id)
    details = get_operation(operation_id, {})
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumen"
    operation = details["operation"]
    ws.append(["Operación", operation["id"]]); ws.append(["Proveedor", operation["proveedor"]]); ws.append(["Estado", operation["estado"]]); ws.append(["Tipo de cambio efectivo", calculation["exchange_rate"]])
    for title, rows in (("Pagos", details["payments"]), ("Gastos", details["expenses"]), ("Discrepancias", details["discrepancies"])):
        sheet = wb.create_sheet(title)
        if rows:
            headers = list(rows[0].keys()); sheet.append(headers)
            for row in rows: sheet.append([_json(row[h]) if isinstance(row[h], (dict, list)) else row[h] for h in headers])
    result_sheet = wb.create_sheet("Costos por SKU")
    expense_names = [key for key, item in calculation["expenses"].items() if item["capitalizable"]]
    headers = ["SKU", "Cantidad", "Cajas", "Volumen m3", "Participación volumen", "Costo base CLP"] + expense_names + ["Gastos CLP", "Costo unitario final CLP", "Costo total CLP"]
    result_sheet.append(headers)
    for result in calculation["results"]:
        result_sheet.append([result["sku"], result["quantity"], result["boxes"], result["volume_total"], result["volume_share"], result["base_total_clp"], *[result["expense_allocations"].get(key, 0) for key in expense_names], result["expenses_total_clp"], result["final_unit_cost_clp"], result["final_total_clp"]])
    stream = io.BytesIO(); wb.save(stream); stream.seek(0)
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="costeo-{operation_id}.xlsx"'})


@router.get("/costs")
def current_costs(q: str | None = None, _: dict = Depends(require_authenticated)):
    params = {"q": f"%{q}%"} if q else {}
    where = "WHERE (p.sku ILIKE :q OR p.codigo_femaco ILIKE :q OR p.nombre_producto ILIKE :q)" if q else ""
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT p.sku,p.codigo_femaco,p.nombre_producto,COALESCE(p.stock_act,0) AS cantidad_inventario,
                   COALESCE(SUM(l.cantidad_remanente),0) AS cantidad_valorizada,
                   GREATEST(COALESCE(p.stock_act,0)-COALESCE(SUM(l.cantidad_remanente),0),0) AS cantidad_pendiente_valorizar,
                   COALESCE(SUM(l.valor_remanente_clp),0) AS valor_inventario,
                   CASE WHEN SUM(l.cantidad_remanente)>0 THEN SUM(l.valor_remanente_clp)/SUM(l.cantidad_remanente) END AS costo_vigente,
                   COUNT(l.id) FILTER (WHERE l.cantidad_remanente>0) AS lotes_activos,MAX(l.creado_en) AS actualizado_en,
                   CASE WHEN COALESCE(p.stock_act,0)>COALESCE(SUM(l.cantidad_remanente),0) THEN 'PARCIAL'
                        WHEN COALESCE(p.stock_act,0)=0 THEN 'SIN_INVENTARIO' ELSE 'COMPLETO' END AS estado_valorizacion,
                   (SELECT r.costo_unitario_clp FROM costeo_resultados r JOIN costeo_versiones v ON v.id=r.version_id WHERE r.sku=p.sku AND v.estado='DEFINITIVO' ORDER BY v.creado_en DESC LIMIT 1) AS ultimo_costo_compra
            FROM dim_productos p LEFT JOIN inventario_lotes_valorizados l ON l.sku=p.sku AND l.cantidad_remanente>0
            {where} GROUP BY p.sku,p.codigo_femaco,p.nombre_producto,p.stock_act ORDER BY p.sku
        """), params).fetchall()
    return [_rowdict(row) for row in rows]


@router.get("/lots")
def list_lots(sku: str | None = None, active_only: bool = True, _: dict = Depends(require_authenticated)):
    clauses, params = [], {}
    if sku: clauses.append("sku=:sku"); params["sku"] = sku
    if active_only: clauses.append("cantidad_remanente>0")
    where = "WHERE " + " AND ".join(clauses) if clauses else ""
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT * FROM inventario_lotes_valorizados {where} ORDER BY sku,fecha_recepcion,id"), params).fetchall()
    return [_rowdict(row) for row in rows]


@router.post("/opening-lots")
def create_opening_lots(body: OpeningInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    if not body.referencia.strip() or not body.respaldo.strip():
        raise HTTPException(400, "El saldo inicial requiere referencia y respaldo")
    user, lots = payload.get("sub", ""), []
    with engine.begin() as conn:
        for item in body.lineas:
            if item.cantidad <= 0 or item.costo_unitario_clp <= 0:
                raise HTTPException(400, f"{item.sku}: cantidad y costo deben ser mayores que cero")
            key = f"opening:{body.referencia}:{item.sku}"
            if conn.execute(text("SELECT 1 FROM inventario_lote_movimientos WHERE idempotency_key=:key"), {"key": key}).fetchone():
                continue
            product = conn.execute(text("SELECT stock_act,codigo_femaco FROM dim_productos WHERE sku=:sku OR codigo_femaco=:sku LIMIT 1 FOR UPDATE"), {"sku": item.sku}).fetchone()
            if not product:
                raise HTTPException(409, f"{item.sku}: no existe en la maestra")
            valued = Decimal(str(conn.execute(text("SELECT COALESCE(SUM(cantidad_remanente),0) FROM inventario_lotes_valorizados WHERE sku=:sku"), {"sku": item.sku}).scalar() or 0))
            stock = Decimal(str(product.stock_act or 0))
            if valued + item.cantidad > stock:
                raise HTTPException(409, f"{item.sku}: el saldo valorizado excedería el inventario actual ({stock})")
            lot_id, value = _id("lot"), item.cantidad * item.costo_unitario_clp
            conn.execute(text("""
                INSERT INTO inventario_lotes_valorizados(id,sku,codigo_femaco,tipo_origen,origen_id,fecha_recepcion,cantidad_original,cantidad_remanente,costo_unitario_clp,valor_inicial_clp,valor_remanente_clp,es_estimado)
                VALUES (:id,:sku,:code,'SALDO_INICIAL',:origin,:date,:quantity,:quantity,:cost,:value,:value,:estimated)
            """), {"id": lot_id, "sku": item.sku, "code": item.codigo_femaco or product.codigo_femaco, "origin": body.referencia, "date": body.fecha, "quantity": item.cantidad, "cost": item.costo_unitario_clp, "value": value, "estimated": item.es_estimado})
            conn.execute(text("""
                INSERT INTO inventario_lote_movimientos(id,lote_id,sku,tipo,cantidad,costo_unitario_clp,costo_total_clp,referencia_tipo,referencia_id,idempotency_key,metadata,creado_por)
                VALUES (:id,:lot,:sku,'SALDO_INICIAL',:quantity,:cost,:value,'INICIALIZACION',:reference,:key,CAST(:metadata AS JSONB),:user)
            """), {"id": _id("movement"), "lot": lot_id, "sku": item.sku, "quantity": item.cantidad, "cost": item.costo_unitario_clp, "value": value, "reference": body.referencia, "key": key, "metadata": _json({"respaldo": body.respaldo, "es_estimado": item.es_estimado}), "user": user})
            lots.append(lot_id)
        _audit(conn, "INICIALIZACION", body.referencia, "CREAR_SALDOS", user, {"lotes": lots, "respaldo": body.respaldo})
    return {"ok": True, "lots": lots, "skipped_duplicates": len(body.lineas) - len(lots)}


@router.get("/expense-catalog")
def list_expense_catalog(include_inactive: bool = False, _: dict = Depends(require_authenticated)):
    where = "" if include_inactive else "WHERE activo"
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT * FROM costeo_gasto_catalogo {where} ORDER BY categoria,nombre")).fetchall()
    return [_rowdict(row) for row in rows]


@router.post("/expense-catalog")
def create_expense_catalog(body: CatalogInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    catalog_id, user = _id("catalog"), payload.get("sub", "")
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO costeo_gasto_catalogo(id,nombre,categoria,activo,configuracion,creado_por)
            VALUES (:id,:name,:category,:active,CAST(:config AS JSONB),:user)
        """), {"id": catalog_id, "name": body.nombre, "category": body.categoria, "active": body.activo, "config": _json(body.configuracion), "user": user})
        _audit(conn, "CATALOGO_GASTO", catalog_id, "CREAR", user, body.model_dump())
    return {"id": catalog_id}

