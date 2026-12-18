import unittest
import pandas as pd
from sqlalchemy import create_engine
from openpyxl import load_workbook
from io import BytesIO
from api.services.analytics_service import AnalyticsService, apply_filters, build_inventory_financial_kpis, compare_periods, pareto, ranking, resolve_fields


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

    def test_inventory_financial_cards_separate_cost_sale_and_store_value(self):
        result = build_inventory_financial_kpis(
            [{"stock": 100, "lot_quantity": 40, "lot_value": 8000, "last_cost": 250, "sale_price": 500}],
            [{"stock": 30, "sale_price": 500}, {"stock": 20, "sale_price": 500}],
        )
        self.assertEqual(result["femaco_cost_clp"]["value"], 23000)
        self.assertEqual(result["femaco_sale_clp"]["value"], 50000)
        self.assertEqual(result["stores_sale_clp"]["value"], 25000)
        self.assertFalse(result["femaco_cost_clp"]["partial"])

    def test_inventory_financial_cards_report_missing_prices_instead_of_zero(self):
        result = build_inventory_financial_kpis(
            [{"stock": 10, "lot_quantity": 0, "lot_value": 0, "last_cost": None, "sale_price": None}],
            [{"stock": 7, "sale_price": None}],
        )
        self.assertIsNone(result["femaco_cost_clp"]["value"])
        self.assertIsNone(result["femaco_sale_clp"]["value"])
        self.assertIsNone(result["stores_sale_clp"]["value"])
        self.assertEqual(result["stores_sale_clp"]["missing_price_units"], 7)


class AnalyticsHistoricalSourceTest(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine('sqlite:///:memory:')
        pd.DataFrame([
            {'sku':'SKU-1','codigo_femaco':'F-1','producto':'Producto 1','tienda_id':'10',
             'tienda':'Tienda Norte','zona':'Norte','canal':'Retail','periodo':'2026-10-01',
             'unidades':12,'venta_neta':120000},
            {'sku':'SKU-1','codigo_femaco':'F-1','producto':'Producto 1','tienda_id':'20',
             'tienda':'Tienda Sur','zona':'Sur','canal':'Retail','periodo':'2026-11-01',
             'unidades':8,'venta_neta':80000},
        ]).to_sql('analytics_sellout_mensual', self.engine, index=False)
        pd.DataFrame([
            {'sku':'SKU-1','nombre_producto':'Producto 1','total_4_sem_verificado':20,
             'stock_actual':5,'transito':0,'compra_sugerida':0}
        ]).to_sql('planificacion_sop', self.engine, index=False)
        pd.DataFrame([
            {'sku':'SKU-1','familia':'Familia 1','categoria':'Categoría 1',
             'subcategoria':'Subcategoría 1','formato':'CR','codigo_femaco':'F-1',
             'stock_act':100,'precio_venta_unitario':500}
        ]).to_sql('dim_productos', self.engine, index=False)
        pd.DataFrame(columns=['id','sku','cantidad_remanente','valor_remanente_clp','creado_en']).to_sql(
            'inventario_lotes_valorizados', self.engine, index=False)
        pd.DataFrame([{'id':'v1','estado':'DEFINITIVO','creado_en':'2026-11-30'}]).to_sql(
            'costeo_versiones', self.engine, index=False)
        pd.DataFrame([{'version_id':'v1','sku':'F-1','costo_unitario_clp':250}]).to_sql(
            'costeo_resultados', self.engine, index=False)
        pd.DataFrame([
            {'sku':'SKU-1','tienda':'Tienda Norte','periodo':'2026-10-01','stock_fisico':10,'valor_stock':1000},
            {'sku':'SKU-1','tienda':'Tienda Norte','periodo':'2026-11-01','stock_fisico':8,'valor_stock':800},
        ]).to_sql('analytics_inventario_tienda_mensual', self.engine, index=False)
        self.service = AnalyticsService(self.engine)

    def test_metadata_checks_rows_periods_and_store_dimension(self):
        metadata = self.service.metadata()
        source = metadata['sources']['sell_out_unidades']
        self.assertTrue(source['available'])
        self.assertTrue(source['store_dimension_available'])
        self.assertEqual(source['rows'], 2)
        self.assertEqual(source['distinct_stores'], 2)
        self.assertEqual(str(source['period_from']), '2026-10-01')
        self.assertEqual(str(source['period_to']), '2026-11-01')
        self.assertEqual(metadata['options']['tienda'], ['Tienda Norte', 'Tienda Sur'])
        self.assertEqual(len(metadata['data_version']), 16)

    def test_store_ranking_redirects_operational_sell_out_to_history(self):
        result = self.service.ranked('tienda', 'sell_out', {}, 10)
        self.assertEqual(result['requested_metric'], 'sell_out')
        self.assertEqual(result['metric'], 'sell_out_unidades')
        self.assertEqual([item['id'] for item in result['items']], ['Tienda Norte', 'Tienda Sur'])
        self.assertEqual([item['valor'] for item in result['items']], [12, 8])

    def test_store_filter_uses_same_identifier_returned_by_ranking(self):
        result = self.service.ranked('tienda', 'sell_out', {'tienda':['Tienda Sur']}, 10)
        self.assertEqual(len(result['items']), 1)
        self.assertEqual(result['items'][0]['id'], 'Tienda Sur')

    def test_existing_but_empty_table_is_not_reported_as_available(self):
        pd.DataFrame(columns=['periodo','sku','tienda','unidades','venta_neta']).to_sql(
            'analytics_sellout_mensual', self.engine, index=False, if_exists='replace')
        source = self.service.metadata()['sources']['sell_out_unidades']
        self.assertFalse(source['available'])
        self.assertIn('no contiene filas', source['reason'])

    def test_data_version_changes_when_historical_values_change(self):
        previous = self.service.metadata()['data_version']
        with self.engine.begin() as connection:
            connection.exec_driver_sql(
                "UPDATE analytics_sellout_mensual SET unidades = 99 WHERE tienda = 'Tienda Norte'")
        current = self.service.metadata()['data_version']
        self.assertNotEqual(previous, current)

    def test_executive_inventory_financial_uses_costeo_master_and_latest_store_snapshot(self):
        result = self.service._inventory_financial_kpis({})

        self.assertEqual(result['femaco_cost_clp']['value'], 25000)
        self.assertEqual(result['femaco_sale_clp']['value'], 50000)
        self.assertEqual(result['stores_sale_clp']['value'], 4000)
        self.assertEqual(result['stores_sale_clp']['period'], '2026-11-01')


if __name__ == '__main__':
    unittest.main()
