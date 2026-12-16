"""Motor financiero puro del módulo Costeo.

No accede a PostgreSQL ni al frontend. Todas las operaciones monetarias usan
Decimal para que importación, API, exportación y pruebas compartan exactamente
las mismas reglas.
"""
from __future__ import annotations

import io
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Iterable

from openpyxl import load_workbook


ZERO = Decimal("0")
MONEY = Decimal("0.01")
CALC = Decimal("0.00000001")


def decimal(value: Any, default: Decimal = ZERO) -> Decimal:
    if value is None or value == "":
        return default
    if isinstance(value, Decimal):
        return value
    if isinstance(value, bool):
        return default
    text = str(value).strip().replace("\u00a0", "")
    if not text:
        return default
    # Acepta 1.234,56 y 1,234.56, además de números ya tipados por openpyxl.
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        parts = text.split(",")
        text = "".join(parts) if len(parts[-1]) == 3 else text.replace(",", ".")
    text = re.sub(r"[^0-9.\-]", "", text)
    try:
        return Decimal(text)
    except Exception:
        return default


def normalize_header(value: Any) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch)).lower()
    return re.sub(r"[^a-z0-9]+", " ", text).strip()


ALIASES = {
    "sku": ("sku", "item no", "item number", "item", "codigo proveedor", "product code"),
    "description_en": ("description en", "english description", "description"),
    "description_es": ("description es", "spanish description", "descripcion"),
    "quantity": ("qty", "quantity", "cantidad", "unidades", "units"),
    "unit": ("unit", "unidad", "uom"),
    "boxes": ("ctn", "cartons", "cajas", "box qty"),
    "gross_weight": ("gross weight", "g w", "peso bruto"),
    "net_weight": ("net weight", "n w", "peso neto"),
    "volume_per_box": ("volume ctn", "cbm ctn", "m3 ctn", "volumen caja"),
    "volume_total": ("total volume", "volume total", "volume", "cbm", "m3", "volumen total"),
    "container": ("container no", "container", "contenedor"),
    "seal": ("seal no", "seal", "sello"),
    "unit_price": ("unit price", "price", "precio unitario", "usd unit"),
    "total_value": ("amount", "total value", "total price", "valor total", "importe"),
}


def _match_field(header: Any) -> str | None:
    normalized = normalize_header(header)
    if not normalized:
        return None
    for field, aliases in ALIASES.items():
        if any(normalized == alias or normalized.startswith(alias + " ") for alias in aliases):
            return field
    return None


def _merged_value(sheet, row: int, col: int):
    value = sheet.cell(row, col).value
    if value is not None:
        return value
    for area in sheet.merged_cells.ranges:
        if area.min_row <= row <= area.max_row and area.min_col <= col <= area.max_col:
            return sheet.cell(area.min_row, area.min_col).value
    return None


def _find_header_rows(sheet) -> list[tuple[int, dict[str, int]]]:
    found = []
    for row in range(1, min(sheet.max_row, 80) + 1):
        mapping: dict[str, int] = {}
        for col in range(1, min(sheet.max_column, 40) + 1):
            field = _match_field(sheet.cell(row, col).value)
            # Los documentos del proveedor usan dos columnas llamadas
            # "Description": inglés primero y español después.
            if field == "description_en" and field in mapping:
                field = "description_es"
            if field and field not in mapping:
                mapping[field] = col
        # En el PL real el volumen por caja no tiene encabezado propio y está
        # inmediatamente antes de la columna "Volume" (total de línea).
        total_volume_col = mapping.get("volume_total")
        if total_volume_col and total_volume_col > 1 and not sheet.cell(row, total_volume_col - 1).value:
            mapping["volume_per_box"] = total_volume_col - 1
        if "sku" in mapping and "quantity" in mapping and len(mapping) >= 4:
            found.append((row, mapping))
    return found


