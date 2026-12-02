"""Prepare a review-only email batch from a user-selected monthly RAR archive."""

import io
import json
import re
import shutil
import subprocess
import tempfile
import unicodedata
import zipfile
from collections import defaultdict
from pathlib import Path, PureWindowsPath

import pymupdf


MAX_ARCHIVE_BYTES = 100_000_000
MAX_EXTRACTED_BYTES = 350_000_000
MAX_ENTRIES = 500
MAX_PAGES = 5000
MAX_AI_TEXT_CHARS = 6000


class PackageError(ValueError):
    pass


def _plain(value):
    return "".join(char for char in unicodedata.normalize("NFD", value.casefold())
                   if unicodedata.category(char) != "Mn")


def _seven_zip():
    # 7zz: Ubuntu's "7zip" package (with "7zip-rar" for RAR support) installs it under this name.
    candidates = [shutil.which("7z"), shutil.which("7za"), shutil.which("7zz"),
                  r"C:\Program Files\7-Zip\7z.exe"]
    return next((path for path in candidates if path and Path(path).is_file()), None)


def _run_7z(executable, *args):
    try:
        result = subprocess.run([executable, *args], capture_output=True,
                                timeout=120, check=False)
    except subprocess.TimeoutExpired as exc:
        raise PackageError("A leitura do RAR excedeu o tempo limite.") from exc
    if result.returncode:
        raise PackageError("Não foi possível abrir o RAR. Confira se o arquivo está íntegro e sem senha.")
    return result.stdout.decode("utf-8", errors="replace")


def _validate_listing(listing):
    # The first Path belongs to the archive; subsequent paths are its members.
    paths = [line[7:] for line in listing.splitlines() if line.startswith("Path = ")][1:]
    sizes = [int(line[7:]) for line in listing.splitlines()
             if line.startswith("Size = ") and line[7:].isdigit()]
    if not paths or len(paths) > MAX_ENTRIES or sum(sizes) > MAX_EXTRACTED_BYTES:
        raise PackageError("O RAR está vazio ou excede os limites de segurança.")
    for path in paths:
        parsed = PureWindowsPath(path)
        if parsed.is_absolute() or parsed.drive or ".." in parsed.parts or ":" in path:
            raise PackageError("O RAR contém um caminho de arquivo inválido.")


def _category(path):
    parents = [_plain(part) for part in path.parts[:-1]]
    if any("relatorios faturamentos" in part for part in parents):
        return "faturamento"
    if any("relatorios recebimentos" in part for part in parents):
        return "recebimento"
    return None


# Ordens de Repasse / Recibos de Adiantamento are already one PDF per representative --
# no splitting needed, just carried through to the destination folder as-is.
PASSTHROUGH_FOLDERS = {"ordens de repasses": "ordens", "recibos adiantamentos": "recibos"}


def _passthrough_category(path):
    parents = [_plain(part) for part in path.parts[:-1]]
    for folder_name, category in PASSTHROUGH_FOLDERS.items():
        if any(folder_name in part for part in parents):
            return category
    return None


def _order_contact(path):
    """Read recipient clues from an order; never attach the order to an email."""
    with pymupdf.open(path) as pdf:
        text = "\n".join(page.get_text() for page in pdf)
    cnpjs = sorted({re.sub(r"\D", "", match) for match in
                    re.findall(r"\d{2}\.\d{3}\.\d{3}/\d{4}-\d{2}", text)})
    emails = sorted({address.lower() for address in
                     re.findall(r"[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}", text, re.IGNORECASE)
                     if not address.lower().endswith(("@industria.exemplo.com.br", "@empresa.exemplo.com.br"))})
    return {"source": path.name, "cnpjs": cnpjs, "emails": emails}


def _safe_name(value):
    return re.sub(r'[<>:"/\\|?*]', "", value).strip().rstrip(".")


RAR_NAME_PATTERN = re.compile(r"^(0[1-9]|1[0-2])\.(\d{4}).*\.rar$", re.IGNORECASE)


def _months(name):
    match = RAR_NAME_PATTERN.match(name)
    if not match:
        raise PackageError("Nomeie o pacote como MM.AAAA.rar, por exemplo 09.2026.rar.")
    month, year = int(match[1]), int(match[2])
    next_month = month % 12 + 1
    next_year = year + (month == 12)
    return f"{year:04d}-{month:02d}", f"{next_year:04d}-{next_month:02d}"


