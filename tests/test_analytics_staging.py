import os
import unittest
from unittest.mock import patch

from scripts.analytics_staging_guard import inspect_target
from scripts.analytics_schema_check import check_schema
from sqlalchemy import create_engine, text


class StagingGuardTests(unittest.TestCase):
    def test_accepts_explicit_staging_target(self):
        with patch.dict(os.environ, {"RRFF_ENV": "staging", "ANALYTICS_ISOLATED_DB": "1"}, clear=False):
            target = inspect_target("postgresql://rrff_staging:x@postgres/rrff_analytics_staging")
        self.assertEqual(target.database, "rrff_analytics_staging")

    def test_rejects_database_without_isolated_name(self):
        with patch.dict(os.environ, {"RRFF_ENV": "staging", "ANALYTICS_ISOLATED_DB": "1"}, clear=False):
            with self.assertRaises(RuntimeError):
                inspect_target("postgresql://user:x@localhost/RRFF_AS_db")

    def test_rejects_known_production_host(self):
        with patch.dict(os.environ, {"RRFF_ENV": "staging", "ANALYTICS_ISOLATED_DB": "1"}, clear=False):
            with self.assertRaises(RuntimeError):
                inspect_target("postgresql://user:x@217.71.200.221/rrff_staging")


class ReleaseSchemaTests(unittest.TestCase):
    def test_required_schema_passes_without_historical_fact_tables(self):
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            connection.execute(text("CREATE TABLE dim_productos (sku TEXT PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE planificacion_sop (sku TEXT PRIMARY KEY)"))
            connection.execute(text("CREATE TABLE usuarios (username TEXT PRIMARY KEY)"))
            connection.execute(text("""
                CREATE TABLE analytics_vistas (
                    id TEXT PRIMARY KEY, username TEXT, configuracion TEXT, schema_version INTEGER
                )
            """))
        report = check_schema(engine)
        self.assertTrue(report["ok"])
        self.assertFalse(report["optional"]["analytics_sellout_mensual"]["available"])
        engine.dispose()

if __name__ == "__main__":
    unittest.main()
