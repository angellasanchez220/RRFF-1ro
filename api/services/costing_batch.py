"""Lectura segura del ZIP de importaciones, sin extraer archivos al disco."""
from __future__ import annotations

import io
import re
import zipfile
from pathlib import PurePosixPath

from api.services.costing_engine import _load_costing_workbooks, normalize_header


MAX_BATCH_BYTES = 100 * 1024 * 1024
MAX_BATCH_FILES = 120
MAX_BATCH_UNCOMPRESSED = 300 * 1024 * 1024
MAX_BATCH_SHIPMENTS = 40
SHIPMENT_FOLDER = re.compile(r"^(?:\d{2})?CL[A-Z0-9-]{4,}$", re.I)


def _infer_excel_role(content: bytes, filename: str) -> str | None:
    try:
        workbook, _ = _load_costing_workbooks(content, filename)
        markers = set()
        for sheet in workbook.worksheets:
            title = normalize_header(sheet.title)
            if "invoice" in title or "factura" in title:
                markers.add("INVOICE")
            if "packing" in title or "container" in title or "contenedor" in title:
                markers.add("PL")
            for row in sheet.iter_rows(min_row=1, max_row=min(sheet.max_row, 30), values_only=True):
                labels = {normalize_header(value) for value in row if isinstance(value, str)}
                if any(label.startswith(("unit price", "precio unitario")) for label in labels) and any(label.startswith(("amount", "importe", "valor total")) for label in labels):
                    markers.add("INVOICE")
                if any(label.startswith(("cbm", "volumen total", "total volume")) for label in labels) and any(label.startswith(("cartons", "cajas", "ctn")) for label in labels):
                    markers.add("PL")
        workbook.close()
        return next(iter(markers)) if len(markers) == 1 else None
    except Exception:
        return None


def scan_costing_archive(content: bytes) -> list[dict]:
    if len(content) > MAX_BATCH_BYTES:
        raise ValueError("El ZIP supera el límite de 100 MB")
    shipments: dict[str, dict] = {}
    seen_paths = set()
    total_size = 0
    try:
        with zipfile.ZipFile(io.BytesIO(content)) as archive:
            members = [item for item in archive.infolist() if not item.is_dir()]
            if len(members) > MAX_BATCH_FILES:
                raise ValueError("El ZIP contiene demasiados archivos (máximo 120)")
            for item in members:
                path_text = item.filename.replace("\\", "/")
                path = PurePosixPath(path_text)
                if (path.is_absolute() or ".." in path.parts or path_text.startswith("/")
                        or re.match(r"^[A-Za-z]:", path_text)):
                    raise ValueError(f"Ruta insegura dentro del ZIP: {item.filename}")
                if item.filename in seen_paths:
                    raise ValueError(f"Archivo duplicado dentro del ZIP: {item.filename}")
                seen_paths.add(item.filename)
                total_size += item.file_size
                if total_size > MAX_BATCH_UNCOMPRESSED:
                    raise ValueError("El contenido descomprimido supera 300 MB")
                if item.file_size > 30 * 1024 * 1024:
                    raise ValueError(f"Un Excel supera 30 MB: {item.filename}")
                if path.name.startswith(".") or "__MACOSX" in path.parts:
                    continue
                folder_index = next((i for i, part in enumerate(path.parts[:-1])
                                     if SHIPMENT_FOLDER.fullmatch(part)), None)
                if folder_index is None:
                    continue
                reference = path.parts[folder_index].upper()
                shipment = shipments.setdefault(reference, {"reference": reference, "files": [], "errors": []})
                if path.suffix.lower() not in {".xlsx", ".xls"}:
                    continue
                name = path.stem.lower()
                role = "INVOICE" if re.search(r"invoice|factura|(^|[_\W])inv([_\W]|$)", name) else (
                    "PL" if re.search(r"packing|(^|[_\W])pl([_\W]|$)", name) else None)
                if role is None:
                    role = _infer_excel_role(archive.read(item), path.name)
                shipment["files"].append({"path": item.filename, "name": path.name,
                                          "role": role, "size": item.file_size})
            if not shipments:
                raise ValueError("No se encontraron carpetas de envío con formato CL… o 19CL…")
            if len(shipments) > MAX_BATCH_SHIPMENTS:
                raise ValueError("El ZIP supera el máximo de 40 envíos")
            # Verificar CRC durante la vista previa; ninguna entrada se extrae.
            for shipment in shipments.values():
                for item in shipment["files"]:
                    with archive.open(item["path"]) as source:
                        while source.read(1024 * 1024):
                            pass
    except (zipfile.BadZipFile, RuntimeError) as exc:
        raise ValueError(f"ZIP inválido o protegido: {exc}") from exc
    for shipment in shipments.values():
        files = shipment["files"]
        if len(files) != 2:
            shipment["errors"].append("Cada carpeta debe contener exactamente dos Excel: PL e Invoice")
        if [item["role"] for item in files].count("PL") != 1 or [item["role"] for item in files].count("INVOICE") != 1:
            shipment["errors"].append("No se pudo identificar un PL y un Invoice por sus nombres")
    return sorted(shipments.values(), key=lambda item: item["reference"])


def read_archive_member(content: bytes, member: str) -> bytes:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        return archive.read(member)
