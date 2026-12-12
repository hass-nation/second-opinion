import unittest
from numeric import numeric_checks

class NumericTests(unittest.TestCase):
    def test_discrepancy(self):
        result=numeric_checks([{"id":"a","text":"Revenue was £10 million"},{"id":"b","text":"Revenue: £7m"}])
        self.assertEqual(len(result),1)
        self.assertEqual(result[0]["status"],"potential_discrepancy")
    def test_equivalent(self):
        self.assertEqual(numeric_checks([{"id":"a","text":"Revenue £1m"},{"id":"b","text":"Revenue £1,000,000"}]),[])
    def test_currency(self):
        self.assertEqual(numeric_checks([{"id":"a","text":"Revenue £1m"},{"id":"b","text":"Revenue $2m"}]),[])
