import unittest
from unittest.mock import patch

import pandas as pd

from src.services.maquila_service import (
    ajustar_formatos_contexto_familia,
    build_maquila_families,
    build_product_lookup_by_internal_code,
    is_discontinued,
)


class BuildMaquilaFamiliesTests(unittest.TestCase):
    def test_only_pack_and_mb_pack_are_reclassified_as_lineal_and_cr(self):
        members = [
            {
                "codigo_femaco": "PACK-BASE",
                "nombre_producto": "PACK CINTA DEMARCA",
                "formato_compra": "CR",
            },
            {
                "codigo_femaco": "PACK-MB",
                "nombre_producto": "MB PACK CINTA DEMARCA",
                "formato_compra": "MB",
            },
        ]

        adjusted = ajustar_formatos_contexto_familia(members)

        self.assertEqual(adjusted[0]["formato_compra"], "LINEAL")
        self.assertEqual(adjusted[1]["formato_compra"], "CR")
        self.assertEqual(members[0]["formato_compra"], "CR")  # no muta origen

    def test_pack_exception_requires_exactly_two_family_members(self):
        members = [
            {"nombre_producto": "PACK CINTA", "formato_compra": "CR"},
            {"nombre_producto": "MB PACK CINTA", "formato_compra": "MB"},
            {"nombre_producto": "CINTA SUELTA", "formato_compra": "LINEAL"},
        ]

        adjusted = ajustar_formatos_contexto_familia(members)

        self.assertEqual([m["formato_compra"] for m in adjusted], ["CR", "MB", "LINEAL"])

    def test_discontinued_status_normalization(self):
        self.assertTrue(is_discontinued("descontinuado"))
        self.assertTrue(is_discontinued(" INACTIVO "))
        self.assertFalse(is_discontinued("ACTIVO"))

    def test_lookup_ignores_empty_and_repeated_internal_codes(self):
        productos = pd.DataFrame([
            {"codigo_femaco": None, "sku": "SIN-COD-1", "stock_act": 9},
            {"codigo_femaco": "", "sku": "SIN-COD-2", "stock_act": 8},
            {
                "codigo_femaco": " cod-a ",
                "sku": "SKU-A",
                "nombre_producto": "Producto A",
                "stock_act": 10,
                "total_4_sem_verificado": 2,
            },
            {
                "codigo_femaco": "COD-A",
                "sku": "SKU-DUPLICADO",
                "nombre_producto": "No debe reemplazar al primero",
                "stock_act": 999,
                "total_4_sem_verificado": 999,
            },
        ])

        lookup = build_product_lookup_by_internal_code(
            productos,
            ritmo_col="total_4_sem_verificado",
        )

        self.assertEqual(set(lookup), {"COD-A"})
        self.assertEqual(lookup["COD-A"]["sku"], "SKU-A")
        self.assertEqual(lookup["COD-A"]["stock_act"], 10)
        self.assertEqual(lookup["COD-A"]["ritmo_mensual"], 2)

    @patch("src.services.maquila_service.pd.read_sql")
    def test_connected_families_include_all_members_and_total_stock(self, read_sql):
        read_sql.return_value = pd.DataFrame([
            {
                "familia_id": 1,
                "sku_maquilable": "FAM-ONE",
                "nombre_familia": "Tiras removibles",
                "sku_componente": "COD-A",
                "no_transformable": False,
            },
            {
                "familia_id": 1,
                "sku_maquilable": "FAM-ONE",
                "nombre_familia": "Tiras removibles",
                "sku_componente": "COD-B",
                "no_transformable": False,
            },
            {
                "familia_id": 2,
                "sku_maquilable": "FAM-TWO",
                "nombre_familia": "Tiras conectadas",
                "sku_componente": "COD-B",
                "no_transformable": False,
            },
            {
                "familia_id": 2,
                "sku_maquilable": "FAM-TWO",
                "nombre_familia": "Tiras conectadas",
                "sku_componente": "COD-C",
                "no_transformable": True,
            },
        ])
        lookup = {
            "COD-A": {"sku": "SKU-A", "nombre_producto": "Producto A", "stock_act": 10, "ritmo_mensual": 2},
            "COD-B": {"sku": "SKU-B", "nombre_producto": "Producto B", "stock_act": 20, "ritmo_mensual": 4},
            "COD-C": {"sku": "SKU-C", "nombre_producto": "Producto C", "stock_act": 5, "ritmo_mensual": 1},
        }

        result = build_maquila_families(object(), lookup)

        self.assertEqual(set(result), {"COD-A", "COD-B", "COD-C"})
        familia = result["COD-A"]
        self.assertEqual([m["codigo_femaco"] for m in familia["familia_skus"]], ["COD-A", "COD-B", "COD-C"])
        self.assertEqual([m["sku"] for m in familia["familia_skus"]], ["SKU-A", "SKU-B", "SKU-C"])
        self.assertEqual(familia["stock_bruto_familia"], 35)
        self.assertEqual(familia["cantidad_miembros"], 3)
        self.assertEqual(familia["familia_ids"], [1, 2])
        self.assertEqual(familia["nombres_familia"], ["Tiras conectadas", "Tiras removibles"])
        self.assertTrue(next(m for m in familia["familia_skus"] if m["codigo_femaco"] == "COD-C")["no_transformable"])

    @patch("src.services.maquila_service.pd.read_sql")
    def test_discontinued_member_uses_normal_family_rules(self, read_sql):
        read_sql.return_value = pd.DataFrame([
            {
                "familia_id": 1,
                "sku_maquilable": "FAM-ONE",
                "nombre_familia": "Familia activa",
                "sku_componente": "COD-A",
                "no_transformable": False,
            },
            {
                "familia_id": 1,
                "sku_maquilable": "FAM-ONE",
                "nombre_familia": "Familia activa",
                "sku_componente": "COD-B",
                "no_transformable": False,
            },
        ])
        lookup = {
            "COD-A": {"sku": "SKU-A", "stock_act": 10, "estado": "ACTIVO"},
            "COD-B": {"sku": "SKU-B", "stock_act": 90, "estado": "DESCONTINUADO"},
        }

        result = build_maquila_families(object(), lookup)

        self.assertEqual(result["COD-A"]["stock_bruto_familia"], 100)
        member_b = next(
            member for member in result["COD-A"]["familia_skus"]
            if member["codigo_femaco"] == "COD-B"
        )
        self.assertTrue(member_b["descontinuado"])
        self.assertIn(
            "COD-B",
            [member["codigo_femaco"] for member in result["COD-A"]["reemplazos_validos"]],
        )


if __name__ == "__main__":
    unittest.main()
