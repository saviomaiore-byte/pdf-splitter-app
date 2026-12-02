"""Reviewed Hostinger SMTP delivery with preview, test, and live modes."""

import base64
import imaplib
import json
import os
import re
import secrets
import smtplib
import ssl
import threading
import time
from email.message import EmailMessage
from email.policy import SMTP
from email.utils import formatdate, make_msgid
from pathlib import Path
from urllib.parse import urlsplit

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse

try:
    from .email_send import SENDER, RECIPIENTS, PRODUCTION_CC, MAX_REQUEST, MAX_MESSAGE_BYTES, _validated_messages
except ImportError:  # Direct app/ import used by the existing test suite.
    from email_send import SENDER, RECIPIENTS, PRODUCTION_CC, MAX_REQUEST, MAX_MESSAGE_BYTES, _validated_messages


router = APIRouter(prefix="/email-test")
HOST = "smtp.hostinger.com"
PORT = 465

# Embedded (CID) branding images for htmlMessage()'s <img src="cid:...">. The server's own
# hostname is internal-only (pdf-splitter.empresa.local), unreachable from a representative's
# inbox, so the logos travel inside the message itself rather than as a linked URL.
# Operators log in with their OWN mailbox (searched for the monthly package); every report
# is still sent from SENDER, whose password therefore lives on the server, root-owned,
# set with deploy/servidor/contas.sh. Both files are re-read on every request.
SENDER_PASSWORD_FILE = Path(os.environ.get("EMAIL_SENDER_PASSWORD_FILE", "/etc/pdf-splitter/remetente"))
OPERATORS_FILE = Path(os.environ.get("EMAIL_OPERATORS_FILE", "/etc/pdf-splitter/operadores"))


def _sender_password():
    try:
        return SENDER_PASSWORD_FILE.read_text(encoding="utf-8").rstrip("\r\n")
    except OSError:
        return ""


def _allowed_operators():
    """Lower-cased e-mails allowed to log in; without the file, only SENDER (no lockout)."""
    try:
        lines = OPERATORS_FILE.read_text(encoding="utf-8").splitlines()
    except OSError:
        return {SENDER.lower()}
    return {line.strip().lower() for line in lines if line.strip() and not line.lstrip().startswith("#")}


LOGO_DIR = Path(__file__).resolve().parent / "static"
LOGO_HEADER_CID = "logo-header@empresa.exemplo.com.br"
LOGO_FOOTER_CID = "logo-footer@empresa.exemplo.com.br"
# Logos opcionais: coloque `logo-header-m.png` e `logo-wordmark-footer.png` em app/static.
# Sem os arquivos, usa um PNG transparente de 1x1 pixel.
_PNG_VAZIO = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
    "0000000d49444154789c6360606060000000050001a5f645400000000049454e44ae426082"
)


def _logo(nome):
    try:
        return (LOGO_DIR / nome).read_bytes()
    except OSError:
        return _PNG_VAZIO


LOGO_HEADER_BYTES = _logo("logo-header-m.png")
LOGO_FOOTER_BYTES = _logo("logo-wordmark-footer.png")
IMAP_HOST = "imap.hostinger.com"
IMAP_PORT = 993
COOKIE = "pdf_splitter_smtp_test"
SESSION_SECONDS = 8 * 60 * 60
AUDIT = Path(__file__).resolve().parent.parent / "work" / "email-test-history.jsonl"
_sessions = {}
_lock = threading.Lock()
_attempted_in_process = set()


def _mode():
    return os.environ.get("EMAIL_DELIVERY_MODE", "preview").strip().lower()


def _config_checks():
    origin = os.environ.get("EMAIL_TEST_ORIGIN", "").strip().rstrip("/")
    uri = urlsplit(origin)
    return {
        "originValid": uri.scheme == "https" and uri.hostname == "pdf-splitter.empresa.local"
                       and not uri.path and not uri.query and not uri.fragment,
    }


def _origin_config():
    """The HTTPS origin only: who the operator really is comes from their own login
    (real mailbox password, checked against Hostinger on every /login), not a server secret.
    """
    if not _config_checks()["originValid"]:
        return None
    return {"origin": os.environ["EMAIL_TEST_ORIGIN"].strip().rstrip("/")}


def _session(request):
    key = request.cookies.get(COOKIE, "")
    with _lock:
        session = _sessions.get(key)
        if session and session["expires"] > time.time():
            return session
        _sessions.pop(key, None)
    return None


def _same_origin(request, config):
    return request.headers.get("origin", "") == config["origin"]


