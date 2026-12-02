"""Microsoft 365 test delivery. No representative address can reach Graph here."""

import base64
import hashlib
import json
import os
import re
import secrets
import threading
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request as UrlRequest, urlopen

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import RedirectResponse


router = APIRouter(prefix="/email-test")
SENDER = "financeiro@empresa.exemplo.com.br"
RECIPIENTS = ("teste1@exemplo.com.br", "teste2@exemplo.com.br")
PRODUCTION_CC = ("copia1@empresa.exemplo.com.br", "copia2@empresa.exemplo.com.br")
SCOPES = ["User.Read", "Mail.Send"]
COOKIE = "pdf_splitter_ms365_test"
SESSION_SECONDS = 8 * 60 * 60
MAX_REQUEST = 32 * 1024 * 1024
MAX_PDF = 18 * 1024 * 1024
MAX_MESSAGE_BYTES = 18 * 1024 * 1024
MAX_BATCH_BYTES = 50 * 1024 * 1024
MAX_MESSAGE_PDFS = 12
MAX_MESSAGES = 30
AUDIT = Path(__file__).resolve().parent.parent / "work" / "email-test-history.jsonl"
_sessions = {}
_lock = threading.Lock()
_accepted_in_process = set()


def _config():
    keys = ("MS365_TENANT_ID", "MS365_CLIENT_ID", "MS365_CLIENT_SECRET", "MS365_REDIRECT_URI")
    values = [os.environ.get(key, "").strip() for key in keys]
    if not all(_config_checks().values()):
        return None
    tenant, client_id, secret, redirect = values
    return {"tenant": tenant, "client_id": client_id, "secret": secret, "redirect": redirect}


def _config_checks():
    tenant = os.environ.get("MS365_TENANT_ID", "").strip()
    client_id = os.environ.get("MS365_CLIENT_ID", "").strip()
    secret = os.environ.get("MS365_CLIENT_SECRET", "").strip()
    uri = urlsplit(os.environ.get("MS365_REDIRECT_URI", "").strip())
    return {
        "tenantIdValid": bool(re.fullmatch(r"[0-9a-fA-F-]{36}", tenant)),
        "clientIdValid": bool(re.fullmatch(r"[0-9a-fA-F-]{36}", client_id)),
        "secretPresent": bool(secret),
        "redirectValid": (uri.path == "/email-test/callback" and not uri.query and not uri.fragment
                          and (uri.scheme == "https" or (uri.scheme == "http" and uri.hostname in {"localhost", "127.0.0.1"}))),
    }


def _msal():
    try:
        import msal
    except ImportError as exc:
        raise HTTPException(503, "Instale as dependências de envio Microsoft 365 no servidor.") from exc
    return msal


def _client(config, cache=None):
    return _msal().ConfidentialClientApplication(
        config["client_id"],
        authority=f'https://login.microsoftonline.com/{config["tenant"]}',
        client_credential=config["secret"], token_cache=cache,
    )


def _session(request):
    key = request.cookies.get(COOKIE, "")
    with _lock:
        session = _sessions.get(key)
        if session and session["expires"] > time.time():
            return key, session
        _sessions.pop(key, None)
    return None, None


def _token(config, session):
    if not session or session.get("account") != SENDER:
        return None
    msal = _msal()
    cache = msal.SerializableTokenCache()
    cache.deserialize(session["cache"])
    client = _client(config, cache)
    accounts = client.get_accounts()
    result = client.acquire_token_silent(SCOPES, account=accounts[0]) if accounts else None
    if cache.has_state_changed:
        session["cache"] = cache.serialize()
    return result.get("access_token") if result else None


