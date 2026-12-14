"""Esquema versionado y persistencia de vistas de Analítica por usuario."""
from __future__ import annotations

from datetime import datetime, timezone
import json
import uuid

from sqlalchemy import text

SCHEMA_VERSION = 1
MAX_CARDS = 100
MAX_CONFIG_BYTES = 250_000
FORBIDDEN_DATA_KEYS = {"items", "rows", "dataset", "commercialData", "inventoryData", "records", "results"}


def validate_view_id(view_id: str) -> str:
    try:
        return str(uuid.UUID(str(view_id)))
    except (ValueError, TypeError, AttributeError) as error:
        raise ValueError("Identificador de vista inválido") from error


def _contains_embedded_data(value) -> bool:
    if isinstance(value, dict):
        return any(key in FORBIDDEN_DATA_KEYS or _contains_embedded_data(child) for key, child in value.items())
    if isinstance(value, list):
        return any(_contains_embedded_data(child) for child in value)
    return False


def validate_view_config(config: dict) -> dict:
    if not isinstance(config, dict):
        raise ValueError("La configuración debe ser un objeto")
    normalized = dict(config)
    normalized["schemaVersion"] = int(normalized.get("schemaVersion") or SCHEMA_VERSION)
    if normalized["schemaVersion"] > SCHEMA_VERSION:
        raise ValueError("La vista usa una versión de esquema más nueva")
    cards = normalized.get("cards", [])
    if not isinstance(cards, list) or len(cards) > MAX_CARDS:
        raise ValueError(f"La vista admite hasta {MAX_CARDS} tarjetas")
    ids = []
    for card in cards:
        if not isinstance(card, dict) or not card.get("instanceId") or not card.get("type"):
            raise ValueError("Cada tarjeta requiere instanceId y type")
        ids.append(str(card["instanceId"]))
    if len(ids) != len(set(ids)):
        raise ValueError("Los identificadores de instancia deben ser únicos")
    payload = json.dumps(normalized, ensure_ascii=False, separators=(",", ":"))
    if len(payload.encode("utf-8")) > MAX_CONFIG_BYTES:
        raise ValueError("La configuración excede el tamaño permitido")
    # Evita que una vista sea usada para almacenar resultados comerciales.
    if _contains_embedded_data(normalized):
        raise ValueError("La vista solo puede guardar referencias y preferencias, no datos comerciales")
    return normalized


class AnalyticsViewRepository:
    def __init__(self, engine):
        self.engine = engine

    def list(self, username: str):
        with self.engine.connect() as conn:
            rows = conn.execute(text("""
                SELECT id, nombre, descripcion, es_predeterminada, schema_version,
                       configuracion, creado_en, actualizado_en
                FROM analytics_vistas WHERE username=:username
                ORDER BY es_predeterminada DESC, actualizado_en DESC
            """), {"username": username}).mappings().all()
        return [dict(row) for row in rows]

    def create(self, username: str, name: str, description: str, config: dict):
        if not username.strip():
            raise ValueError("Usuario no autenticado")
        if not name.strip():
            raise ValueError("El nombre de la vista es obligatorio")
        normalized = validate_view_config(config)
        view_id = str(uuid.uuid4())
        with self.engine.begin() as conn:
            conn.execute(text("""
                INSERT INTO analytics_vistas
                    (id, username, nombre, descripcion, schema_version, configuracion)
                VALUES (:id, :username, :nombre, :descripcion, :version, CAST(:config AS JSONB))
            """), {"id": view_id, "username": username, "nombre": name.strip(),
                    "descripcion": description.strip(), "version": SCHEMA_VERSION,
                    "config": json.dumps(normalized, ensure_ascii=False)})
        return {"id": view_id, "schema_version": SCHEMA_VERSION}

    def update(self, username: str, view_id: str, name: str, description: str,
               config: dict, default: bool = False):
        view_id = validate_view_id(view_id)
        if not name.strip():
            raise ValueError("El nombre de la vista es obligatorio")
        normalized = validate_view_config(config)
        now = datetime.now(timezone.utc)
        with self.engine.begin() as conn:
            exists = conn.execute(text("SELECT 1 FROM analytics_vistas WHERE id=:id AND username=:username"),
                                  {"id": view_id, "username": username}).first()
            if not exists:
                return False
            if default:
                conn.execute(text("UPDATE analytics_vistas SET es_predeterminada=FALSE WHERE username=:username"),
                             {"username": username})
            conn.execute(text("""
                UPDATE analytics_vistas SET nombre=:nombre, descripcion=:descripcion,
                    schema_version=:version, configuracion=CAST(:config AS JSONB),
                    es_predeterminada=:default, actualizado_en=:now
                WHERE id=:id AND username=:username
            """), {"id": view_id, "username": username, "nombre": name.strip(),
                    "descripcion": description.strip(), "version": SCHEMA_VERSION,
                    "config": json.dumps(normalized, ensure_ascii=False), "default": default, "now": now})
        return True

    def delete(self, username: str, view_id: str):
        view_id = validate_view_id(view_id)
        with self.engine.begin() as conn:
            result = conn.execute(text("DELETE FROM analytics_vistas WHERE id=:id AND username=:username"),
                                  {"id": view_id, "username": username})
        return bool(result.rowcount)
