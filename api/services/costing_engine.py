"""Motor financiero puro del módulo Costeo.

No accede a PostgreSQL ni al frontend. Todas las operaciones monetarias usan
Decimal para que importación, API, exportación y pruebas compartan exactamente
las mismas reglas.
"""
from __future__ import annotations

import io
import ast
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass
from decimal import Decimal, ROUND_DOWN, ROUND_HALF_UP
from typing import Any, Iterable

from openpyxl import Workbook, load_workbook
from openpyxl.utils.cell import column_index_from_string, coordinate_from_string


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


def optional_decimal(value: Any, field: str | None = None) -> Decimal | None:
    """Convierte un dato documental sin convertir vacíos o errores en cero."""
    if value is None or value == "" or isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, (int, float)):
        return Decimal(str(value))
    raw = str(value).strip().replace("\u00a0", "").replace(" ", "")
    if not raw:
        return None
    text = raw
    if "," in text and "." in text:
        if text.rfind(",") > text.rfind("."):
            text = text.replace(".", "").replace(",", ".")
        else:
            text = text.replace(",", "")
    elif "," in text:
        # Cantidades enteras suelen usar coma como separador de miles. Para
        # pesos, volumen y precios se prioriza la coma decimal del documento.
        parts = text.split(",")
        integer_field = field in {"quantity", "boxes"}
        text = "".join(parts) if integer_field and len(parts) > 1 and all(len(x) == 3 for x in parts[1:]) else text.replace(",", ".")
    elif text.count(".") > 1:
        text = text.replace(".", "")
    text = re.sub(r"[^0-9.\-]", "", text)
    if not text or text in {"-", ".", "-."}:
        return None
    try:
        return Decimal(text)
    except Exception:
        return None


LINE_VALUE_ALIASES = {
    "sku": ("sku",),
    "description": ("description", "descripcion_es", "description_es", "descripcion_en", "description_en"),
    "quantity": ("quantity", "cantidad"),
    "boxes": ("boxes", "cajas"),
    "gross_weight": ("gross_weight", "peso_bruto"),
    "net_weight": ("net_weight", "peso_neto"),
    "volume_per_box": ("volume_per_box", "volumen_caja"),
    "volume_total": ("volume_total", "volumen_total"),
    "unit_price": ("unit_price", "precio_unitario"),
    "total_value": ("total_value", "valor_total"),
    "container": ("container", "contenedor"),
    "source_row": ("source_row", "fila_origen"),
    "sheet": ("sheet", "hoja"),
    "document": ("document", "documento_origen"),
    "document_id": ("document_id", "documento_id"),
}
LINE_NUMERIC_FIELDS = {
    "quantity", "boxes", "gross_weight", "net_weight", "volume_per_box",
    "volume_total", "unit_price", "total_value",
}
CORRECTION_NUMERIC_FIELDS = {
    "cantidad": "quantity", "cajas": "boxes", "peso_bruto": "gross_weight",
    "peso_neto": "net_weight", "volumen_caja": "volume_per_box",
    "volumen_total": "volume_total", "precio_unitario": "unit_price",
    "valor_total": "total_value",
}


def normalize_costing_line(source: dict) -> dict:
    """Normaliza una línea importada o persistida sin perder sus datos de auditoría.

    Los archivos usan nombres en inglés, mientras PostgreSQL conserva nombres en
    español. Esta función es la única frontera entre ambos formatos y también
    acepta borradores anteriores que solo tengan datos originales/corregidos.
    """
    line = dict(source)
    corrected = line.get("datos_corregidos") if isinstance(line.get("datos_corregidos"), dict) else {}
    original = line.get("datos_originales") if isinstance(line.get("datos_originales"), dict) else {}
    for canonical, aliases in LINE_VALUE_ALIASES.items():
        found = False
        value = None
        # Una corrección auditable es autoritativa incluso si explícitamente
        # dejó el campo vacío. Sin corrección, un NULL legado no debe tapar un
        # valor documental válido que ya existe en datos_originales.
        for alias in aliases:
            if alias in corrected:
                value = corrected[alias]
                found = True
                break
        if not found:
            for container in (line, original):
                for alias in aliases:
                    if alias in container and container[alias] not in (None, ""):
                        value = container[alias]
                        found = True
                        break
                if found:
                    break
        if canonical in LINE_NUMERIC_FIELDS:
            value = optional_decimal(value, canonical)
        line[canonical] = value
    return line


def normalize_line_correction(field: str, value: Any) -> Any:
    """Convierte correcciones numéricas de UI (coma o punto) a Decimal."""
    canonical = CORRECTION_NUMERIC_FIELDS.get(field)
    if not canonical:
        return value.strip() if isinstance(value, str) else value
    if value is None or value == "":
        return None
    parsed = optional_decimal(value, canonical)
    if parsed is None:
        raise ValueError(f"El valor de {field.replace('_', ' ')} no es un número válido")
    return parsed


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
    "boxes": ("ctn", "cartons", "cajas", "box qty", "pkg", "pkgs"),
    "gross_weight": ("gross weight", "g w", "peso bruto"),
    "net_weight": ("net weight", "n w", "peso neto"),
    "volume_per_box": ("volume ctn", "cbm ctn", "m3 ctn", "volumen caja"),
    "volume_total": ("total volume", "volume total", "volume", "cbm", "m3", "volumen total", "ttl cbm", "total cbm"),
    "container": ("container no", "container", "contenedor"),
    "seal": ("seal no", "seal", "sello"),
    "unit_price": ("unit price", "price", "precio unitario", "usd unit"),
    "total_value": ("amount", "total value", "total price", "valor total", "importe", "total"),
}


