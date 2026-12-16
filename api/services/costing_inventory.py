"""Operaciones transaccionales sobre lotes valorizados y snapshots."""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import text


def _id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex}"


def _d(value: Any) -> Decimal:
    return Decimal(str(value or 0))


def create_inventory_snapshot(conn, *, content: bytes, filename: str, rows: list[dict], user: str,
                              effective_date: date | None = None, source: str = "EXCEL",
                              scope: str = "FEMACO", partial: bool = False) -> dict:
    """Guarda una carga válida una sola vez y calcula su variación residual."""
    digest = hashlib.sha256(content).hexdigest()
    existing = conn.execute(text("SELECT id FROM inventario_snapshots WHERE sha256=:hash AND ambito=:scope"), {"hash": digest, "scope": scope}).fetchone()
    if existing:
        return {"id": existing.id, "duplicate": True, "reconciliations": 0}
    snapshot_id = _id("snap")
    effective = effective_date or date.today()
    conn.execute(text("""
        INSERT INTO inventario_snapshots(id,fecha_efectiva,fuente,nombre_archivo,sha256,es_parcial,ambito,creado_por)
        VALUES (:id,:date,:source,:filename,:hash,:partial,:scope,:user)
    """), {"id": snapshot_id, "date": effective, "source": source, "filename": filename, "hash": digest, "partial": partial, "scope": scope, "user": user})
    consolidated: dict[tuple[str, str], Decimal] = {}
    for row in rows:
        sku = str(row.get("sku") or "").strip()
        location = str(row.get("location") or "")
        if not sku:
            continue
        key = (sku, location)
        consolidated[key] = consolidated.get(key, Decimal("0")) + _d(row.get("quantity"))
    for (sku, location), quantity in consolidated.items():
        conn.execute(text("""
            INSERT INTO inventario_snapshot_detalle(id,snapshot_id,sku,codigo_femaco,ubicacion,cantidad)
            VALUES (:id,:snapshot,:sku,:code,:location,:quantity)
        """), {"id": _id("snapline"), "snapshot": snapshot_id, "sku": sku, "code": next((r.get("codigo_femaco") for r in rows if str(r.get("sku")) == sku), None), "location": location, "quantity": quantity})
    previous = conn.execute(text("""
        SELECT id,procesado_en FROM inventario_snapshots
        WHERE ambito=:scope AND id<>:id AND estado='VALIDO'
          AND (fecha_efectiva<:date OR (fecha_efectiva=:date AND procesado_en<(SELECT procesado_en FROM inventario_snapshots WHERE id=:id)))
        ORDER BY fecha_efectiva DESC,procesado_en DESC LIMIT 1
    """), {"scope": scope, "id": snapshot_id, "date": effective}).fetchone()
    reconciliation_count = 0
    if previous:
        previous_rows = conn.execute(text("SELECT sku,ubicacion,cantidad FROM inventario_snapshot_detalle WHERE snapshot_id=:id"), {"id": previous.id}).fetchall()
        previous_map = {(row.sku, row.ubicacion): _d(row.cantidad) for row in previous_rows}
        keys = set(consolidated) if partial else set(consolidated) | set(previous_map)
        for sku, location in sorted(keys):
            before, current = previous_map.get((sku, location), Decimal("0")), consolidated.get((sku, location), Decimal("0"))
            known = conn.execute(text("""
                SELECT COALESCE(SUM(CASE WHEN tipo IN ('RECEPCION','SALDO_INICIAL','MAQUILA_ENTRADA','AJUSTE_ENTRADA') THEN cantidad ELSE -cantidad END),0)
                FROM inventario_lote_movimientos
                WHERE sku=:sku AND creado_en>(SELECT procesado_en FROM inventario_snapshots WHERE id=:previous)
                  AND creado_en<=(SELECT procesado_en FROM inventario_snapshots WHERE id=:current)
            """), {"sku": sku, "previous": previous.id, "current": snapshot_id}).scalar()
            residual = current - before - _d(known)
            status = "CONCILIADO" if residual == 0 else ("SALIDA_INFERIDA_PENDIENTE" if residual < 0 else "INGRESO_SIN_ORIGEN")
            conn.execute(text("""
                INSERT INTO inventario_conciliaciones(id,snapshot_anterior_id,snapshot_actual_id,sku,ubicacion,stock_anterior,stock_actual,movimientos_netos_conocidos,diferencia_residual,estado,detalle)
                VALUES (:id,:previous,:current,:sku,:location,:before,:after,:known,:residual,:status,CAST(:detail AS JSONB))
            """), {"id": _id("recon"), "previous": previous.id, "current": snapshot_id, "sku": sku, "location": location, "before": before, "after": current, "known": known, "residual": residual, "status": status, "detail": json.dumps({"formula": "actual - anterior - movimientos_netos_conocidos"})})
            reconciliation_count += 1
    return {"id": snapshot_id, "duplicate": False, "reconciliations": reconciliation_count}


