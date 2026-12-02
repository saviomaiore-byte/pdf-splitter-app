"""Builds the destination path for finished monthly PDF reports on the shared J:\\ drive.

BASE_PATH points at a real, live production file share with company data. Nothing in this
module ever writes to disk by itself -- it only computes Path objects. Callers (the
`/wizard/salvar` route) are responsible for the actual filesystem writes, and every test that
exercises this module or that route must patch BASE_PATH to a temporary directory before any
write can happen.
"""

import os
from pathlib import Path

# Fixed root from the design doc (docs/2026-10-26-automacao-email-rar-design.md) / plan
# (Global Constraints). Never touched directly by anything in this codebase except the
# human-supervised rehearsal task, and never by any automated test.
DEFAULT_BASE_PATH = Path(
    r"J:\Clientes\Industria Exemplo\Projetos\Representação Comercial"
    r"\...RELATÓRIOS MENSAIS (por FATUR. - por RECEB.)"
)
BASE_PATH_ENV = "ARCHIVE_PATHS_BASE_OVERRIDE"


def _base_path_from_env() -> Path:
    """ARCHIVE_PATHS_BASE_OVERRIDE (e.g. a scratch folder for a rehearsal) wins over the J: root."""
    override = os.environ.get(BASE_PATH_ENV, "").strip()
    return Path(override) if override else DEFAULT_BASE_PATH


# Read once at import: set the variable before starting the server.
BASE_PATH = _base_path_from_env()

CATEGORY_FOLDERS = {"faturamento": "Relatórios Faturamentos", "recebimento": "Relatórios Recebimentos",
                     "ordens": "Ordens de Repasses", "recibos": "Recibos Adiantamentos"}


def month_folder_name(report: str, reference: str) -> str:
    report_year, report_month = report.split("-")
    reference_year, reference_month = reference.split("-")
    return f"{report_month}-{report_year} (ref. {reference_month}-{reference_year})"


def month_dir(report: str, reference: str, override: str | None) -> Path:
    """The folder shared by both categories for a given report/reference month."""
    if override:
        return Path(override)
    report_year = report.split("-")[0]
    return BASE_PATH / report_year / month_folder_name(report, reference)


def target_dir(report: str, reference: str, category: str, override: str | None) -> Path:
    return month_dir(report, reference, override) / CATEGORY_FOLDERS[category]