def _load_costing_workbooks(content: bytes, filename: str):
    """Lee XLSX o XLS antiguo sin modificar el documento comercial original."""
    if content.startswith(b"\xd0\xcf\x11\xe0") or filename.lower().endswith(".xls"):
        import xlrd

        source = xlrd.open_workbook(file_contents=content, formatting_info=True)
        workbook = Workbook()
        workbook.remove(workbook.active)
        for original in source.sheets():
            sheet = workbook.create_sheet(original.name)
            for row in range(original.nrows):
                for col in range(original.ncols):
                    cell = original.cell(row, col)
                    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK, xlrd.XL_CELL_ERROR):
                        continue
                    value = cell.value
                    if cell.ctype == xlrd.XL_CELL_DATE:
                        value = xlrd.xldate_as_datetime(value, source.datemode)
                    elif cell.ctype == xlrd.XL_CELL_NUMBER and value.is_integer():
                        value = int(value)
                    elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                        value = bool(value)
                    sheet.cell(row + 1, col + 1, value)
            for row_start, row_end, col_start, col_end in original.merged_cells:
                sheet.merge_cells(start_row=row_start + 1, end_row=row_end,
                                  start_column=col_start + 1, end_column=col_end)
        source.release_resources()
        # XLS guarda los resultados de las fórmulas. xlrd entrega esos valores
        # calculados; no inventamos ni intentamos reescribir fórmulas antiguas.
        return workbook, workbook
    return (load_workbook(io.BytesIO(content), data_only=False, read_only=False),
            load_workbook(io.BytesIO(content), data_only=True, read_only=False))


def _match_field(header: Any) -> str | None:
    normalized = normalize_header(header)
    if not normalized:
        return None
    # "Unit Price (USD)" no debe caer en el alias más corto "Unit".
    candidates = sorted(((alias, field) for field, aliases in ALIASES.items() for alias in aliases),
                        key=lambda pair: len(pair[0]), reverse=True)
    for alias, field in candidates:
        if normalized == alias or normalized.startswith(alias + " "):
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


def _merged_anchor(sheet, row: int, col: int) -> tuple[int, int]:
    for area in sheet.merged_cells.ranges:
        if area.min_row <= row <= area.max_row and area.min_col <= col <= area.max_col:
            return area.min_row, area.min_col
    return row, col


def _safe_formula_value(formula_sheet, value_sheet, row: int, col: int, seen=None):
    """Lee el valor guardado y evalúa aritmética simple si Excel no dejó caché."""
    row, col = _merged_anchor(formula_sheet, row, col)
    cached = value_sheet.cell(row, col).value
    formula = formula_sheet.cell(row, col).value
    if cached is not None:
        return cached, "cached_formula" if isinstance(formula, str) and formula.startswith("=") else "document"
    if not isinstance(formula, str) or not formula.startswith("="):
        return formula, "document" if formula is not None else "missing"
    seen = set(seen or ())
    coordinate = formula_sheet.cell(row, col).coordinate
    if coordinate in seen:
        return None, "formula_unresolved"
    seen.add(coordinate)
    expression = formula[1:].strip()

    def sum_range(match):
        start, end = match.group(1).replace("$", ""), match.group(2).replace("$", "")
        start_col, start_row = coordinate_from_string(start)
        end_col, end_row = coordinate_from_string(end)
        values = []
        for source_row in range(start_row, end_row + 1):
            for source_col in range(column_index_from_string(start_col), column_index_from_string(end_col) + 1):
                value, _ = _safe_formula_value(formula_sheet, value_sheet, source_row, source_col, seen)
                parsed = optional_decimal(value)
                if parsed is None:
                    return "INVALID"
                values.append(parsed)
        return str(sum(values, ZERO))

    expression = re.sub(r"(?i)SUM\(\$?([A-Z]+\$?\d+):\$?([A-Z]+\$?\d+)\)", sum_range, expression)

    def cell_reference(match):
        ref = match.group(0).replace("$", "")
        letters, source_row = coordinate_from_string(ref)
        value, _ = _safe_formula_value(formula_sheet, value_sheet, source_row, column_index_from_string(letters), seen)
        parsed = optional_decimal(value)
        return str(parsed) if parsed is not None else "INVALID"

    expression = re.sub(r"(?<![A-Z0-9_])\$?[A-Z]{1,3}\$?\d+", cell_reference, expression, flags=re.I)
    if "INVALID" in expression or not re.fullmatch(r"[0-9eE+\-*/(). ]+", expression):
        return None, "formula_unresolved"
    try:
        tree = ast.parse(expression, mode="eval")
        allowed = (ast.Expression, ast.BinOp, ast.UnaryOp, ast.Add, ast.Sub, ast.Mult, ast.Div,
                   ast.Pow, ast.USub, ast.UAdd, ast.Constant, ast.Load)
        if any(not isinstance(node, allowed) for node in ast.walk(tree)):
            return None, "formula_unresolved"
        return eval(compile(tree, "<excel-formula>", "eval"), {"__builtins__": {}}, {}), "calculated_formula"
    except Exception:
        return None, "formula_unresolved"


