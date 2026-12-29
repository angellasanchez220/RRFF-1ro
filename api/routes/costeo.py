"""API del módulo Costeo, lotes y valorización de inventario."""
from __future__ import annotations

import hashlib
import io
import json
import os
import re
import time
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from pydantic import BaseModel, Field
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from api.db import engine
from api.routes.auth import require_authenticated, require_permission
from api.services.costing_engine import (
    calculate_costs,
    inventory_valuation,
    inspect_costing_profile,
    inspect_workbook,
    line_validation_issues,
    normalize_costing_line,
    normalize_line_correction,
    payment_reconciliation,
    prepare_calculation_lines,
    reconcile_documents,
    select_block,
    weighted_exchange_rate,
)
from api.services.costing_inventory import receive_costed_inventory
from api.services.costing_batch import MAX_BATCH_BYTES, MAX_BATCH_SHIPMENTS, read_archive_member, scan_costing_archive

router = APIRouter()
ROOT = Path(__file__).resolve().parent.parent.parent
DOCUMENT_ROOT = Path(os.getenv("COSTEO_DOCUMENT_DIR", ROOT / "data" / "costeo" / "documentos"))
ALLOWED_EXTENSIONS = {".xlsx", ".xls", ".pdf", ".png", ".jpg", ".jpeg", ".doc", ".docx"}
MAX_FILE_BYTES = int(os.getenv("COSTEO_MAX_FILE_BYTES", str(30 * 1024 * 1024)))
BATCH_CHUNK_BYTES = 256 * 1024
MAX_BATCH_CHUNKS = (MAX_BATCH_BYTES + BATCH_CHUNK_BYTES - 1) // BATCH_CHUNK_BYTES


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _safe_name(filename: str) -> str:
    name = Path(filename or "documento").name
    return re.sub(r"[^A-Za-z0-9._ -]+", "_", name)[:180]


def _format_decimal_cl(value: Any, digits: int = 2) -> str:
    formatted = f"{Decimal(str(value or 0)):,.{digits}f}"
    return formatted.replace(",", "_").replace(".", ",").replace("_", ".")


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
    value = conn.execute(text("""SELECT COALESCE(SUM(l.valor_total),0) FROM costeo_lineas l
        WHERE l.operacion_id=:op AND l.tipo_fuente='INVOICE' AND l.activa
          AND EXISTS (SELECT 1 FROM dim_productos p WHERE UPPER(TRIM(p.sku))=UPPER(TRIM(l.sku)) OR UPPER(TRIM(p.codigo_femaco))=UPPER(TRIM(l.sku)))"""), {"op": operation_id}).scalar()
    return Decimal(str(value or 0))


def _batch_stage_path(token: str) -> Path:
    if not re.fullmatch(r"[a-f0-9]{32}", token):
        raise HTTPException(400, "Identificador de carga masiva inválido")
    return DOCUMENT_ROOT / "_batch" / f"{token}.zip"


def _batch_parts_path(token: str) -> Path:
    _batch_stage_path(token)  # valida el identificador antes de construir la ruta
    return DOCUMENT_ROOT / "_batch" / "parts" / token


def _batch_parts_metadata(path: Path) -> dict:
    metadata_file = path / "upload.json"
    if not metadata_file.is_file():
        raise HTTPException(404, "La carga por partes no existe; vuelve a seleccionar el ZIP")
    return json.loads(metadata_file.read_text(encoding="utf-8"))


def _remove_expired_batch_parts(root: Path) -> None:
    if not root.is_dir():
        return
    for folder in root.iterdir():
        if (not folder.is_dir() or folder.is_symlink()
                or not re.fullmatch(r"[a-f0-9]{32}", folder.name)
                or time.time() - folder.stat().st_mtime <= 24 * 3600):
            continue
        for part in folder.glob("*.part"):
            if re.fullmatch(r"\d{4}\.part", part.name) and not part.is_symlink():
                part.unlink(missing_ok=True)
        (folder / "upload.json").unlink(missing_ok=True)
        try:
            folder.rmdir()
        except OSError:
            pass


def _load_batch_stage(token: str, user: str) -> tuple[bytes, list[dict]]:
    archive_path = _batch_stage_path(token)
    manifest_path = archive_path.with_suffix(".json")
    if not archive_path.is_file() or not manifest_path.is_file():
        raise HTTPException(404, "La carga masiva no existe; vuelve a subir el ZIP")
    if time.time() - archive_path.stat().st_mtime > 24 * 3600:
        raise HTTPException(410, "La vista previa del ZIP expiró; vuelve a subirlo")
    metadata = json.loads(manifest_path.read_text(encoding="utf-8"))
    if metadata.get("user") != user:
        raise HTTPException(403, "Esta carga masiva pertenece a otro usuario")
    return archive_path.read_bytes(), metadata["shipments"]


def _batch_shipment_data(content: bytes, shipment: dict, known: set[str]) -> dict:
    files = {item["role"]: item for item in shipment["files"]}
    pl_file, inv_file = files["PL"], files["INVOICE"]
    pl_bytes = read_archive_member(content, pl_file["path"])
    inv_bytes = read_archive_member(content, inv_file["path"])
    pl = inspect_workbook(pl_bytes, pl_file["name"], "PL")
    invoice = inspect_workbook(inv_bytes, inv_file["name"], "INVOICE")
    pl_block, invoice_block = select_block(pl), select_block(invoice)
    for block in (pl_block, invoice_block):
        for line in block["lines"]:
            line["en_maestra"] = str(line.get("sku") or "").strip().upper() in known
    eligible_pl = [line for line in pl_block["lines"] if line["en_maestra"]]
    eligible_invoice = [line for line in invoice_block["lines"] if line["en_maestra"]]
    issues = line_validation_issues(eligible_pl, "PL", pl_file["name"]) + line_validation_issues(eligible_invoice, "INVOICE", inv_file["name"])
    differences = reconcile_documents(eligible_pl, eligible_invoice)
    invoice_usd = sum((line.get("total_value") or (line.get("unit_price") or Decimal(0)) * (line.get("quantity") or Decimal(0))
                       for line in eligible_invoice), Decimal(0))
    pl_profile = inspect_costing_profile(pl_bytes, pl_file["name"], "PL")
    invoice_profile = inspect_costing_profile(inv_bytes, inv_file["name"], "INVOICE")
    combined_freight_insurance = any(hint.get("includes_insurance") for hint in invoice_profile["expenses"])
    hints: dict[str, dict] = {}
    for hint in pl_profile["expenses"] + invoice_profile["expenses"]:
        if (combined_freight_insurance and hint["catalogo_id"] == "catalog_seguro_internacional"
                and hint.get("standard")):
            continue
        key = hint["catalogo_id"]
        if key not in hints or (hints[key].get("standard") and not hint.get("standard")):
            hints[key] = hint
    batch_key = hashlib.sha256(pl_bytes + b"\0" + inv_bytes).hexdigest()
    return {"files": files, "bytes": {"PL": pl_bytes, "INVOICE": inv_bytes},
            "blocks": {"PL": pl_block, "INVOICE": invoice_block},
            "metadata": {**pl["metadata"], **invoice["metadata"]},
            "sku_count": len({line["sku"] for line in eligible_pl}),
            "line_count": len(eligible_pl), "excluded_count": len(pl_block["lines"]) - len(eligible_pl),
            "invoice_total_usd": invoice_usd, "issues": issues, "discrepancies": differences,
            "expenses": list(hints.values()), "batch_key": batch_key}


