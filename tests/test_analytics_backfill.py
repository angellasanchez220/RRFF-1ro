import unittest
import os
import tempfile
from pathlib import Path
from unittest.mock import patch
import pandas as pd
from src.loader import _upsert_analytics_rows, load_analytics_processed
from scripts.analytics_backfill import plan_backfill
from scripts.analytics_sync import sync_analytics

class AnalyticsBackfillTest(unittest.TestCase):
    def test_dry_run_resolves_duplicates_and_reports_periods(self):
        df=pd.DataFrame([
            {'periodo':'2026-01-01','sku':'1','tienda_id':'A','canal':'R','unidades':1},
            {'periodo':'2026-01-01','sku':'1','tienda_id':'A','canal':'R','unidades':2},
            {'periodo':'2026-02-01','sku':'2','tienda_id':'A','canal':'R','unidades':3},
        ])
        result=_upsert_analytics_rows(df,'analytics_sellout_mensual',None,dry_run=True)
        self.assertEqual(result['rows'],2)
        self.assertEqual(result['duplicates_resolved'],2)
        self.assertEqual(result['periods'],['2026-01-01','2026-02-01'])

    def test_apply_requires_explicit_isolated_database_guard(self):
        previous=os.environ.pop('ANALYTICS_ISOLATED_DB',None)
        try:
            with self.assertRaisesRegex(RuntimeError,'aislada'):
                plan_backfill(Path('.'),apply=True)
        finally:
            if previous is not None: os.environ['ANALYTICS_ISOLATED_DB']=previous

    def test_production_sync_requires_explicit_analytics_only_confirmation(self):
        with self.assertRaisesRegex(RuntimeError, 'ANALYTICS_ONLY'):
            sync_analytics(Path('.'), apply=True, confirmation=None,
                           engine_factory=lambda: self.fail('No debe conectar'))

    def test_operational_loader_only_upserts_available_analytics_files(self):
        with tempfile.TemporaryDirectory() as directory:
            processed = Path(directory)
            pd.DataFrame([{
                'periodo': '2026-01-01', 'sku': 'SKU1', 'tienda_id': 'T1',
                'canal': 'Retail', 'unidades': 2,
            }]).to_csv(processed / 'analytics_sellout_mensual.csv', sep=';', index=False)
            with patch('src.loader._upsert_analytics_rows', return_value={
                'rows': 1, 'table_rows_after': 1,
            }) as upsert:
                result = load_analytics_processed(object(), processed)
            self.assertEqual(result['analytics_sellout_mensual'], 1)
            self.assertEqual(result['analytics_sellin_mensual'], 0)
            self.assertEqual(result['analytics_inventario_tienda_mensual'], 0)
            upsert.assert_called_once()

if __name__=='__main__': unittest.main()