def receive_costed_inventory(conn, *, operation_id: str, version_id: str, receipt_id: str,
                             received_at: date, reference: str, packing_list_ref: str,
                             pi_ref: str, container: str, lines: list[dict], user: str) -> dict:
    existing = conn.execute(text("SELECT id FROM costeo_recepciones WHERE operacion_id=:op AND referencia_externa=:ref"), {"op": operation_id, "ref": reference}).fetchone()
    if existing:
        return {"id": existing.id, "duplicate": True, "lots": []}
    conn.execute(text("""
        INSERT INTO costeo_recepciones(id,operacion_id,version_id,fecha_recepcion,packing_list_ref,pi_ref,contenedor,referencia_externa,creado_por)
        VALUES (:id,:op,:version,:date,:pl,:pi,:container,:ref,:user)
    """), {"id": receipt_id, "op": operation_id, "version": version_id, "date": received_at, "pl": packing_list_ref, "pi": pi_ref, "container": container, "ref": reference, "user": user})
    lots = []
    for line in lines:
        sku, quantity = str(line["sku"]).strip(), _d(line["cantidad"])
        if quantity <= 0:
            raise ValueError(f"La recepción de {sku} debe ser mayor que cero")
        result = conn.execute(text("SELECT costo_unitario_clp,cantidad FROM costeo_resultados WHERE version_id=:version AND sku=:sku"), {"version": version_id, "sku": sku}).fetchone()
        if not result:
            raise ValueError(f"El SKU {sku} no pertenece a la versión de costeo")
        received = _d(conn.execute(text("""
            SELECT COALESCE(SUM(d.cantidad),0) FROM costeo_recepcion_detalle d
            JOIN costeo_recepciones r ON r.id=d.recepcion_id
            WHERE r.version_id=:version AND d.sku=:sku AND r.estado='CONFIRMADA'
        """), {"version": version_id, "sku": sku}).scalar())
        if received + quantity > _d(result.cantidad):
            raise ValueError(f"La recepción excede las unidades costeadas de {sku}")
        detail_id, lot_id = _id("receiptline"), _id("lot")
        unit_cost = _d(result.costo_unitario_clp)
        conn.execute(text("INSERT INTO costeo_recepcion_detalle(id,recepcion_id,sku,codigo_femaco,cantidad,costo_unitario_clp) VALUES (:id,:receipt,:sku,:code,:quantity,:cost)"), {"id": detail_id, "receipt": receipt_id, "sku": sku, "code": line.get("codigo_femaco"), "quantity": quantity, "cost": unit_cost})
        conn.execute(text("""
            INSERT INTO inventario_lotes_valorizados(id,sku,codigo_femaco,tipo_origen,origen_id,operacion_id,version_id,packing_list_ref,pi_ref,contenedor,fecha_recepcion,cantidad_original,cantidad_remanente,costo_unitario_clp,valor_inicial_clp,valor_remanente_clp)
            VALUES (:id,:sku,:code,'IMPORTACION',:origin,:op,:version,:pl,:pi,:container,:date,:quantity,:quantity,:cost,:value,:value)
        """), {"id": lot_id, "sku": sku, "code": line.get("codigo_femaco"), "origin": detail_id, "op": operation_id, "version": version_id, "pl": packing_list_ref, "pi": pi_ref, "container": container, "date": received_at, "quantity": quantity, "cost": unit_cost, "value": quantity * unit_cost})
        conn.execute(text("""
            INSERT INTO inventario_lote_movimientos(id,lote_id,sku,tipo,cantidad,costo_unitario_clp,costo_total_clp,referencia_tipo,referencia_id,idempotency_key,creado_por)
            VALUES (:id,:lot,:sku,'RECEPCION',:quantity,:cost,:value,'RECEPCION',:receipt,:key,:user)
        """), {"id": _id("movement"), "lot": lot_id, "sku": sku, "quantity": quantity, "cost": unit_cost, "value": quantity * unit_cost, "receipt": receipt_id, "key": f"receipt:{receipt_id}:{sku}", "user": user})
        lots.append(lot_id)
    return {"id": receipt_id, "duplicate": False, "lots": lots}


