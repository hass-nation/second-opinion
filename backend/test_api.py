import asyncio
import json
import os
import tempfile
import unittest
from contextlib import closing
from unittest import mock

_tmp = tempfile.mkdtemp()
os.environ["SECOND_OPINION_DB"] = os.path.join(_tmp, "test.db")
for _key in ("ASI_ONE_API_KEY", "LLM_API_KEY", "OPENAI_API_KEY", "NEBIUS_API_KEY", "API_ACCESS_TOKEN", "ENVIRONMENT"):
    os.environ.pop(_key, None)

from fastapi.testclient import TestClient  # noqa: E402

import main  # noqa: E402

CASE = {
    "question": "Should we proceed with this fictional acquisition?",
    "documents": [
        {"id": "a", "text": "Revenue was £10 million."},
        {"id": "b", "text": "Revenue was £7 million."},
    ],
}


def run_offline_case(client):
    case_id = client.post("/api/cases", json=CASE).json()["id"]
    asyncio.run(main.run_case(case_id, CASE))
    return case_id


class ActionEngineTests(unittest.TestCase):
    def setUp(self):
        self.client = TestClient(main.app)

    def test_offline_case_proposes_tasks_linked_to_evidence(self):
        case_id = run_offline_case(self.client)
        verdict = self.client.get(f"/api/cases/{case_id}/verdict").json()
        self.assertEqual(verdict["mode"], "offline_demo")
        self.assertEqual(verdict["numeric_findings"][0]["id"], "N1")
        tasks = self.client.get(f"/api/cases/{case_id}/actions").json()
        self.assertEqual(len(tasks), 1)
        self.assertEqual(tasks[0]["status"], "proposed")
        self.assertEqual(tasks[0]["owner"], "unassigned")
        self.assertEqual(tasks[0]["evidence_ids"], ["N1"])
        evidence_ids = [e["id"] for e in self.client.get(f"/api/cases/{case_id}/evidence").json()]
        self.assertEqual(evidence_ids, ["E1", "E2"])

    def test_repeated_approval_does_not_duplicate(self):
        case_id = run_offline_case(self.client)
        task_id = self.client.get(f"/api/cases/{case_id}/actions").json()[0]["id"]
        first = self.client.post(f"/api/cases/{case_id}/actions/{task_id}/approve").json()
        second = self.client.post(f"/api/cases/{case_id}/actions/{task_id}/approve").json()
        self.assertTrue(first["newly_approved"])
        self.assertFalse(second["newly_approved"])
        self.assertEqual(second["status"], "task_created")
        self.assertEqual(first["approved_at"], second["approved_at"])
        self.assertEqual(len(self.client.get(f"/api/cases/{case_id}/actions").json()), 1)
        with closing(main.connect()) as c, c:
            completed = c.execute("SELECT COUNT(*) FROM events WHERE case_id=? AND kind='action_completed'", (case_id,)).fetchone()[0]
        self.assertEqual(completed, 1)

    def test_approval_rejects_unknown_or_foreign_task(self):
        case_a = run_offline_case(self.client)
        case_b = run_offline_case(self.client)
        task_a = self.client.get(f"/api/cases/{case_a}/actions").json()[0]["id"]
        self.assertEqual(self.client.post(f"/api/cases/{case_b}/actions/{task_a}/approve").status_code, 404)
        self.assertEqual(self.client.post(f"/api/cases/{case_a}/actions/nope/approve").status_code, 404)

    def test_report_is_markdown(self):
        case_id = run_offline_case(self.client)
        report = self.client.get(f"/api/cases/{case_id}/report").text
        self.assertTrue(report.startswith("# Second Opinion decision report"))
        self.assertIn("Offline demonstration", report)
        self.assertIn("| N1 | revenue | GBP | a |", report)
        self.assertIn("No email was sent", report)
        self.assertNotIn('"verdict":', report)

    def test_failed_debate_is_reported_as_failed(self):
        case_id = self.client.post("/api/cases", json=CASE).json()["id"]
        with mock.patch.object(main, "offline", return_value=False), \
             mock.patch.object(main, "debate", side_effect=RuntimeError("provider down")):
            asyncio.run(main.run_case(case_id, CASE))
        self.assertEqual(main.get_case(case_id)["status"], "failed")
        self.assertEqual(self.client.get(f"/api/cases/{case_id}/verdict").status_code, 409)
        self.assertEqual(self.client.get(f"/api/cases/{case_id}/actions").json(), [])


class ProposalTests(unittest.TestCase):
    def test_normalize_accepts_strings_and_objects_and_drops_unknown_ids(self):
        result = main.normalize_proposals(
            ["Call the CFO", {"description": "Reconcile revenue", "evidence_ids": ["N1", "E9", 3]}, "call the cfo", "", None],
            {"N1", "E1"},
        )
        self.assertEqual(result, [
            {"description": "Call the CFO", "evidence_ids": []},
            {"description": "Reconcile revenue", "evidence_ids": ["N1"]},
        ])
        self.assertEqual(main.normalize_proposals("not a list", set()), [])


class ChatParsingTests(unittest.TestCase):
    TEXT = ("Please review. Management report: Revenue was £10 million. Profit was £2 million. "
            "Audited financial statement: Revenue was £7 million. Profit was £1 million.")

    def test_documents_from_chat_splits_headings(self):
        docs = main.documents_from_chat(self.TEXT)
        self.assertEqual([d["id"] for d in docs], ["asi1_submission", "management_report", "audited_financial_statement"])

    def test_quick_summary_computes_differences(self):
        summary = main.quick_financial_summary(main.documents_from_chat(self.TEXT))
        self.assertIn("Revenue differs by £3,000,000", summary)
        self.assertIn("Profit differs by £1,000,000", summary)
        self.assertIn("Management profit margin: 20.00%", summary)
        self.assertIn("Audited profit margin: 14.29%", summary)


class AcpCommandTests(unittest.TestCase):
    def test_approve_and_status_over_chat(self):
        client = TestClient(main.app)
        case_id = run_offline_case(client)
        task_id = client.get(f"/api/cases/{case_id}/actions").json()[0]["id"]
        sender = "agent1qtestsender"
        with closing(main.connect()) as c, c:
            c.execute("INSERT OR REPLACE INTO agent_sessions(sender,case_id) VALUES(?,?)", (sender, case_id))
        replies = []

        async def capture(destination, text):
            replies.append(text)

        with mock.patch.object(main, "send_acp_reply", capture):
            asyncio.run(main.process_acp_message(sender, "approve " + task_id))
            asyncio.run(main.process_acp_message(sender, "approve " + task_id))
            asyncio.run(main.process_acp_message(sender, "status " + task_id))
            asyncio.run(main.process_acp_message("someone-else", "status " + task_id))
        self.assertTrue(replies[0].startswith("Investigation task created."))
        self.assertTrue(replies[1].startswith("This task was already approved"))
        self.assertIn("status: task_created", replies[2])
        self.assertIn("Evidence: N1", replies[2])
        self.assertIn("couldn't find", replies[3])


if __name__ == "__main__":
    unittest.main()
