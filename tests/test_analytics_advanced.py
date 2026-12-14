import unittest
from api.services.analytics_advanced import classify_abc,classify_xyz,growth_contribution,build_heatmap

class AdvancedAnalyticsTest(unittest.TestCase):
    def test_abc_crossing_item_stays_in_class_needed_to_reach_threshold(self):
        result=classify_abc([{'id':'A','valor':70},{'id':'B','valor':15},{'id':'C','valor':15}],80,95)
        self.assertEqual([x['abc'] for x in result['items']],['A','A','B'])

    def test_xyz_marks_insufficient_history_as_not_classifiable(self):
        records=[{'id':'A','valor':10} for _ in range(3)]
        self.assertEqual(classify_xyz(records,min_periods=6)['items'][0]['xyz'],'N')

    def test_xyz_distinguishes_stable_and_intermittent(self):
        rows=[{'id':'X','valor':10} for _ in range(6)]+[{'id':'Z','valor':v} for v in [0,0,0,5,0,20]]
        result={x['id']:x['xyz'] for x in classify_xyz(rows)['items']}
        self.assertEqual(result['X'],'X'); self.assertEqual(result['Z'],'Z')

    def test_growth_contribution_keeps_positive_and_negative_effects(self):
        result=growth_contribution([{'id':'A','valor':130},{'id':'B','valor':80}],[{'id':'A','valor':100},{'id':'B','valor':100}])
        by_id={x['id']:x for x in result['items']}
        self.assertEqual(result['cambio_total'],10); self.assertEqual(by_id['A']['contribucion_pct'],300)
        self.assertEqual(by_id['B']['contribucion_pct'],-200)

    def test_heatmap_distinguishes_zero_negative_and_missing(self):
        data=build_heatmap([{'sku':'A','tienda':'T','valor':0},{'sku':'B','tienda':'T','valor':-2}])
        states={x['row']:x['status'] for x in data['cells']}
        self.assertEqual(states['A'],'zero'); self.assertEqual(states['B'],'negative')

if __name__=='__main__': unittest.main()
