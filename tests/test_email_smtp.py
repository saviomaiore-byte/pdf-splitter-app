"""SMTP test routing never reaches representative or Cc addresses."""

import asyncio
import base64
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from app import email_smtp


def batch():
    return {"confirmation": "ENVIAR TESTE PARA 2 CONTAS", "messages": [{
        "code": "10000382", "reviewed": True,
        "subject": "[TESTE] RELATÓRIOS 10/2026 (ref.: 09/2026) - Exemplo",
        "html": "<!doctype html><html><body>Exemplo</body></html>",
        "to": ["representante@example.com"], "cc": ["juridico@example.com"],
        "attachments": [{"name": "10000382 - Exemplo.pdf",
                         "data": base64.b64encode(b"%PDF-1.4\nexample").decode()}],
    }]}


class FakeRequest:
    cookies = {email_smtp.COOKIE: "session"}
    headers = {"origin": "https://pdf-splitter.empresa.local", "x-csrf-token": "csrf"}

    def __init__(self, payload):
        self.payload = payload

    async def body(self):
        return json.dumps(self.payload).encode()


class EmailSmtpTests(unittest.TestCase):
    def setUp(self):
        self.mode = patch.dict(os.environ, {"EMAIL_DELIVERY_MODE": "test"})
        self.mode.start()
        self.addCleanup(self.mode.stop)
        email_smtp._attempted_in_process.clear()

    def test_status_reports_configured_without_exposing_the_session_password(self):
        # The password now lives only in the operator's own live session (set at /login),
        # never a server-side secret -- status must still never leak it back out.
        env = {"EMAIL_TEST_ORIGIN": "https://pdf-splitter.empresa.local"}
        with patch.dict(os.environ, env), patch.object(
            email_smtp, "_session",
            return_value={"csrf": "csrf", "mode": "test", "password": "mail-secret", "expires": 9e18}):
            result = email_smtp.status(FakeRequest({}))
        self.assertTrue(result["configured"])
        self.assertTrue(result["connected"])
        self.assertTrue(result["sentCopyEnabled"])
        self.assertEqual(result["maxMessageBytes"], 18 * 1024 * 1024)
        self.assertNotIn("mail-secret", json.dumps(result))

    def test_message_has_only_two_test_recipients_and_no_cc(self):
        from app.email_send import _validated_messages
        item = _validated_messages(batch())[0]
        message = email_smtp._message(item)
        self.assertEqual(message["To"], ", ".join(email_smtp.RECIPIENTS))
        self.assertIsNone(message["Cc"])
        self.assertNotIn("representante@example.com", message.as_string())
        self.assertNotIn("juridico@example.com", message.as_string())
        self.assertEqual(len(list(message.iter_attachments())), 1)

    def test_preview_is_default_and_cannot_send(self):
        with patch.dict(os.environ, {"EMAIL_DELIVERY_MODE": "preview"}), \
             patch.object(email_smtp, "_origin_config", return_value={"origin": "https://pdf-splitter.empresa.local"}), \
             patch.object(email_smtp, "_session", return_value={"csrf": "csrf", "mode": "preview"}), \
             patch.object(email_smtp.smtplib, "SMTP_SSL") as smtp:
            state = email_smtp.status(FakeRequest({}))
            self.assertFalse(state["sendEnabled"])
            self.assertEqual(state["cc"], email_smtp.PRODUCTION_CC)
            # A blank password is rejected before ever contacting SMTP, in every mode.
            with self.assertRaises(HTTPException):
                asyncio.run(email_smtp.login(FakeRequest({"email": email_smtp.SENDER, "password": ""})))
            with self.assertRaises(HTTPException):
                asyncio.run(email_smtp.send(FakeRequest(batch())))
            smtp.assert_not_called()

    def test_live_routing_uses_representative_and_copies_in_smtp_and_sent_copy(self):
        from app.email_send import _validated_messages
        payload = batch()
        payload["confirmation"] = "ENVIAR REPRESENTANTES"
        payload["messages"][0]["subject"] = "RELATÓRIOS 10/2026 (ref.: 09/2026) - Exemplo"
        payload["messages"][0]["cc"] = list(email_smtp.PRODUCTION_CC)
        item = _validated_messages(payload, mode="live")[0]
        message = email_smtp._message(item)
        self.assertEqual(message["To"], "representante@example.com")
        self.assertEqual(message["Cc"], ", ".join(email_smtp.PRODUCTION_CC))
        with patch.object(email_smtp.smtplib, "SMTP_SSL") as smtp_class, \
             patch.object(email_smtp.imaplib, "IMAP4_SSL") as imap_class:
            smtp_class.return_value.__enter__.return_value.sendmail.return_value = {}
            imap_class.return_value.__enter__.return_value.list.return_value = (
                "OK", [b'(\\HasNoChildren \\Sent) "/" "INBOX.Sent"'])
            imap_class.return_value.__enter__.return_value.append.return_value = ("OK", [b"1"])
            self.assertTrue(email_smtp._send("secret", item))
            self.assertEqual(smtp_class.return_value.__enter__.return_value.sendmail.call_args.args[1],
                             ["representante@example.com", *email_smtp.PRODUCTION_CC])
            self.assertEqual(imap_class.return_value.__enter__.return_value.append.call_args.args[0], "INBOX.Sent")

    def test_login_uses_the_operators_own_allowed_account_and_never_sends(self):
        with tempfile.TemporaryDirectory() as directory, \
             patch.dict(os.environ, {"EMAIL_TEST_ORIGIN": "https://pdf-splitter.empresa.local"}), \
             patch.object(email_smtp, "OPERATORS_FILE", Path(directory) / "operadores"), \
             patch.object(email_smtp.smtplib, "SMTP_SSL") as smtp_class, \
             patch.object(email_smtp.imaplib, "IMAP4_SSL") as imap_class:
            (Path(directory) / "operadores").write_text("# operadores\nOperador@empresa.exemplo.com.br\n", encoding="utf-8")
            with self.assertRaises(HTTPException):  # not on the list
                asyncio.run(email_smtp.login(FakeRequest({"email": "outro@empresa.exemplo.com.br", "password": "secret"})))
            imap_class.assert_not_called()
            response = asyncio.run(email_smtp.login(FakeRequest({"email": " operador@empresa.exemplo.com.br ", "password": "secret"})))
            self.assertEqual(response.status_code, 200)
            imap_class.return_value.__enter__.return_value.login.assert_called_once_with("operador@empresa.exemplo.com.br", "secret")
            smtp_class.assert_not_called()  # the operator's own account is never used to send
            token = response.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
            self.addCleanup(email_smtp._sessions.pop, token, None)
            self.assertEqual(email_smtp._sessions[token]["email"], "operador@empresa.exemplo.com.br")

    def test_without_an_operators_file_only_the_sender_may_log_in(self):
        with patch.object(email_smtp, "OPERATORS_FILE", Path("/nao/existe/operadores")):
            self.assertEqual(email_smtp._allowed_operators(), {email_smtp.SENDER.lower()})

    def test_sending_uses_the_sender_password_stored_on_the_server(self):
        with tempfile.TemporaryDirectory() as directory:
            secret = Path(directory) / "remetente"
            secret.write_text("senha-de-teste\n", encoding="utf-8")
            with patch.object(email_smtp, "SENDER_PASSWORD_FILE", secret):
                self.assertEqual(email_smtp._sender_password(), "senha-de-teste")
            with patch.object(email_smtp, "SENDER_PASSWORD_FILE", Path(directory) / "falta"):
                self.assertEqual(email_smtp._sender_password(), "")

    def test_sent_copy_uses_same_message_and_smtp_is_not_repeated(self):
        from app.email_send import _validated_messages
        item = _validated_messages(batch())[0]
        with patch.object(email_smtp.smtplib, "SMTP_SSL") as smtp_class, \
             patch.object(email_smtp.imaplib, "IMAP4_SSL") as imap_class:
            smtp_class.return_value.__enter__.return_value.sendmail.return_value = {}
            imap_class.return_value.__enter__.return_value.list.return_value = (
                "OK", [b'(\\HasNoChildren \\Sent) "/" "Sent"'])
            imap_class.return_value.__enter__.return_value.append.return_value = ("OK", [b"1"])
            self.assertTrue(email_smtp._send("secret", item))
            sent = smtp_class.return_value.__enter__.return_value.sendmail.call_args.args[2]
            copied = imap_class.return_value.__enter__.return_value.append.call_args.args[3]
            self.assertEqual(sent, copied)
            smtp_class.return_value.__enter__.return_value.sendmail.assert_called_once()
            self.assertEqual(imap_class.return_value.__enter__.return_value.append.call_args.args[0], "Sent")

    def test_send_requires_session_csrf_and_explicit_review(self):
        config = {"origin": "https://pdf-splitter.empresa.local"}
        with patch.object(email_smtp, "_origin_config", return_value=config), \
             patch.object(email_smtp, "_session", return_value=None):
            with self.assertRaises(HTTPException):
                asyncio.run(email_smtp.send(FakeRequest(batch())))
        with patch.object(email_smtp, "_origin_config", return_value=config), \
             patch.object(email_smtp, "_session", return_value={"csrf": "csrf", "mode": "test", "password": "secret"}), \
             tempfile.TemporaryDirectory() as directory, \
             patch.object(email_smtp, "AUDIT", Path(directory) / "audit.jsonl"), \
             patch.object(email_smtp, "_send") as transmit:
            bad = FakeRequest(batch())
            bad.headers = {**bad.headers, "x-csrf-token": "wrong"}
            with self.assertRaises(HTTPException):
                asyncio.run(email_smtp.send(bad))
            pending = batch()
            pending["messages"][0]["reviewed"] = False
            with self.assertRaises(HTTPException):
                asyncio.run(email_smtp.send(FakeRequest(pending)))
            transmit.assert_not_called()

    def test_accepted_message_is_recorded_and_not_resent(self):
        config = {"origin": "https://pdf-splitter.empresa.local"}
        with patch.object(email_smtp, "_origin_config", return_value=config), \
             patch.object(email_smtp, "_session", return_value={"csrf": "csrf", "mode": "test", "password": "secret"}), \
             tempfile.TemporaryDirectory() as directory, \
             patch.object(email_smtp, "AUDIT", Path(directory) / "audit.jsonl"), \
             patch.object(email_smtp, "_sender_password", return_value="senha-de-teste"), \
             patch.object(email_smtp, "_MailSession") as mail_session_cls:
            mail_session_cls.return_value.__enter__.return_value.send.return_value = True
            first = asyncio.run(email_smtp.send(FakeRequest(batch())))
            second = asyncio.run(email_smtp.send(FakeRequest(batch())))
            self.assertEqual(first["accepted"], ["10000382"])
            self.assertEqual(second["accepted"], [])
            self.assertEqual(len(second["skipped"]), 1)
            mail_session_cls.return_value.__enter__.return_value.send.assert_called_once()
            mail_session_cls.assert_called_with("senha-de-teste")
            # Second call has nothing left to send: no connection should even be opened.
            mail_session_cls.assert_called_once()


if __name__ == "__main__":
    unittest.main()
