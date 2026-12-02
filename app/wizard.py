"""Wizard endpoints: find the next unprocessed mailbox candidate, prepare it, save its PDFs.

Every route requires an unlocked operator session (cookie + X-CSRF-Token, and the
configured origin on POST) -- see email_smtp.require_operator_session. The session can be
opened in preview mode too, so the wizard stays usable while nothing can be sent.
"""

import base64
import binascii
import errno
import json
import os
import re
import secrets
import tempfile
import threading
import time
from pathlib import Path, PureWindowsPath

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response, StreamingResponse

try:
    from . import ai_review, archive_paths
    from .email_smtp import _mode, require_operator_session
    from .mailbox_watch import find_next_candidate, mark_candidate, processed_fingerprints
    from .monthly_package import MAX_ARCHIVE_BYTES, PackageError, _months, prepare_rar
except ImportError:  # Direct app/ import used by the existing test suite.
    import ai_review
    import archive_paths
    from email_smtp import _mode, require_operator_session
    from mailbox_watch import find_next_candidate, mark_candidate, processed_fingerprints
    from monthly_package import MAX_ARCHIVE_BYTES, PackageError, _months, prepare_rar


router = APIRouter(prefix="/wizard", dependencies=[Depends(require_operator_session)])
TOKEN_SECONDS = 2 * 60 * 60
_candidates = {}
_lock = threading.Lock()
CONTACTS_PATH = Path(__file__).resolve().parent.parent / "contatos" / "representantes.xlsx"
CONTACTS_MEDIA_TYPE = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
# Allowlist for a split report name: "<code> - <safe text>.pdf" (the shape prepare_rar emits).
PDF_NAME_PATTERN = re.compile(r'^\d+ *- *[^<>:"/\\|?*\x00-\x1f]+\.pdf$', re.IGNORECASE)
MAX_NAME_LENGTH = 200
MAX_OVERRIDE_LENGTH = 400


def _empty_response():
    return {"found": False, "token": None, "sender": None, "receivedAt": None, "filename": None}


def _offer(candidate):
    if candidate is None:
        return _empty_response()
    token = secrets.token_urlsafe(24)
    with _lock:
        _candidates[token] = {"candidate": candidate, "expires": time.time() + TOKEN_SECONDS}
    return {"found": True, "token": token, "sender": candidate.sender, "mailbox": candidate.mailbox,
            "receivedAt": candidate.received_at.isoformat(), "filename": candidate.filename}


def _next_candidate(session):
    """Search only the logged-in operator's own inbox."""
    return find_next_candidate(exclude_fingerprints=processed_fingerprints(),
                               account_email=session.get("email"), account_password=session.get("password"))


def _take(token):
    with _lock:
        entry = _candidates.get(token)
        if entry and entry["expires"] > time.time():
            del _candidates[token]
            return entry["candidate"]
        _candidates.pop(token, None)
    return None


@router.get("/verificar-caixa")
def verificar_caixa(session: dict = Depends(require_operator_session)):
    return _offer(_next_candidate(session))


@router.post("/rejeitar")
async def rejeitar(request: Request, session: dict = Depends(require_operator_session)):
    try:
        payload = json.loads(await request.body())
    except ValueError as exc:
        raise HTTPException(400, "Solicitação inválida.") from exc
    token = payload.get("token") if isinstance(payload, dict) else None
    candidate = _take(token) if isinstance(token, str) else None
    if candidate is None:
        raise HTTPException(400, "Token desconhecido ou expirado.")
    mark_candidate(candidate, "rejeitado")
    return _offer(_next_candidate(session))