def line_validation_issues(lines: list[dict], document_type: str, filename: str = "") -> list[dict]:
    issues = []
    for source in lines:
        line = normalize_costing_line(source)
        missing = []
        if not str(line.get("sku") or "").strip():
            missing.append("SKU")
        quantity = optional_decimal(line.get("quantity"), "quantity")
        if quantity is None or quantity <= 0:
            missing.append("cantidad")
        if document_type.upper() == "PL":
            volume = optional_decimal(line.get("volume_total"), "volume_total")
            if volume is None or volume <= 0:
                missing.append("volumen total")
        elif document_type.upper() == "INVOICE":
            total = optional_decimal(line.get("total_value"), "total_value")
            price = optional_decimal(line.get("unit_price"), "unit_price")
            if (total is None or total <= 0) and (price is None or price <= 0):
                missing.append("precio unitario o valor total")
        if missing:
            issues.append({
                "sku": line.get("sku"),
                "description": line.get("description_es") or line.get("description_en"),
                "container": line.get("container"),
                "source_row": line.get("source_row") or line.get("fila_origen"),
                "sheet": line.get("sheet") or line.get("hoja"),
                "document": line.get("document") or line.get("documento_origen") or filename,
                "document_type": document_type.upper(),
                "fields": missing,
                "message": f"Faltan datos válidos: {', '.join(missing)}",
            })
    return issues


def _find_header_rows(sheet) -> list[tuple[int, dict[str, int]]]:
    found = []
    for row in range(1, min(sheet.max_row, 80) + 1):
        mapping: dict[str, int] = {}
        for col in range(1, min(sheet.max_column, 40) + 1):
            field = _match_field(sheet.cell(row, col).value)
            if field == "volume_total" and "volume_total" in mapping:
                # "cbm" seguido de "Total cbm": el primero es por caja.
                if normalize_header(sheet.cell(row, col).value).startswith(("total ", "ttl ")):
                    mapping["volume_per_box"] = mapping["volume_total"]
                    mapping["volume_total"] = col
                continue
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


def _extract_document_metadata(workbook) -> dict:
    labels = {
        "supplier": ("supplier", "proveedor", "vendor"),
        "pi": ("pi no", "pi number", "proforma invoice", "n pi"),
        "invoice": ("invoice no", "invoice number", "factura no", "n invoice"),
        "document_date": ("date", "fecha"),
    }
    metadata = {}
    for sheet in workbook.worksheets:
        if not metadata.get("supplier") and sheet.cell(1, 1).value:
            first = str(sheet.cell(1, 1).value).strip()
            if re.search(r"\b(?:LTD|LIMITED|CO\.|COMPANY|S\.A\.)\b", first, re.I):
                metadata["supplier"] = first
        for row in range(1, min(sheet.max_row, 35) + 1):
            for col in range(1, min(sheet.max_column, 20) + 1):
                raw = sheet.cell(row, col).value
                normalized = normalize_header(raw)
                if not normalized:
                    continue
                for field, aliases in labels.items():
                    if field in metadata or not any(normalized == alias or normalized.startswith(alias + " ") for alias in aliases):
                        continue
                    candidate = None
                    for next_col in range(col + 1, min(col + 4, sheet.max_column + 1)):
                        value = sheet.cell(row, next_col).value
                        if value not in (None, ""):
                            candidate = value
                            break
                    if candidate not in (None, ""):
                        metadata[field] = str(candidate).strip()
                if "invoice" not in metadata:
                    match = re.search(r"\bINVOICE\s*:\s*([A-Z0-9-]+)", str(raw), re.I)
                    if match:
                        metadata["invoice"] = match.group(1)
                if "document_date" not in metadata:
                    match = re.search(r"\b(\d{1,2}\s+[A-Z]{3}\s+20\d{2})\b", str(raw), re.I)
                    if match:
                        metadata["document_date"] = match.group(1)
    return metadata


# Estos encabezados identifican gastos añadidos al documento comercial. Las
# columnas de subtotal/costo unitario quedan fuera deliberadamente: volver a
# importarlas duplicaría importes ya recogidos de las líneas anteriores.
PROFILE_EXPENSE_HEADERS = {
    "PL": {
        "seguro": ("catalog_seguro_internacional", "Seguro internacional", "USD"),
        "flete internacional": ("catalog_flete_internacional", "Flete internacional", "USD"),
        "flete nacional": ("catalog_flete_nacional", "Flete nacional", "USD"),
        "segurointerno": ("catalog_seguro_carga", "Seguro interno", "USD"),
        "seguro interno": ("catalog_seguro_carga", "Seguro interno", "USD"),
    },
    "INVOICE": {
        "agencia": ("catalog_agencia_aduanas", "Agencia de aduanas", "CLP"),
        "gasto despacho": ("catalog_despacho", "Gastos de despacho", "CLP"),
        "almacen agencia": ("catalog_almacenamiento", "Almacenamiento agencia", "CLP"),
        "otros gastos": ("catalog_otros", "Otros gastos", "CLP"),
        "seguir carga": ("catalog_seguimiento_carga", "Seguimiento de carga", "CLP"),
    },
}

# Valores base de la hoja de costeo FEMACO 19CL09047D. Se proponen sólo si
# el concepto no tiene importe en los documentos de la operación actual.
FEMACO_REAL_PL_STANDARDS = (
    ("catalog_seguro_internacional", "Seguro internacional", Decimal("600"), None),
    ("catalog_flete_internacional", "Flete internacional", Decimal("5000"), None),
    ("catalog_flete_nacional", "Flete nacional", Decimal("400"), Decimal("380000")),
    ("catalog_seguro_carga", "Seguro interno", Decimal("300000") / Decimal("950"), Decimal("300000")),
)
FEMACO_REAL_INVOICE_STANDARDS = (
    ("catalog_agencia_aduanas", "Agencia de aduanas", Decimal("235980")),
    ("catalog_despacho", "Gastos de despacho", Decimal("194512.6050420168")),
    ("catalog_almacenamiento", "Almacenamiento agencia", Decimal("92625.21008403362")),
    ("catalog_otros", "Otros gastos", Decimal("65480.67226890757")),
    ("catalog_seguimiento_carga", "Seguimiento de carga", Decimal("114204")),
)