def inspect_workbook(content: bytes, filename: str, document_type: str) -> dict:
    """Detecta bloques comerciales sin sumar bloques detalle y consolidado."""
    formula_wb = load_workbook(io.BytesIO(content), data_only=False, read_only=False)
    value_wb = load_workbook(io.BytesIO(content), data_only=True, read_only=False)
    sheets = []
    for formula_sheet in formula_wb.worksheets:
        value_sheet = value_wb[formula_sheet.title]
        header_rows = _find_header_rows(formula_sheet)
        blocks = []
        for block_index, (header_row, mapping) in enumerate(header_rows):
            next_header = header_rows[block_index + 1][0] if block_index + 1 < len(header_rows) else formula_sheet.max_row + 1
            segments: list[list[dict]] = []
            lines: list[dict] = []
            empty_run = 0
            for row in range(header_row + 1, next_header):
                sku = _merged_value(value_sheet, row, mapping["sku"])
                qty = decimal(_merged_value(value_sheet, row, mapping["quantity"]))
                if not sku or qty <= 0:
                    empty_run += 1
                    if empty_run >= 2 and lines:
                        segments.append(lines)
                        lines = []
                    continue
                empty_run = 0
                line = {"source_row": row, "sku": str(sku).strip()}
                for field, col in mapping.items():
                    if field == "sku":
                        continue
                    raw = _merged_value(value_sheet, row, col)
                    if field in {"quantity", "boxes", "gross_weight", "net_weight", "volume_per_box", "volume_total", "unit_price", "total_value"}:
                        line[field] = decimal(raw)
                    else:
                        line[field] = str(raw).strip() if raw is not None else None
                if line.get("volume_total", ZERO) <= 0 and line.get("volume_per_box", ZERO) > 0 and line.get("boxes", ZERO) > 0:
                    line["volume_total"] = line["volume_per_box"] * line["boxes"]
                    line["volume_source"] = "calculated_box_volume"
                else:
                    line["volume_source"] = "document"
                if line.get("total_value", ZERO) <= 0 and line.get("unit_price", ZERO) > 0:
                    line["total_value"] = line["unit_price"] * qty
                lines.append(line)
            if lines:
                segments.append(lines)
            for segment_index, segment in enumerate(segments):
                lines = segment
                container_count = len({x.get("container") for x in lines if x.get("container")})
                block_kind = "detail" if container_count else ("consolidated" if segment_index else "detail")
                blocks.append({
                    "id": f"{formula_sheet.title}:{header_row}:{segment_index + 1}",
                    "sheet": formula_sheet.title,
                    "header_row": header_row,
                    "kind": block_kind,
                    "mapping": mapping,
                    "line_count": len(lines),
                    "container_count": container_count,
                    "quantity_total": sum((x["quantity"] for x in lines), ZERO),
                    "volume_total": sum((x.get("volume_total", ZERO) for x in lines), ZERO),
                    "lines": lines,
                })
        sheets.append({"name": formula_sheet.title, "blocks": blocks})
    return {"filename": filename, "document_type": document_type.upper(), "sheets": sheets}


def select_block(inspection: dict, block_id: str | None = None) -> dict:
    blocks = [block for sheet in inspection["sheets"] for block in sheet["blocks"]]
    if not blocks:
        raise ValueError("No se detectó un bloque de líneas comerciales")
    if block_id:
        for block in blocks:
            if block["id"] == block_id:
                return block
        raise ValueError("El bloque seleccionado no existe")
    details = [b for b in blocks if b["kind"] == "detail"]
    return max(details or blocks, key=lambda b: (b["container_count"], b["line_count"]))


def weighted_exchange_rate(payments: Iterable[dict]) -> Decimal | None:
    usd = ZERO
    clp = ZERO
    for payment in payments:
        amount_usd = decimal(payment.get("amount_usd"))
        amount_clp = decimal(payment.get("amount_clp"))
        rate = decimal(payment.get("exchange_rate"))
        if amount_usd <= 0:
            continue
        if amount_clp <= 0 and rate > 0:
            amount_clp = amount_usd * rate
        if amount_clp <= 0:
            continue
        usd += amount_usd
        clp += amount_clp
    return (clp / usd).quantize(CALC) if usd > 0 else None


