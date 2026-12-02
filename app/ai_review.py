"""Optional AI cross-check of a representative's commission report before it can be sent.

Compares the PDF text, the expected value from the monthly sheet, and the registered
e-mail/CNPJ against what the Ordem de Repasse itself says. Needs ANTHROPIC_API_KEY; with
no key configured, the wizard offers to skip this step entirely (see /wizard/conferir-ia).
Uses only the standard library -- no SDK dependency to add for one HTTP call.
"""

import json
import os
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

API_URL = "https://api.anthropic.com/v1/messages"
MODEL = "claude-sonnet-5-5"
MAX_ITEMS = 60
MAX_TEXT_CHARS = 6000
TIMEOUT_SECONDS = 45

SYSTEM_PROMPT = (
    "Você confere relatórios de comissão de representantes comerciais antes do envio por "
    "e-mail. Para cada representante, receberá: o texto extraído do PDF individual do "
    "relatório, o valor total esperado (vindo da planilha de comissões), o e-mail/CNPJ "
    "cadastrado do representante e o e-mail/CNPJ encontrado na Ordem de Repasse dele (quando "
    "disponível). Aponte só problemas reais e concretos: valor que não bate, e-mail/CNPJ "
    "divergente, texto do PDF ilegível/vazio/cortado, ou PDF que parece ser de outro "
    "representante. Não invente problemas por falta de certeza; na dúvida, não aponte nada. "
    'Responda só com um JSON: uma lista de objetos {"code": <código recebido>, "ok": '
    'true|false, "problems": [<frases curtas em português, uma por problema>]}. Um objeto '
    "por representante recebido, na mesma ordem, sem texto fora do JSON."
)


class AIReviewUnavailable(RuntimeError):
    pass


def _api_key():
    return os.environ.get("ANTHROPIC_API_KEY", "").strip()


def configured():
    return bool(_api_key())


def review_batch(items):
    """items: list of {code, company, expectedValue, pdfText, registeredEmail, registeredCnpj,
    orderEmail, orderCnpj}. Returns {code: {"ok": bool, "problems": [str, ...]}}.

    Fails closed: any item the model doesn't return a verdict for, or any failure talking to
    the API at all, is reported with ok=False and a "confira manualmente" problem -- an
    unreachable or confused check must never look like a clean pass.
    """
    key = _api_key()
    if not key:
        raise AIReviewUnavailable("Nenhuma chave de IA configurada (ANTHROPIC_API_KEY) no servidor.")
    if not items:
        return {}
    if len(items) > MAX_ITEMS:
        raise AIReviewUnavailable(f"Lote grande demais para conferência por IA (máximo {MAX_ITEMS} por vez).")

    payload = {
        "model": MODEL,
        "max_tokens": 4096,
        "system": SYSTEM_PROMPT,
        "messages": [{"role": "user", "content": json.dumps(
            [{"code": item["code"], "company": item["company"],
              "expectedValue": item["expectedValue"],
              "pdfText": (item.get("pdfText") or "")[:MAX_TEXT_CHARS],
              "registeredEmail": item.get("registeredEmail") or "",
              "registeredCnpj": item.get("registeredCnpj") or "",
              "orderEmail": item.get("orderEmail") or "",
              "orderCnpj": item.get("orderCnpj") or ""}
             for item in items], ensure_ascii=False)}],
    }
    data = json.dumps(payload).encode("utf-8")
    request = Request(API_URL, data=data, method="POST", headers={
        "x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            body = json.loads(response.read())
    except HTTPError as exc:
        detail = exc.read(2048).decode("utf-8", errors="replace")
        raise AIReviewUnavailable(f"A IA recusou a solicitação (HTTP {exc.code}): {detail}") from exc
    except URLError as exc:
        raise AIReviewUnavailable("Não foi possível conectar ao serviço de IA.") from exc
    except (OSError, TimeoutError) as exc:
        raise AIReviewUnavailable("Tempo esgotado ao falar com o serviço de IA.") from exc

    try:
        text = "".join(block.get("text", "") for block in body["content"] if block.get("type") == "text")
        verdicts = json.loads(text)
    except (KeyError, ValueError, TypeError) as exc:
        raise AIReviewUnavailable("A IA respondeu em um formato inesperado.") from exc

    result = {item["code"]: {"ok": False,
                              "problems": ["A IA não retornou um resultado para este representante; confira manualmente."]}
              for item in items}
    if isinstance(verdicts, list):
        for verdict in verdicts:
            if not isinstance(verdict, dict):
                continue
            code = verdict.get("code")
            if code in result:
                problems = verdict.get("problems")
                problems = [str(problem) for problem in problems] if isinstance(problems, list) else []
                result[code] = {"ok": verdict.get("ok") is True and not problems, "problems": problems}
    return result
