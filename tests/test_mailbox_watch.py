"""Mailbox scanning finds the most recent unprocessed monthly RAR attachment."""

import base64
import hashlib
import imaplib
import os
import tempfile
import unittest
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock, patch

from app import mailbox_watch as mw


def _rar_message(filename, date_value, rar_bytes=b"RAR-PLACEHOLDER-BYTES",
                  sender="remetente@example.com"):
    message = EmailMessage()
    message["From"] = sender
    message["To"] = "financeiro@empresa.exemplo.com.br"
    message["Subject"] = "Pacote mensal"
    message["Date"] = date_value
    message.set_content("corpo")
    message.add_attachment(rar_bytes, maintype="application",
                            subtype="x-rar-compressed", filename=filename)
    return message.as_bytes()


def _fake_imap(*messages):
    """One fake mailbox holding the given raw messages (sequence numbers 1..n).

    BODYSTRUCTURE is approximated by the raw MIME headers, which carry the same
    filename/content-type text a real server would echo back.
    """
    imap = MagicMock()
    imap.select.return_value = ("OK", [str(len(messages)).encode()])
    imap.search.return_value = ("OK", [b" ".join(str(i + 1).encode() for i in range(len(messages)))])

    def fetch(uid, spec):
        raw = messages[int(uid) - 1]
        if spec == "(BODYSTRUCTURE)":
            headers = b"\n".join(line for line in raw.splitlines() if b":" in line or b"=" in line[:40])
            return ("OK", [b"1 (BODYSTRUCTURE (" + headers + b"))"])
        return ("OK", [(b"1 (BODY[] {1})", raw), b")"])

    imap.fetch.side_effect = fetch
    return imap


def _fake_imap_empty():
    imap = MagicMock()
    imap.select.return_value = ("OK", [b"0"])
    imap.search.return_value = ("OK", [b""])
    return imap


def _full_fetches(imap):
    return [c for c in imap.fetch.call_args_list if c.args[1] != "(BODYSTRUCTURE)"]