def reconcile_documents(pl_lines: list[dict], invoice_lines: list[dict]) -> list[dict]:
    """Compara agregados por SKU sin joins many-to-many."""
    def aggregate(lines):
        result = defaultdict(lambda: {"quantity": ZERO, "total_value": ZERO, "volume_total": ZERO, "line_count": 0})
        for line in lines:
            sku = str(line.get("sku") or "").strip()
            if not sku:
                continue
            bucket = result[sku]
            bucket["quantity"] += decimal(line.get("quantity"))
            bucket["total_value"] += decimal(line.get("total_value"))
            bucket["volume_total"] += decimal(line.get("volume_total"))
            bucket["line_count"] += 1
        return result
    pl, inv = aggregate(pl_lines), aggregate(invoice_lines)
    discrepancies = []
    for sku in sorted(set(pl) | set(inv)):
        if sku not in pl:
            kind = "ONLY_INVOICE"
        elif sku not in inv:
            kind = "ONLY_PL"
        elif pl[sku]["quantity"] != inv[sku]["quantity"]:
            kind = "QUANTITY_MISMATCH"
        else:
            continue
        discrepancies.append({"sku": sku, "type": kind, "pl": dict(pl.get(sku, {})), "invoice": dict(inv.get(sku, {})), "blocking": True})
    return discrepancies


def _allocate_money(total: Decimal, weights: list[tuple[str, Decimal]]) -> dict[str, Decimal]:
    """Largest remainder a centavos: asigna exactamente el total redondeado."""
    total = decimal(total).quantize(MONEY, rounding=ROUND_HALF_UP)
    positive = [(key, weight) for key, weight in weights if weight > 0]
    denominator = sum((w for _, w in positive), ZERO)
    if total == 0:
        return {key: ZERO for key, _ in weights}
    if denominator <= 0:
        raise ValueError("No existe volumen elegible para distribuir el gasto")
    raw = {key: total * weight / denominator for key, weight in positive}
    allocated = {key: value.quantize(MONEY, rounding=ROUND_DOWN) for key, value in raw.items()}
    cents = int(((total - sum(allocated.values(), ZERO)) / MONEY).to_integral_value())
    order = sorted(positive, key=lambda pair: (raw[pair[0]] - allocated[pair[0]], pair[0]), reverse=True)
    for index in range(cents):
        allocated[order[index % len(order)][0]] += MONEY
    return {key: allocated.get(key, ZERO) for key, _ in weights}


