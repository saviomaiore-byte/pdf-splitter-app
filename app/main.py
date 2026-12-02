import io
import json
import re
import zipfile
from pathlib import Path

import pymupdf
from fastapi import FastAPI, UploadFile, File, HTTPException
from fastapi.staticfiles import StaticFiles
from fastapi.responses import FileResponse, StreamingResponse
if __package__:
    from .monthly_package import MAX_ARCHIVE_BYTES, PackageError, prepare_rar
    from .email_smtp import router as email_test_router
    from .wizard import router as wizard_router
else:  # Existing splitter tests import main.py directly from app/.
    from monthly_package import MAX_ARCHIVE_BYTES, PackageError, prepare_rar
    from email_smtp import router as email_test_router
    from wizard import router as wizard_router


app = FastAPI(title="PDF Splitter")
app.include_router(email_test_router)
app.include_router(wizard_router)
APP_DIR = Path(__file__).resolve().parent
app.mount("/static", StaticFiles(directory=APP_DIR / "static"), name="static")


@app.post("/preparar-pacote")
async def preparar_pacote(arquivo: UploadFile = File(...)):
    """Prepare PDFs for browser review; this endpoint never sends email."""
    if not (arquivo.filename or "").lower().endswith(".rar"):
        raise HTTPException(400, "Selecione um arquivo .rar do mês.")
    import tempfile
    with tempfile.TemporaryDirectory(prefix="pdf-splitter-upload-") as directory:
        path = Path(directory) / "pacote.rar"
        size = 0
        with path.open("wb") as destination:
            while chunk := await arquivo.read(1024 * 1024):
                size += len(chunk)
                if size > MAX_ARCHIVE_BYTES:
                    raise HTTPException(413, "RAR acima do limite de 100 MB.")
                destination.write(chunk)
        try:
            output = prepare_rar(path, arquivo.filename, analisar_documento, identificar_rotulo_relatorio)
        except PackageError as exc:
            raise HTTPException(422, str(exc)) from exc
    return StreamingResponse(output, media_type="application/zip",
                             headers={"Content-Disposition": 'attachment; filename="pacote-preparado.zip"',
                                      "Cache-Control": "no-store"})


def identificar_periodo(nome_arquivo):
    match = re.search(
        r"S\s*(\d{2})\s*[-./]\s*(\d{2})",
        nome_arquivo,
        re.IGNORECASE
    )

    if not match:
        return None

    ano_inicio = int(match.group(1))
    ano_fim = int(match.group(2))

    return f"S 20{ano_inicio:02d}-20{ano_fim:02d}"


def identificar_tipo_relatorio(conteudo, nome_arquivo=""):
    """
    Identifica automaticamente relatórios 'Por Recebimento'.

    Retorna:
        "POR RECEBIMENTO" quando o PDF for desse tipo.
        None para os demais formatos.
    """

    nome_normalizado = (nome_arquivo or "").lower()

    if "por recebimento" in nome_normalizado:
        return "POR RECEBIMENTO"

    pdf = pymupdf.open(
        stream=conteudo,
        filetype="pdf"
    )

    try:
        # As primeiras páginas são suficientes para identificar
        # o cabeçalho do relatório.
        limite = min(3, len(pdf))

        for indice in range(limite):
            texto = pdf[indice].get_text()

            if re.search(
                r"Lista\s+da\s+comiss[aã]o\s+do\s+Vendedor\s*-\s*Por\s+Recebimento",
                texto,
                re.IGNORECASE
            ):
                return "POR RECEBIMENTO"

            if re.search(
                r"\bPor\s+Recebimento\b",
                texto,
                re.IGNORECASE
            ):
                return "POR RECEBIMENTO"

    finally:
        pdf.close()

    return None


def identificar_rotulo_relatorio(conteudo, nome_arquivo=""):
    tipo = identificar_tipo_relatorio(
        conteudo,
        nome_arquivo
    )

    if tipo == "POR RECEBIMENTO":
        return "POR RECEBIMENTO"

    return identificar_periodo(
        nome_arquivo
    )


def carregar_cadastro():
    """
    Lê o cadastro de vendedores (código -> nome) de `vendedores.json`.

    O arquivo real fica fora do Git (ver .gitignore). Sem ele, usa
    `vendedores.exemplo.json`, que traz apenas nomes fictícios.
    """
    pasta = Path(__file__).resolve().parent

    for nome in ("vendedores.json", "vendedores.exemplo.json"):
        caminho = pasta / nome

        if caminho.exists():
            with open(caminho, encoding="utf-8") as arquivo:
                return {str(k): v for k, v in json.load(arquivo).items()}

    return {}