def _audit(conn, entity: str, entity_id: str, action: str, user: str, detail: Any = None):
    conn.execute(text("""
        INSERT INTO costeo_auditoria(id, entidad, entidad_id, accion, usuario, detalle)
        VALUES (:id, :entity, :entity_id, :action, :user, CAST(:detail AS JSONB))
    """), {"id": _id("audit"), "entity": entity, "entity_id": entity_id, "action": action, "user": user, "detail": _json(detail or {})})


def _operation_deletion_impact(receipts: int, lots: int, consumed_lots: int) -> dict:
    return {
        "recepciones_eliminadas": int(receipts or 0),
        "lotes_eliminados": int(lots or 0),
        "lotes_con_consumo": int(consumed_lots or 0),
    }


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
    tipo_cambio_base: Decimal | None = None
    factor_margen: Decimal | None = None
    monto_clp: Decimal | None = None
    es_estimacion: bool = False
    observaciones: str = ""
    documento_id: str | None = None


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


class BatchImportInput(BaseModel):
    reference: str
    base_rate: Decimal
    fecha_recepcion: date


class BatchFinalizeInput(BaseModel):
    operation_ids: list[str]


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


class ExpenseTemplateInput(BaseModel):
    nombre: str
    descripcion: str = ""
    items: list[dict] = Field(default_factory=list)
    activo: bool = True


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
        inventory_rows = _inventory_valuation_rows(conn)
    valued = [row for row in inventory_rows if Decimal(str(row["cantidad_valorizada"] or 0)) > 0]
    cost_values = [Decimal(str(row["valor_inventario_costo"])) for row in inventory_rows if row["valor_inventario_costo"] is not None]
    sale_values = [Decimal(str(row["valor_inventario_venta"])) for row in inventory_rows if row["valor_inventario_venta"] is not None]
    pending = sum((Decimal(str(row["cantidad_pendiente_valorizar"] or 0)) for row in inventory_rows), Decimal("0"))
    missing_sale = sum(1 for row in inventory_rows if Decimal(str(row["cantidad_inventario"] or 0)) > 0 and row["precio_venta_unitario"] is None)
    result = _rowdict(op)
    result.update({
        "sku_valorizados": len(valued),
        "valor_inventario": sum(cost_values, Decimal("0")),
        "valor_inventario_costo": sum(cost_values, Decimal("0")),
        "valor_inventario_venta": sum(sale_values, Decimal("0")),
        "margen_potencial_clp": sum(sale_values, Decimal("0")) - sum(cost_values, Decimal("0")) if not pending and not missing_sale else None,
        "unidades_pendientes_valorizar": pending,
        "sku_sin_precio_venta": missing_sale,
    })
    return result


@router.post("/preview")
async def preview_documents(
    packing_list: UploadFile = File(...),
    invoice: UploadFile = File(...),
    _: dict = Depends(require_permission("can_manage_costeo")),
):
    pl_content, invoice_content = await packing_list.read(), await invoice.read()
    pl = inspect_workbook(pl_content, packing_list.filename or "packing-list.xlsx", "PL")
    inv = inspect_workbook(invoice_content, invoice.filename or "invoice.xlsx", "INVOICE")
    pl_profile = inspect_costing_profile(pl_content, packing_list.filename or "packing-list.xlsx", "PL")
    inv_profile = inspect_costing_profile(invoice_content, invoice.filename or "invoice.xlsx", "INVOICE")
    profile_expenses = pl_profile["expenses"] + inv_profile["expenses"]
    if any(item.get("includes_insurance") for item in inv_profile["expenses"]):
        profile_expenses = [item for item in profile_expenses
                            if item["catalogo_id"] != "catalog_seguro_internacional" or not item.get("standard")]
    invoice_freight = next((item for item in inv_profile["expenses"]
                            if item["catalogo_id"] == "catalog_flete_internacional" and not item.get("standard")), None)
    if invoice_freight:
        # CIF incluye el flete declarado: reemplaza el estándar del PL, y si
        # también figura en el PL no se carga dos veces.
        profile_expenses = [item for item in profile_expenses
                            if item["catalogo_id"] != "catalog_flete_internacional"]
        pl_freight = next((item for item in pl_profile["expenses"]
                           if item["catalogo_id"] == "catalog_flete_internacional" and not item.get("standard")), None)
        profile_expenses.append(pl_freight or invoice_freight)
    pl_block, invoice_block = select_block(pl), select_block(inv)
    with engine.connect() as conn:
        master = conn.execute(text("SELECT sku,codigo_femaco FROM dim_productos")).fetchall()
    known = {str(value).strip().upper() for row in master for value in row if value}
    for block in (pl_block, invoice_block):
        for line in block["lines"]:
            line["en_maestra"] = bool(line.get("sku") and str(line["sku"]).strip().upper() in known)
    eligible_pl = [line for line in pl_block["lines"] if line["en_maestra"]]
    eligible_invoice = [line for line in invoice_block["lines"] if line["en_maestra"]]
    return {"packing_list": pl, "invoice": inv,
            "suggested": {"pl_block_id": pl_block["id"], "invoice_block_id": invoice_block["id"]},
            "validation_issues": pl_block.get("validation_issues", []) + invoice_block.get("validation_issues", []),
            "discrepancies": reconcile_documents(eligible_pl, eligible_invoice),
            "femaco_real": {"exchange_hint": pl_profile["exchange_hint"] or inv_profile["exchange_hint"],
                            "expenses": profile_expenses,
                            "purchase_basis": "FOB: líneas del Invoice; el total CIF no se suma de nuevo"}}


def _prepare_costing_batch(content: bytes, user: str) -> dict:
    try:
        shipments = scan_costing_archive(content)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    token = uuid.uuid4().hex
    stage = _batch_stage_path(token)
    stage.parent.mkdir(parents=True, exist_ok=True)
    for old in stage.parent.glob("*.zip"):
        if time.time() - old.stat().st_mtime > 24 * 3600:
            old.unlink(missing_ok=True)
            old.with_suffix(".json").unlink(missing_ok=True)
    stage.write_bytes(content)
    stage.with_suffix(".json").write_text(_json({"user": user, "shipments": [
        {"reference": item["reference"], "files": item["files"], "errors": item["errors"]} for item in shipments
    ]}), encoding="utf-8")
    return {"token": token, "shipments": shipments, "expires_in_hours": 24}


@router.post("/batch/preview")
async def preview_costing_batch(file: UploadFile = File(...), payload: dict = Depends(require_permission("can_manage_costeo"))):
    content = await file.read(MAX_BATCH_BYTES + 1)
    return _prepare_costing_batch(content, payload.get("sub", ""))


@router.post("/batch/chunks/{token}/complete")
def complete_costing_batch_chunks(token: str, payload: dict = Depends(require_permission("can_manage_costeo"))):
    folder = _batch_parts_path(token)
    metadata = _batch_parts_metadata(folder)
    if metadata["user"] != payload.get("sub", ""):
        raise HTTPException(403, "La carga por partes pertenece a otro usuario")
    if time.time() - metadata["created_at"] > 24 * 3600:
        raise HTTPException(410, "La carga por partes expiró; vuelve a subir el ZIP")
    parts = []
    total_size = 0
    for index in range(metadata["total_parts"]):
        part = folder / f"{index:04d}.part"
        if not part.is_file():
            raise HTTPException(409, f"Falta la parte {index + 1} de {metadata['total_parts']}")
        data = part.read_bytes()
        total_size += len(data)
        if len(data) > BATCH_CHUNK_BYTES or total_size > MAX_BATCH_BYTES:
            raise HTTPException(413, "El ZIP supera el tamaño permitido")
        parts.append(data)
    result = _prepare_costing_batch(b"".join(parts), payload.get("sub", ""))
    for index in range(metadata["total_parts"]):
        (folder / f"{index:04d}.part").unlink()
    (folder / "upload.json").unlink()
    folder.rmdir()
    return result