def _profile_exchange_hint(formula_sheet, value_sheet) -> dict | None:
    """Reconoce la terna dólar base, factor y dólar de costeo, sin fijar columnas."""
    for row in range(1, min(formula_sheet.max_row, 8) + 1):
        for col in range(1, min(formula_sheet.max_column - 1, 40) + 1):
            base, _ = _safe_formula_value(formula_sheet, value_sheet, row, col)
            factor, _ = _safe_formula_value(formula_sheet, value_sheet, row, col + 1)
            adjusted, _ = _safe_formula_value(formula_sheet, value_sheet, row, col + 2)
            base, factor, adjusted = optional_decimal(base), optional_decimal(factor), optional_decimal(adjusted)
            if (base is not None and base > 100 and factor == Decimal("1.05")
                    and adjusted is not None and abs(base * factor - adjusted) <= Decimal("0.01")):
                return {"base_rate": base, "factor": factor, "costing_rate": adjusted,
                        "source_sheet": formula_sheet.title,
                        "source_cells": [formula_sheet.cell(row, c).coordinate for c in (col, col + 1, col + 2)]}
    return None


def _profile_expense_hints(formula_sheet, value_sheet, document_type: str) -> list[dict]:
    """Lee únicamente importes documentales de una fila de gastos identificada."""
    aliases = PROFILE_EXPENSE_HEADERS.get(document_type.upper(), {})
    hints = []
    for header_row, mapping in _find_header_rows(formula_sheet):
        commercial_end = max(mapping.values())
        for col in range(commercial_end + 1, min(formula_sheet.max_column, 40) + 1):
            label = normalize_header(_merged_value(formula_sheet, header_row, col))
            definition = aliases.get(label)
            if not definition:
                continue
            amount_row = header_row - 1
            amount, value_source = _safe_formula_value(formula_sheet, value_sheet, amount_row, col)
            amount = optional_decimal(amount)
            if amount is None or amount <= 0:
                continue
            catalog_id, name, currency = definition
            raw = formula_sheet.cell(amount_row, col).value
            hint = {"catalogo_id": catalog_id, "nombre": name, "monto": amount,
                    "moneda": currency, "document_type": document_type.upper(),
                    "source_sheet": formula_sheet.title,
                    "source_cell": formula_sheet.cell(amount_row, col).coordinate,
                    "source_header_cell": formula_sheet.cell(header_row, col).coordinate,
                    "value_source": value_source, "original_formula": raw if isinstance(raw, str) and raw.startswith("=") else None,
                    "needs_review": False}
            if document_type.upper() == "PL" and hint["original_formula"]:
                # En el perfil FEMACO real, el PL expresa ciertos gastos en
                # USD después de dividir un CLP de origen por el dólar base.
                # Se conserva esa conversión y se aplica luego el 1,05 al
                # dólar de costeo, tal como solicitó la usuaria.
                match = re.fullmatch(r"=\s*([0-9]+(?:[.,][0-9]+)?)\s*/\s*\$?[A-Z]{1,3}\$?\d+\s*", raw, re.I)
                if match:
                    hint["monto_origen_clp"] = optional_decimal(match.group(1))
                elif label in {"flete nacional", "seguro interno", "segurointerno"}:
                    hint["needs_review"] = True
            hints.append(hint)
    return hints


def inspect_costing_profile(content: bytes, filename: str, document_type: str) -> dict:
    """Propone gastos y dólar de referencia sin modificar los Excel originales."""
    formulas, values = _load_costing_workbooks(content, filename)
    expenses = []
    exchange = None
    for sheet in formulas.worksheets:
        value_sheet = values[sheet.title]
        exchange = exchange or _profile_exchange_hint(sheet, value_sheet)
        expenses.extend({**hint, "filename": filename} for hint in _profile_expense_hints(sheet, value_sheet, document_type))
        if document_type.upper() == "INVOICE" and _sheet_role(sheet.title) in (None, "INVOICE"):
            for row in range(1, sheet.max_row + 1):
                for col in range(1, sheet.max_column):
                    label = normalize_header(_merged_value(sheet, row, col))
                    if label not in {"freight fee", "freight charge", "ocean freight", "freight insurance", "freight and insurance"}:
                        continue
                    candidates = []
                    for amount_col in range(col + 1, sheet.max_column + 1):
                        amount, source = _safe_formula_value(sheet, value_sheet, row, amount_col)
                        amount = optional_decimal(amount)
                        if amount is not None and amount > 0:
                            candidates.append((amount_col, amount, source))
                    if candidates:
                        amount_col, amount, source = candidates[-1]
                        includes_insurance = label in {"freight insurance", "freight and insurance"}
                        expenses.append({"catalogo_id": "catalog_flete_internacional",
                                         "nombre": "Flete y seguro internacional" if includes_insurance else "Flete internacional",
                                         "includes_insurance": includes_insurance, "monto": amount,
                                         "moneda": "USD", "document_type": "INVOICE",
                                         "allocation_basis": "VOLUME", "filename": filename,
                                         "source_sheet": sheet.title,
                                         "source_cell": sheet.cell(row, amount_col).coordinate,
                                         "value_source": source, "needs_review": False})
    if document_type.upper() == "PL":
        detected = {item["catalogo_id"] for item in expenses}
        for catalog_id, name, amount_usd, original_clp in FEMACO_REAL_PL_STANDARDS:
            if catalog_id in detected:
                continue
            # La hoja de referencia convirtió estos dos CLP a USD con 950.
            # El monto USD se multiplica por el dólar de cada operación.
            expenses.append({"catalogo_id": catalog_id, "nombre": name,
                             "monto": amount_usd, "moneda": "USD", "document_type": "PL", "filename": filename,
                             "standard": True, "needs_review": True,
                             "monto_origen_clp": original_clp})
    elif document_type.upper() == "INVOICE":
        detected = {item["catalogo_id"] for item in expenses}
        for catalog_id, name, amount in FEMACO_REAL_INVOICE_STANDARDS:
            if catalog_id not in detected:
                expenses.append({"catalogo_id": catalog_id, "nombre": name,
                                 "monto": amount, "moneda": "CLP",
                                 "document_type": "INVOICE", "filename": filename,
                                 "allocation_basis": "PURCHASE_VALUE", "standard": True,
                                 "needs_review": True})
    return {"filename": filename, "exchange_hint": exchange, "expenses": expenses}


