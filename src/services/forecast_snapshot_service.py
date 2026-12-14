"""Versionado inmutable de cada corrida del forecast operativo."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import uuid

import pandas as pd
from sqlalchemy import text


def build_forecast_snapshot(df: pd.DataFrame, meses: list[tuple[int, int]]) -> list[dict]:
    """Convierte las columnas mensuales del planner a detalle normalizado."""
    rows: list[dict] = []
    if "sku" not in df:
        return rows
    for horizon, (month, year) in enumerate(meses, 1):
        label = f"{date(year, month, 1).strftime('%b').lower()}_{year}"
        # planner usa nombres españoles; strftime depende del locale del servidor.
        spanish = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")
        label = f"{spanish[month - 1]}_{year}"
        for metric, prefix in (("sell_out", "sellout"), ("sell_in", "sellin")):
            column = f"{prefix}_{label}"
            if column not in df:
                continue
            values = pd.to_numeric(df[column], errors="coerce")
            for sku, value in zip(df["sku"], values):
                rows.append({
                    "sku": str(sku).strip(),
                    "periodo_proyectado": date(year, month, 1),
                    "horizonte": horizon,
                    "metrica": metric,
                    "valor": None if pd.isna(value) else float(value),
                })
    return rows


def persist_forecast_version(engine, df: pd.DataFrame, meses: list[tuple[int, int]],
                             base_date: date, parameters: dict | None = None,
                             source: str = "planner") -> dict:
    """Guarda cabecera y detalle en una transacción, sin sobrescribir versiones."""
    version_id = str(uuid.uuid4())
    generated_at = datetime.now(timezone.utc)
    detail = build_forecast_snapshot(df, meses)
    header = {
        "version_id": version_id,
        "generated_at": generated_at,
        "base_date": base_date,
        "parameters": json.dumps(parameters or {}, ensure_ascii=False, default=str),
        "source": source,
    }
    with engine.begin() as conn:
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS forecast_versiones (
                version_id TEXT PRIMARY KEY,
                generated_at TIMESTAMPTZ NOT NULL,
                base_date DATE NOT NULL,
                parameters JSONB NOT NULL DEFAULT '{}'::jsonb,
                source TEXT NOT NULL
            )
        """))
        conn.execute(text("""
            CREATE TABLE IF NOT EXISTS forecast_version_detalle (
                version_id TEXT NOT NULL REFERENCES forecast_versiones(version_id) ON DELETE CASCADE,
                sku TEXT NOT NULL,
                periodo_proyectado DATE NOT NULL,
                horizonte INTEGER NOT NULL,
                metrica TEXT NOT NULL,
                valor NUMERIC,
                PRIMARY KEY (version_id, sku, periodo_proyectado, metrica)
            )
        """))
        conn.execute(text("""
            INSERT INTO forecast_versiones
                (version_id, generated_at, base_date, parameters, source)
            VALUES (:version_id, :generated_at, :base_date, CAST(:parameters AS JSONB), :source)
        """), header)
        if detail:
            conn.execute(text("""
                INSERT INTO forecast_version_detalle
                    (version_id, sku, periodo_proyectado, horizonte, metrica, valor)
                VALUES (:version_id, :sku, :periodo_proyectado, :horizonte, :metrica, :valor)
            """), [{"version_id": version_id, **row} for row in detail])
    return {"version_id": version_id, "generated_at": generated_at.isoformat(), "rows": len(detail)}