def consume_fifo_db(conn, *, sku: str, quantity: Decimal, reference_type: str,
                    reference_id: str, idempotency_key: str, user: str, movement_type: str = "SALIDA_FIFO") -> dict:
    previous = conn.execute(text("SELECT metadata FROM inventario_lote_movimientos WHERE idempotency_key=:key LIMIT 1"), {"key": idempotency_key}).fetchone()
    if previous:
        metadata = previous.metadata if isinstance(previous.metadata, dict) else json.loads(previous.metadata or "{}")
        return {**metadata, "duplicate": True}
    lots = conn.execute(text("""
        SELECT id,cantidad_remanente,costo_unitario_clp FROM inventario_lotes_valorizados
        WHERE sku=:sku AND cantidad_remanente>0 ORDER BY fecha_recepcion,id FOR UPDATE
    """), {"sku": sku}).fetchall()
    requested, remaining, cost, movements = _d(quantity), _d(quantity), Decimal("0"), []
    for lot in lots:
        if remaining <= 0:
            break
        used = min(_d(lot.cantidad_remanente), remaining)
        movement_cost = used * _d(lot.costo_unitario_clp)
        new_remaining = _d(lot.cantidad_remanente) - used
        conn.execute(text("""
            UPDATE inventario_lotes_valorizados SET cantidad_consumida=cantidad_consumida+:used,
                cantidad_remanente=:remaining,valor_remanente_clp=:remaining*costo_unitario_clp,
                estado=CASE WHEN :remaining=0 THEN 'AGOTADO' ELSE 'ACTIVO' END WHERE id=:id
        """), {"used": used, "remaining": new_remaining, "id": lot.id})
        move_id = _id("movement")
        metadata = {"requested": str(requested), "lot_id": lot.id}
        conn.execute(text("""
            INSERT INTO inventario_lote_movimientos(id,lote_id,sku,tipo,cantidad,costo_unitario_clp,costo_total_clp,referencia_tipo,referencia_id,idempotency_key,metadata,creado_por)
            VALUES (:id,:lot,:sku,:type,:quantity,:unit,:total,:ref_type,:ref_id,:key,CAST(:metadata AS JSONB),:user)
        """), {"id": move_id, "lot": lot.id, "sku": sku, "type": movement_type, "quantity": used, "unit": lot.costo_unitario_clp, "total": movement_cost, "ref_type": reference_type, "ref_id": reference_id, "key": f"{idempotency_key}:{lot.id}", "metadata": json.dumps(metadata), "user": user})
        movements.append({"movement_id": move_id, "lot_id": lot.id, "quantity": used, "cost": movement_cost})
        cost += movement_cost
        remaining -= used
    # Marcador único incluso cuando no hay lotes o se consumen varios.
    summary = {"sku": sku, "requested": str(requested), "consumed": str(requested - remaining), "shortage": str(remaining), "cost": str(cost), "movements": movements}
    conn.execute(text("""
        INSERT INTO inventario_lote_movimientos(id,lote_id,sku,tipo,cantidad,costo_total_clp,referencia_tipo,referencia_id,idempotency_key,metadata,creado_por)
        VALUES (:id,NULL,:sku,'RESUMEN_FIFO',0,:cost,:ref_type,:ref_id,:key,CAST(:metadata AS JSONB),:user)
    """), {"id": _id("movement"), "sku": sku, "cost": cost, "ref_type": reference_type, "ref_id": reference_id, "key": idempotency_key, "metadata": json.dumps(summary), "user": user})
    return {**summary, "duplicate": False}