class MailboxWatchTests(unittest.TestCase):
    def test_finds_most_recent_candidate_across_two_mailboxes(self):
        older = _rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00 -0300")
        newer = _rar_message("09.2026.rar", "Mon, 05 Oct 2026 10:00:00 -0300")
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x"),
                     mw.MailboxConfig("copia2@empresa.exemplo.com.br", "y")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL",
                          side_effect=[_fake_imap(older), _fake_imap(newer)]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.mailbox, "copia2@empresa.exemplo.com.br")
        self.assertEqual(candidate.filename, "09.2026.rar")
        self.assertEqual(candidate.uid, b"1")
        self.assertEqual(candidate.rar_bytes, b"RAR-PLACEHOLDER-BYTES")
        self.assertEqual(candidate.fingerprint,
                         hashlib.sha256(b"RAR-PLACEHOLDER-BYTES").hexdigest())
        self.assertEqual(candidate.sender, "remetente@example.com")

    def test_excludes_already_processed_fingerprints(self):
        message_bytes = _rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00 -0300",
                                      rar_bytes=b"CONTENT-FOR-EXCLUSION")
        fingerprint = hashlib.sha256(b"CONTENT-FOR-EXCLUSION").hexdigest()
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL",
                          side_effect=[_fake_imap(message_bytes)]):
            candidate = mw.find_next_candidate(exclude_fingerprints={fingerprint}, account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertIsNone(candidate)

    def test_returns_none_when_nothing_matches(self):
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL",
                          side_effect=[_fake_imap_empty()]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertIsNone(candidate)

    def test_ignores_attachments_not_matching_rar_pattern(self):
        message_bytes = _rar_message("relatorio-final.rar", "Thu, 01 Oct 2026 10:00:00 -0300")
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL",
                          side_effect=[_fake_imap(message_bytes)]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertIsNone(candidate)

    def test_mailbox_failure_does_not_block_other_mailbox(self):
        working = _rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00 -0300",
                                rar_bytes=b"SECOND-MAILBOX-CONTENT")
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x"),
                     mw.MailboxConfig("copia2@empresa.exemplo.com.br", "y")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL",
                          side_effect=[imaplib.IMAP4.error("connection refused"),
                                       _fake_imap(working)]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.mailbox, "copia2@empresa.exemplo.com.br")
        self.assertEqual(candidate.rar_bytes, b"SECOND-MAILBOX-CONTENT")

    def test_naive_date_header_without_utc_offset_does_not_crash_sort(self):
        # No UTC offset -> email.utils.parsedate_to_datetime returns a naive datetime.
        naive_date_message = _rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00",
                                           rar_bytes=b"NAIVE-DATE-CONTENT")
        # With a UTC offset -> an aware datetime, later in UTC than the naive one above.
        aware_date_message = _rar_message("09.2026.rar", "Mon, 05 Oct 2026 07:00:00 -0300",
                                           rar_bytes=b"AWARE-DATE-CONTENT")
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x"),
                     mw.MailboxConfig("copia2@empresa.exemplo.com.br", "y")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL",
                          side_effect=[_fake_imap(naive_date_message),
                                       _fake_imap(aware_date_message)]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertIsNotNone(candidate)
        # The aware date (Oct 5) is more recent than the normalized-to-UTC naive one (Oct 1);
        # the sort must not crash mixing naive/aware values, and the more recent one wins.
        self.assertEqual(candidate.mailbox, "copia2@empresa.exemplo.com.br")
        self.assertEqual(candidate.rar_bytes, b"AWARE-DATE-CONTENT")

    def test_rfc2047_encoded_attachment_filename_is_recognized(self):
        # Outlook-style encoded-word filename for "09.2026 relatório.rar".
        encoded = "=?UTF-8?B?" + base64.b64encode("09.2026 relatório.rar".encode()).decode() + "?="
        raw = (b"From: remetente@example.com\r\nTo: financeiro@empresa.exemplo.com.br\r\n"
               b"Date: Thu, 01 Oct 2026 10:00:00 -0300\r\nSubject: Pacote\r\nMIME-Version: 1.0\r\n"
               b'Content-Type: multipart/mixed; boundary="BB"\r\n\r\n'
               b"--BB\r\nContent-Type: text/plain\r\n\r\ncorpo\r\n"
               b'--BB\r\nContent-Type: application/octet-stream; name="' + encoded.encode() + b'"\r\n'
               b'Content-Disposition: attachment; filename="' + encoded.encode() + b'"\r\n'
               b"Content-Transfer-Encoding: base64\r\n\r\n"
               + base64.b64encode(b"ENCODED-NAME-RAR") + b"\r\n--BB--\r\n")
        self.assertNotIn(b".rar", raw)  # the name is only visible after decoding
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL", side_effect=[_fake_imap(raw)]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertIsNotNone(candidate)
        self.assertEqual(candidate.filename, "09.2026 relatório.rar")
        self.assertEqual(candidate.rar_bytes, b"ENCODED-NAME-RAR")
        self.assertIsInstance(candidate.sender, str)

    def test_imap_connection_uses_a_timeout(self):
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL", side_effect=[_fake_imap_empty()]) as imap_class:
            mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertEqual(imap_class.call_args.kwargs["timeout"], mw.IMAP_TIMEOUT_SECONDS)
        self.assertLessEqual(mw.IMAP_TIMEOUT_SECONDS, 60)

    def test_a_timed_out_mailbox_is_skipped_and_the_other_still_scanned(self):
        working = _rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00 -0300", rar_bytes=b"OK-RAR")
        stalled = MagicMock()
        stalled.login.side_effect = TimeoutError("timed out")
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x"),
                     mw.MailboxConfig("copia2@empresa.exemplo.com.br", "y")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL", side_effect=[stalled, _fake_imap(working)]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertEqual(candidate.rar_bytes, b"OK-RAR")

    def test_only_messages_that_may_carry_a_rar_are_downloaded(self):
        plain = EmailMessage()
        plain["From"], plain["Date"], plain["Subject"] = "x@example.com", "Thu, 01 Oct 2026 10:00:00 -0300", "Oi"
        plain.set_content("sem anexo")
        with_rar = _rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00 -0300", rar_bytes=b"R")
        imap = _fake_imap(plain.as_bytes(), with_rar)
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL", side_effect=[imap]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertEqual(candidate.rar_bytes, b"R")
        self.assertEqual([c.args[0] for c in _full_fetches(imap)], [b"2"])
        # Full bodies are fetched with PEEK so scanning never marks mail as read.
        self.assertTrue(all("PEEK" in c.args[1] for c in _full_fetches(imap)))

    def test_malformed_date_header_does_not_break_the_scan(self):
        bad = _rar_message("08.2026.rar", "isto nao e uma data", rar_bytes=b"BAD-DATE")
        good = _rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00 -0300", rar_bytes=b"GOOD-DATE")
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL", side_effect=[_fake_imap(bad, good)]):
            first = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        # The bad-date message sorts as oldest (not most recent); the scan itself still succeeds.
        self.assertEqual(first.rar_bytes, b"GOOD-DATE")
        good_fp = hashlib.sha256(b"GOOD-DATE").hexdigest()
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL", side_effect=[_fake_imap(bad, good)]):
            second = mw.find_next_candidate(exclude_fingerprints={good_fp}, account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertEqual(second.rar_bytes, b"BAD-DATE")
        self.assertEqual(second.received_at, mw.OLDEST)

    def test_received_at_handles_garbage_dates(self):
        for value in ["isto nao e uma data", "Thu, 99 Zzz 2026 99:99:99", ""]:
            with self.subTest(value=value):
                message = EmailMessage()
                if value:
                    message["Date"] = value
                self.assertEqual(mw._received_at(message), mw.OLDEST)

    def test_select_failure_skips_that_mailbox_only(self):
        refused = _fake_imap(_rar_message("09.2026.rar", "Thu, 01 Oct 2026 10:00:00 -0300", rar_bytes=b"A"))
        refused.select.return_value = ("NO", [b"[NONEXISTENT] Unknown Mailbox"])
        working = _fake_imap(_rar_message("09.2026.rar", "Fri, 02 Oct 2026 10:00:00 -0300", rar_bytes=b"B"))
        mailboxes = [mw.MailboxConfig("financeiro@empresa.exemplo.com.br", "x"),
                     mw.MailboxConfig("copia2@empresa.exemplo.com.br", "y")]
        with patch.object(mw, "configured_mailboxes", return_value=mailboxes), \
             patch.object(mw.imaplib, "IMAP4_SSL", side_effect=[refused, working]):
            candidate = mw.find_next_candidate(exclude_fingerprints=set(), account_email="op@empresa.exemplo.com.br", account_password="x")
        self.assertEqual(candidate.rar_bytes, b"B")
        refused.search.assert_not_called()
        refused.fetch.assert_not_called()

    def test_mark_candidate_then_processed_fingerprints_round_trips(self):
        candidate = mw.Candidate(
            mailbox="copia2@empresa.exemplo.com.br", uid=b"1", sender="remetente@example.com",
            received_at=mw.parsedate_to_datetime("Thu, 01 Oct 2026 10:00:00 -0300"),
            filename="09.2026.rar", rar_bytes=b"abc", fingerprint="deadbeef")
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(mw, "PROCESSED_LOG", Path(directory) / "log.jsonl"):
            self.assertEqual(mw.processed_fingerprints(), set())
            mw.mark_candidate(candidate, "rejeitado")
            self.assertIn(candidate.fingerprint, mw.processed_fingerprints())

    def test_processed_fingerprints_ignores_other_statuses(self):
        candidate = mw.Candidate(
            mailbox="copia2@empresa.exemplo.com.br", uid=b"1", sender="remetente@example.com",
            received_at=mw.parsedate_to_datetime("Thu, 01 Oct 2026 10:00:00 -0300"),
            filename="09.2026.rar", rar_bytes=b"abc", fingerprint="ignoreme")
        with tempfile.TemporaryDirectory() as directory, \
             patch.object(mw, "PROCESSED_LOG", Path(directory) / "log.jsonl"):
            mw.mark_candidate(candidate, "enviado-para-revisao")
            self.assertNotIn(candidate.fingerprint, mw.processed_fingerprints())

    def test_only_the_logged_in_account_is_scanned(self):
        mailboxes = mw.configured_mailboxes("op@empresa.exemplo.com.br", "secret")
        self.assertEqual([(m.address, m.password) for m in mailboxes], [("op@empresa.exemplo.com.br", "secret")])
        self.assertEqual(mw.configured_mailboxes("op@empresa.exemplo.com.br", ""), [])
        self.assertEqual(mw.configured_mailboxes("", "secret"), [])


if __name__ == "__main__":
    unittest.main()