@router.get("/baixar-pacote")
def baixar_pacote(token: str):
    candidate = _peek(token)
    if candidate is None:
        raise HTTPException(400, "Token desconhecido ou expirado.")
    if len(candidate.rar_bytes) > MAX_ARCHIVE_BYTES:
        raise HTTPException(413, "RAR acima do limite de 100 MB.")
    try:
        from .main import analisar_documento, identificar_rotulo_relatorio
    except ImportError:  # Direct app/ import used by the existing test suite.
        from main import analisar_documento, identificar_rotulo_relatorio
    with tempfile.TemporaryDirectory(prefix="pdf-splitter-wizard-") as directory:
        path = Path(directory) / "pacote.rar"
        path.write_bytes(candidate.rar_bytes)
        try:
            output = prepare_rar(path, candidate.filename, analisar_documento, identificar_rotulo_relatorio)
        except PackageError as exc:
            raise HTTPException(422, str(exc)) from exc
    return StreamingResponse(output, media_type="application/zip",
                             headers={"Content-Disposition": 'attachment; filename="pacote-preparado.zip"',
                                      "Cache-Control": "no-store"})


@router.get("/contatos-base")
def contatos_base():
    if not CONTACTS_PATH.is_file():
        raise HTTPException(503, "Base de contatos (contatos/representantes.xlsx) não encontrada no servidor.")
    return Response(content=CONTACTS_PATH.read_bytes(), media_type=CONTACTS_MEDIA_TYPE,
                    headers={"Cache-Control": "no-store"})


@router.get("/conferir-ia/status")
def conferir_ia_status():
    return {"configured": ai_review.configured()}


MAX_AI_FIELD_LENGTH = 300


def _ai_item(item):
    if not isinstance(item, dict) or not isinstance(item.get("code"), str) or not item["code"]:
        raise HTTPException(400, "Solicitação inválida.")
    return {"code": item["code"],
            "company": str(item.get("company") or "")[:MAX_AI_FIELD_LENGTH],
            "expectedValue": str(item.get("expectedValue") or "")[:MAX_AI_FIELD_LENGTH],
            "pdfText": str(item.get("pdfText") or "")[:ai_review.MAX_TEXT_CHARS],
            "registeredEmail": str(item.get("registeredEmail") or "")[:MAX_AI_FIELD_LENGTH],
            "registeredCnpj": str(item.get("registeredCnpj") or "")[:MAX_AI_FIELD_LENGTH],
            "orderEmail": str(item.get("orderEmail") or "")[:MAX_AI_FIELD_LENGTH],
            "orderCnpj": str(item.get("orderCnpj") or "")[:MAX_AI_FIELD_LENGTH]}


@router.post("/conferir-ia")
async def conferir_ia(request: Request):
    try:
        payload = json.loads(await request.body())
    except ValueError as exc:
        raise HTTPException(400, "Solicitação inválida.") from exc
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        raise HTTPException(400, "Solicitação inválida.")
    cleaned = [_ai_item(item) for item in items]
    try:
        results = ai_review.review_batch(cleaned)
    except ai_review.AIReviewUnavailable as exc:
        raise HTTPException(503, str(exc)) from exc
    return {"results": results}


def _peek(token):
    """Look up a token's candidate without consuming it (so a validation failure can be retried)."""
    with _lock:
        entry = _candidates.get(token) if isinstance(token, str) else None
        if entry and entry["expires"] > time.time():
            return entry["candidate"]
    return None


def _valid_pdf_name(name):
    return (isinstance(name, str) and 0 < len(name) <= MAX_NAME_LENGTH
            and PDF_NAME_PATTERN.fullmatch(name) is not None
            and ".." not in name and ":" not in name and name == name.strip()
            and PureWindowsPath(name).name == name)


# Ordens de Repasse / Recibos de Adiantamento / the monthly xlsx keep their original,
# code-less file name (e.g. "Fulano de Tal.pdf", "Comissões Recebimento 11.2026.xlsx") --
# same safety rules as PDF_NAME_PATTERN, just without the leading "<code> - " requirement.
PASSTHROUGH_NAME_PATTERN = re.compile(r'^[^<>:"/\\|?*\x00-\x1f]+\.(pdf|xlsx)$', re.IGNORECASE)
SHEET_CATEGORY = "planilha"
PASSTHROUGH_CATEGORIES = {"ordens", "recibos", SHEET_CATEGORY}


def _valid_passthrough_name(name):
    return (isinstance(name, str) and 0 < len(name) <= MAX_NAME_LENGTH
            and PASSTHROUGH_NAME_PATTERN.fullmatch(name) is not None
            and ".." not in name and ":" not in name and name == name.strip()
            and PureWindowsPath(name).name == name)