def _sheet_role(title: str) -> str | None:
    name = normalize_header(title)
    if ("invoice" in name or "factura" in name) and ("packing" in name or "container" in name):
        return None
    if "invoice" in name or "factura" in name:
        return "INVOICE"
    if "packing" in name or "container" in name or "contenedor" in name:
        return "PL"
    return None


def _section_container(sheet, header_row: int) -> str | None:
    for row in range(header_row - 1, max(0, header_row - 4), -1):
        heading = str(sheet.cell(row, 1).value or "")
        match = re.search(r"\bCONTAINER\s+([A-Z]{4}\d{7})\b", heading, re.I)
        if match:
            return match.group(1).upper()
    return None


def _resolve_shared_mix_volume(lines: list[dict]) -> None:
    """Reparte un volumen compartido sólo si las otras líneas del mismo SKU
    demuestran el volumen unitario y su suma coincide con el total del pallet.
    """
    reference = defaultdict(list)
    groups = defaultdict(list)
    for line in lines:
        if line.get("mix_group"):
            groups[(line.get("container"), line["mix_group"])].append(line)
        elif line.get("sku") and line.get("quantity") and line.get("volume_total"):
            reference[line["sku"]].append(line["volume_total"] / line["quantity"])
    for members in groups.values():
        anchors = [line for line in members if line.get("volume_total") is not None and line["volume_total"] > 0]
        if len(anchors) != 1 or len(members) < 2:
            continue
        derived = []
        for line in members:
            rates = reference.get(line.get("sku"), [])
            if not rates or line.get("quantity") is None or any(abs(rate - rates[0]) > Decimal("0.00000001") for rate in rates):
                break
            derived.append(line["quantity"] * rates[0])
        if len(derived) != len(members) or abs(sum(derived, ZERO) - anchors[0]["volume_total"]) > Decimal("0.000001"):
            continue
        shared_total = anchors[0]["volume_total"]
        for line, volume in zip(members, derived):
            line["shared_volume_total"] = shared_total
            line["volume_total"] = volume
            line["volume_source"] = "derived_shared_package_volume"


def _summarize_block(block_id: str, sheet: str, header_row: int, kind: str,
                     mapping: dict, lines: list[dict], document_type: str,
                     filename: str) -> dict:
    return {"id": block_id, "sheet": sheet, "header_row": header_row,
            "kind": kind, "mapping": mapping, "line_count": len(lines),
            "container_count": len({line.get("container") for line in lines if line.get("container")}),
            "quantity_total": sum((line["quantity"] for line in lines if line.get("quantity") is not None), ZERO),
            "volume_total": sum((line["volume_total"] for line in lines if line.get("volume_total") is not None), ZERO),
            "validation_issues": line_validation_issues(lines, document_type, filename), "lines": lines}


