"""Safety checks for the test-only Microsoft 365 delivery boundary."""

import asyncio
import base64
import json
import os
import unittest
from unittest.mock import patch

from fastapi import HTTPException

from app import email_send


def batch(**changes):
    message = {"code": "10000382", "reviewed": True,
               "subject": "[TESTE] RELATÓRIOS 10/2026 (ref.: 09/2026) - Exemplo",
               "html": "<!doctype html><html><body>Exemplo</body></html>",
               "to": ["representante@example.com"], "cc": ["juridico@example.com"],
               "attachments": [{"name": "10000382 - Exemplo.pdf",
                                "data": base64.b64encode(b"%PDF-1.4\nexample").decode()}]}
    message.update(changes)
    return {"confirmation": "ENVIAR TESTE PARA 2 CONTAS", "messages": [message]}


class FakeRequest:
    cookies = {email_send.COOKIE: "test-session"}
    headers = {"origin": "http://localhost:8000", "x-csrf-token": "csrf"}

    def __init__(self, value):
        self.value = value

    async def body(self):
        return json.dumps(self.value).encode()


class EmailSendTests(unittest.TestCase):
    def setUp(self):
        email_send._accepted_in_process.clear()

    def test_configuration_diagnostics_only_return_validity_flags(self):
        with patch.dict(os.environ, {"MS365_TENANT_ID": "wrong", "MS365_CLIENT_ID": "",
                                    "MS365_CLIENT_SECRET": "example-secret",
                                    "MS365_REDIRECT_URI": "http://localhost:8001/email-test/callback"}):
            checks = email_send._config_checks()
            self.assertEqual(checks, {"tenantIdValid": False, "clientIdValid": False,
                                      "secretPresent": True, "redirectValid": True})
            self.assertNotIn("example-secret", json.dumps(checks))

    def test_server_overrides_every_requested_recipient(self):
        item = email_send._validated_messages(batch())[0]
        graph = item["graph"]["message"]
        self.assertEqual([entry["emailAddress"]["address"] for entry in graph["toRecipients"]],
                         list(email_send.RECIPIENTS))
        self.assertEqual(graph["ccRecipients"], [])
        self.assertEqual(graph["bccRecipients"], [])
        self.assertNotIn("representante@example.com", json.dumps(graph))

    def test_incomplete_review_or_wrong_pdf_is_blocked(self):
        for value in (batch(reviewed=False), batch(attachments=[]),
                      batch(attachments=[{"name": "999 - Exemplo.pdf",
                                          "data": base64.b64encode(b"%PDF-1.4\nexample").decode()}])):
            with self.subTest(value=value), self.assertRaises(HTTPException):
                email_send._validated_messages(value)
        with self.assertRaises(HTTPException):
            email_send._validated_messages({**batch(), "confirmation": ""})

    def test_live_requires_real_recipient_fixed_copies_and_distinct_confirmation(self):
        payload = batch(subject="RELATÓRIOS 10/2026 (ref.: 09/2026) - Exemplo",
                        cc=list(email_send.PRODUCTION_CC))
        with self.assertRaises(HTTPException):
            email_send._validated_messages(payload, mode="live")
        payload["confirmation"] = "ENVIAR REPRESENTANTES"
        item = email_send._validated_messages(payload, mode="live")[0]
        source = item["graph"]["message"]
        self.assertEqual(source["toRecipients"][0]["emailAddress"]["address"], "representante@example.com")
        self.assertEqual([entry["emailAddress"]["address"] for entry in source["ccRecipients"]],
                         list(email_send.PRODUCTION_CC))
        payload["messages"][0]["cc"] = []
        with self.assertRaises(HTTPException):
            email_send._validated_messages(payload, mode="live")
        payload["messages"][0]["cc"] = list(email_send.PRODUCTION_CC)
        payload["messages"][0]["reviewed"] = False
        with self.assertRaises(HTTPException):
            email_send._validated_messages(payload, mode="live")

    def test_pdf_above_old_two_mb_limit_is_allowed_for_smtp_test(self):
        value = batch()
        value["messages"][0]["attachments"][0]["data"] = base64.b64encode(
            b"%PDF-1.4\n" + b"x" * (3 * 1024 * 1024)).decode()
        item = email_send._validated_messages(value)[0]
        self.assertEqual(item["code"], "10000382")

    def test_send_requires_session_and_confirmation_before_graph(self):
        config = {"redirect": "http://localhost:8000/email-test/callback"}
        session = {"csrf": "csrf", "account": email_send.SENDER}
        with patch.object(email_send, "_config", return_value=config), \
             patch.object(email_send, "_session", return_value=("session", session)), \
             patch.object(email_send, "_token", return_value="token"), \
             patch.object(email_send, "_accepted_fingerprints", return_value=set()), \
             patch.object(email_send, "_audit") as audit, \
             patch.object(email_send, "_graph", return_value=(202, None)) as graph:
            result = asyncio.run(email_send.send(FakeRequest(batch())))
            self.assertEqual(result["accepted"], ["10000382"])
            self.assertEqual(graph.call_count, 1)
            self.assertEqual(audit.call_args.args[1], "accepted")
            bad = FakeRequest(batch())
            bad.headers = {**bad.headers, "x-csrf-token": "wrong"}
            with self.assertRaises(HTTPException):
                asyncio.run(email_send.send(bad))
            self.assertEqual(graph.call_count, 1)

    def test_accepted_message_is_not_reported_as_unsent_if_history_fails(self):
        config = {"redirect": "http://localhost:8000/email-test/callback"}
        session = {"csrf": "csrf", "account": email_send.SENDER}
        with patch.object(email_send, "_config", return_value=config), \
             patch.object(email_send, "_session", return_value=("session", session)), \
             patch.object(email_send, "_token", return_value="token"), \
             patch.object(email_send, "_accepted_fingerprints", return_value=set()), \
             patch.object(email_send, "_ensure_audit_writable"), \
             patch.object(email_send, "_audit", side_effect=OSError("disk failed")), \
             patch.object(email_send, "_graph", return_value=(202, None)) as graph:
            result = asyncio.run(email_send.send(FakeRequest(batch())))
            self.assertEqual(result["accepted"], ["10000382"])
            self.assertIn("não reenvie", result["failed"][0]["error"].lower())
            self.assertEqual(graph.call_count, 1)


if __name__ == "__main__":
    unittest.main()
