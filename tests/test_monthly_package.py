import sys
import tempfile
import unittest
from pathlib import Path, PureWindowsPath

import pymupdf

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from monthly_package import PackageError, _months, _order_contact, _passthrough_category, _validate_listing


class MonthlyPackageTests(unittest.TestCase):
    def test_reference_and_report_month_roll_over_year(self):
        self.assertEqual(_months("12.2026.rar"), ("2026-12", "2027-01"))
        with self.assertRaises(PackageError):
            _months("relatorios.rar")

    def test_accepts_filename_with_extra_suffix_before_extension(self):
        self.assertEqual(_months("09.2026 a.rar"), ("2026-09", "2026-10"))

    def test_still_rejects_names_without_a_leading_month_year(self):
        with self.assertRaises(PackageError):
            _months("relatorios 09.2026.rar")

    def test_archive_cannot_escape_the_temporary_directory(self):
        with self.assertRaises(PackageError):
            _validate_listing("Path = pacote.rar\nPath = ..\\segredo.pdf\nSize = 10")

    def test_order_supplies_email_and_cnpj_but_not_internal_addresses(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "ordem.pdf"
            with pymupdf.open() as pdf:
                page = pdf.new_page()
                page.insert_text((30, 30), "11.137.118/0001-82")
                page.insert_text((30, 50), "cliente@example.com")
                page.insert_text((30, 70), "financeiro@industria.exemplo.com.br")
                pdf.save(path)
            result = _order_contact(path)
            self.assertEqual(result["cnpjs"], ["11137118000182"])
            self.assertEqual(result["emails"], ["cliente@example.com"])

    def test_passthrough_category_recognizes_ordens_and_recibos_case_and_accent_insensitive(self):
        self.assertEqual(_passthrough_category(PureWindowsPath("09.2026/Ordens de Repasses/Fulano.pdf")), "ordens")
        self.assertEqual(_passthrough_category(PureWindowsPath("09.2026/ORDENS DE REPASSES/Fulano.pdf")), "ordens")
        self.assertEqual(_passthrough_category(PureWindowsPath("09.2026/Recibos Adiantamentos/Fulano.pdf")), "recibos")
        self.assertEqual(_passthrough_category(PureWindowsPath("09.2026/Relatórios Faturamentos/arquivo.pdf")), None)
        self.assertEqual(_passthrough_category(PureWindowsPath("fora.pdf")), None)


if __name__ == "__main__":
    unittest.main()