def inspect_workbook(content: bytes, filename: str, document_type: str) -> dict:
    """Detecta bloques comerciales sin sumar bloques detalle y consolidado."""
    formula_wb, value_wb = _load_costing_workbooks(content, filename)
    sheets = []
    for formula_sheet in formula_wb.worksheets:
        value_sheet = value_wb[formula_sheet.title]
        role = _sheet_role(formula_sheet.title)
        if role and role != document_type.upper():
            sheets.append({"name": formula_sheet.title, "blocks": []})
            continue
        header_rows = _find_header_rows(formula_sheet)
        blocks = []
        for block_index, (header_row, mapping) in enumerate(header_rows):
            next_header = header_rows[block_index + 1][0] if block_index + 1 < len(header_rows) else formula_sheet.max_row + 1
            section_container = _section_container(formula_sheet, header_row)
            segments: list[list[dict]] = []
            lines: list[dict] = []
            empty_run = 0
            for row in range(header_row + 1, next_header):
                sku, _ = _safe_formula_value(formula_sheet, value_sheet, row, mapping["sku"])
                sku_text = str(sku or "").strip()
                sku_label = normalize_header(sku_text)
                if sku_label.startswith("container summary"):
                    break
                if sku_label.startswith(("total", "subtotal", "ocean freight", "currency", "packages", "measurement shown", "container ", "40hq ", "40gp ")):
                    continue
                if _merged_anchor(formula_sheet, row, mapping["sku"]) == _merged_anchor(formula_sheet, row, mapping["quantity"]):
                    continue
                probes = []
                for probe_field in ("quantity", "description_en", "description_es"):
                    if mapping.get(probe_field):
                        probe, _ = _safe_formula_value(formula_sheet, value_sheet, row, mapping[probe_field])
                        probes.append(probe)
                row_text = " ".join(normalize_header(formula_sheet.cell(row, col).value) for col in range(1, min(formula_sheet.max_column, 40) + 1))
                total_row = not sku and any(word in row_text.split() for word in ("total", "subtotal", "fob", "cif"))
                if (not sku and not any(value not in (None, "") for value in probes)) or total_row:
                    empty_run += 1
                    if empty_run >= 2 and lines:
                        segments.append(lines)
                        lines = []
                    continue
                empty_run = 0
                line = {"source_row": row, "sheet": formula_sheet.title, "document": filename,
                        "sku": str(sku).strip() if sku is not None else None, "source_cells": {}}
                mix = re.fullmatch(r"(.+?)\s*/\s*(MIX[- ]?\d+)\s*", sku_text, re.I)
                if mix:
                    line["sku_original"] = sku_text
                    line["sku"] = mix.group(1).strip()
                    line["mix_group"] = mix.group(2).upper().replace(" ", "-")
                for field, col in mapping.items():
                    if field == "sku":
                        continue
                    anchor_row, anchor_col = _merged_anchor(formula_sheet, row, col)
                    raw_formula = formula_sheet.cell(anchor_row, anchor_col).value
                    cached = value_sheet.cell(anchor_row, anchor_col).value
                    raw, value_source = _safe_formula_value(formula_sheet, value_sheet, row, col)
                    line["source_cells"][field] = {
                        "coordinate": formula_sheet.cell(anchor_row, anchor_col).coordinate,
                        "raw": raw_formula,
                        "cached": cached,
                        "value_source": value_source,
                    }
                    if field in {"quantity", "boxes", "gross_weight", "net_weight", "volume_per_box", "volume_total", "unit_price", "total_value"}:
                        line[field] = optional_decimal(raw, field)
                    else:
                        line[field] = str(raw).strip() if raw is not None else None
                if section_container and not line.get("container"):
                    line["container"] = section_container
                qty = line.get("quantity")
                volume = line.get("volume_total")
                per_box = line.get("volume_per_box")
                boxes = line.get("boxes")
                if (volume is None or volume <= 0) and per_box is not None and per_box > 0 and boxes is not None and boxes > 0:
                    line["volume_total"] = line["volume_per_box"] * line["boxes"]
                    line["volume_source"] = "calculated_box_volume"
                else:
                    line["volume_source"] = line["source_cells"].get("volume_total", {}).get("value_source", "document")
                total = line.get("total_value")
                price = line.get("unit_price")
                if (total is None or total <= 0) and price is not None and price > 0 and qty is not None and qty > 0:
                    line["total_value"] = line["unit_price"] * qty
                    line["total_value_source"] = "calculated_unit_price"
                lines.append(line)
            if lines:
                segments.append(lines)
            for segment_index, segment in enumerate(segments):
                lines = segment
                container_count = len({x.get("container") for x in lines if x.get("container")})
                block_kind = "detail" if container_count else ("consolidated" if segment_index else "detail")
                _resolve_shared_mix_volume(lines)
                blocks.append(_summarize_block(f"{formula_sheet.title}:{header_row}:{segment_index + 1}",
                                               formula_sheet.title, header_row, block_kind, mapping,
                                               lines, document_type, filename))
        container_blocks = [block for block in blocks if block["container_count"] == 1]
        if len(container_blocks) > 1 and len({block["lines"][0]["container"] for block in container_blocks}) == len(container_blocks):
            combined_lines = [line for block in container_blocks for line in block["lines"]]
            _resolve_shared_mix_volume(combined_lines)
            for index, block in enumerate(blocks):
                if block in container_blocks:
                    blocks[index] = _summarize_block(block["id"], block["sheet"], block["header_row"],
                                                     block["kind"], block["mapping"], block["lines"],
                                                     document_type, filename)
            blocks.append(_summarize_block(f"{formula_sheet.title}:all-containers", formula_sheet.title,
                                           container_blocks[0]["header_row"], "detail", container_blocks[0]["mapping"],
                                           combined_lines, document_type, filename))
        sheets.append({"name": formula_sheet.title, "blocks": blocks})
    return {"filename": filename, "document_type": document_type.upper(),
            "metadata": _extract_document_metadata(value_wb), "sheets": sheets}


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


def payment_reconciliation(invoice_total: Any, payments: Iterable[dict]) -> dict:
    """Resume pagos sin redondear el promedio ponderado ni ocultar diferencias."""
    invoice = decimal(invoice_total)
    normalized = list(payments)
    paid_usd = sum((decimal(row.get("amount_usd", row.get("monto_usd"))) for row in normalized), ZERO)
    paid_clp = ZERO
    for row in normalized:
        usd = decimal(row.get("amount_usd", row.get("monto_usd")))
        clp = decimal(row.get("amount_clp", row.get("monto_clp")))
        rate = decimal(row.get("exchange_rate", row.get("tipo_cambio")))
        paid_clp += clp if clp > 0 else usd * rate
    difference = invoice - paid_usd
    effective_rate = paid_clp / paid_usd if paid_usd > 0 else None
    return {
        "invoice_total_usd": invoice,
        "paid_total_usd": paid_usd,
        "paid_percentage": paid_usd / invoice * Decimal("100") if invoice > 0 else None,
        "pending_usd": max(difference, ZERO),
        "excess_usd": max(-difference, ZERO),
        "paid_total_clp": paid_clp,
        "effective_exchange_rate": effective_rate,
        "is_balanced": invoice > 0 and abs(difference) <= Decimal("0.01"),
    }