def _override_root(override):
    """Validate an operator-chosen folder: absolute local/UNC path that already exists."""
    if override is None:
        return None
    invalid = HTTPException(400, "Pasta alternativa inválida. Informe um caminho absoluto existente, "
                                 "por exemplo D:\\Relatorios ou \\\\servidor\\pasta.")
    if not isinstance(override, str):
        raise invalid
    value = override.strip()
    if (not value or len(value) > MAX_OVERRIDE_LENGTH or any(ord(char) < 32 for char in value)
            or value.replace("/", "\\").startswith(("\\\\?\\", "\\\\.\\"))):
        raise invalid
    parsed = PureWindowsPath(value)
    if (not parsed.is_absolute() or ".." in parsed.parts
            or any(":" in part for part in parsed.parts[1:])
            or any(char in value for char in '<>"|?*')):
        raise invalid
    root = Path(value)
    if not root.is_dir():
        raise HTTPException(400, f"A pasta alternativa não existe: {value}. Nada foi salvo.")
    return value


def _inside(path, root):
    try:
        return path.resolve().is_relative_to(root.resolve())
    except OSError:
        return False


def _long(path):
    """Win32 extended-length form of an absolute path (bypasses the 260-character MAX_PATH
    limit without needing the LongPathsEnabled registry policy set on every machine this
    runs on). Representative/category folder names routinely push the real J:\\ path past
    260 characters even though the folder itself is well under that limit.
    """
    text = str(path)
    if os.name != "nt" or text.startswith("\\\\?\\"):
        return text
    if text.startswith("\\\\"):
        return "\\\\?\\UNC\\" + text[2:]
    return "\\\\?\\" + text


def _write_temp(path, content):
    """Write content to a brand-new file (exclusive create), flushed to disk."""
    with open(_long(path), "xb") as handle:
        handle.write(content)
        handle.flush()
        os.fsync(handle.fileno())


def _publish(temporary, destination):
    """Move a finished temp file into place without ever replacing an existing file.

    Returns False if the destination already exists (another write won the race).
    """
    if os.name == "nt":
        # Windows rename never overwrites: it raises FileExistsError instead.
        try:
            os.rename(_long(temporary), _long(destination))
        except FileExistsError:
            return False
        return True
    try:
        os.link(temporary, destination)  # atomic, fails if destination exists
    except FileExistsError:
        return False
    except OSError as exc:
        # A Windows share mounted over CIFS refuses hard links. Fall back to check-then-rename:
        # not atomic, but the save route is the only writer and runs one file at a time.
        if exc.errno not in (errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK):
            raise
        if os.path.exists(destination):
            return False
        os.rename(temporary, destination)
    return True


def _save_exclusive(directory, name, content):
    """True if saved, False if a file with that name already exists. Raises OSError on failure.

    The bytes land under a temporary name first, so an interrupted write never leaves a
    truncated file under the final name (which would otherwise be "skipped" forever).
    """
    destination = directory / name
    if os.path.exists(_long(destination)):
        return False
    temporary = directory / f"{name}.partial-{secrets.token_hex(6)}"
    try:
        _write_temp(temporary, content)
        return _publish(temporary, destination)
    finally:
        try:
            os.unlink(_long(temporary))
        except OSError:
            pass