@router.post("/batch/chunks/{token}/part/{index}")
async def upload_costing_batch_chunk(token: str, index: int, total: int, request: Request,
                                     payload: dict = Depends(require_permission("can_manage_costeo"))):
    if not 1 <= total <= MAX_BATCH_CHUNKS or not 0 <= index < total:
        raise HTTPException(400, "Número de fragmento inválido")
    content = await request.body()
    if not content or len(content) > BATCH_CHUNK_BYTES:
        raise HTTPException(413, "El fragmento supera 256 KB")
    folder = _batch_parts_path(token)
    if index == 0 and not (folder / "upload.json").is_file():
        _remove_expired_batch_parts(folder.parent)
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "upload.json").write_text(_json({"user": payload.get("sub", ""),
                                                   "total_parts": total, "created_at": time.time()}), encoding="utf-8")
    metadata = _batch_parts_metadata(folder)
    if metadata["user"] != payload.get("sub", "") or metadata["total_parts"] != total:
        raise HTTPException(403, "Esta carga por partes no coincide con el usuario o el ZIP inicial")
    if time.time() - metadata["created_at"] > 24 * 3600:
        raise HTTPException(410, "La carga por partes expiró; vuelve a subir el ZIP")
    part = folder / f"{index:04d}.part"
    if part.is_file() and part.read_bytes() != content:
        raise HTTPException(409, "El fragmento ya fue enviado con otro contenido")
    part.write_bytes(content)
    return {"ok": True, "part": index + 1, "total": total}


@router.get("/batch/{token}/inspect/{reference}")
def inspect_costing_batch_shipment(token: str, reference: str,
                                   payload: dict = Depends(require_permission("can_manage_costeo"))):
    content, shipments = _load_batch_stage(token, payload.get("sub", ""))
    shipment = next((item for item in shipments if item["reference"] == reference.upper()), None)
    if not shipment:
        raise HTTPException(404, "El envío no figura en este ZIP")
    if shipment["errors"]:
        return {**shipment, "inspected": True}
    try:
        with engine.connect() as conn:
            known = {str(value).strip().upper() for row in conn.execute(text("SELECT sku,codigo_femaco FROM dim_productos"))
                     for value in row if value}
            data = _batch_shipment_data(content, shipment, known)
            existing = conn.execute(text("SELECT id,estado FROM costeo_operaciones WHERE metadata->>'batch_key'=:key LIMIT 1"),
                                    {"key": data["batch_key"]}).fetchone()
    except (ValueError, KeyError) as exc:
        return {**shipment, "inspected": True, "errors": [f"No se pudieron interpretar los Excel: {exc}"]}
    return {**shipment, "inspected": True,
            "supplier": data["metadata"].get("supplier"),
            "invoice_reference": data["metadata"].get("invoice"),
            "invoice_total_usd": data["invoice_total_usd"],
            "sku_count": data["sku_count"], "line_count": data["line_count"],
            "excluded_count": data["excluded_count"],
            "issues": data["issues"], "discrepancies": data["discrepancies"],
            "expense_hints": [{key: hint.get(key) for key in ("catalogo_id", "nombre", "monto", "moneda", "standard", "document_type", "source_cell")}
                              for hint in data["expenses"]],
            "existing_operation": existing.id if existing else None,
            "existing_status": existing.estado if existing else None}


@router.post("/batch/{token}/import")
async def import_costing_batch_shipment(token: str, body: BatchImportInput,
                                        payload: dict = Depends(require_permission("can_manage_costeo"))):
    content, shipments = _load_batch_stage(token, payload.get("sub", ""))
    shipment = next((item for item in shipments if item["reference"] == body.reference.upper()), None)
    if not shipment:
        raise HTTPException(404, "El envío no figura en este ZIP")
    if shipment["errors"]:
        raise HTTPException(409, "; ".join(shipment["errors"]))
    if body.base_rate <= 0 or body.base_rate > Decimal("100000"):
        raise HTTPException(400, "Ingresa un dólar base positivo y válido para este envío")
    with engine.connect() as conn:
        known = {str(value).strip().upper() for row in conn.execute(text("SELECT sku,codigo_femaco FROM dim_productos"))
                 for value in row if value}
    try:
        data = _batch_shipment_data(content, shipment, known)
    except (ValueError, KeyError) as exc:
        raise HTTPException(409, f"No se pudieron interpretar los Excel: {exc}") from exc
    if not data["sku_count"] or data["invoice_total_usd"] <= 0:
        raise HTTPException(409, "El envío no tiene productos FEMACO e importe Invoice válidos")
    with engine.connect() as conn:
        existing = conn.execute(text("SELECT id,estado FROM costeo_operaciones WHERE metadata->>'batch_key'=:key LIMIT 1"),
                                {"key": data["batch_key"]}).fetchone()
    if existing:
        return {"reference": shipment["reference"], "operation_id": existing.id,
                "status": "EXISTENTE", "message": "Estos mismos documentos ya fueron importados"}
    metadata = data["metadata"]
    try:
        operation = create_operation(OperationCreate(proveedor=metadata.get("supplier") or "",
            referencia=shipment["reference"], moneda_compra="USD",
            pi_referencias=[metadata["pi"]] if metadata.get("pi") else [],
            metadata={"costing_profile": "FEMACO_REAL", "batch_key": data["batch_key"],
                      "batch_folder": shipment["reference"], "exchange_hint": {"base_rate": str(body.base_rate)},
                      "fecha_recepcion_sugerida": body.fecha_recepcion.isoformat(),
                      "invoice_reference": metadata.get("invoice")}), payload)
    except IntegrityError:
        with engine.connect() as conn:
            existing = conn.execute(text("SELECT id,estado FROM costeo_operaciones WHERE metadata->>'batch_key'=:key LIMIT 1"),
                                    {"key": data["batch_key"]}).fetchone()
        if existing:
            return {"reference": shipment["reference"], "operation_id": existing.id,
                    "status": "EXISTENTE", "message": "Estos mismos documentos ya fueron importados"}
        raise
    operation_id = operation["id"]
    document_ids = {}
    for role in ("PL", "INVOICE"):
        selected = data["blocks"][role]
        document = UploadFile(file=io.BytesIO(data["bytes"][role]), filename=data["files"][role]["name"])
        uploaded = await upload_document(operation_id, role, document, selected["id"], payload)
        document_ids[role] = uploaded["id"]
    save_payments(operation_id, [PaymentInput(monto_usd=data["invoice_total_usd"], porcentaje=Decimal("100"),
        tipo_cambio_base=body.base_rate, factor_margen=Decimal("1.05"), es_estimacion=True,
        observaciones="Dólar base informado en carga masiva; revisar antes de cierre definitivo")], payload)
    expenses = [ExpenseInput(catalogo_id=hint["catalogo_id"], nombre=hint["nombre"],
        monto=hint["monto"], moneda=hint["moneda"],
        alcance={"type": "pl", "document_ids": [document_ids["PL"]], "allocation_basis": "VOLUME", "source_document": "PL"}
                if hint["document_type"] == "PL" else
                {"type": "operation", "allocation_basis": hint.get("allocation_basis", "PURCHASE_VALUE"), "source_document": "INVOICE"},
        observaciones=("Valor estándar FEMACO estimado; verificar respaldo y monto" if hint.get("standard") else
                       f"Detectado en {hint.get('filename', '')} · {hint.get('source_sheet', '')}!{hint.get('source_cell', '')}"))
        for hint in data["expenses"]]
    if expenses:
        save_expenses(operation_id, expenses, payload)
    if data["issues"] or data["discrepancies"]:
        return {"reference": shipment["reference"], "operation_id": operation_id,
                "status": "REVISAR", "message": f"Importado como borrador: {len(data['issues'])} datos inválidos y {len(data['discrepancies'])} diferencias documentales"}
    try:
        calculation = calculate_operation(operation_id, CalculateInput(), payload)
        close_operation(operation_id, CloseInput(estado="ESTIMADO"), payload)
    except (HTTPException, ValueError) as exc:
        return {"reference": shipment["reference"], "operation_id": operation_id,
                "status": "REVISAR", "message": str(exc.detail if isinstance(exc, HTTPException) else exc)}
    return {"reference": shipment["reference"], "operation_id": operation_id,
            "status": "ESTIMADO", "invoice_total_usd": data["invoice_total_usd"],
            "cost_total_clp": calculation["total_cost_clp"], "sku_count": data["sku_count"],
            "message": "Calculado como estimado; revisa gastos y datos antes del cierre definitivo"}