def inventory_valuation(stock: Any, lot_quantity: Any, lot_value: Any,
                        last_definitive_cost: Any, sale_unit_price: Any) -> dict:
    """Valoriza el stock vigente sin presentar como cero los costos desconocidos.

    Los lotes conservan prioridad. El último costeo definitivo sólo completa la
    porción del stock actual que todavía no tiene lote valorizado.
    """
    stock_qty = max(decimal(stock), ZERO)
    valued_lot_qty = max(decimal(lot_quantity), ZERO)
    valued_lot_total = max(decimal(lot_value), ZERO)
    last_cost = decimal(last_definitive_cost) if last_definitive_cost is not None else None
    sale_price = decimal(sale_unit_price) if sale_unit_price is not None else None
    pending_after_lots = max(stock_qty - valued_lot_qty, ZERO)
    fallback_qty = pending_after_lots if last_cost is not None and last_cost > 0 else ZERO
    valued_qty = min(valued_lot_qty, stock_qty) + fallback_qty
    cost_value = valued_lot_total + fallback_qty * last_cost if valued_qty > 0 else (ZERO if stock_qty == 0 else None)
    pending_cost_qty = max(stock_qty - valued_qty, ZERO)
    current_cost = cost_value / valued_qty if cost_value is not None and valued_qty > 0 else None
    sale_value = stock_qty * sale_price if sale_price is not None and sale_price > 0 else None
    fully_valued = stock_qty == 0 or pending_cost_qty == 0
    margin_value = sale_value - cost_value if sale_value is not None and cost_value is not None and fully_valued else None
    margin_pct = margin_value / sale_value * Decimal("100") if margin_value is not None and sale_value > 0 else None
    if stock_qty == 0:
        status = "SIN_INVENTARIO"
    elif pending_cost_qty > 0:
        status = "PARCIAL" if valued_qty > 0 else "SIN_COSTO"
    else:
        status = "COMPLETO"
    if valued_lot_qty > 0 and fallback_qty > 0:
        source = "LOTES_Y_ULTIMO_COSTO"
    elif valued_lot_qty > 0:
        source = "LOTES"
    elif fallback_qty > 0:
        source = "ULTIMO_COSTO_DEFINITIVO"
    else:
        source = "NO_DISPONIBLE"
    return {
        "cantidad_valorizada": valued_qty,
        "cantidad_pendiente_valorizar": pending_cost_qty,
        "valor_inventario_costo": cost_value,
        "valor_inventario_venta": sale_value,
        "costo_vigente": current_cost,
        "margen_potencial_clp": margin_value,
        "margen_potencial_pct": margin_pct,
        "estado_valorizacion": status,
        "fuente_costo": source,
    }


def reconcile_documents(pl_lines: list[dict], invoice_lines: list[dict]) -> list[dict]:
    """Compara agregados por SKU sin joins many-to-many."""
    def aggregate(lines):
        result = defaultdict(lambda: {"quantity": ZERO, "total_value": ZERO, "volume_total": ZERO, "line_count": 0})
        for source in lines:
            line = normalize_costing_line(source)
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


def prepare_calculation_lines(pl_lines: list[dict], invoice_lines: list[dict]) -> list[dict]:
    """Combina PL e Invoice por SKU usando exactamente los valores efectivos.

    Evita que SQL, la pantalla y el motor implementen normalizaciones distintas.
    El valor del Invoice se reparte proporcionalmente entre líneas repetidas del
    mismo SKU sin generar un join many-to-many.
    """
    packing = [normalize_costing_line(line) for line in pl_lines]
    invoices = [normalize_costing_line(line) for line in invoice_lines]
    pl_quantity = defaultdict(Decimal)
    invoice_value = defaultdict(Decimal)
    for line in packing:
        pl_quantity[str(line.get("sku") or "")] += line.get("quantity") or ZERO
    for line in invoices:
        sku = str(line.get("sku") or "")
        total = line.get("total_value") or ZERO
        if total <= 0:
            total = (line.get("unit_price") or ZERO) * (line.get("quantity") or ZERO)
        invoice_value[sku] += total
    prepared = []
    for line in packing:
        sku = str(line.get("sku") or "")
        quantity = line.get("quantity") or ZERO
        total_value = invoice_value[sku] * quantity / pl_quantity[sku] if pl_quantity[sku] > 0 else ZERO
        prepared.append({**line, "total_value": total_value})
    return prepared