@router.post("/salvar")
async def salvar(request: Request):
    try:
        payload = json.loads(await request.body())
    except ValueError as exc:
        raise HTTPException(400, "Solicitação inválida.") from exc
    if not isinstance(payload, dict):
        raise HTTPException(400, "Solicitação inválida.")

    token = payload.get("token")
    candidate = _peek(token)
    if candidate is None:
        raise HTTPException(400, "Token desconhecido ou expirado.")

    # The destination month comes from the candidate's own filename, never from the client.
    try:
        reference, report = _months(candidate.filename)
    except PackageError as exc:
        raise HTTPException(400, str(exc)) from exc
    if payload.get("reference") != reference or payload.get("report") != report:
        raise HTTPException(400, "Os meses informados não correspondem ao pacote "
                                 f"{candidate.filename} (ref. {reference}, relatório {report}). Nada foi salvo.")

    files = payload.get("files")
    if not isinstance(files, list) or not files:
        raise HTTPException(400, "Solicitação inválida.")
    override = _override_root(payload.get("overridePath"))

    validated = []
    for file in files:
        if not isinstance(file, dict):
            raise HTTPException(400, "Arquivo inválido.")
        name, category, data = file.get("name"), file.get("category"), file.get("data")
        if category in PASSTHROUGH_CATEGORIES:
            name_ok = _valid_passthrough_name(name)
        elif category in archive_paths.CATEGORY_FOLDERS:
            name_ok = _valid_pdf_name(name)
        else:
            name_ok = False
        if not name_ok or not isinstance(data, str):
            raise HTTPException(400, "Arquivo inválido.")
        try:
            content = base64.b64decode(data, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(400, "PDF com codificação inválida.") from exc
        if category == SHEET_CATEGORY:
            if not content.startswith(b"PK\x03\x04"):
                raise HTTPException(400, "Planilha inválida.")
        elif not content.startswith(b"%PDF-"):
            raise HTTPException(400, "PDF inválido.")
        validated.append((name, category, content))

    if override is None:
        root = archive_paths.BASE_PATH
        # Never invent a parallel tree on the live share: the base folder must already exist
        # (the year/month subfolders below it may legitimately be new).
        if not root.is_dir():
            raise HTTPException(503, f"Pasta base do arquivo mensal não encontrada: {root}. "
                                     "Confira se a unidade está conectada. Nada foi salvo.")
    else:
        root = Path(override)

    saved, skipped, directories = [], [], {}
    for name, category, content in validated:
        directory = directories.get(category)
        if directory is None:
            directory = (archive_paths.month_dir(report, reference, override) if category == SHEET_CATEGORY
                         else archive_paths.target_dir(report, reference, category, override))
            if not _inside(directory, root):
                raise HTTPException(400, "Destino fora da pasta permitida. Nada foi salvo.")
            directories[category] = directory
        # No _inside()/.resolve() round-trip here: name already passed _valid_pdf_name, which
        # forbids "/", "\\", ":" and "..", so directory / name can never land outside directory --
        # checking it again against the (possibly not-yet-created) network share only added a
        # flaky resolve() call that could turn a transient share hiccup into a false "invalid name".
        destination = directory / name
        if destination.parent != directory:
            raise HTTPException(400, f"Nome de arquivo inválido: {name}. Nada foi salvo.")
        try:
            Path(_long(directory)).mkdir(parents=True, exist_ok=True)
            written = _save_exclusive(directory, name, content)
        except OSError as exc:
            done = f" {len(saved)} PDF(s) já gravado(s) nesta tentativa continuam na pasta." if saved else ""
            raise HTTPException(503, f"Falha ao gravar {name} em {directory}: {exc.strerror or exc}. "
                                     f"Nenhum arquivo parcial ficou com esse nome.{done} "
                                     "Tente novamente; arquivos já existentes não são sobrescritos.") from exc
        if written:
            saved.append(name)
        else:
            skipped.append({"name": name, "reason": "já existe"})

    # Only a live send attempt the operator went through closes the month. Preview never
    # sends and test mode only reaches the two test accounts, so the package stays
    # available for the real run.
    # Saving comes before sending now: the package stays open (token kept) until /concluir.
    path = archive_paths.month_dir(report, reference, override)
    return {"path": str(path), "saved": saved, "skipped": skipped}


@router.post("/concluir")
async def concluir(request: Request):
    """Close the month after the send step. Only a live run marks the package as done (so the
    mailbox stops offering it); preview and test just release the token, keeping the package
    available for the real run."""
    try:
        payload = json.loads(await request.body())
    except ValueError as exc:
        raise HTTPException(400, "Solicitação inválida.") from exc
    token = payload.get("token") if isinstance(payload, dict) else None
    candidate = _peek(token)
    if candidate is None:
        raise HTTPException(400, "Token desconhecido ou expirado.")
    concluded = _mode() == "live"
    if concluded:
        mark_candidate(candidate, "concluido")
    with _lock:
        _candidates.pop(token, None)
    return {"concluded": concluded}