def create_maquila_output_lot(conn, *, liquidation_id: int, sku: str, quantity: Decimal,
                              total_cost: Decimal, received_at: date, user: str,
                              source_detail: dict) -> dict:
    """Crea el lote destino una sola vez después de consumir los lotes origen."""
    existing = conn.execute(text("SELECT id,estado,detalle FROM costeo_transformaciones_maquila WHERE liquidacion_id=:id"), {"id": liquidation_id}).fetchone()
    if existing:
        return {"id": existing.id, "status": existing.estado, "duplicate": True}
    quantity, total_cost = _d(quantity), _d(total_cost)
    if quantity <= 0:
        raise ValueError("La producción efectiva debe ser mayor que cero")
    transformation_id = _id("transform")
    unit_cost = total_cost / quantity
    lot_id = _id("lot")
    detail = {**source_detail, "destination_lot_id": lot_id, "destination_unit_cost": str(unit_cost)}
    conn.execute(text("""
        INSERT INTO costeo_transformaciones_maquila(id,liquidacion_id,estado,costo_origen_clp,costo_materiales_clp,costo_adicional_clp,detalle)
        VALUES (:id,:liquidation,'VALORIZADA',:origin,:materials,:additional,CAST(:detail AS JSONB))
    """), {"id": transformation_id, "liquidation": liquidation_id, "origin": _d(source_detail.get("source_cost")), "materials": _d(source_detail.get("materials_cost")), "additional": _d(source_detail.get("additional_cost")), "detail": json.dumps(detail, default=str)})
    conn.execute(text("""
        INSERT INTO inventario_lotes_valorizados(id,sku,tipo_origen,origen_id,fecha_recepcion,cantidad_original,cantidad_remanente,costo_unitario_clp,valor_inicial_clp,valor_remanente_clp)
        VALUES (:id,:sku,'MAQUILA',:origin,:date,:quantity,:quantity,:unit,:total,:total)
    """), {"id": lot_id, "sku": sku, "origin": transformation_id, "date": received_at, "quantity": quantity, "unit": unit_cost, "total": total_cost})
    conn.execute(text("""
        INSERT INTO inventario_lote_movimientos(id,lote_id,sku,tipo,cantidad,costo_unitario_clp,costo_total_clp,referencia_tipo,referencia_id,idempotency_key,metadata,creado_por)
        VALUES (:id,:lot,:sku,'MAQUILA_ENTRADA',:quantity,:unit,:total,'LIQUIDACION_MAQUILA',:reference,:key,CAST(:metadata AS JSONB),:user)
    """), {"id": _id("movement"), "lot": lot_id, "sku": sku, "quantity": quantity, "unit": unit_cost, "total": total_cost, "reference": str(liquidation_id), "key": f"maquila-output:{liquidation_id}:{sku}", "metadata": json.dumps(detail, default=str), "user": user})
    return {"id": transformation_id, "lot_id": lot_id, "unit_cost": unit_cost, "status": "VALORIZADA", "duplicate": False}


def record_pending_maquila_valuation(conn, *, liquidation_id: int, source_cost: Decimal,
                                     materials_cost: Decimal, additional_cost: Decimal,
                                     detail: dict) -> dict:
    transformation_id = _id("transform")
    conn.execute(text("""
        INSERT INTO costeo_transformaciones_maquila(id,liquidacion_id,estado,costo_origen_clp,costo_materiales_clp,costo_adicional_clp,detalle)
        VALUES (:id,:liquidation,'PENDIENTE_VALORIZACION',:origin,:materials,:additional,CAST(:detail AS JSONB))
        ON CONFLICT (liquidacion_id) DO NOTHING
    """), {"id": transformation_id, "liquidation": liquidation_id, "origin": source_cost, "materials": materials_cost, "additional": additional_cost, "detail": json.dumps(detail, default=str)})
    return {"id": transformation_id, "status": "PENDIENTE_VALORIZACION"}