def require_operator_session(request: Request):
    """Router dependency: an unlocked operator session for the current mode, plus CSRF.

    Returns the session dict (callers that need the operator's live mailbox password,
    e.g. the wizard's mailbox scan, add this as an explicit parameter to read it).

    Every request must carry the session cookie and its X-CSRF-Token (a custom header a
    cross-site page cannot set). Non-GET requests must also come from the configured
    origin; same-origin GET fetches carry no Origin header, so a GET is only refused
    when it carries a *different* one.
    """
    mode = _mode()
    config = _origin_config()
    session = _session(request)
    if not config or not session or session.get("mode") != mode:
        raise HTTPException(401, "Faça login com a conta de e-mail antes de usar o assistente.")
    origin = request.headers.get("origin")
    if request.method in {"GET", "HEAD"}:
        origin_ok = origin is None or origin == config["origin"]
    else:
        origin_ok = origin == config["origin"]
    supplied = request.headers.get("x-csrf-token", "").encode("utf-8", "surrogateescape")
    if not origin_ok or not secrets.compare_digest(supplied, session["csrf"].encode("ascii")):
        raise HTTPException(403, "Origem ou sessão inválida.")
    return session


@router.get("/status")
def status(request: Request):
    mode = _mode()
    config = _origin_config()
    session = _session(request)
    # sessionActive: operator logged in for this mode (also possible in preview, where
    # /send still refuses outright, so nothing can be sent regardless).
    session_active = bool(config and session and session.get("mode") == mode)
    connected = bool(session_active and mode in {"test", "live"})
    return {"configured": bool(config), "connected": connected, "sender": SENDER,
            "mode": mode, "sendEnabled": mode in {"test", "live"},
            "sessionActive": session_active,
            "operator": session.get("email") if session_active else None,
            "senderReady": bool(_sender_password()),
            "recipients": RECIPIENTS if mode == "test" else [],
            "cc": PRODUCTION_CC if mode != "test" else [],
            "csrf": session["csrf"] if session_active else None,
            "provider": "Hostinger SMTP", "sentCopyEnabled": True,
            "maxMessageBytes": MAX_MESSAGE_BYTES, "setup": _config_checks()}


@router.post("/login")
async def login(request: Request):
    mode = _mode()
    config = _origin_config()
    if not config:
        raise HTTPException(503, "Configure o endereço (origem) HTTPS no servidor antes de entrar.")
    if not _same_origin(request, config):
        raise HTTPException(403, "Origem inválida.")
    try:
        body = await request.body()
        if len(body) > 2048:
            raise HTTPException(413, "Solicitação acima do limite.")
        payload = json.loads(body)
    except ValueError as exc:
        raise HTTPException(400, "Solicitação inválida.") from exc
    email = payload.get("email", "") if isinstance(payload, dict) else ""
    password = payload.get("password", "") if isinstance(payload, dict) else ""
    email = email.strip().lower() if isinstance(email, str) else ""
    if not email or email not in _allowed_operators():
        raise HTTPException(401, "Esta conta não está autorizada a usar o PDF Splitter. Peça para incluí-la na lista de operadores.")
    if not isinstance(password, str) or not password:
        raise HTTPException(401, "Informe a senha da caixa de e-mail.")
    # Real login every time: the operator's password is never stored on the server, only kept
    # in this session's memory once Hostinger itself confirms it (it is used to search their inbox).
    _verify_mail_accounts(email, password)
    token = secrets.token_urlsafe(32)
    with _lock:
        _sessions[token] = {"csrf": secrets.token_urlsafe(32), "mode": mode, "email": email,
                            "password": password, "expires": time.time() + SESSION_SECONDS}
    response = JSONResponse({"connected": mode in {"test", "live"}, "sessionActive": True})
    response.set_cookie(COOKIE, token, max_age=SESSION_SECONDS,
                        httponly=True, secure=True, samesite="strict")
    return response


def _verify_mail_accounts(email, password):
    try:
        with imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=20) as imap:
            imap.login(email, password)
    except (OSError, imaplib.IMAP4.error) as exc:
        raise HTTPException(401, f"Não foi possível entrar com {email}. Confira o e-mail e a senha.") from exc


