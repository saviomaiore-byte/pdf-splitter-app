"""archive_paths: builds destination paths on the shared J:\\ drive, never touches it."""

import importlib
import os
import unittest
from pathlib import Path
from unittest.mock import patch

from app import archive_paths
from app.archive_paths import month_dir, month_folder_name, target_dir


class ArchivePathsTests(unittest.TestCase):
    def test_month_folder_name_matches_the_existing_drive_convention(self):
        self.assertEqual(month_folder_name("2026-10", "2026-09"), "10-2026 (ref. 09-2026)")

    def test_month_dir_is_the_shared_parent_of_both_category_subfolders(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/fake")):
            result = month_dir("2026-10", "2026-09", override=None)
        self.assertEqual(result, Path("Z:/fake/2026/10-2026 (ref. 09-2026)"))

    def test_month_dir_honors_override_and_ignores_base_path(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/should-not-be-used")):
            result = month_dir("2026-10", "2026-09", override="D:/custom")
        self.assertEqual(result, Path("D:/custom"))

    def test_target_dir_builds_on_top_of_month_dir(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/fake")):
            expected_parent = month_dir("2026-10", "2026-09", override=None)
            result = target_dir("2026-10", "2026-09", "faturamento", override=None)
        self.assertEqual(result, expected_parent / "Relatórios Faturamentos")

    def test_target_dir_uses_report_year_and_category_subfolder(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/fake")):
            result = target_dir("2026-10", "2026-09", "faturamento", override=None)
        self.assertEqual(result, Path("Z:/fake/2026/10-2026 (ref. 09-2026)/Relatórios Faturamentos"))

    def test_target_dir_uses_recebimento_subfolder(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/fake")):
            result = target_dir("2026-10", "2026-09", "recebimento", override=None)
        self.assertEqual(result, Path("Z:/fake/2026/10-2026 (ref. 09-2026)/Relatórios Recebimentos"))

    def test_target_dir_uses_ordens_subfolder(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/fake")):
            result = target_dir("2026-10", "2026-09", "ordens", override=None)
        self.assertEqual(result, Path("Z:/fake/2026/10-2026 (ref. 09-2026)/Ordens de Repasses"))

    def test_target_dir_uses_recibos_subfolder(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/fake")):
            result = target_dir("2026-10", "2026-09", "recibos", override=None)
        self.assertEqual(result, Path("Z:/fake/2026/10-2026 (ref. 09-2026)/Recibos Adiantamentos"))

    def test_target_dir_honors_override_path(self):
        result = target_dir("2026-10", "2026-09", "recebimento", override="D:/custom")
        self.assertEqual(result, Path("D:/custom/Relatórios Recebimentos"))

    def test_base_path_defaults_to_the_j_drive_root(self):
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop(archive_paths.BASE_PATH_ENV, None)
            self.assertEqual(archive_paths._base_path_from_env(), archive_paths.DEFAULT_BASE_PATH)
        self.assertTrue(str(archive_paths.DEFAULT_BASE_PATH).startswith("J:\\"))

    def test_env_override_replaces_base_path_at_import(self):
        self.assertEqual(archive_paths.BASE_PATH_ENV, "ARCHIVE_PATHS_BASE_OVERRIDE")
        try:
            with patch.dict(os.environ, {"ARCHIVE_PATHS_BASE_OVERRIDE": "  D:\\ensaio\\base  "}):
                importlib.reload(archive_paths)
                self.assertEqual(archive_paths.BASE_PATH, Path("D:/ensaio/base"))
                self.assertEqual(archive_paths.month_dir("2026-10", "2026-09", None),
                                 Path("D:/ensaio/base/2026/10-2026 (ref. 09-2026)"))
            with patch.dict(os.environ, {"ARCHIVE_PATHS_BASE_OVERRIDE": "   "}):
                importlib.reload(archive_paths)
                self.assertEqual(archive_paths.BASE_PATH, archive_paths.DEFAULT_BASE_PATH)
        finally:
            importlib.reload(archive_paths)

    def test_target_dir_override_ignores_base_path_entirely(self):
        with patch.object(archive_paths, "BASE_PATH", Path("Z:/should-not-be-used")):
            result = target_dir("2026-10", "2026-09", "faturamento", override="D:/custom")
        self.assertEqual(result, Path("D:/custom/Relatórios Faturamentos"))


if __name__ == "__main__":
    unittest.main()