@router.post("/batch/finalize")
def finalize_costing_batch(body: BatchFinalizeInput,
                           payload: dict = Depends(require_permission("can_manage_costeo"))):
    ids = list(dict.fromkeys(body.operation_ids))
    if not ids or len(ids) > MAX_BATCH_SHIPMENTS:
        raise HTTPException(400, "Selecciona entre 1 y 40 costeos para calcular")
    results = []
    for operation_id in ids:
        with engine.connect() as conn:
            row = conn.execute(text("SELECT referencia,estado,metadata->>'batch_key' AS batch_key FROM costeo_operaciones WHERE id=:id"),
                               {"id": operation_id}).fetchone()
        if not row:
            results.append({"operation_id": operation_id, "status": "ERROR", "message": "Costeo no encontrado"})
            continue
        if not row.batch_key:
            results.append({"operation_id": operation_id, "reference": row.referencia,
                            "status": "ERROR", "message": "Esta acción es para costeos de carga masiva"})
            continue
        if row.estado == "DEFINITIVO":
            results.append({"operation_id": operation_id, "reference": row.referencia,
                            "status": "EXISTENTE", "message": "Ya tiene costeo definitivo"})
            continue
        try:
            closed = close_operation(operation_id, CloseInput(estado="DEFINITIVO"), payload)
            results.append({"operation_id": operation_id, "reference": row.referencia,
                            "status": "DEFINITIVO", "version_id": closed["version_id"],
                            "message": "Costo definitivo calculado"})
        except (HTTPException, ValueError) as exc:
            results.append({"operation_id": operation_id, "reference": row.referencia,
                            "status": "ERROR", "message": str(exc.detail if isinstance(exc, HTTPException) else exc)})
    return {"results": results,
            "completed": sum(item["status"] == "DEFINITIVO" for item in results),
            "failed": sum(item["status"] == "ERROR" for item in results)}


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
            FROM dim_productos p WHERE l.operacion_id=:op AND (UPPER(TRIM(p.sku))=UPPER(TRIM(l.sku)) OR UPPER(TRIM(p.codigo_femaco))=UPPER(TRIM(l.sku)))
        """), {"op": operation_id})
        rows = conn.execute(text("""SELECT l.tipo_fuente,l.sku,l.codigo_femaco,l.cantidad,l.valor_total,l.volumen_total,
            l.datos_originales,l.datos_corregidos,
            EXISTS (SELECT 1 FROM dim_productos p WHERE UPPER(TRIM(p.sku))=UPPER(TRIM(l.sku)) OR UPPER(TRIM(p.codigo_femaco))=UPPER(TRIM(l.sku))) AS en_maestra
            FROM costeo_lineas l WHERE l.operacion_id=:op AND l.activa"""), {"op": operation_id}).fetchall()
        pl = [normalize_costing_line(_rowdict(row)) for row in rows if row.tipo_fuente == "PL" and row.en_maestra]
        inv = [normalize_costing_line(_rowdict(row)) for row in rows if row.tipo_fuente == "INVOICE" and row.en_maestra]
        discrepancies = reconcile_documents(pl, inv) if pl or inv else []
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
    # Reevalúa borradores guardados antes de excluir artículos de otra bodega.
    _refresh_discrepancies(operation_id)
    with engine.connect() as conn:
        operation = conn.execute(text("SELECT * FROM costeo_operaciones WHERE id=:id"), {"id": operation_id}).fetchone()
        if not operation:
            raise HTTPException(404, "Operación no encontrada")
        documents = conn.execute(text("SELECT id,tipo,nombre_original,sha256,tamano_bytes,cargado_por,cargado_en,metadata FROM costeo_documentos WHERE operacion_id=:id ORDER BY cargado_en"), {"id": operation_id}).fetchall()
        discrepancies = conn.execute(text("SELECT * FROM costeo_discrepancias WHERE operacion_id=:id ORDER BY creado_en"), {"id": operation_id}).fetchall()
        payments = conn.execute(text("SELECT * FROM costeo_pagos WHERE operacion_id=:id ORDER BY fecha NULLS LAST,creado_en"), {"id": operation_id}).fetchall()
        expenses = conn.execute(text("SELECT * FROM costeo_gastos WHERE operacion_id=:id ORDER BY creado_en"), {"id": operation_id}).fetchall()
        invoice_total = _invoice_total(conn, operation_id)
    payment_data = [_rowdict(row) for row in payments]
    payment_summary = payment_reconciliation(invoice_total, payment_data)
    return {"operation": _rowdict(operation), "documents": [_rowdict(row) for row in documents], "discrepancies": [_rowdict(row) for row in discrepancies], "payments": payment_data, "expenses": [_rowdict(row) for row in expenses], **payment_summary}


@router.delete("/operations/{operation_id}")
def delete_operation(operation_id: str, payload: dict = Depends(require_permission("can_manage_costeo"))):
    document_paths: list[Path] = []
    with engine.begin() as conn:
        operation = conn.execute(
            text("SELECT * FROM costeo_operaciones WHERE id=:id FOR UPDATE"),
            {"id": operation_id},
        ).fetchone()
        if not operation:
            raise HTTPException(404, "Operación no encontrada")

        receipts = int(conn.execute(
            text("SELECT COUNT(*) FROM costeo_recepciones WHERE operacion_id=:id"),
            {"id": operation_id},
        ).scalar() or 0)
        lots = int(conn.execute(
            text("SELECT COUNT(*) FROM inventario_lotes_valorizados WHERE operacion_id=:id"),
            {"id": operation_id},
        ).scalar() or 0)
        consumed_lots = int(conn.execute(
            text("SELECT COUNT(*) FROM inventario_lotes_valorizados WHERE operacion_id=:id AND cantidad_consumida>0"),
            {"id": operation_id},
        ).scalar() or 0)
        impact = _operation_deletion_impact(receipts, lots, consumed_lots)

        stored_paths = conn.execute(
            text("SELECT ruta_almacenamiento FROM costeo_documentos WHERE operacion_id=:id"),
            {"id": operation_id},
        ).scalars()
        document_paths = [Path(path) for path in stored_paths]
        operation_data = _rowdict(operation)
        _audit(
            conn,
            "costeo_operacion",
            operation_id,
            "ELIMINAR",
            payload.get("sub", ""),
            {
                "referencia": operation_data.get("referencia"),
                "estado": operation_data.get("estado"),
                "proveedor": operation_data.get("proveedor"),
                **impact,
            },
        )

        # Si una maquila consumió unidades de estos lotes, su producto físico se
        # conserva, pero la valorización deja de ser confiable y debe recalcularse.
        transformations = conn.execute(text("""
            SELECT DISTINCT t.id
            FROM inventario_lote_movimientos m
            JOIN inventario_lotes_valorizados l ON l.id=m.lote_id
            JOIN costeo_transformaciones_maquila t
              ON CAST(t.liquidacion_id AS TEXT)=m.referencia_id
            WHERE l.operacion_id=:id AND m.referencia_tipo='LIQUIDACION_MAQUILA'
        """), {"id": operation_id}).fetchall()
        for transformation in transformations:
            conn.execute(text("""
                UPDATE costeo_transformaciones_maquila
                SET estado='PENDIENTE_VALORIZACION',
                    detalle=detalle || CAST(:detail AS JSONB)
                WHERE id=:id
            """), {
                "id": transformation.id,
                "detail": _json({"motivo": "Costeo de origen eliminado", "operacion_eliminada": operation_id}),
            })
            conn.execute(text("""
                UPDATE inventario_lotes_valorizados
                SET es_estimado=TRUE
                WHERE tipo_origen='MAQUILA' AND origen_id=:id
            """), {"id": transformation.id})

        # Las conciliaciones que apuntaban a un movimiento eliminado deben
        # revisarse; no se conserva una conciliación aparentemente válida.
        conn.execute(text("""
            UPDATE inventario_conciliaciones
            SET movimiento_id=NULL,
                estado='PENDIENTE_RECALCULO',
                detalle=detalle || CAST(:detail AS JSONB)
            WHERE movimiento_id IN (
                SELECT target.id
                FROM inventario_lote_movimientos target
                WHERE target.id IN (
                    SELECT m.id FROM inventario_lote_movimientos m
                    JOIN inventario_lotes_valorizados l ON l.id=m.lote_id
                    WHERE l.operacion_id=:id
                ) OR EXISTS (
                    SELECT 1 FROM inventario_lote_movimientos source
                    JOIN inventario_lotes_valorizados l ON l.id=source.lote_id
                    WHERE l.operacion_id=:id
                      AND source.referencia_tipo=target.referencia_tipo
                      AND source.referencia_id=target.referencia_id
                )
            )
        """), {
            "id": operation_id,
            "detail": _json({"motivo": "Costeo de origen eliminado", "operacion_eliminada": operation_id}),
        })
        conn.execute(text("""
            UPDATE inventario_lote_movimientos target
            SET costo_unitario_clp=NULL,
                costo_total_clp=NULL,
                metadata=metadata || CAST(:detail AS JSONB)
            WHERE target.lote_id IS NULL AND EXISTS (
                SELECT 1 FROM inventario_lote_movimientos source
                JOIN inventario_lotes_valorizados l ON l.id=source.lote_id
                WHERE l.operacion_id=:id
                  AND source.referencia_tipo=target.referencia_tipo
                  AND source.referencia_id=target.referencia_id
            )
        """), {
            "id": operation_id,
            "detail": _json({"valorizacion_invalida": True, "operacion_eliminada": operation_id}),
        })
        conn.execute(text("""
            DELETE FROM inventario_lote_movimientos
            WHERE lote_id IN (SELECT id FROM inventario_lotes_valorizados WHERE operacion_id=:id)
        """), {"id": operation_id})
        conn.execute(text("DELETE FROM inventario_lotes_valorizados WHERE operacion_id=:id"), {"id": operation_id})
        conn.execute(text("DELETE FROM costeo_recepciones WHERE operacion_id=:id"), {"id": operation_id})
        # Las versiones no tienen borrado en cascada; sus resultados sí.
        conn.execute(text("DELETE FROM costeo_versiones WHERE operacion_id=:id"), {"id": operation_id})
        conn.execute(text("DELETE FROM costeo_operaciones WHERE id=:id"), {"id": operation_id})

    operation_directory = (DOCUMENT_ROOT / operation_id).resolve()
    for document_path in document_paths:
        try:
            resolved_path = document_path.resolve()
            resolved_path.relative_to(operation_directory)
            if resolved_path.is_file():
                resolved_path.unlink()
        except (OSError, ValueError):
            # No se borran rutas externas aunque haya un dato histórico inválido.
            continue
    try:
        operation_directory.rmdir()
    except OSError:
        pass
    return {"ok": True, "id": operation_id, "estado": operation_data.get("estado"), **impact}


@router.get("/operations/{operation_id}/lines")
def list_operation_lines(operation_id: str, source: str | None = None, _: dict = Depends(require_authenticated)):
    params = {"op": operation_id}
    clause = " AND tipo_fuente=:source" if source else ""
    if source:
        params["source"] = source.upper()
    with engine.connect() as conn:
        rows = conn.execute(text(f"""
            SELECT l.*,d.nombre_original AS documento_origen,
                   EXISTS (SELECT 1 FROM dim_productos p WHERE UPPER(TRIM(p.sku))=UPPER(TRIM(l.sku)) OR UPPER(TRIM(p.codigo_femaco))=UPPER(TRIM(l.sku))) AS en_maestra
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
    try:
        corrected_value = normalize_line_correction(body.campo, body.valor)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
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
        """), {"value": corrected_value, "change": _json({body.campo: corrected_value}), "line": line_id, "op": operation_id})
        conn.execute(text("""
            INSERT INTO costeo_correcciones(id,operacion_id,linea_id,campo,valor_original,valor_corregido,motivo,usuario)
            VALUES (:id,:op,:line,:field,CAST(:original AS JSONB),CAST(:corrected AS JSONB),:reason,:user)
        """), {"id": _id("correction"), "op": operation_id, "line": line_id, "field": body.campo, "original": _json(line.value), "corrected": _json(corrected_value), "reason": body.motivo, "user": user})
        _audit(conn, "LINEA", line_id, "CORREGIR", user, {"campo": body.campo, "original": line.value, "corregido": corrected_value, "motivo": body.motivo})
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
            elif amount > 0 and invoice_total > 0:
                values["porcentaje"] = amount / invoice_total * Decimal("100")
            base_rate = values["tipo_cambio_base"]
            if base_rate is not None:
                if base_rate <= 0 or values["factor_margen"] not in (None, Decimal("1.05")):
                    raise HTTPException(409, "El dólar base debe ser positivo y el factor de Costeo FEMACO real es 1,05")
                values["factor_margen"] = Decimal("1.05")
                expected_rate = base_rate * values["factor_margen"]
                if values["tipo_cambio"] and abs(values["tipo_cambio"] - expected_rate) > Decimal("0.000001"):
                    raise HTTPException(409, "El dólar de costeo no coincide con dólar base × 1,05")
                values["tipo_cambio"] = expected_rate
            rate, clp = values["tipo_cambio"], values["monto_clp"]
            if rate and clp and abs(Decimal(str(clp)) - Decimal(str(values["monto_usd"])) * Decimal(str(rate))) > Decimal("1"):
                raise HTTPException(409, "El monto CLP no coincide con USD × tipo de cambio")
            if rate and not clp:
                values["monto_clp"] = Decimal(str(values["monto_usd"])) * Decimal(str(rate))
            if values["documento_id"] and not conn.execute(text("SELECT 1 FROM costeo_documentos WHERE id=:id AND operacion_id=:op"), {"id": values["documento_id"], "op": operation_id}).fetchone():
                raise HTTPException(409, "El respaldo del pago no pertenece a esta operación")
            if Decimal(str(values["monto_usd"] or 0)) <= 0:
                continue
            normalized_payments.append(values)
        conn.execute(text("DELETE FROM costeo_pagos WHERE operacion_id=:op"), {"op": operation_id})
        for values in normalized_payments:
            conn.execute(text("""
                INSERT INTO costeo_pagos(id,operacion_id,fecha,monto_usd,porcentaje,tipo_cambio,tipo_cambio_base,factor_margen,monto_clp,es_estimacion,observaciones,documento_id,creado_por)
                VALUES (:id,:op,:date,:usd,:percent,:rate,:base_rate,:factor,:clp,:estimate,:notes,:document,:user)
            """), {"id": values["id"] or _id("pay"), "op": operation_id, "date": values["fecha"], "usd": values["monto_usd"], "percent": values["porcentaje"], "rate": values["tipo_cambio"], "base_rate": values["tipo_cambio_base"], "factor": values["factor_margen"], "clp": values["monto_clp"], "estimate": values["es_estimacion"], "notes": values["observaciones"], "document": values["documento_id"], "user": user})
        _audit(conn, "OPERACION", operation_id, "MODIFICAR_PAGOS", user, {"cantidad": len(payments)})
    summary = payment_reconciliation(invoice_total, normalized_payments)
    return {"ok": True, **summary}


def _normalize_legacy_expense_scope(values: dict) -> dict:
    scope = values.get("alcance") or {}
    # Los borradores antiguos podían conservar el alcance inicial del catálogo,
    # "contenedor", aunque el PL no tuviera contenedores identificados.
    # El gasto de agencia sin selección se aplica a toda la operación.
    is_agency_storage = (
        values.get("catalogo_id") == "catalog_almacenamiento"
        or str(values.get("nombre") or "").strip().casefold() == "almacenamiento agencia"
    )
    if scope.get("type") == "container" and not scope.get("containers") and is_agency_storage:
        return {**scope, "type": "operation"}
    return scope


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
            scope = _normalize_legacy_expense_scope(values)
            values["alcance"] = scope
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
    # Repara de forma idempotente conciliaciones de borradores creados antes
    # de que las columnas persistidas se normalizaran igual que el importador.
    _refresh_discrepancies(operation_id)
    with engine.connect() as conn:
        rows = conn.execute(text("""
            SELECT l.*,d.nombre_original AS documento_origen,
                   EXISTS (SELECT 1 FROM dim_productos p WHERE UPPER(TRIM(p.sku))=UPPER(TRIM(l.sku)) OR UPPER(TRIM(p.codigo_femaco))=UPPER(TRIM(l.sku))) AS en_maestra
            FROM costeo_lineas l LEFT JOIN costeo_documentos d ON d.id=l.documento_id
            WHERE l.operacion_id=:op AND l.tipo_fuente IN ('PL','INVOICE') AND l.activa
            ORDER BY l.tipo_fuente,l.fila_origen,l.id
        """), {"op": operation_id}).fetchall()
        payments = [_rowdict(row) for row in conn.execute(text("SELECT monto_usd AS amount_usd,monto_clp AS amount_clp,tipo_cambio AS exchange_rate FROM costeo_pagos WHERE operacion_id=:op"), {"op": operation_id}).fetchall()]
        expenses = [_rowdict(row) for row in conn.execute(text("SELECT id,nombre AS name,categoria AS category,monto AS amount,porcentaje AS percentage,base_porcentaje AS percentage_base,moneda AS currency,tipo_cambio AS exchange_rate,alcance AS scope,incorporable AS capitalizable FROM costeo_gastos WHERE operacion_id=:op"), {"op": operation_id}).fetchall()]
        operation = conn.execute(text("SELECT * FROM costeo_operaciones WHERE id=:op"), {"op": operation_id}).fetchone()
        documents = conn.execute(text("SELECT id,tipo,nombre_original,cargado_en FROM costeo_documentos WHERE operacion_id=:op ORDER BY cargado_en"), {"op": operation_id}).fetchall()
        last_costs = conn.execute(text("""
            SELECT DISTINCT ON (r.sku) r.sku,r.costo_unitario_clp
            FROM costeo_resultados r JOIN costeo_versiones v ON v.id=r.version_id
            WHERE v.estado='DEFINITIVO' AND v.operacion_id<>:op
            ORDER BY r.sku,v.creado_en DESC
        """), {"op": operation_id}).fetchall()
    excluded = [_rowdict(row) for row in rows if not row.en_maestra]
    persisted = [_rowdict(row) for row in rows if row.en_maestra]
    if not any(row["tipo_fuente"] == "PL" for row in persisted):
        raise HTTPException(409, "No hay productos del Packing List asociados a la maestra FEMACO para costear")
    calculation_lines = prepare_calculation_lines(
        [row for row in persisted if row["tipo_fuente"] == "PL"],
        [row for row in persisted if row["tipo_fuente"] == "INVOICE"],
    )
    invalid = line_validation_issues(calculation_lines, "PL")
    if invalid:
        issue = invalid[0]
        context = [f"SKU {issue.get('sku') or 'sin SKU'}"]
        if issue.get("description"): context.append(issue["description"])
        if issue.get("container"): context.append(f"contenedor {issue['container']}")
        if issue.get("source_row"): context.append(f"fila {issue['source_row']}")
        if issue.get("document"): context.append(f"documento {issue['document']}")
        raise HTTPException(409, f"{', '.join(context)}: {issue['message']}. Vuelve a Cruce para corregirla.")
    invoice_lines = [normalize_costing_line(row) for row in persisted if row["tipo_fuente"] == "INVOICE"]
    invoice_total = sum(((line.get("total_value") or Decimal("0")) or
                         (line.get("unit_price") or Decimal("0")) * (line.get("quantity") or Decimal("0"))
                         for line in invoice_lines), Decimal("0"))
    payment_summary = payment_reconciliation(invoice_total, payments)
    rate = explicit_rate or payment_summary["effective_exchange_rate"]
    if not rate:
        raise HTTPException(409, "Falta un tipo de cambio efectivo o estimado")
    calculation = calculate_costs(calculation_lines, expenses, rate)
    previous = {row.sku: Decimal(str(row.costo_unitario_clp)) for row in last_costs}
    for result in calculation["results"]:
        last = previous.get(result["sku"])
        result["last_definitive_unit_cost_clp"] = last
        result["cost_variation_clp"] = result["final_unit_cost_clp"] - last if last is not None else None
        result["cost_variation_percentage"] = (result["final_unit_cost_clp"] - last) / last * Decimal("100") if last else None
    calculation.update({
        "excluded_lines": [{"sku": row.get("sku"), "description": row.get("descripcion_es") or row.get("descripcion_en"),
                            "source": row.get("tipo_fuente"), "source_row": row.get("fila_origen"),
                            "document": row.get("documento_origen"), "quantity": row.get("cantidad")}
                           for row in excluded],
        "operation": _rowdict(operation) if operation else {},
        "documents": [_rowdict(row) for row in documents],
        "payment_summary": payment_summary,
        "invoice_total_usd": invoice_total,
        "iva_total_clp": sum((item["total_clp"] for key, item in calculation["expenses"].items()
                              if "iva" in str(item.get("name") or key).lower()), Decimal("0")),
        "total_units": sum((row["quantity"] for row in calculation["results"]), Decimal("0")),
        "total_boxes": sum((row["boxes"] for row in calculation["results"]), Decimal("0")),
        "total_volume": sum((row["volume_total"] for row in calculation["results"]), Decimal("0")),
        "reconciliation_status": "CONCILIADO" if payment_summary["is_balanced"] and abs(calculation["pending_allocation_clp"]) <= Decimal("0.01") else "PENDIENTE_CONCILIACION",
    })
    return calculation


@router.post("/operations/{operation_id}/calculate")
def calculate_operation(operation_id: str, body: CalculateInput, _: dict = Depends(require_authenticated)):
    try:
        return _calculation_data(operation_id, body.exchange_rate)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def _validate_definitive_closure(calculation: dict, blocking_discrepancies: int) -> None:
    """Los pagos son información financiera auditable, no un bloqueo operativo."""
    if abs(Decimal(str(calculation["pending_allocation_clp"]))) > Decimal("0.01"):
        raise HTTPException(409, "Existen gastos incorporables pendientes de asignación")
    if blocking_discrepancies:
        raise HTTPException(409, f"Existen {blocking_discrepancies} discrepancias bloqueantes sin resolver")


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
            _validate_definitive_closure(calculation, int(blocking or 0))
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
        operation = conn.execute(text("SELECT metadata->>'fecha_recepcion_sugerida' AS fecha_recepcion_sugerida FROM costeo_operaciones WHERE id=:op"), {"op": operation_id}).fetchone()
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
    return {"version_id": version.id, "version": version.numero,
            "fecha_recepcion_sugerida": operation.fecha_recepcion_sugerida if operation else None,
            "lines": [_rowdict(row) for row in rows]}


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


def _build_operation_workbook(calculation: dict, details: dict) -> Workbook:
    wb = Workbook()
    ws = wb.active
    ws.title = "Resumen"
    operation = details["operation"]
    summary_rows = [
        ("Operación", operation["id"]), ("Proveedor", operation["proveedor"] or "No informado"),
        ("PI / referencia", ", ".join(operation.get("pi_referencias") or []) or operation.get("referencia")),
        ("Estado", operation["estado"]), ("Estado de conciliación", calculation["reconciliation_status"]),
        ("Fecha de operación", operation["creado_en"]), ("Valor de adquisición (USD)", calculation["invoice_total_usd"]),
        ("Tipo de cambio efectivo (CLP/USD)", calculation["exchange_rate"]),
        ("Valor de adquisición (CLP)", calculation["base_total_clp"]),
        ("Gastos incorporables (CLP)", calculation["incorporable_input_clp"]),
        ("Gastos no incorporables (CLP)", calculation["non_incorporable_total_clp"]),
        ("Costo final de importación (CLP)", calculation["total_cost_clp"]),
        ("Desembolso total (CLP)", calculation["total_disbursement_clp"]),
        ("Unidades", calculation["total_units"]), ("Cajas", calculation["total_boxes"]),
        ("Volumen total (m³)", calculation["total_volume"]),
        ("Diferencia de conciliación (CLP)", calculation["reconciliation_difference_clp"]),
    ]
    ws.append(["Resumen financiero de la importación", None])
    for label, value in summary_rows: ws.append([label, value])
    payments_sheet = wb.create_sheet("Pagos")
    payments_sheet.append(["Fecha", "Participación (%)", "Monto asignado (USD)", "Dólar base (CLP/USD)", "Factor de costeo", "Tipo de cambio (CLP/USD)", "Equivalente (CLP)", "Estimado", "Observaciones", "Documento de respaldo"])
    for row in details["payments"]:
        payments_sheet.append([row.get("fecha"), row.get("porcentaje"), row.get("monto_usd"), row.get("tipo_cambio_base"), row.get("factor_margen"), row.get("tipo_cambio"), row.get("monto_clp"), row.get("es_estimacion"), row.get("observaciones"), row.get("documento_id")])
    expenses_sheet = wb.create_sheet("Gastos")
    expenses_sheet.append(["Concepto", "Categoría", "Monto fijo", "Porcentaje (%)", "Base del porcentaje", "Moneda", "Tipo de cambio (CLP/USD)", "Documento de origen", "Distribución", "Alcance", "Incorporable", "Equivalente (CLP)", "Observaciones", "Documento de respaldo"])
    expense_calculation = calculation["expenses"]
    for row in details["expenses"]:
        item = expense_calculation.get(row["id"], {})
        expenses_sheet.append([row.get("nombre"), row.get("categoria"), row.get("monto"), row.get("porcentaje"), row.get("base_porcentaje"), row.get("moneda"), row.get("tipo_cambio"), (row.get("alcance") or {}).get("source_document"), (row.get("alcance") or {}).get("allocation_basis", "VOLUME"), _json(row.get("alcance") or {}), row.get("incorporable"), item.get("total_clp"), row.get("observaciones"), row.get("documento_id")])
    discrepancy_sheet = wb.create_sheet("Discrepancias")
    discrepancy_sheet.append(["SKU", "Tipo", "Bloqueante", "Resuelta", "Detalle"])
    for row in details["discrepancies"]: discrepancy_sheet.append([row.get("sku"), row.get("tipo"), row.get("bloqueante"), row.get("resuelta"), _json(row.get("detalle") or {})])
    result_sheet = wb.create_sheet("Costos por SKU")
    expense_entries = [(key, item) for key, item in calculation["expenses"].items() if item["capitalizable"]]
    headers = ["Código interno", "SKU", "Descripción", "Cantidad (un)", "Cajas", "Volumen total (m³)", "Volumen unitario (m³/un)", "Participación volumétrica (%)", "Precio original (USD/un)", "Adquisición total (USD)", "Tipo de cambio (CLP/USD)", "Costo base (CLP/un)", "Costo base total (CLP)"] + [f"{item['name']} asignado (CLP)" for _, item in expense_entries] + ["Gastos (CLP/un)", "Gastos por SKU (CLP)", "Costo final (CLP/un)", "Costo final por SKU (CLP)", "Último costo definitivo (CLP/un)", "Variación (CLP/un)", "Variación (%)"]
    result_sheet.append(headers)
    for result in calculation["results"]:
        result_sheet.append([result.get("internal_code"), result["sku"], result.get("description"), result["quantity"], result["boxes"], result["volume_total"], result["volume_unit"], result["volume_share"], result["unit_price_original_usd"], result["total_value_usd"], calculation["exchange_rate"], result["base_unit_cost_clp"], result["base_total_clp"], *[result["expense_allocations"].get(key, 0) for key, _ in expense_entries], result["expenses_unit_clp"], result["expenses_total_clp"], result["final_unit_cost_clp"], result["final_total_clp"], result.get("last_definitive_unit_cost_clp"), result.get("cost_variation_clp"), (result.get("cost_variation_percentage") / Decimal("100") if result.get("cost_variation_percentage") is not None else None)])
    for sheet in wb.worksheets:
        sheet.freeze_panes = "A2"
        sheet.auto_filter.ref = sheet.dimensions
        for cell in sheet[1]:
            cell.font = Font(bold=True, color="FFFFFF")
            cell.fill = PatternFill("solid", fgColor="365D13")
            cell.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
        for column in range(1, sheet.max_column + 1):
            values = [str(sheet.cell(row, column).value or "") for row in range(1, min(sheet.max_row, 100) + 1)]
            sheet.column_dimensions[get_column_letter(column)].width = min(max(max(map(len, values), default=8) + 2, 12), 36)
    for row in range(2, result_sheet.max_row + 1):
        result_sheet.cell(row, 8).number_format = "0.0000%"
        result_sheet.cell(row, result_sheet.max_column).number_format = "0.00%"
    ws.freeze_panes = None; ws.auto_filter.ref = None; ws.column_dimensions["A"].width = 38; ws.column_dimensions["B"].width = 28
    return wb


@router.get("/operations/{operation_id}/export.xlsx")
def export_operation(operation_id: str, _: dict = Depends(require_authenticated)):
    calculation = _calculation_data(operation_id)
    details = get_operation(operation_id, {})
    wb = _build_operation_workbook(calculation, details)
    stream = io.BytesIO(); wb.save(stream); stream.seek(0)
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", headers={"Content-Disposition": f'attachment; filename="costeo-{operation_id}.xlsx"'})


@router.get("/costs")
def current_costs(q: str | None = None, _: dict = Depends(require_authenticated)):
    with engine.connect() as conn:
        return _inventory_valuation_rows(conn, q)


def _costs_workbook(rows: list[dict]) -> Workbook:
    book = Workbook()
    sheet = book.active
    sheet.title = "Costos por SKU"
    columns = [
        ("SKU", "sku"), ("Producto", "nombre_producto"), ("Código FEMACO", "codigo_femaco"),
        ("Stock actual (un)", "cantidad_inventario"),
        ("Stock valorizado (un)", "cantidad_valorizada"),
        ("Stock pendiente de valorizar (un)", "cantidad_pendiente_valorizar"),
        ("Estado de valorización", "estado_valorizacion"),
        ("Fuente del costo", "fuente_costo"),
        ("Costo vigente unitario (CLP/un)", "costo_vigente"),
        ("Inventario a costo FEMACO (CLP)", "valor_inventario_costo"),
        ("Venta unitaria Maestra (CLP/un)", "precio_venta_unitario"),
        ("Inventario a valor de venta (CLP)", "valor_inventario_venta"),
        ("Margen potencial (CLP)", "margen_potencial_clp"),
        ("Margen potencial (% sobre venta)", "margen_potencial_pct"),
        ("Lotes activos", "lotes_activos"),
    ]
    sheet.append([label for label, _ in columns])
    text_fields = {"sku", "nombre_producto", "codigo_femaco", "estado_valorizacion", "fuente_costo"}
    for row in rows:
        sheet.append([row.get(key) if key in text_fields or row.get(key) is None
                      else Decimal(str(row[key])) for _, key in columns])
        for col, (_, key) in enumerate(columns, 1):
            cell = sheet.cell(sheet.max_row, col)
            if key in text_fields:
                cell.data_type = "s"  # Un SKU o nombre no debe interpretarse como fórmula.
            elif cell.value is not None:
                cell.number_format = '#,##0.00' if key.endswith("_pct") or "costo" in key or "precio" in key or "valor_inventario" in key or "margen_potencial_clp" == key else '#,##0'
    for cell in sheet[1]:
        cell.fill = PatternFill("solid", fgColor="2C3E27")
        cell.font = Font(color="FFFFFF", bold=True)
        cell.alignment = Alignment(wrap_text=True, vertical="center")
    sheet.row_dimensions[1].height = 32
    sheet.freeze_panes = "D2"
    sheet.auto_filter.ref = sheet.dimensions
    for col, width in enumerate((19, 48, 19, 19, 21, 29, 24, 25, 25, 29, 28, 29, 25, 28, 15), 1):
        sheet.column_dimensions[get_column_letter(col)].width = width
    return book


@router.get("/costs/export.xlsx")
def export_current_costs(_: dict = Depends(require_authenticated)):
    with engine.connect() as conn:
        rows = _inventory_valuation_rows(conn)
    book = _costs_workbook(rows)
    stream = io.BytesIO()
    book.save(stream)
    stream.seek(0)
    filename = f"Costos_por_SKU_{date.today().isoformat()}.xlsx"
    return StreamingResponse(stream, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                             headers={"Content-Disposition": f'attachment; filename="{filename}"'})


def _inventory_valuation_rows(conn, q: str | None = None) -> list[dict]:
    params = {"q": f"%{q}%"} if q else {}
    where = "WHERE (p.sku ILIKE :q OR p.codigo_femaco ILIKE :q OR p.nombre_producto ILIKE :q)" if q else ""
    rows = conn.execute(text(f"""
            SELECT p.sku,p.codigo_femaco,p.nombre_producto,COALESCE(p.stock_act,0) AS cantidad_inventario,
                   p.precio_venta_unitario,p.precio_venta_casepack,
                   COALESCE(SUM(l.cantidad_remanente),0) AS cantidad_lotes,
                   COALESCE(SUM(l.valor_remanente_clp),0) AS valor_lotes,
                   COUNT(l.id) FILTER (WHERE l.cantidad_remanente>0) AS lotes_activos,MAX(l.creado_en) AS actualizado_en,
                   (SELECT r.costo_unitario_clp FROM costeo_resultados r JOIN costeo_versiones v ON v.id=r.version_id WHERE (r.sku=p.sku OR r.sku=p.codigo_femaco) AND v.estado='DEFINITIVO' ORDER BY v.creado_en DESC LIMIT 1) AS ultimo_costo_compra
            FROM dim_productos p LEFT JOIN inventario_lotes_valorizados l ON (l.sku=p.sku OR l.sku=p.codigo_femaco) AND l.cantidad_remanente>0
            {where} GROUP BY p.sku,p.codigo_femaco,p.nombre_producto,p.stock_act,p.precio_venta_unitario,p.precio_venta_casepack ORDER BY p.sku
        """), params).fetchall()
    result = []
    for row in rows:
        item = _rowdict(row)
        item.update(inventory_valuation(
            item["cantidad_inventario"], item["cantidad_lotes"], item["valor_lotes"],
            item["ultimo_costo_compra"], item["precio_venta_unitario"],
        ))
        item["valor_inventario"] = item["valor_inventario_costo"]
        result.append(item)
    return result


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


@router.patch("/expense-catalog/{catalog_id}")
def update_expense_catalog(catalog_id: str, body: CatalogInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    user = payload.get("sub", "")
    with engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE costeo_gasto_catalogo
            SET nombre=:name,categoria=:category,activo=:active,configuracion=CAST(:config AS JSONB),actualizado_en=NOW()
            WHERE id=:id RETURNING id
        """), {"id": catalog_id, "name": body.nombre.strip(), "category": body.categoria, "active": body.activo, "config": _json(body.configuracion)}).fetchone()
        if not row:
            raise HTTPException(404, "Concepto de gasto no encontrado")
        _audit(conn, "CATALOGO_GASTO", catalog_id, "ACTUALIZAR", user, body.model_dump())
    return {"id": catalog_id}