def _message(item):
    source = item["graph"]["message"]
    to = [entry["emailAddress"]["address"] for entry in source["toRecipients"]]
    cc = [entry["emailAddress"]["address"] for entry in source["ccRecipients"]]
    message = EmailMessage()
    message["From"] = SENDER
    message["To"] = ", ".join(to)
    if cc:
        message["Cc"] = ", ".join(cc)
    message["Subject"] = source["subject"]
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain="empresa.exemplo.com.br")
    message.set_content("Este relatório contém conteúdo HTML. Abra-o em um cliente de e-mail compatível.")
    message.add_alternative(source["body"]["content"], subtype="html")
    html_part = message.get_payload()[-1]  # the text/html alternative just added, not the plain-text one
    html_part.add_related(LOGO_HEADER_BYTES, maintype="image", subtype="png", cid=f"<{LOGO_HEADER_CID}>")
    html_part.add_related(LOGO_FOOTER_BYTES, maintype="image", subtype="png", cid=f"<{LOGO_FOOTER_CID}>")
    for attachment in source["attachments"]:
        message.add_attachment(base64.b64decode(attachment["contentBytes"]),
                               maintype="application", subtype="pdf", filename=attachment["name"])
    return message


def _sent_folder(imap):
    configured = os.environ.get("EMAIL_IMAP_SENT_FOLDER", "").strip()
    status, folders = imap.list()
    if status != "OK" or not folders:
        raise RuntimeError("Não foi possível listar as pastas IMAP.")
    candidates = []
    for line in folders:
        value = line.decode("utf-8", errors="replace") if isinstance(line, bytes) else str(line)
        match = re.match(r'\(([^)]*)\)\s+"[^"]+"\s+("[^"]+"|\S+)$', value)
        if not match:
            continue
        flags, folder = match.groups()
        folder = folder.strip('"')
        candidates.append((flags.lower(), folder))
    if configured:
        for _, folder in candidates:
            if folder == configured:
                return folder
        raise RuntimeError("A pasta IMAP configurada não foi encontrada.")
    for flags, folder in candidates:
        if "\\sent" in flags:
            return folder
    for preferred in ("Sent", "Sent Items", "Enviados"):
        for _, folder in candidates:
            if folder.casefold() == preferred.casefold():
                return folder
    raise RuntimeError("Pasta Enviados não encontrada no IMAP.")


class _MailSession:
    """One SMTP + one IMAP connection, opened once and reused for a whole /send batch.

    Reconnecting (full TLS handshake + login, twice) for every single message was most of
    where the time went: ~14s average per message in the first real run, for batches of PDFs
    rarely more than a few MB. The actual message bytes barely matter at that scale.
    """
    def __init__(self, password):
        self.password = password

    def __enter__(self):
        self._smtp_cm = smtplib.SMTP_SSL(HOST, PORT, timeout=30, context=ssl.create_default_context())
        self.smtp = self._smtp_cm.__enter__()
        self.smtp.login(SENDER, self.password)
        self._imap_cm = imaplib.IMAP4_SSL(IMAP_HOST, IMAP_PORT, ssl_context=ssl.create_default_context(), timeout=30)
        self.imap = self._imap_cm.__enter__()
        self.imap.login(SENDER, self.password)
        self.sent_folder = _sent_folder(self.imap)
        return self

    def __exit__(self, exc_type, exc, tb):
        for cm in (getattr(self, "_smtp_cm", None), getattr(self, "_imap_cm", None)):
            if cm is None:
                continue
            try:
                cm.__exit__(exc_type, exc, tb)
            except (OSError, smtplib.SMTPException, imaplib.IMAP4.error):
                pass
        return False

    def send(self, item):
        message = _message(item)
        content = message.as_bytes(policy=SMTP)
        source = item["graph"]["message"]
        recipients = [entry["emailAddress"]["address"] for field in ("toRecipients", "ccRecipients")
                      for entry in source[field]]
        refused = self.smtp.sendmail(SENDER, recipients, content)
        if refused:
            raise RuntimeError("O servidor SMTP recusou um ou mais destinatários.")
        # SMTP delivery does not place a message in the IMAP Sent folder. A failed
        # append must not cause a second SMTP submission of the same message.
        try:
            status, _ = self.imap.append(self.sent_folder, "\\Seen", imaplib.Time2Internaldate(time.time()), content)
            return status == "OK"
        except (OSError, imaplib.IMAP4.error):
            return False


def _send(password, item):
    """Single-message convenience path (used standalone, e.g. by tests); the /send route
    below uses _MailSession directly to share one connection across the whole batch."""
    with _MailSession(password) as mail:
        return mail.send(item)


def _previous_attempts():
    if not AUDIT.exists():
        return set()
    result = set()
    for line in AUDIT.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
            if record.get("status") in {"accepted", "uncertain"}:
                result.add(record["fingerprint"])
        except (ValueError, KeyError):
            continue
    return result


