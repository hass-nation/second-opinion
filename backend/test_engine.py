import unittest
from engine import verify_claims

class EvidenceTests(unittest.TestCase):
    def test_exact_match(self):
        docs=[{"id":"a","text":"Revenue was 7 million."}]
        result=verify_claims([{"document_id":"a","quote":"7 million"},{"document_id":"a","quote":"10 million"},{"document_id":"b","quote":"7 million"},{"document_id":"a","quote":""}],docs)
        self.assertEqual([r["status"] for r in result],["quote_matched","unverified","unverified","unverified"])

if __name__ == "__main__":
    unittest.main()