def prepare_rar(archive_path, archive_name, analyze_document, report_label):
    """Return an in-memory ZIP with the monthly sheet, individual report PDFs, and the
    Ordens de Repasse / Recibos de Adiantamento PDFs carried through unchanged (one per
    representative already, no splitting needed). The review email still attaches only
    the individual faturamento/recebimento reports -- orders/receipts are save-only.
    """
    reference, report = _months(archive_name)
    executable = _seven_zip()
    if not executable:
        raise PackageError("7-Zip não está instalado neste servidor; não é possível ler arquivos RAR.")
    listing = _run_7z(executable, "l", "-slt", "-sccUTF-8", str(archive_path))
    _validate_listing(listing)
    with tempfile.TemporaryDirectory(prefix="pdf-splitter-month-") as directory:
        root = Path(directory)
        _run_7z(executable, "x", "-y", "-bd", "-sccUTF-8", f"-o{root}", str(archive_path))
        files = [path for path in root.rglob("*") if path.is_file()]
        if len(files) > MAX_ENTRIES or sum(path.stat().st_size for path in files) > MAX_EXTRACTED_BYTES:
            raise PackageError("O conteúdo extraído excede os limites de segurança.")
        if any(path.is_symlink() or not path.resolve().is_relative_to(root.resolve()) for path in files):
            raise PackageError("O RAR contém um caminho de arquivo inválido.")
        sheets = [path for path in files if path.suffix.lower() == ".xlsx"]
        sources = [path for path in files if path.suffix.lower() == ".pdf" and _category(path.relative_to(root))]
        if len(sheets) != 1 or not sources:
            raise PackageError("O pacote precisa conter uma planilha XLSX e relatórios de faturamento ou recebimento.")
        sources.sort(key=lambda path: (0 if _category(path.relative_to(root)) == "faturamento" else 1,
                                       _plain(path.name)))
        output = io.BytesIO()
        manifest = {"reference": reference, "report": report,
                    "sheetName": sheets[0].name, "sources": [], "attachments": [], "orderContacts": [],
                    "passthrough": [],
                    "ignoredOtherPdfs": sum(path.suffix.lower() == ".pdf" and not _category(path.relative_to(root))
                                            and not _passthrough_category(path.relative_to(root)) for path in files)}
        used_names = set()
        used_passthrough = set()
        total_pages = 0
        with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as prepared:
            prepared.write(sheets[0], "planilha.xlsx")
            for path in files:
                if path.suffix.lower() != ".pdf":
                    continue
                category = _passthrough_category(path.relative_to(root))
                if not category:
                    continue
                if category == "ordens":
                    try:
                        manifest["orderContacts"].append(_order_contact(path))
                    except Exception as exc:
                        raise PackageError(f"Não foi possível ler a ordem de repasse {path.name}.") from exc
                name = _safe_name(path.stem) + ".pdf"
                key = (category, name.casefold())
                if key in used_passthrough:
                    raise PackageError(f"Arquivo duplicado em {category}: {name}.")
                used_passthrough.add(key)
                zip_path = f"passthrough/{category}/{name}"
                prepared.writestr(zip_path, path.read_bytes())
                manifest["passthrough"].append({"zipPath": zip_path, "category": category, "name": name})
            for source in sources:
                data = source.read_bytes()
                try:
                    analysis = analyze_document(data)
                    label = report_label(data, source.name)
                except Exception as exc:
                    raise PackageError(f"Não foi possível analisar {source.name}.") from exc
                if analysis["paginas_sem_vendedor"] or analysis["paginas_ambiguas"]:
                    raise PackageError(f"{source.name} contém páginas sem representante seguro. Confira esse relatório no Splitter.")
                if not label:
                    raise PackageError(f"Não foi possível identificar o período de {source.name}.")
                total_pages += analysis["total_paginas"]
                if total_pages > MAX_PAGES:
                    raise PackageError("O pacote excede o limite de 5.000 páginas de relatórios.")
                grouped = defaultdict(list)
                names = {}
                for page in analysis["paginas"]:
                    seller = page["vendedor"]
                    if not seller:
                        raise PackageError(f"Página {page['pagina']} de {source.name} sem representante.")
                    grouped[seller["codigo"]].append(page["pagina"] - 1)
                    names[seller["codigo"]] = seller["nome"]
                manifest["sources"].append({"name": source.name, "type": _category(source.relative_to(root)),
                                            "period": label, "pages": analysis["total_paginas"],
                                            "representatives": len(grouped)})
                with pymupdf.open(stream=data, filetype="pdf") as source_pdf:
                    for code, page_numbers in grouped.items():
                        individual = pymupdf.open()
                        try:
                            for page_number in page_numbers:
                                individual.insert_pdf(source_pdf, from_page=page_number, to_page=page_number)
                            title = _safe_name(f"{code} - {names[code]} - {label}")
                            filename = title + ".pdf"
                            if filename.casefold() in used_names:
                                raise PackageError(f"PDF duplicado para {code}: {label}.")
                            used_names.add(filename.casefold())
                            prepared.writestr("pdfs/" + filename, individual.tobytes())
                            # Capped, plain text for the optional AI review step -- never used
                            # for anything that must be exact (splitting already happened above).
                            text = "\n".join(page.get_text() for page in individual)[:MAX_AI_TEXT_CHARS]
                            manifest["attachments"].append({"name": filename, "code": code,
                                                             "source": source.name, "period": label,
                                                             "pages": len(page_numbers), "text": text})
                        finally:
                            individual.close()
            prepared.writestr("manifest.json", json.dumps(manifest, ensure_ascii=False))
        output.seek(0)
        return output
