"""Scans the logged-in operator's Hostinger mailbox for the monthly RAR package."""

import email
import email.policy
import hashlib
import imaplib
import json
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

try:
    from .monthly_package import RAR_NAME_PATTERN
except ImportError:  # Direct app/ import used by the existing test suite.
    from monthly_package import RAR_NAME_PATTERN


IMAP_HOST = "imap.hostinger.com"
IMAP_PORT = 993
SEARCH_WINDOW_DAYS = 10
IMAP_TIMEOUT_SECONDS = 30  # a stalled server must not hang /wizard/verificar-caixa forever
PROCESSED_LOG = Path(__file__).resolve().parent.parent / "work" / "wizard-processed.jsonl"
PROCESSED_STATUSES = {"rejeitado", "concluido"}


@dataclass(frozen=True)
class MailboxConfig:
    address: str
    password: str


@dataclass
class Candidate:
    mailbox: str
    uid: bytes
    sender: str
    received_at: datetime
    filename: str
    rar_bytes: bytes
    fingerprint: str


def configured_mailboxes(account_email, account_password):
    """Only the logged-in operator's own inbox: the session's credentials, never stored."""
    if account_email and account_password:
        return [MailboxConfig(account_email, account_password)]
    return []


def _rar_attachment(message):
    for part in message.walk():
        # policy.default decodes RFC 2047 / RFC 2231 filenames (common from Outlook).
        filename = part.get_filename()
        if filename and RAR_NAME_PATTERN.match(filename):
            rar_bytes = part.get_payload(decode=True)
            if rar_bytes is not None:
                return filename, rar_bytes
    return None, None


OLDEST = datetime.min.replace(tzinfo=timezone.utc)


def _received_at(message):
    """Date header as an aware datetime; a missing or malformed one sorts as very old."""
    try:
        header = message["Date"]
        if not header:
            return OLDEST
        received_at = parsedate_to_datetime(str(header))
    except (TypeError, ValueError, IndexError):
        return OLDEST
    if received_at.tzinfo is None:
        # A Date header without a UTC offset parses to a naive datetime;
        # normalize it so sorting never mixes naive and aware values.
        received_at = received_at.replace(tzinfo=timezone.utc)
    return received_at


def _flatten(fetch_data):
    chunks = []
    for item in fetch_data or []:
        parts = item if isinstance(item, tuple) else (item,)
        chunks.extend(part for part in parts if isinstance(part, bytes))
    return b" ".join(chunks)


def _may_have_rar(structure):
    """Cheap BODYSTRUCTURE pre-filter: only download messages that could carry a .rar.

    "rar" covers plain/RFC 2231 names and rar MIME types; "=?" covers RFC 2047
    encoded-word names whose text is hidden in base64/quoted-printable.
    """
    lowered = structure.lower()
    return b"rar" in lowered or b"=?" in lowered


def _candidates_in_mailbox(mailbox):
    since = (datetime.now() - timedelta(days=SEARCH_WINDOW_DAYS)).strftime("%d-%b-%Y")
    candidates = []
    imap = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, timeout=IMAP_TIMEOUT_SECONDS)
    try:
        imap.login(mailbox.address, mailbox.password)
        status, _ = imap.select("INBOX", readonly=True)
        if status != "OK":
            raise imaplib.IMAP4.error(f"Não foi possível abrir a caixa de entrada de {mailbox.address}.")
        status, data = imap.search(None, f'(SINCE "{since}")')
        if status != "OK" or not data or not data[0]:
            return candidates
        for uid in data[0].split():
            status, structure = imap.fetch(uid, "(BODYSTRUCTURE)")
            if status != "OK" or not _may_have_rar(_flatten(structure)):
                continue
            status, fetch_data = imap.fetch(uid, "(BODY.PEEK[])")
            if status != "OK":
                continue
            raw = next((item[1] for item in fetch_data if isinstance(item, tuple)), None)
            if raw is None:
                continue
            message = email.message_from_bytes(raw, policy=email.policy.default)
            filename, rar_bytes = _rar_attachment(message)
            if filename is None:
                continue
            candidates.append(Candidate(
                mailbox=mailbox.address, uid=uid, sender=str(message.get("From", "")),
                received_at=_received_at(message), filename=filename, rar_bytes=rar_bytes,
                fingerprint=hashlib.sha256(rar_bytes).hexdigest()))
    finally:
        try:
            imap.logout()
        except (OSError, imaplib.IMAP4.error):
            pass
    return candidates


def find_next_candidate(exclude_fingerprints, account_email, account_password):
    all_candidates = []
    for mailbox in configured_mailboxes(account_email, account_password):
        try:
            all_candidates.extend(_candidates_in_mailbox(mailbox))
        except (OSError, imaplib.IMAP4.error):
            # A connection/login/protocol failure on one mailbox must not stop
            # the other mailbox from being scanned this run.
            continue
    matches = [candidate for candidate in all_candidates
               if candidate.fingerprint not in exclude_fingerprints]
    if not matches:
        return None
    # Most recent send wins: within the short search window, a newer message supersedes
    # an older one (e.g. a same-week resend/correction), rather than queuing the oldest first.
    matches.sort(key=lambda candidate: candidate.received_at, reverse=True)
    return matches[0]


def processed_fingerprints():
    if not PROCESSED_LOG.exists():
        return set()
    result = set()
    for line in PROCESSED_LOG.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if record.get("status") in PROCESSED_STATUSES:
            result.add(record["fingerprint"])
    return result


def mark_candidate(candidate, status):
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "status": status, "mailbox": candidate.mailbox,
              "filename": candidate.filename, "fingerprint": candidate.fingerprint}
    PROCESSED_LOG.parent.mkdir(parents=True, exist_ok=True)
    with PROCESSED_LOG.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