CADASTRO_VENDEDORES = carregar_cadastro()


def _encontrar_vendedor_legado(texto):
    """
    Reconhece os dois formatos atualmente usados:

    1) Por Faturamento:
       10000039 - NOME DO VENDEDOR
       Vendedor

    2) Por Recebimento:
       No PDF extraído pelo PyMuPDF o bloco costuma aparecer como:
       Vendedor
       ...
       10000039
       -
       NOME DO VENDEDOR Part: ...
    """

    linhas = [
        linha.strip()
        for linha in texto.splitlines()
        if linha.strip()
    ]

    # ---------------------------------------------------------
    # FORMATO: POR RECEBIMENTO
    # ---------------------------------------------------------
    for i, linha in enumerate(linhas):
        if linha.lower() != "vendedor":
            continue

        # Procura, logo depois de "Vendedor", um código conhecido.
        # Existem valores/totais entre a palavra Vendedor e o código,
        # por isso não podemos assumir que ele esteja na linha seguinte.
        limite = min(len(linhas), i + 20)

        for j in range(i + 1, limite):
            candidato = linhas[j]

            if candidato in CADASTRO_VENDEDORES:
                return {
                    "codigo": candidato,
                    "nome": CADASTRO_VENDEDORES[candidato],
                }

        # Fallback para vendedor ainda não cadastrado:
        # procura um código numérico seguido, nas próximas linhas,
        # de um texto contendo "Part:".
        for j in range(i + 1, limite):
            candidato = linhas[j]

            if not re.fullmatch(r"\d{5,}", candidato):
                continue

            limite_nome = min(len(linhas), j + 6)

            for k in range(j + 1, limite_nome):
                if "Part:" not in linhas[k]:
                    continue

                nome = linhas[k].split("Part:", 1)[0].strip()
                nome = nome.lstrip("-").strip()

                if nome:
                    return {
                        "codigo": candidato,
                        "nome": nome,
                    }

    # ---------------------------------------------------------
    # FORMATO ORIGINAL: POR FATURAMENTO
    # ---------------------------------------------------------
    for i, linha in enumerate(linhas):
        if linha == "Vendedor":
            for anterior in reversed(linhas[:i]):
                match = re.match(
                    r"^(\d+)\s*-\s*(.+)",
                    anterior
                )

                if match:
                    codigo = match.group(1)
                    nome = match.group(2).strip()

                    nome_cadastrado = CADASTRO_VENDEDORES.get(codigo)

                    if nome_cadastrado:
                        nome = nome_cadastrado

                    return {
                        "codigo": codigo,
                        "nome": nome,
                    }

    return None


def identificar_vendedor_pagina(texto):
    """A regra nova é restrita ao cabeçalho Siagri Por Faturamento."""
    siagri = "siagri" in texto.lower() and re.search(
        r"Lista\s+da\s+Comiss[aã]o\s+do\s+Vendedor\s*-\s*Por\s+Faturamento",
        texto, re.IGNORECASE,
    )
    if not siagri:
        return _encontrar_vendedor_legado(texto), False

    linhas = [linha.strip() for linha in texto.splitlines() if linha.strip()]
    marcadores = [i for i, linha in enumerate(linhas) if linha.lower().rstrip(": ") == "vendedor"]
    candidatos = {}
    incompleto = False
    for i in marcadores:
        # O nome vem antes do rótulo, separado dele apenas pelos totais.
        # Nunca atravesse um bloco de cliente ou outro vendedor.
        inicio = max(0, i - 12)
        for j in range(inicio, i):
            if linhas[j].lower().startswith("cliente") or j in marcadores:
                inicio = j + 1
        anteriores = linhas[inicio:i]
        # Um código/nome logo após Cliente pertence ao cliente.
        if inicio and linhas[inicio - 1].lower().startswith("cliente"):
            anteriores = []
        bloco = "\n".join(anteriores)
        matches = list(re.finditer(r"(?:^|\n)(\d+)\s*-\s*([^\n]*[^\W\d_][^\n]*)", bloco))
        if not matches:
            # Ordem visual alternativa: rótulo antes do código/nome.
            posteriores = []
            for linha in linhas[i + 1:i + 13]:
                if linha.lower().startswith("cliente") or linha.lower().rstrip(": ") == "vendedor":
                    break
                posteriores.append(linha)
            matches = list(re.finditer(r"(?:^|\n)(\d+)\s*-\s*([^\n]*[^\W\d_][^\n]*)", "\n".join(posteriores)))
        if not matches:
            incompleto = True
        for match in matches:
            codigo, nome = match.group(1), match.group(2).strip()
            candidatos[codigo] = {"codigo": codigo, "nome": CADASTRO_VENDEDORES.get(codigo, nome)}
    ambiguo = incompleto or len(candidatos) > 1
    return (next(iter(candidatos.values())) if len(candidatos) == 1 and not ambiguo else None), ambiguo


