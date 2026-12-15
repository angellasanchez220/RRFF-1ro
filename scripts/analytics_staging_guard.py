"""Barrera reutilizable para escrituras de Analítica en bases aisladas.

La variable de entorno no basta: también se comprueba el nombre de la base y
una marca creada dentro del PostgreSQL de staging.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

from sqlalchemy import text
from sqlalchemy.engine import Engine, make_url


EXPECTED_ENVIRONMENTS = {"staging", "testing", "test", "local-isolated"}
SAFE_DATABASE_MARKERS = ("staging", "testing", "test", "sandbox", "isolated")
BLOCKED_HOST_MARKERS = ("217.71.200.221", "render.com", "renderusercontent.com")
DEFAULT_MARKER = "RRFF_ANALYTICS_STAGING_V1"


@dataclass(frozen=True)
class StagingTarget:
    environment: str
    host: str
    port: int | None
    database: str
    username: str


def inspect_target(database_url: str | None = None) -> StagingTarget:
    environment = os.getenv("RRFF_ENV", "").strip().lower()
    if environment not in EXPECTED_ENVIRONMENTS:
        raise RuntimeError("La base aislada exige RRFF_ENV=staging/testing/local-isolated")
    if os.getenv("ANALYTICS_ISOLATED_DB") != "1":
        raise RuntimeError("ANALYTICS_ISOLATED_DB=1 es obligatorio para escribir")

    raw_url = database_url or os.getenv("DATABASE_URL", "")
    if not raw_url:
        raise RuntimeError("DATABASE_URL es obligatorio para validar el destino")
    url = make_url(raw_url)
    host = (url.host or "").lower()
    database = (url.database or "").lower()
    if any(marker in host for marker in BLOCKED_HOST_MARKERS):
        raise RuntimeError("El host coincide con un destino productivo bloqueado")
    if not any(marker in database for marker in SAFE_DATABASE_MARKERS):
        raise RuntimeError("El nombre de base debe contener staging/test/sandbox/isolated")
    return StagingTarget(environment, host, url.port, database, url.username or "")


def verify_database_marker(engine: Engine, expected_marker: str | None = None) -> StagingTarget:
    target = inspect_target(str(engine.url))
    marker = expected_marker or os.getenv("ANALYTICS_STAGING_MARKER", DEFAULT_MARKER)
    with engine.connect() as connection:
        row = connection.execute(text("""
            SELECT environment, marker, current_database()
            FROM staging_control.environment_guard
            WHERE singleton = TRUE
        """)).mappings().one()
    if row["environment"] != "staging" or row["marker"] != marker:
        raise RuntimeError("La marca interna de staging no coincide")
    if str(row["current_database"]).lower() != target.database:
        raise RuntimeError("La marca fue leída desde una base distinta a la esperada")
    return target


def require_isolated_database(engine: Engine) -> StagingTarget:
    """Falla antes de una escritura si el destino no acredita aislamiento."""
    return verify_database_marker(engine)