@router.get("/expense-templates")
def list_expense_templates(include_inactive: bool = False, _: dict = Depends(require_authenticated)):
    where = "" if include_inactive else "WHERE activo"
    with engine.connect() as conn:
        rows = conn.execute(text(f"SELECT * FROM costeo_gasto_plantillas {where} ORDER BY nombre")).fetchall()
    return [_rowdict(row) for row in rows]


@router.post("/expense-templates")
def create_expense_template(body: ExpenseTemplateInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    template_id, user = _id("expense_template"), payload.get("sub", "")
    with engine.begin() as conn:
        conn.execute(text("""
            INSERT INTO costeo_gasto_plantillas(id,nombre,descripcion,items,activo,creado_por)
            VALUES (:id,:name,:description,CAST(:items AS JSONB),:active,:user)
        """), {"id": template_id, "name": body.nombre.strip(), "description": body.descripcion, "items": _json(body.items), "active": body.activo, "user": user})
        _audit(conn, "PLANTILLA_GASTO", template_id, "CREAR", user, body.model_dump())
    return {"id": template_id}


@router.patch("/expense-templates/{template_id}")
def update_expense_template(template_id: str, body: ExpenseTemplateInput, payload: dict = Depends(require_permission("can_manage_costeo"))):
    user = payload.get("sub", "")
    with engine.begin() as conn:
        row = conn.execute(text("""
            UPDATE costeo_gasto_plantillas
            SET nombre=:name,descripcion=:description,items=CAST(:items AS JSONB),activo=:active,actualizado_en=NOW()
            WHERE id=:id RETURNING id
        """), {"id": template_id, "name": body.nombre.strip(), "description": body.descripcion, "items": _json(body.items), "active": body.activo}).fetchone()
        if not row:
            raise HTTPException(404, "Plantilla de gastos no encontrada")
        _audit(conn, "PLANTILLA_GASTO", template_id, "ACTUALIZAR", user, body.model_dump())
    return {"id": template_id}

