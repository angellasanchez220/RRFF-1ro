import io
import unittest

import pandas as pd
from openpyxl import load_workbook

from api.routes.maquila import _build_maquila_template, _parse_maquila_excel
from api.routes.materiales_maquila import _build_materiales_template


class MaquilaExcelTests(unittest.TestCase):
    def test_all_templates_are_real_xlsx_files_with_separate_columns(self):
        templates = [
            (_build_maquila_template(), "FAMILIAS_MAQUILA", "CODIGO_O_SKU"),
            (_build_materiales_template(), "Inventario_Materiales", "sku"),
        ]

        for template, sheet_name, expected_header in templates:
            contents = template.getvalue()
            self.assertTrue(contents.startswith(b"PK"), "La plantilla no es un XLSX válido")
            workbook = load_workbook(io.BytesIO(contents), read_only=True)
            worksheet = workbook[sheet_name]
            headers = [cell.value for cell in next(worksheet.iter_rows(min_row=1, max_row=1))]
            self.assertIn(expected_header, headers)
            self.assertGreater(len(headers), 1, "La plantilla dejó todos los datos en una sola columna")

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
