import unittest
from api.services.analytics_views import validate_view_config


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


if __name__=='__main__': unittest.main()
