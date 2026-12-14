import unittest
import pandas as pd
from src.loader import _upsert_analytics_rows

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

if __name__=='__main__': unittest.main()