def calculate_costs(lines: list[dict], expenses: list[dict], exchange_rate: Any) -> dict:
    """Calcula costos por línea y consolida por SKU usando volumen por alcance."""
    rate = decimal(exchange_rate)
    if rate <= 0:
        raise ValueError("El tipo de cambio efectivo debe ser mayor que cero")
    normalized = []
    for index, source in enumerate(lines):
        line = dict(source)
        line_id = str(line.get("id") or f"line-{index + 1}")
        qty = decimal(line.get("quantity"))
        volume = decimal(line.get("volume_total"))
        if volume <= 0:
            volume = decimal(line.get("volume_per_box")) * decimal(line.get("boxes"))
        if qty <= 0 or volume <= 0:
            raise ValueError(f"La línea {line_id} requiere cantidad y volumen válidos")
        total_usd = decimal(line.get("total_value"))
        if total_usd <= 0:
            total_usd = decimal(line.get("unit_price")) * qty
        base_clp = (total_usd * rate).quantize(CALC)
        normalized.append({**line, "id": line_id, "quantity": qty, "volume_total": volume, "base_total_clp": base_clp, "expense_allocations": {}})

    expense_totals = {}
    for position, expense in enumerate(expenses):
        expense_id = str(expense.get("id") or f"expense-{position + 1}")
        currency = str(expense.get("currency") or "CLP").upper()
        fixed = decimal(expense.get("amount"))
        percentage = decimal(expense.get("percentage"))
        base_amount = decimal(expense.get("percentage_base"))
        amount = fixed + (base_amount * percentage / Decimal("100"))
        expense_rate = decimal(expense.get("exchange_rate"), rate if currency == "USD" else Decimal("1"))
        total_clp = amount * (expense_rate if currency != "CLP" else Decimal("1"))
        if not expense.get("capitalizable", True):
            expense_totals[expense_id] = {"name": expense.get("name"), "total_clp": total_clp, "allocated_clp": ZERO, "capitalizable": False}
            continue
        scope = expense.get("scope") or {}
        containers = {str(x) for x in scope.get("containers", [])}
        skus = {str(x) for x in scope.get("skus", [])}
        line_ids = {str(x) for x in scope.get("line_ids", [])}
        eligible = [line for line in normalized if (not containers or str(line.get("container")) in containers) and (not skus or str(line.get("sku")) in skus) and (not line_ids or line["id"] in line_ids)]
        allocation = _allocate_money(total_clp, [(line["id"], line["volume_total"]) for line in eligible])
        for line in normalized:
            line["expense_allocations"][expense_id] = allocation.get(line["id"], ZERO)
        allocated_total = sum(allocation.values(), ZERO)
        expense_totals[expense_id] = {"name": expense.get("name"), "total_clp": total_clp.quantize(MONEY), "allocated_clp": allocated_total, "capitalizable": True}

    by_sku = defaultdict(lambda: {"quantity": ZERO, "boxes": ZERO, "volume_total": ZERO, "base_total_clp": ZERO, "expenses_total_clp": ZERO, "expense_allocations": defaultdict(Decimal)})
    total_volume = sum((line["volume_total"] for line in normalized), ZERO)
    for line in normalized:
        line_expenses = sum(line["expense_allocations"].values(), ZERO)
        line["expenses_total_clp"] = line_expenses
        line["final_total_clp"] = line["base_total_clp"] + line_expenses
        line["final_unit_cost_clp"] = line["final_total_clp"] / line["quantity"]
        bucket = by_sku[str(line.get("sku"))]
        for key in ("quantity", "boxes", "volume_total", "base_total_clp"):
            bucket[key] += decimal(line.get(key))
        bucket["expenses_total_clp"] += line_expenses
        for expense_id, amount in line["expense_allocations"].items():
            bucket["expense_allocations"][expense_id] += amount
    results = []
    for sku, bucket in sorted(by_sku.items()):
        total = bucket["base_total_clp"] + bucket["expenses_total_clp"]
        results.append({
            "sku": sku,
            **{k: v for k, v in bucket.items() if k != "expense_allocations"},
            "expense_allocations": dict(bucket["expense_allocations"]),
            "volume_share": bucket["volume_total"] / total_volume if total_volume else ZERO,
            "base_unit_cost_clp": bucket["base_total_clp"] / bucket["quantity"],
            "expenses_unit_clp": bucket["expenses_total_clp"] / bucket["quantity"],
            "final_total_clp": total,
            "final_unit_cost_clp": total / bucket["quantity"],
        })
    return {"exchange_rate": rate, "lines": normalized, "expenses": expense_totals, "results": results, "allocated_total_clp": sum((x["allocated_clp"] for x in expense_totals.values()), ZERO)}


@dataclass(frozen=True)
class FifoConsumption:
    consumed_quantity: Decimal
    consumed_cost: Decimal
    shortage: Decimal
    lots: tuple[dict, ...]


def consume_fifo(lots: Iterable[dict], quantity: Any) -> FifoConsumption:
    requested = decimal(quantity)
    if requested <= 0:
        raise ValueError("La cantidad a consumir debe ser mayor que cero")
    remaining = requested
    consumed_cost = ZERO
    movements = []
    ordered = sorted(lots, key=lambda x: (str(x.get("received_at") or ""), str(x.get("id") or "")))
    for lot in ordered:
        available = decimal(lot.get("remaining_quantity"))
        if available <= 0 or remaining <= 0:
            continue
        used = min(available, remaining)
        cost = used * decimal(lot.get("unit_cost"))
        movements.append({"lot_id": lot.get("id"), "quantity": used, "unit_cost": decimal(lot.get("unit_cost")), "cost": cost, "remaining_quantity": available - used})
        remaining -= used
        consumed_cost += cost
    return FifoConsumption(requested - remaining, consumed_cost, remaining, tuple(movements))
