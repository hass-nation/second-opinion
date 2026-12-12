"""Simulates ASI:One posting signed Agent Chat Protocol envelopes to /chat."""
import json
import os
import tempfile
import time
import unittest
from unittest import mock

os.environ.setdefault("SECOND_OPINION_DB", os.path.join(tempfile.mkdtemp(), "chat.db"))

from fastapi.testclient import TestClient  # noqa: E402
from uagents_core.contrib.protocols.chat import ChatAcknowledgement, ChatMessage, StartSessionContent, TextContent  # noqa: E402
from uagents_core.identity import Identity  # noqa: E402
from uagents_core.models import Model  # noqa: E402
from uagents_core.types import DeliveryStatus, MsgStatus  # noqa: E402
from uagents_core.utils.messages import generate_message_envelope  # noqa: E402

import main  # noqa: E402

AGENT = Identity.from_seed("second opinion test agent seed", 0)
USER = Identity.from_seed("asi one test user seed", 0)
CASE_TEXT = ("Management report: Revenue was £10 million. Profit was £2 million. "
             "Audited financial statement: Revenue was £7 million. Profit was £1 million.")


def envelope(msg):
    return generate_message_envelope(
        destination=AGENT.address,
        message_schema_digest=Model.build_schema_digest(msg),
        message_body=json.loads(msg.model_dump_json()),
        sender=USER,
    )


class ChatProtocolTests(unittest.TestCase):
    def setUp(self):
        self.sent = []

        def fake_send(destination, msg, sender, session_id=None, **kwargs):
            self.sent.append({"destination": destination, "msg": msg, "session": session_id})
            return [MsgStatus(status=DeliveryStatus.SENT, detail="ok", destination=destination, endpoint="https://x", session=session_id)]

        patches = [
            mock.patch.object(main, "agent_identity", AGENT),
            mock.patch.object(main, "send_message_to_agent", fake_send),
            mock.patch.object(main, "offline", return_value=True),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def post(self, msg):
        env = envelope(msg)
        with TestClient(main.app) as client:
            response = client.post("/chat", content=env.model_dump_json(), headers={"Content-Type": "application/json"})
            for _ in range(50):
                if not main.acp_tasks:
                    break
                time.sleep(0.05)
        return env, response

    def test_replies_reuse_the_conversation_session(self):
        env, response = self.post(ChatMessage([TextContent(CASE_TEXT)]))
        self.assertEqual(response.status_code, 200)
        kinds = [type(s["msg"]).__name__ for s in self.sent]
        self.assertEqual(kinds[0], "ChatAcknowledgement")
        self.assertIn("ChatMessage", kinds)
        self.assertTrue(all(s["destination"] == USER.address for s in self.sent))
        self.assertTrue(all(s["session"] == env.session for s in self.sent), [s["session"] for s in self.sent])
        texts = [s["msg"].text() for s in self.sent if isinstance(s["msg"], ChatMessage)]
        self.assertTrue(any("Revenue differs by £3,000,000" in t for t in texts), texts)

    def test_acknowledgement_from_asi_one_is_accepted(self):
        _, response = self.post(ChatAcknowledgement(timestamp=main.datetime.now(main.timezone.utc), acknowledged_msg_id=main.uuid.uuid4()))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.sent, [])

    def test_start_session_without_text_is_accepted(self):
        _, response = self.post(ChatMessage([StartSessionContent()]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual([type(s["msg"]).__name__ for s in self.sent], ["ChatAcknowledgement"])

    def test_diagnostics_record_inbound_and_outbound(self):
        env, _ = self.post(ChatMessage([TextContent(CASE_TEXT)]))
        with TestClient(main.app) as client:
            data = client.get("/acp/diagnostics").json()
        self.assertEqual(data["agent_address"], AGENT.address)
        kinds = [e["kind"] for e in data["recent_events"]]
        self.assertIn("inbound", kinds)
        self.assertIn("outbound_sent", kinds)
        self.assertNotIn("second opinion test agent seed", json.dumps(data))

    def test_registration_sends_discoverability_fields(self):
        calls = []
        with mock.patch.object(main, "AGENTVERSE_KEY", "k"), mock.patch.object(main, "SEED", "s"), \
             mock.patch.object(main, "register_chat_agent", lambda *a, **k: calls.append((a, k)) or True):
            result = main.register_with_agentverse()
        self.assertEqual(result["status"], "registered")
        kwargs = calls[0][1]
        self.assertTrue(kwargs["readme"].startswith("# Second Opinion"))
        self.assertTrue(kwargs["description"])
        self.assertTrue(kwargs["starter_prompts"])
        self.assertEqual(kwargs["metadata"]["is_public"], "True")

    def test_registration_failure_is_reported(self):
        def boom(*a, **k):
            raise RuntimeError("invalid api key")
        with mock.patch.object(main, "AGENTVERSE_KEY", "k"), mock.patch.object(main, "SEED", "s"), \
             mock.patch.object(main, "register_chat_agent", boom):
            result = main.register_with_agentverse()
        self.assertEqual(result["status"], "failed")
        self.assertIn("invalid api key", result["error"])

    def test_failed_delivery_raises(self):
        with mock.patch.object(main, "send_message_to_agent", return_value=[]):
            with self.assertRaises(RuntimeError):
                main._deliver(USER.address, ChatMessage([TextContent("x")]))


if __name__ == "__main__":
    unittest.main()