def _audit(item, status, mode, error=None, sent_copy=None, operator=None):
    source = item["graph"]["message"]
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
              "status": status, "transport": "smtp", "mode": mode, "sender": SENDER,
              "recipients": [entry["emailAddress"]["address"] for entry in source["toRecipients"]],
              "cc": [entry["emailAddress"]["address"] for entry in source["ccRecipients"]],
              "code": item["code"],
              "subject": item["subject"], "attachments": item["file_names"],
              "fingerprint": item["fingerprint"]}
    if error:
        record["error"] = error
    if sent_copy is not None:
        record["sent_copy"] = sent_copy
    if operator:
        record["operator"] = operator
    with AUDIT.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


@router.post("/send")
async def send(request: Request):
    mode = _mode()
    if mode not in {"test", "live"}:
        raise HTTPException(403, "Envio desativado. O lote está somente em prévia.")
    config = _origin_config()
    session = _session(request)
    if not config or not session or session.get("mode") != mode:
        raise HTTPException(401, "Entre com a conta de e-mail antes de enviar.")
    if not _same_origin(request, config) or request.headers.get("x-csrf-token") != session["csrf"]:
        raise HTTPException(403, "Origem ou sessão inválida.")
    content = await request.body()
    if len(content) > MAX_REQUEST:
        raise HTTPException(413, "Solicitação acima do limite de anexos.")
    try:
        items = _validated_messages(json.loads(content), mode=mode)
    except ValueError as exc:
        raise HTTPException(400, "Dados do lote inválidos.") from exc
    accepted, skipped, failed, copy_warnings = [], [], [], []
    with _lock:
        try:
            AUDIT.parent.mkdir(parents=True, exist_ok=True)
            with AUDIT.open("a", encoding="utf-8"):
                pass
            prior = _previous_attempts() | _attempted_in_process
        except OSError as exc:
            raise HTTPException(503, "Histórico indisponível; nenhum e-mail foi enviado.") from exc
        to_send = []
        for item in items:
            if item["fingerprint"] in prior:
                skipped.append({"code": item["code"], "reason": "Envio anterior ou resultado incerto; confira o histórico."})
            else:
                to_send.append(item)
        # One SMTP + one IMAP connection for the whole batch (see _MailSession) instead of
        # reconnecting per message -- opened only if there is actually something to send.
        sender_password = _sender_password()
        if to_send and not sender_password:
            raise HTTPException(503, f"A senha de envio da conta {SENDER} não está configurada no servidor. Nenhum e-mail foi enviado.")
        if to_send:
            try:
                mail = _MailSession(sender_password).__enter__()
            except (OSError, smtplib.SMTPException, imaplib.IMAP4.error, RuntimeError) as exc:
                raise HTTPException(502, "Não foi possível conectar à conta de e-mail. Nenhuma mensagem foi enviada neste lote.") from exc
            try:
                for item in to_send:
                    # Record the attempt first. A disconnected SMTP session can leave the
                    # delivery result uncertain, so automatic retry must never duplicate it.
                    try:
                        _audit(item, "uncertain", mode, "Tentativa iniciada; conferir antes de reenviar.", operator=session.get("email"))
                    except OSError as exc:
                        raise HTTPException(503, "Histórico indisponível; nenhum e-mail foi enviado.") from exc
                    prior.add(item["fingerprint"])
                    _attempted_in_process.add(item["fingerprint"])
                    try:
                        copy_saved = mail.send(item)
                        accepted.append(item["code"])
                        if copy_saved is False:
                            copy_warnings.append(item["code"])
                        try:
                            _audit(item, "accepted", mode, sent_copy=copy_saved is not False, operator=session.get("email"))
                        except OSError:
                            failed.append({"code": item["code"], "error": "SMTP aceitou a mensagem, mas o histórico falhou. Confira a caixa antes de reenviar."})
                            break
                    except (OSError, smtplib.SMTPException, RuntimeError) as exc:
                        # A dropped connection can happen after the server already queued the message --
                        # smtplib has no way to tell "definitely not sent" from "sent, confirmation lost".
                        # Audited as "uncertain" (like the pre-attempt record), which _previous_attempts()
                        # already protects against auto-retry; an "failed" status here was wrongly treated
                        # as safe to retry and caused two real representatives to receive their report twice.
                        try:
                            _audit(item, "uncertain", mode, type(exc).__name__, operator=session.get("email"))
                        except OSError:
                            pass
                        failed.append({"code": item["code"], "error": "Falha ou resultado incerto no SMTP. Confira a caixa de enviados antes de tentar novamente."})
                        break
            finally:
                mail.__exit__(None, None, None)
    return {"accepted": accepted, "skipped": skipped, "failed": failed,
            "sentCopyWarnings": copy_warnings,
            "meaning": "Aceito pelo servidor SMTP; a entrega na caixa de entrada ainda não foi confirmada."}
