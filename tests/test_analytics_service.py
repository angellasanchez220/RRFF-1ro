import unittest
import pandas as pd
from api.services.analytics_service import apply_filters, pareto, ranking, resolve_fields


ROWS = [
    {"id": "A", "descripcion": "A", "valor": 24},
    {"id": "B", "descripcion": "B", "valor": 16},
    {"id": "C", "descripcion": "C", "valor": 12},
    {"id": "D", "descripcion": "D", "valor": 48},
]


class AnalyticsRulesTest(unittest.TestCase):
    def test_pareto_includes_element_that_crosses_threshold(self):
        result = pareto(ROWS, 50)
        self.assertEqual(result["elementos_incluidos"], 2)
        self.assertEqual(result["alcanzado_pct"], 72)

    def test_ranking_share_uses_complete_universe_before_top_n(self):
        result = ranking(ROWS, limit=1)
        self.assertEqual(result[0]["id"], "D")
        self.assertEqual(result[0]["participacion_pct"], 48)

    def test_bottom_and_zero_total_are_explicit(self):
        self.assertEqual(ranking(ROWS, limit=2, bottom=True)[0]["id"], "C")
        self.assertIsNone(ranking([{"id":"X", "descripcion":"X", "valor":0}], 1)[0]["participacion_pct"])

    def test_filters_only_apply_to_compatible_real_columns(self):
        df = pd.DataFrame([{"sku":"1", "familia":"A"}, {"sku":"2", "familia":"B"}])
        fields = resolve_fields(df.columns)
        result = apply_filters(df, {"familia":["A"], "formato":["CR"]}, fields)
        self.assertEqual(result["sku"].tolist(), ["1"])


if __name__ == '__main__':
    unittest.main()