def encontrar_vendedor(texto):
    return identificar_vendedor_pagina(texto)[0]


def analisar_documento(conteudo):
    vendedores, paginas_sem_vendedor, paginas_ambiguas, paginas = [], [], [], []
    vendedor_anterior = None
    with pymupdf.open(stream=conteudo, filetype="pdf") as pdf:
        total_paginas = len(pdf)
        for numero, pagina in enumerate(pdf, start=1):
            vendedor, ambiguo = identificar_vendedor_pagina(pagina.get_text())
            origem = "direto" if vendedor else "continuacao"
            if ambiguo:
                paginas_ambiguas.append(numero)
                vendedor_anterior = None
                origem = "ambiguo"
            elif vendedor:
                vendedor_anterior = vendedor
            if vendedor_anterior is None:
                paginas_sem_vendedor.append(numero)
            paginas.append({"pagina": numero, "vendedor": vendedor_anterior, "origem": origem})
            if vendedor_anterior:
                if (not vendedores or vendedores[-1]["codigo"] != vendedor_anterior["codigo"]
                        or vendedores[-1]["fim"] != numero - 1):
                    vendedores.append({**vendedor_anterior, "inicio": numero, "fim": numero, "status": "OK"})
                else:
                    vendedores[-1]["fim"] = numero
    if paginas_sem_vendedor:
        for vendedor in vendedores:
            vendedor["status"] = "ATENÇÃO"
    return {"total_paginas": total_paginas, "total_vendedores": len(vendedores),
            "paginas_sem_vendedor": paginas_sem_vendedor, "paginas_ambiguas": paginas_ambiguas,
            "paginas": paginas, "vendedores": vendedores}


@app.get("/")
def inicio():
    return FileResponse(APP_DIR / "index.html")


@app.post("/analisar")
async def analisar_pdf(arquivo: UploadFile = File(...)):
    conteudo = await arquivo.read()

    resultado = analisar_documento(conteudo)

    periodo = identificar_rotulo_relatorio(
        conteudo,
        arquivo.filename or ""
    )

    resultado["periodo"] = periodo

    return resultado


@app.post("/gerar")
async def gerar_pdfs(arquivo: UploadFile = File(...)):
    conteudo = await arquivo.read()

    analise = analisar_documento(conteudo)
    if analise["paginas_sem_vendedor"] or not analise["vendedores"]:
        raise HTTPException(status_code=422, detail="Existem páginas sem vendedor seguro. Confira as pendências antes de gerar.")
    pdf = pymupdf.open(stream=conteudo, filetype="pdf")
    vendedores = analise["vendedores"]

    periodo = identificar_rotulo_relatorio(
        conteudo,
        arquivo.filename or ""
    ) or ""

    zip_buffer = io.BytesIO()

    with zipfile.ZipFile(
        zip_buffer,
        "w",
        zipfile.ZIP_DEFLATED
    ) as zip_file:
        nomes_usados = set()

        for vendedor in vendedores:
            pdf_vendedor = pymupdf.open()

            pdf_vendedor.insert_pdf(
                pdf,
                from_page=vendedor["inicio"] - 1,
                to_page=vendedor["fim"] - 1
            )

            nome = (
                f'{vendedor["codigo"]} - '
                f'{vendedor["nome"]} - '
                f'{periodo}.pdf'
            )

            nome = re.sub(
                r'[<>:"/\\|?*]',
                '',
                nome
            )

            if nome in nomes_usados:
                nome = nome[:-4] + f' - paginas {vendedor["inicio"]}-{vendedor["fim"]}.pdf'
            nomes_usados.add(nome)

            zip_file.writestr(
                nome,
                pdf_vendedor.tobytes()
            )

            pdf_vendedor.close()

    pdf.close()

    zip_buffer.seek(0)

    nome_zip = re.sub(
        r'[<>:"/\\|?*]',
        '',
        (arquivo.filename or "PDF-desmembrado.pdf").rsplit(".", 1)[0]
    ) + ".zip"

    return StreamingResponse(
        zip_buffer,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{nome_zip}"'
        }
    )