def _allocate_money(total: Decimal, weights: list[tuple[str, Decimal]]) -> dict[str, Decimal]:
    """Largest remainder a centavos: asigna exactamente el total redondeado."""
    total = decimal(total).quantize(MONEY, rounding=ROUND_HALF_UP)
    positive = [(key, weight) for key, weight in weights if weight > 0]
    denominator = sum((w for _, w in positive), ZERO)
    if total == 0:
        return {key: ZERO for key, _ in weights}
    if denominator <= 0:
        raise ValueError("No existe una base elegible para distribuir el gasto")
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
        line = normalize_costing_line(source)
        line_id = str(line.get("id") or f"line-{index + 1}")
        qty = decimal(line.get("quantity"))
        volume = decimal(line.get("volume_total"))
        if volume <= 0:
            volume = decimal(line.get("volume_per_box")) * decimal(line.get("boxes"))
        if qty <= 0 or volume <= 0:
            missing = []
            if qty <= 0:
                missing.append("cantidad")
            if volume <= 0:
                missing.append("volumen total")
            context = [f"SKU {line.get('sku') or 'sin SKU'}"]
            if line.get("description") or line.get("descripcion_es"):
                context.append(str(line.get("description") or line.get("descripcion_es")))
            if line.get("container") or line.get("contenedor"):
                context.append(f"contenedor {line.get('container') or line.get('contenedor')}")
            if line.get("source_row") or line.get("fila_origen"):
                context.append(f"fila {line.get('source_row') or line.get('fila_origen')}")
            if line.get("document") or line.get("documento_origen"):
                context.append(f"documento {line.get('document') or line.get('documento_origen')}")
            raise ValueError(f"{', '.join(context)}: requiere {', '.join(missing)} válidos")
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
        if currency == "CLP":
            expense_rate = Decimal("1")
        else:
            expense_rate = decimal(expense.get("exchange_rate"), rate if currency == "USD" else ZERO)
            if expense_rate <= 0:
                raise ValueError(f"{expense.get('name') or expense_id}: falta un tipo de cambio válido para {currency}")
        total_clp = amount * expense_rate
        if not expense.get("capitalizable", True):
            expense_totals[expense_id] = {"name": expense.get("name"), "total_clp": total_clp, "allocated_clp": ZERO, "capitalizable": False,
                                          "source_document": (expense.get("scope") or {}).get("source_document")}
            continue
        scope = expense.get("scope") or {}
        containers = {str(x) for x in scope.get("containers", [])}
        skus = {str(x) for x in scope.get("skus", [])}
        line_ids = {str(x) for x in scope.get("line_ids", [])}
        document_ids = {str(x) for x in scope.get("document_ids", [])}
        eligible = [line for line in normalized if (not containers or str(line.get("container")) in containers) and (not skus or str(line.get("sku")) in skus) and (not line_ids or line["id"] in line_ids) and (not document_ids or str(line.get("document_id")) in document_ids)]
        allocation_basis = str(scope.get("allocation_basis") or "VOLUME").upper()
        if allocation_basis not in {"VOLUME", "PURCHASE_VALUE"}:
            raise ValueError(f"{expense.get('name') or expense_id}: base de distribución no válida")
        weight_field = "base_total_clp" if allocation_basis == "PURCHASE_VALUE" else "volume_total"
        allocation = _allocate_money(total_clp, [(line["id"], line[weight_field]) for line in eligible])
        for line in normalized:
            line["expense_allocations"][expense_id] = allocation.get(line["id"], ZERO)
        allocated_total = sum(allocation.values(), ZERO)
        expense_totals[expense_id] = {"name": expense.get("name"), "total_clp": total_clp.quantize(MONEY), "allocated_clp": allocated_total, "capitalizable": True,
                                      "allocation_basis": allocation_basis, "source_document": scope.get("source_document")}

    by_sku = defaultdict(lambda: {"quantity": ZERO, "boxes": ZERO, "volume_total": ZERO,
                                  "total_value_usd": ZERO, "base_total_clp": ZERO,
                                  "expenses_total_clp": ZERO, "expense_allocations": defaultdict(Decimal),
                                  "internal_code": None, "description": None})
    total_volume = sum((line["volume_total"] for line in normalized), ZERO)
    for line in normalized:
        line_expenses = sum(line["expense_allocations"].values(), ZERO)
        line["expenses_total_clp"] = line_expenses
        line["final_total_clp"] = line["base_total_clp"] + line_expenses
        line["final_unit_cost_clp"] = line["final_total_clp"] / line["quantity"]
        bucket = by_sku[str(line.get("sku"))]
        for key in ("quantity", "boxes", "volume_total", "base_total_clp"):
            bucket[key] += decimal(line.get(key))
        bucket["total_value_usd"] += decimal(line.get("total_value"))
        bucket["internal_code"] = bucket["internal_code"] or line.get("codigo_femaco")
        bucket["description"] = bucket["description"] or line.get("description") or line.get("descripcion_es")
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
            "volume_unit": bucket["volume_total"] / bucket["quantity"],
            "unit_price_original_usd": bucket["total_value_usd"] / bucket["quantity"],
            "base_unit_cost_clp": bucket["base_total_clp"] / bucket["quantity"],
            "expenses_unit_clp": bucket["expenses_total_clp"] / bucket["quantity"],
            "final_total_clp": total,
            "final_unit_cost_clp": total / bucket["quantity"],
        })
    base_total = sum((line["base_total_clp"] for line in normalized), ZERO)
    expenses_total = sum((x["allocated_clp"] for x in expense_totals.values()), ZERO)
    incorporable_input = sum((x["total_clp"] for x in expense_totals.values() if x["capitalizable"]), ZERO)
    non_incorporable = sum((x["total_clp"] for x in expense_totals.values() if not x["capitalizable"]), ZERO)
    return {"exchange_rate": rate, "lines": normalized, "expenses": expense_totals, "results": results,
            "base_total_clp": base_total, "allocated_total_clp": expenses_total,
            "incorporable_input_clp": incorporable_input,
            "non_incorporable_total_clp": non_incorporable,
            "pending_allocation_clp": incorporable_input - expenses_total,
            "total_cost_clp": base_total + expenses_total,
            "total_disbursement_clp": base_total + incorporable_input + non_incorporable,
            "reconciliation_difference_clp": base_total + incorporable_input - (base_total + expenses_total)}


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
