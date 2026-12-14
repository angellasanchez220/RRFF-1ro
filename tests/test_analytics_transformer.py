import tempfile
import unittest
from pathlib import Path
from src.analytics_transformer import transform_sellout, transform_sellin


class AnalyticsTransformerTest(unittest.TestCase):
    def test_sellout_preserves_store_and_money_without_duplicates(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'sellout_historico.csv'
            p.write_text('Fecha;SKU;Codigo_Femaco;Nombre_Producto;Local_ID;Local;Zona;Canal;Cantidad;Venta_Neta\n2026-01-02;1;A;Prod;10;Tienda;N;Retail;2;1.000,50\n2026-01-03;1;A;Prod;10;Tienda;N;Retail;3;2.000,50\n',encoding='utf-8-sig')
            df=transform_sellout(Path(d))
            self.assertEqual(len(df),1); self.assertEqual(df.iloc[0].unidades,5)
            self.assertEqual(df.iloc[0].venta_neta,3001)

    def test_sellin_keeps_confirmed_and_informed_units(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'sellin_historico.csv'
            p.write_text('Fecha_emision_OC;OC;SKU;Codigo_Femaco;Nombre_Producto;Local_ID;Local;Zona;Unidades_Informadas;Unidades_Confirmadas;Costo;Neto_OC;Monto_Neto;Estado OC\n2026-02-01;OC1;1;A;Prod;10;Tienda;N;8;7;100;700;700;Cerrada\n',encoding='utf-8-sig')
            df=transform_sellin(Path(d)); self.assertEqual(df.iloc[0].unidades,7)
            self.assertEqual(df.iloc[0].unidades_informadas,8)


if __name__=='__main__': unittest.main()
