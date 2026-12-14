import unittest
from api.services.analytics_views import validate_view_config, validate_view_id


class AnalyticsViewsTest(unittest.TestCase):
    def test_accepts_preferences_without_business_data(self):
        result=validate_view_config({'cards':[{'instanceId':'one','type':'ranking','config':{'limit':20}}]})
        self.assertEqual(result['schemaVersion'],1)

    def test_rejects_duplicate_instance_ids(self):
        with self.assertRaisesRegex(ValueError,'únicos'):
            validate_view_config({'cards':[{'instanceId':'same','type':'ranking'},{'instanceId':'same','type':'pareto'}]})

    def test_rejects_embedded_business_rows(self):
        with self.assertRaisesRegex(ValueError,'datos comerciales'):
            validate_view_config({'cards':[{'instanceId':'one','type':'ranking','items':[{'sku':'secret'}]}]})

    def test_rejects_nested_business_rows(self):
        with self.assertRaisesRegex(ValueError,'datos comerciales'):
            validate_view_config({'cards':[{'instanceId':'one','type':'ranking','config':{'results':[1,2]}}]})

    def test_view_id_requires_uuid(self):
        with self.assertRaisesRegex(ValueError,'inválido'):
            validate_view_id("' OR 1=1 --")


if __name__=='__main__': unittest.main()