def _graph(method, path, token, payload=None):
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    headers = {"Authorization": f"Bearer {token}", "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json; charset=utf-8"
    request = UrlRequest("https://graph.microsoft.com/v1.0" + path, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=25) as response:
            body = response.read(65536)
            return response.status, json.loads(body) if body else None
    except HTTPError as exc:
        detail = exc.read(2048).decode("utf-8", errors="replace")
        raise RuntimeError(f"Microsoft Graph retornou HTTP {exc.code}: {detail}") from exc
    except URLError as exc:
        raise RuntimeError("Não foi possível conectar ao Microsoft Graph.") from exc


@router.get("/status")
def status(request: Request):
    config = _config()
    _, session = _session(request)
    connected = bool(config and _token(config, session)) if session else False
    return {"configured": bool(config), "connected": connected, "sender": SENDER,
            "recipients": RECIPIENTS, "csrf": session["csrf"] if connected else None,
            "setup": _config_checks()}


@router.get("/login")
def login(request: Request):
    config = _config()
    if not config:
        raise HTTPException(503, "Registro Microsoft Entra ainda não configurado no servidor.")
    msal = _msal()
    cache = msal.SerializableTokenCache()
    flow = _client(config, cache).initiate_auth_code_flow(
        SCOPES, redirect_uri=config["redirect"], prompt="select_account")
    if "auth_uri" not in flow:
        raise HTTPException(503, "Não foi possível iniciar o login Microsoft.")
    key = secrets.token_urlsafe(32)
    with _lock:
        _sessions[key] = {"flow": flow, "cache": cache.serialize(), "csrf": secrets.token_urlsafe(32),
                          "expires": time.time() + SESSION_SECONDS}
    response = RedirectResponse(flow["auth_uri"], status_code=302)
    response.set_cookie(COOKIE, key, max_age=SESSION_SECONDS, httponly=True, samesite="lax",
                        secure=urlsplit(config["redirect"]).scheme == "https")
    return response


@router.get("/callback")
def callback(request: Request):
    config = _config()
    _, session = _session(request)
    if not config or not session or not session.get("flow"):
        raise HTTPException(401, "Sessão de login expirada. Inicie o login novamente.")
    msal = _msal()
    cache = msal.SerializableTokenCache()
    cache.deserialize(session["cache"])
    try:
        result = _client(config, cache).acquire_token_by_auth_code_flow(session.pop("flow"), dict(request.query_params))
    except ValueError as exc:
        raise HTTPException(400, "Resposta de login inválida.") from exc
    if "access_token" not in result:
        raise HTTPException(401, "Login Microsoft não autorizado para envio.")
    try:
        _, profile = _graph("GET", "/me?$select=mail,userPrincipalName", result["access_token"])
    except RuntimeError as exc:
        raise HTTPException(502, str(exc)) from exc
    identities = {str(profile.get(field, "")).lower() for field in ("mail", "userPrincipalName")}
    if SENDER not in identities:
        raise HTTPException(403, "Entre com a conta financeiro@empresa.exemplo.com.br.")
    session["account"] = SENDER
    session["cache"] = cache.serialize()
    session["expires"] = time.time() + SESSION_SECONDS
    return RedirectResponse("/static/emails.html", status_code=303)


def _validated_messages(raw, *, mode="test"):
    confirmation = "ENVIAR TESTE PARA 2 CONTAS" if mode == "test" else "ENVIAR REPRESENTANTES"
    if mode not in {"test", "live"} or not isinstance(raw, dict) or raw.get("confirmation") != confirmation:
        raise HTTPException(400, "Confirmação explícita ausente.")
    messages = raw.get("messages")
    if not isinstance(messages, list) or not 1 <= len(messages) <= MAX_MESSAGES:
        raise HTTPException(400, "Selecione de 1 a 30 mensagens revisadas.")
    result, seen, total = [], set(), 0
    for item in messages:
        if not isinstance(item, dict) or item.get("reviewed") is not True:
            raise HTTPException(400, "Há mensagem sem revisão concluída.")
        code, subject, html = item.get("code"), item.get("subject"), item.get("html")
        if not isinstance(code, str) or not re.fullmatch(r"\d{1,12}", code) or code in seen:
            raise HTTPException(400, "Código inválido ou repetido no lote.")
        prefix = "[TESTE] RELATÓRIOS " if mode == "test" else "RELATÓRIOS "
        if not isinstance(subject, str) or not subject.startswith(prefix) or len(subject) > 300:
            raise HTTPException(400, "Assunto inválido para o modo de envio.")
        # Only "<report>/<year> (ref.: <ref>/<year>)" is stable across re-runs: the company-name
        # suffix is read from source text and can come back with different accents/encoding each
        # time (e.g. "REPRESENTACOES" vs "REPRESENTAÇÕES"), which defeated fingerprint dedup and
        # resent a representative's report because the subject text itself had changed slightly.
        period_match = re.match(r"(?:\[TESTE\] )?RELATÓRIOS (\d{2}/\d{4} \(ref\.: \d{2}/\d{4}\))", subject)
        if not period_match:
            raise HTTPException(400, "Assunto sem o período do relatório.")
        period = period_match.group(1)
        if mode == "live":
            to, cc = item.get("to"), item.get("cc")
            if (not isinstance(to, list) or not 1 <= len(to) <= 5 or
                not isinstance(cc, list) or tuple(cc) != PRODUCTION_CC):
                raise HTTPException(400, "Destinatários ou cópias divergentes da revisão.")
            if any(not isinstance(address, str) or not re.fullmatch(r"[^\s@;,<>]+@[^\s@;,<>]+\.[^\s@;,<>]+", address) for address in to):
                raise HTTPException(400, "E-mail de representante inválido.")
            if len(set(address.casefold() for address in [*to, *cc])) != len(to) + len(cc):
                raise HTTPException(400, "Endereço de e-mail repetido entre destinatários e cópias.")
        else:
            to, cc = RECIPIENTS, ()
        if not isinstance(html, str) or not html.startswith("<!doctype html>") or len(html) > 100_000:
            raise HTTPException(400, "Corpo do e-mail inválido.")
        files = item.get("attachments")
        if not isinstance(files, list) or not 1 <= len(files) <= MAX_MESSAGE_PDFS:
            raise HTTPException(400, "Mensagem sem PDFs ou acima do limite de anexos.")
        attachments, size = [], 0
        for file in files:
            if not isinstance(file, dict) or not isinstance(file.get("name"), str) or not isinstance(file.get("data"), str):
                raise HTTPException(400, "Anexo inválido.")
            name = file["name"]
            if not name.startswith(code + " - ") or not name.lower().endswith(".pdf") or any(c in name for c in "/\\\r\n"):
                raise HTTPException(400, "PDF não corresponde ao representante.")
            try:
                content = base64.b64decode(file["data"], validate=True)
            except (ValueError, base64.binascii.Error) as exc:
                raise HTTPException(400, "PDF com codificação inválida.") from exc
            if not content.startswith(b"%PDF-") or not content:
                raise HTTPException(400, "PDF inválido.")
            if len(content) > MAX_PDF:
                raise HTTPException(400, f"PDF {name} excede o limite de 18 MB do teste.")
            size += len(content)
            attachments.append({"@odata.type": "#microsoft.graph.fileAttachment", "name": name,
                                "contentType": "application/pdf", "contentBytes": base64.b64encode(content).decode("ascii")})
        if size > MAX_MESSAGE_BYTES:
            raise HTTPException(400, f"Anexos da mensagem {code}: {size / 1024 / 1024:.1f} MB; limite de 18 MB. Reduza os PDFs antes de enviar.")
        total += size
        if total > MAX_BATCH_BYTES:
            raise HTTPException(400, "O lote excede 50 MB de PDFs. Envie as mensagens revisadas individualmente ou em lotes menores.")
        seen.add(code)
        # Identity for dedup is the representative + reporting period + recipients -- never the
        # full subject (company-name text varies), the HTML body, or PDF bytes. Splitting the
        # same source .rar again regenerates PDFs with different bytes each time (pymupdf isn't
        # byte-stable across runs), which let a re-run defeat fingerprint-based dedup and resend
        # the same representative's report for the same month. Found live during the first run.
        fingerprint_parts = [code, period]
        if mode == "live":
            fingerprint_parts.extend([to, cc])
        fingerprint = hashlib.sha256(json.dumps(fingerprint_parts,
            ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        result.append({"code": code, "subject": subject, "fingerprint": fingerprint,
                       "file_names": [file["name"] for file in attachments],
                       "graph": {"message": {"subject": subject, "body": {"contentType": "HTML", "content": html},
                              "toRecipients": [{"emailAddress": {"address": address}} for address in to],
                              "ccRecipients": [{"emailAddress": {"address": address}} for address in cc], "bccRecipients": [], "attachments": attachments},
                              "saveToSentItems": True}})
    return result


def _accepted_fingerprints():
    if not AUDIT.exists():
        return set()
    result = set()
    for line in AUDIT.read_text(encoding="utf-8").splitlines():
        try:
            record = json.loads(line)
            if record.get("status") == "accepted":
                result.add(record["fingerprint"])
        except (ValueError, KeyError):
            continue
    return result


def _ensure_audit_writable():
    try:
        AUDIT.parent.mkdir(parents=True, exist_ok=True)
        with AUDIT.open("a", encoding="utf-8"):
            pass
    except OSError as exc:
        raise HTTPException(503, "Histórico de envio indisponível; nenhum e-mail foi disparado.") from exc


def _audit(item, status, error=None):
    AUDIT.parent.mkdir(parents=True, exist_ok=True)
    record = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "status": status,
              "sender": SENDER, "recipients": RECIPIENTS, "code": item["code"],
              "subject": item["subject"], "attachments": item["file_names"],
              "fingerprint": item["fingerprint"]}
    if error:
        record["error"] = str(error)[:500]
    with AUDIT.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


@router.post("/send")
async def send(request: Request):
    config = _config()
    _, session = _session(request)
    if not config or not session:
        raise HTTPException(401, "Entre com a conta Microsoft 365 da Financeiro.")
    origin = request.headers.get("origin", "")
    redirect = urlsplit(config["redirect"])
    if origin != f"{redirect.scheme}://{redirect.netloc}" or request.headers.get("x-csrf-token") != session["csrf"]:
        raise HTTPException(403, "Origem ou confirmação da sessão inválida.")
    token = _token(config, session)
    if not token:
        raise HTTPException(401, "Sessão Microsoft expirada. Entre novamente.")
    content = await request.body()
    if len(content) > MAX_REQUEST:
        raise HTTPException(413, "Lote acima do limite do teste.")
    try:
        messages = _validated_messages(json.loads(content))
    except ValueError as exc:
        raise HTTPException(400, "Dados do lote inválidos.") from exc
    accepted, skipped, failed = [], [], []
    with _lock:
        _ensure_audit_writable()
        prior = _accepted_fingerprints() | _accepted_in_process
        for item in messages:
            if item["fingerprint"] in prior:
                skipped.append({"code": item["code"], "reason": "Já aceito anteriormente; não reenviado."})
                continue
            try:
                status_code, _ = _graph("POST", "/me/sendMail", token, item["graph"])
                if status_code != 202:
                    raise RuntimeError(f"Microsoft Graph retornou HTTP {status_code}.")
                prior.add(item["fingerprint"])
                _accepted_in_process.add(item["fingerprint"])
                accepted.append(item["code"])
                try:
                    _audit(item, "accepted")
                except OSError:
                    failed.append({"code": item["code"], "error":
                                   "Aceito pela Microsoft, mas falhou o histórico local. Não reenvie sem conferir a caixa de enviados."})
                    break
            except RuntimeError as exc:
                try:
                    _audit(item, "failed", exc)
                except OSError:
                    pass
                failed.append({"code": item["code"], "error": str(exc)[:250]})
                break
    return {"accepted": accepted, "skipped": skipped, "failed": failed,
            "meaning": "Aceito pelo Microsoft Graph; a entrega ainda não foi confirmada."}
