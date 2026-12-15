import unittest
import pandas as pd

from scripts.analytics_reconcile import compare_breakdowns, compare_frames


class AnalyticsReconcileTest(unittest.TestCase):
    def test_exact_match_passes_and_preserves_zero(self):
        source=pd.DataFrame([{'periodo':'2026-01-01','sku':'A','valor':0}])
        result=compare_frames(source,source.copy(),['periodo','sku'],['valor'])
        self.assertTrue(result['ok'])
        self.assertEqual(result['totals']['valor']['source'],0)

    def test_difference_and_extra_key_fail(self):
        source=pd.DataFrame([{'periodo':'2026-01-01','sku':'A','valor':10}])
        database=pd.DataFrame([{'periodo':'2026-01-01','sku':'A','valor':9},{'periodo':'2026-01-01','sku':'B','valor':1}])
        result=compare_frames(source,database,['periodo','sku'],['valor'])
        self.assertFalse(result['ok'])
        self.assertEqual(result['extra_keys_in_database'],1)

    def test_breakdown_detects_offsetting_differences(self):
        expected = pd.DataFrame({"sku": ["A", "B"], "unidades": [10, 20]})
        actual = pd.DataFrame({"sku": ["A", "B"], "unidades": [11, 19]})
        report = compare_breakdowns(expected, actual, ["sku"], ["unidades"])
        self.assertFalse(report["sku"]["ok"])
        self.assertEqual(report["sku"]["mismatch_count"], 2)


if __name__=='__main__': unittest.main()
