import asyncio
import json
import unittest
from unittest import mock

import engine

DOCS = [{"id": "a", "text": "Revenue was £10 million."}, {"id": "b", "text": "Revenue was £7 million."}]
CASE = {"question": "Proceed?", "documents": DOCS}


def run(fake_infer):
    events = []

    async def emit(kind, data):
        events.append((kind, data))

    with mock.patch.object(engine, "infer", fake_infer):
        verdict, evidence = asyncio.run(engine.debate(CASE, emit))
    return verdict, evidence, events


class DebateResilienceTests(unittest.TestCase):
    def test_one_agent_failure_does_not_abort(self):
        async def fake(role, instruction, payload):
            if role == "analyst":
                raise TimeoutError()
            if role == "judge":
                return {"verdict": "Clarify revenue", "proposed_actions": [{"description": "Reconcile", "evidence_ids": ["N1"]}]}
            return {"argument": role, "claims": [{"statement": "x", "document_id": "a", "quote": "Revenue was £10 million."}]}
        verdict, evidence, events = run(fake)
        self.assertEqual(verdict["judge_status"], "ok")
        self.assertEqual(verdict["agent_failures"], [{"agent": "analyst", "phase": "argument", "error": "TimeoutError"}])
        self.assertNotIn("analyst", verdict["agents_completed"])
        self.assertEqual(evidence[0]["status"], "quote_matched")
        self.assertIn("error", [k for k, _ in events])

    def test_judge_failure_gives_labelled_deterministic_verdict(self):
        async def fake(role, instruction, payload):
            if role == "judge":
                raise ValueError("bad json")
            return {"argument": role}
        verdict, _, _ = run(fake)
        self.assertEqual(verdict["judge_status"], "failed")
        self.assertIn("judge model unavailable", verdict["verdict"])
        self.assertEqual(verdict["proposed_actions"][0]["evidence_ids"], ["N1"])

    def test_all_agents_failing_raises(self):
        async def fake(role, instruction, payload):
            raise TimeoutError()
        with self.assertRaises(RuntimeError):
            run(fake)


class ParseTests(unittest.TestCase):
    def test_tolerates_fences_and_prose(self):
        self.assertEqual(engine.parse_json_object('```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(engine.parse_json_object('Sure! Here it is: {"a": {"b": 2}} Hope that helps.'), {"a": {"b": 2}})
        with self.assertRaises(ValueError):
            engine.parse_json_object("no json here")


if __name__ == "__main__":
    unittest.main()
