import unittest
import pandas as pd

from src.services.forecast_snapshot_service import build_forecast_snapshot


class ForecastSnapshotTest(unittest.TestCase):
    def test_normalizes_both_metrics_without_modifying_formulas(self):
        frame = pd.DataFrame({
            "sku": ["A", "B"],
            "sellout_may_2026": [10, 0],
            "sellin_may_2026": [12, None],
        })
        rows = build_forecast_snapshot(frame, [(5, 2026)])
        self.assertEqual(len(rows), 4)
        self.assertEqual({row["metrica"] for row in rows}, {"sell_out", "sell_in"})
        missing = next(row for row in rows if row["sku"] == "B" and row["metrica"] == "sell_in")
        self.assertIsNone(missing["valor"])
        self.assertEqual(frame.loc[0, "sellout_may_2026"], 10)

    def test_ignores_projection_columns_that_do_not_exist(self):
        self.assertEqual(build_forecast_snapshot(pd.DataFrame({"sku": ["A"]}), [(5, 2026)]), [])


if __name__ == "__main__":
    unittest.main()
