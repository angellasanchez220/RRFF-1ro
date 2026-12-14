import unittest
import pandas as pd
from openpyxl import load_workbook
from io import BytesIO
from api.services.analytics_service import AnalyticsService, apply_filters, compare_periods, pareto, ranking, resolve_fields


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

    def test_temporal_comparison_handles_zero_and_missing(self):
        self.assertEqual(compare_periods(120,100)['variacion_pct'],20)
        self.assertEqual(compare_periods(5,0)['status'],'base_cero')
        self.assertEqual(compare_periods(None,5)['status'],'datos_incompletos')

    def test_xlsx_export_keeps_numbers_and_metadata(self):
        service=object.__new__(AnalyticsService)
        service.ranked=lambda *args,**kwargs:{'items':[{'id':'A','valor':1250.5}], 'source':{'source':'fact'}}
        data=service.export_xlsx('sell_out_clp','producto',{},'ranking')
        wb=load_workbook(BytesIO(data.read()),data_only=True)
        self.assertEqual(wb['Datos']['B2'].value,1250.5)
        self.assertEqual(wb['Metadata']['A2'].value,'Métrica')

    def test_fact_filters_apply_family_store_and_period_together(self):
        df=pd.DataFrame([{'sku':'1','familia':'CR','tienda':'A','periodo':'2026-01-01'},
                         {'sku':'2','familia':'Lineal','tienda':'A','periodo':'2026-01-01'}])
        result=AnalyticsService._filter_fact(df,{'familia':['CR'],'tienda':['A'],'desde':'2026-01-01'})
        self.assertEqual(result.sku.tolist(),['1'])


if __name__ == '__main__':
    unittest.main()
