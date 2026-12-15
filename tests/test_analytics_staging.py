import os
import unittest
from unittest.mock import patch

from scripts.analytics_staging_guard import inspect_target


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

if __name__ == "__main__":
    unittest.main()
