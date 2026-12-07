import io
import unittest

import pandas as pd

from api.routes.maquila import _build_maquila_template, _parse_maquila_excel


class MaquilaExcelTests(unittest.TestCase):
    def test_downloaded_template_can_be_uploaded(self):
        template = _build_maquila_template()

        groups = _parse_maquila_excel(template.getvalue())

        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["nombre_familia"], "Familia ejemplo")
        self.assertEqual(len(groups[0]["miembros"]), 3)
        self.assertEqual(groups[0]["miembros"][0]["raw_code"], "SKU-0001")
        self.assertEqual(groups[0]["miembros"][2]["tipo_componente"], "MATERIAL")

    def test_parser_groups_rows_and_accepts_sku_or_femaco_code(self):
        dataframe = pd.DataFrame([
            {
                "NOMBRE_FAMILIA": "Sellos",
                "ACTIVA": "SI",
                "CODIGO_O_SKU": 7461445.0,
                "TIPO_COMPONENTE": "PRODUCTO",
                "CANTIDAD_POR_UNIDAD": 1,
            },
            {
                "NOMBRE_FAMILIA": "Sellos",
                "ACTIVA": "SI",
                "CODIGO_O_SKU": "PQ1041",
                "TIPO_COMPONENTE": "PRODUCTO",
                "CANTIDAD_POR_UNIDAD": 2,
            },
        ])
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            dataframe.to_excel(writer, sheet_name="FAMILIAS_MAQUILA", index=False)

        groups = _parse_maquila_excel(output.getvalue())

        self.assertEqual(len(groups), 1)
        self.assertEqual(
            [member["raw_code"] for member in groups[0]["miembros"]],
            ["7461445", "PQ1041"],
        )
        self.assertEqual(groups[0]["miembros"][1]["cantidad_por_unidad"], 2)

    def test_parser_reports_missing_required_columns(self):
        output = io.BytesIO()
        with pd.ExcelWriter(output, engine="openpyxl") as writer:
            pd.DataFrame([{"FAMILIA": "Sin código"}]).to_excel(
                writer, sheet_name="FAMILIAS_MAQUILA", index=False
            )

        with self.assertRaisesRegex(ValueError, "CODIGO_O_SKU"):
            _parse_maquila_excel(output.getvalue())


if __name__ == "__main__":
    unittest.main()
