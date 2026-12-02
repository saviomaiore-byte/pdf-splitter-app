"""Wizard router: auth gate, mailbox candidates, package download and the J: save step."""

import base64
import errno
import io
import os
import tempfile
import time
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import archive_paths, email_smtp, wizard
from app.main import app
from app.mailbox_watch import Candidate
from app.monthly_package import MAX_ARCHIVE_BYTES, PackageError


ORIGIN = "https://pdf-splitter.empresa.local"
SESSION = "wizard-test-session"
CSRF = "wizard-test-csrf"
FAKE_PDF = base64.b64encode(b"%PDF-1.4 fake pdf bytes").decode("ascii")
NAME_F = "10000039 - JR REPRESENTACOES por Faturamento 10-2026.pdf"
NAME_R = "10000039 - JR REPRESENTACOES por Recebimento 10-2026.pdf"

anonymous = TestClient(app)
client = TestClient(app, headers={"Cookie": f"{email_smtp.COOKIE}={SESSION}",
                                  "X-CSRF-Token": CSRF, "Origin": ORIGIN})


def _candidate(filename, sender, fingerprint):
    return Candidate(
        mailbox="copia2@empresa.exemplo.com.br", uid=b"1", sender=sender,
        received_at=datetime(2026, 10, 1, 10, 0, 0, tzinfo=timezone.utc),
        filename=filename, rar_bytes=b"RAR-BYTES", fingerprint=fingerprint)


def _save_body(token, files, override=None, **extra):
    return {"token": token, "reference": "2026-09", "report": "2026-10",
            "files": files, "overridePath": override, **extra}


def _file(name=NAME_F, category="faturamento", data=FAKE_PDF):
    return {"name": name, "category": category, "data": data}


class WizardTestCase(unittest.TestCase):
    """Authenticated operator session in preview mode unless a test switches mode."""

    def setUp(self):
        wizard._candidates.clear()
        env = patch.dict(os.environ, {"EMAIL_DELIVERY_MODE": "preview", "EMAIL_TEST_ORIGIN": ORIGIN})
        env.start()
        self.addCleanup(env.stop)
        self.use_mode("preview")
        self.addCleanup(email_smtp._sessions.pop, SESSION, None)

    def use_mode(self, mode):
        os.environ["EMAIL_DELIVERY_MODE"] = mode
        # password: the operator's own live session password (never an env var in this design).
        email_smtp._sessions[SESSION] = {"csrf": CSRF, "mode": mode, "password": "test-password",
                                         "expires": time.time() + 999}

    def offer(self, candidate, token):
        wizard._candidates[token] = {"candidate": candidate, "expires": time.time() + 999}
        return candidate


class WizardAuthTests(WizardTestCase):
    ROUTES = [("get", "/wizard/verificar-caixa", {}),
              ("post", "/wizard/rejeitar", {"json": {"token": "tok"}}),
              ("get", "/wizard/baixar-pacote", {"params": {"token": "tok"}}),
              ("get", "/wizard/contatos-base", {}),
              ("post", "/wizard/salvar", {"json": _save_body("tok", [_file()])}),
              ("post", "/wizard/concluir", {"json": {"token": "tok"}}),
              ("get", "/wizard/conferir-ia/status", {}),
              ("post", "/wizard/conferir-ia", {"json": {"items": [{"code": "1"}]}})]

    def _call(self, http, method, url, kwargs, headers=None):
        return getattr(http, method)(url, headers=headers or {}, **kwargs)

    def test_every_wizard_route_rejects_a_request_without_a_session(self):
        candidate = self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")
        with patch("app.wizard.find_next_candidate", return_value=candidate) as find, \
             patch("app.wizard.mark_candidate") as mark, \
             patch("app.wizard.prepare_rar") as prepared, \
             patch("app.wizard._save_exclusive") as save:
            for method, url, kwargs in self.ROUTES:
                with self.subTest(url=url):
                    response = self._call(anonymous, method, url, kwargs)
                    self.assertEqual(response.status_code, 401)
        find.assert_not_called(); mark.assert_not_called()
        prepared.assert_not_called(); save.assert_not_called()
        self.assertIn("tok", wizard._candidates)

    def test_every_wizard_route_rejects_a_wrong_csrf_token(self):
        self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")
        with patch("app.wizard.find_next_candidate") as find, patch("app.wizard.mark_candidate") as mark:
            for method, url, kwargs in self.ROUTES:
                with self.subTest(url=url):
                    response = self._call(client, method, url, kwargs, {"X-CSRF-Token": "wrong"})
                    self.assertEqual(response.status_code, 403)
                    response = self._call(client, method, url, kwargs, {"X-CSRF-Token": ""})
                    self.assertEqual(response.status_code, 403)
        find.assert_not_called(); mark.assert_not_called()

    def test_every_wizard_route_rejects_a_foreign_origin(self):
        with patch("app.wizard.find_next_candidate") as find:
            for method, url, kwargs in self.ROUTES:
                with self.subTest(url=url):
                    response = self._call(client, method, url, kwargs, {"Origin": "https://evil.example"})
                    self.assertEqual(response.status_code, 403)
        find.assert_not_called()

    def test_post_without_origin_is_rejected_but_same_origin_get_without_origin_works(self):
        headers = {"Cookie": f"{email_smtp.COOKIE}={SESSION}", "X-CSRF-Token": CSRF}
        no_origin = TestClient(app, headers=headers)
        self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")
        with patch("app.wizard.mark_candidate") as mark:
            self.assertEqual(no_origin.post("/wizard/rejeitar", json={"token": "tok"}).status_code, 403)
        mark.assert_not_called()
        with patch("app.wizard.find_next_candidate", return_value=None), \
             patch("app.wizard.processed_fingerprints", return_value=set()):
            self.assertEqual(no_origin.get("/wizard/verificar-caixa").status_code, 200)

    def test_session_from_another_mode_or_expired_is_rejected(self):
        email_smtp._sessions[SESSION]["mode"] = "live"  # server now runs in preview
        with patch("app.wizard.find_next_candidate") as find:
            self.assertEqual(client.get("/wizard/verificar-caixa").status_code, 401)
            email_smtp._sessions[SESSION] = {"csrf": CSRF, "mode": "preview", "expires": time.time() - 1}
            self.assertEqual(client.get("/wizard/verificar-caixa").status_code, 401)
        find.assert_not_called()

    def test_no_origin_configured_means_no_wizard_access(self):
        os.environ.pop("EMAIL_TEST_ORIGIN")
        with patch("app.wizard.find_next_candidate") as find:
            self.assertEqual(client.get("/wizard/verificar-caixa").status_code, 401)
        find.assert_not_called()

    def test_preview_login_opens_a_wizard_session_but_sending_stays_impossible(self):
        email_smtp._sessions.pop(SESSION)
        with patch.object(email_smtp, "OPERATORS_FILE", Path("/nao/existe/operadores")), \
             patch.object(email_smtp.smtplib, "SMTP_SSL") as smtp, \
             patch.object(email_smtp.imaplib, "IMAP4_SSL") as imap:
            imap.return_value.__enter__.return_value.list.return_value = (
                "OK", [b'(\\HasNoChildren \\Sent) "/" "Sent"'])
            bad = anonymous.post("/email-test/login", json={"email": email_smtp.SENDER, "password": ""},
                                 headers={"Origin": ORIGIN})
            self.assertEqual(bad.status_code, 401)
            response = anonymous.post("/email-test/login",
                                      json={"email": email_smtp.SENDER, "password": "correct-password"},
                                      headers={"Origin": ORIGIN})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json(), {"connected": False, "sessionActive": True})
            # Login genuinely authenticates (the operator's own inbox) even in preview -- only /send
            # stays blocked by mode, and the operator's account is never used to send.
            imap.return_value.__enter__.return_value.login.assert_called_once_with(
                email_smtp.SENDER, "correct-password")
            smtp.assert_not_called()
        cookie = response.headers["set-cookie"].split(";", 1)[0].split("=", 1)[1]
        self.addCleanup(email_smtp._sessions.pop, cookie, None)
        session_headers = {"Cookie": f"{email_smtp.COOKIE}={cookie}", "Origin": ORIGIN}
        state = anonymous.get("/email-test/status", headers=session_headers).json()
        self.assertTrue(state["sessionActive"])
        self.assertFalse(state["connected"])
        self.assertFalse(state["sendEnabled"])
        self.assertTrue(state["csrf"])
        session_headers["X-CSRF-Token"] = state["csrf"]
        with patch("app.wizard.find_next_candidate", return_value=None), \
             patch("app.wizard.processed_fingerprints", return_value=set()):
            self.assertEqual(anonymous.get("/wizard/verificar-caixa", headers=session_headers).status_code, 200)
        with patch.object(email_smtp, "_send") as transmit:
            send = anonymous.post("/email-test/send", headers=session_headers,
                                  json={"confirmation": "ENVIAR REPRESENTANTES", "messages": []})
        self.assertEqual(send.status_code, 403)
        transmit.assert_not_called()


class WizardCandidateTests(WizardTestCase):
    def test_verificar_caixa_reports_no_candidate(self):
        with patch("app.wizard.find_next_candidate", return_value=None), \
             patch("app.wizard.processed_fingerprints", return_value=set()):
            response = client.get("/wizard/verificar-caixa")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"found": False, "token": None, "sender": None,
                                            "receivedAt": None, "filename": None})

    def test_verificar_caixa_reports_the_candidate_found(self):
        candidate_a = _candidate("09.2026.rar", "remetente@example.com", "fp-a")
        with patch("app.wizard.find_next_candidate", return_value=candidate_a), \
             patch("app.wizard.processed_fingerprints", return_value=set()):
            response = client.get("/wizard/verificar-caixa")
        body = response.json()
        self.assertTrue(body["found"])
        self.assertIsInstance(body["token"], str)
        self.assertTrue(body["token"])
        self.assertEqual(body["sender"], "remetente@example.com")
        self.assertEqual(body["filename"], "09.2026.rar")
        self.assertEqual(body["receivedAt"], "2026-10-01T10:00:00+00:00")
        self.assertIn(body["token"], wizard._candidates)

    def test_verificar_caixa_then_rejeitar_offers_the_next_candidate(self):
        candidate_a = _candidate("09.2026.rar", "a@example.com", "fp-a")
        candidate_b = _candidate("10.2026.rar", "b@example.com", "fp-b")
        with patch("app.wizard.find_next_candidate", side_effect=[candidate_a, candidate_b]), \
             patch("app.wizard.processed_fingerprints", return_value=set()), \
             patch("app.wizard.mark_candidate") as mark:
            first = client.get("/wizard/verificar-caixa").json()
            second = client.post("/wizard/rejeitar", json={"token": first["token"]})
        self.assertEqual(second.status_code, 200)
        body = second.json()
        self.assertTrue(body["found"])
        self.assertEqual(body["sender"], "b@example.com")
        self.assertEqual(body["filename"], "10.2026.rar")
        self.assertNotEqual(body["token"], first["token"])
        mark.assert_called_once_with(candidate_a, "rejeitado")
        self.assertNotIn(first["token"], wizard._candidates)

    def test_rejeitar_with_nothing_left_says_so_and_does_not_reoffer_the_rejected_one(self):
        candidate_a = _candidate("09.2026.rar", "a@example.com", "fp-a")
        with patch("app.wizard.find_next_candidate", side_effect=[candidate_a, None]), \
             patch("app.wizard.processed_fingerprints", return_value=set()), \
             patch("app.wizard.mark_candidate") as mark:
            first = client.get("/wizard/verificar-caixa").json()
            second = client.post("/wizard/rejeitar", json={"token": first["token"]})
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json(), {"found": False, "token": None, "sender": None,
                                          "receivedAt": None, "filename": None})
        mark.assert_called_once_with(candidate_a, "rejeitado")

    def test_rejeitar_with_unknown_token_is_a_400(self):
        response = client.post("/wizard/rejeitar", json={"token": "does-not-exist"})
        self.assertEqual(response.status_code, 400)

    def test_rejeitar_with_expired_token_is_a_400(self):
        candidate_a = _candidate("09.2026.rar", "a@example.com", "fp-a")
        wizard._candidates["expired-token"] = {"candidate": candidate_a, "expires": time.time() - 1}
        response = client.post("/wizard/rejeitar", json={"token": "expired-token"})
        self.assertEqual(response.status_code, 400)
        self.assertNotIn("expired-token", wizard._candidates)

    def test_rejeitar_with_missing_token_is_a_400(self):
        response = client.post("/wizard/rejeitar", json={})
        self.assertEqual(response.status_code, 400)

    def test_baixar_pacote_streams_whatever_prepare_rar_returns(self):
        self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")
        with patch("app.wizard.prepare_rar", return_value=io.BytesIO(b"fake zip bytes")) as prepared:
            response = client.get("/wizard/baixar-pacote", params={"token": "tok"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"], "application/zip")
        self.assertEqual(response.content, b"fake zip bytes")
        self.assertEqual(prepared.call_args.args[1], "09.2026.rar")

    def test_baixar_pacote_returns_422_on_a_package_error(self):
        self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")
        with patch("app.wizard.prepare_rar", side_effect=PackageError("ruim")):
            response = client.get("/wizard/baixar-pacote", params={"token": "tok"})
        self.assertEqual(response.status_code, 422)

    def test_baixar_pacote_with_unknown_token_is_a_400(self):
        response = client.get("/wizard/baixar-pacote", params={"token": "nao-existe"})
        self.assertEqual(response.status_code, 400)

    def test_baixar_pacote_rejects_a_candidate_over_the_size_limit(self):
        candidate_a = self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")
        candidate_a.rar_bytes = b"x" * (MAX_ARCHIVE_BYTES + 1)
        with patch("app.wizard.prepare_rar") as prepared:
            response = client.get("/wizard/baixar-pacote", params={"token": "tok"})
        self.assertEqual(response.status_code, 413)
        prepared.assert_not_called()

    def test_baixar_pacote_does_not_consume_the_token(self):
        self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")
        with patch("app.wizard.prepare_rar", return_value=io.BytesIO(b"fake zip bytes")):
            response = client.get("/wizard/baixar-pacote", params={"token": "tok"})
        self.assertEqual(response.status_code, 200)
        self.assertIn("tok", wizard._candidates)

    def test_contatos_base_serves_the_contacts_file_bytes(self):
        payload = b"PK\x03\x04fake-xlsx-bytes"
        with tempfile.TemporaryDirectory() as directory:
            contacts = Path(directory) / "representantes.xlsx"
            contacts.write_bytes(payload)
            with patch.object(wizard, "CONTACTS_PATH", contacts):
                response = client.get("/wizard/contatos-base")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["content-type"],
                         "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet")
        self.assertEqual(response.content, payload)

    def test_contatos_base_is_503_when_file_missing(self):
        with patch.object(wizard, "CONTACTS_PATH", Path("does/not/exist.xlsx")):
            response = client.get("/wizard/contatos-base")
        self.assertEqual(response.status_code, 503)
        self.assertIn("contatos", response.json()["detail"].lower())


class WizardAIReviewTests(WizardTestCase):
    def test_status_reflects_whether_a_key_is_configured(self):
        with patch.object(wizard.ai_review, "configured", return_value=False):
            self.assertFalse(client.get("/wizard/conferir-ia/status").json()["configured"])
        with patch.object(wizard.ai_review, "configured", return_value=True):
            self.assertTrue(client.get("/wizard/conferir-ia/status").json()["configured"])

    def test_conferir_ia_forwards_cleaned_items_and_returns_results(self):
        with patch.object(wizard.ai_review, "review_batch", return_value={"10000039": {"ok": True, "problems": []}}) as batch:
            response = client.post("/wizard/conferir-ia", json={"items": [
                {"code": "10000039", "company": "JR", "expectedValue": "R$ 1,00", "pdfText": "texto",
                 "registeredEmail": "a@example.com", "orderEmail": "a@example.com"}]})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"results": {"10000039": {"ok": True, "problems": []}}})
        self.assertEqual(batch.call_args.args[0][0]["code"], "10000039")

    def test_conferir_ia_without_a_key_is_a_503(self):
        with patch.object(wizard.ai_review, "review_batch",
                           side_effect=wizard.ai_review.AIReviewUnavailable("sem chave")):
            response = client.post("/wizard/conferir-ia", json={"items": [{"code": "1"}]})
        self.assertEqual(response.status_code, 503)
        self.assertIn("sem chave", response.json()["detail"])

    def test_conferir_ia_rejects_an_empty_or_malformed_batch(self):
        self.assertEqual(client.post("/wizard/conferir-ia", json={"items": []}).status_code, 400)
        self.assertEqual(client.post("/wizard/conferir-ia", json={"items": [{"company": "sem código"}]}).status_code, 400)
        self.assertEqual(client.post("/wizard/conferir-ia", json={}).status_code, 400)


class WizardSaveTests(WizardTestCase):
    def setUp(self):
        super().setUp()
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        base = patch.object(archive_paths, "BASE_PATH", self.base)
        base.start()
        self.addCleanup(base.stop)
        mark = patch("app.wizard.mark_candidate")
        self.mark = mark.start()
        self.addCleanup(mark.stop)
        self.candidate = self.offer(_candidate("09.2026.rar", "a@example.com", "fp-a"), "tok")

    def all_files(self):
        return sorted(str(path.relative_to(self.base)) for path in self.base.rglob("*") if path.is_file())

    def test_salvar_writes_files_and_reports_the_month_folder(self):
        response = client.post("/wizard/salvar", json=_save_body("tok", [_file()]))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["saved"], [NAME_F])
        self.assertEqual(body["skipped"], [])
        self.assertEqual(body["path"], str(archive_paths.month_dir("2026-10", "2026-09", override=None)))
        written = Path(body["path"]) / "Relatórios Faturamentos" / NAME_F
        self.assertEqual(written.read_bytes(), base64.b64decode(FAKE_PDF))
        # Only the final file: no leftover temporary copy.
        self.assertEqual(self.all_files(), [str(written.relative_to(self.base))])
        # Saving now comes before sending: the package stays open until /concluir.
        self.assertIn("tok", wizard._candidates)
        self.mark.assert_not_called()

    def test_salvar_skips_a_file_that_already_exists(self):
        destination = archive_paths.target_dir("2026-10", "2026-09", "faturamento", override=None)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / NAME_F).write_bytes(b"ORIGINAL-BYTES-MUST-SURVIVE")
        response = client.post("/wizard/salvar", json=_save_body("tok", [_file()]))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertEqual(body["saved"], [])
        self.assertEqual(body["skipped"], [{"name": NAME_F, "reason": "já existe"}])
        self.assertEqual((destination / NAME_F).read_bytes(), b"ORIGINAL-BYTES-MUST-SURVIVE")

    def test_salvar_honors_override_path_instead_of_base_path(self):
        with tempfile.TemporaryDirectory() as override_dir, \
             patch.object(archive_paths, "BASE_PATH", Path("Z:/must-not-be-touched")):
            response = client.post("/wizard/salvar", json=_save_body(
                "tok", [_file(NAME_R, "recebimento")], override=override_dir))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.json()["path"], str(Path(override_dir)))
            self.assertTrue((Path(override_dir) / "Relatórios Recebimentos" / NAME_R).is_file())

    def test_salvar_with_both_categories_reports_the_shared_month_folder(self):
        response = client.post("/wizard/salvar", json=_save_body(
            "tok", [_file(NAME_F, "faturamento"), _file(NAME_R, "recebimento")]))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        expected = archive_paths.month_dir("2026-10", "2026-09", override=None)
        self.assertEqual(body["path"], str(expected))
        self.assertEqual(sorted(body["saved"]), sorted([NAME_F, NAME_R]))
        self.assertTrue((expected / "Relatórios Faturamentos" / NAME_F).is_file())
        self.assertTrue((expected / "Relatórios Recebimentos" / NAME_R).is_file())

    def test_salvar_copies_ordens_and_recibos_through_unchanged_by_person_name(self):
        order_name, receipt_name = "Fulano de Tal.pdf", "Ciclano da Silva.pdf"
        response = client.post("/wizard/salvar", json=_save_body(
            "tok", [_file(order_name, "ordens"), _file(receipt_name, "recibos")]))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        expected = archive_paths.month_dir("2026-10", "2026-09", override=None)
        self.assertEqual(sorted(body["saved"]), sorted([order_name, receipt_name]))
        self.assertTrue((expected / "Ordens de Repasses" / order_name).is_file())
        self.assertTrue((expected / "Recibos Adiantamentos" / receipt_name).is_file())

    def test_salvar_writes_the_monthly_sheet_at_the_month_folder_root(self):
        xlsx_bytes = base64.b64encode(b"PK\x03\x04 fake xlsx bytes").decode("ascii")
        sheet_name = "Comissões Recebimento 10.2026 Representantes.xlsx"
        response = client.post("/wizard/salvar", json=_save_body(
            "tok", [_file(sheet_name, "planilha", xlsx_bytes)]))
        self.assertEqual(response.status_code, 200)
        body = response.json()
        expected = archive_paths.month_dir("2026-10", "2026-09", override=None)
        self.assertEqual(body["saved"], [sheet_name])
        self.assertTrue((expected / sheet_name).is_file())

    def test_salvar_rejects_a_planilha_whose_bytes_are_not_actually_xlsx(self):
        bad = base64.b64encode(b"not actually an xlsx").decode("ascii")
        response = client.post("/wizard/salvar", json=_save_body(
            "tok", [_file("planilha.xlsx", "planilha", bad)]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("tok", wizard._candidates)

    def test_salvar_still_requires_the_leading_code_for_faturamento_and_recebimento(self):
        # Ordens/recibos/planilha allow a bare person/file name; faturamento/recebimento do not.
        response = client.post("/wizard/salvar", json=_save_body(
            "tok", [_file("Fulano de Tal.pdf", "faturamento")]))
        self.assertEqual(response.status_code, 400)
        self.mark.assert_not_called()

    def test_salvar_with_unknown_token_is_a_400_and_writes_nothing(self):
        response = client.post("/wizard/salvar", json=_save_body("does-not-exist", [_file()]))
        self.assertEqual(response.status_code, 400)
        self.mark.assert_not_called()
        self.assertEqual(self.all_files(), [])

    def test_salvar_rejects_an_unknown_category(self):
        response = client.post("/wizard/salvar", json=_save_body("tok", [_file(category="bogus")]))
        self.assertEqual(response.status_code, 400)
        self.mark.assert_not_called()
        self.assertIn("tok", wizard._candidates)  # a corrected retry is still possible

    def test_salvar_rejects_data_that_is_not_a_pdf(self):
        bad = base64.b64encode(b"not a pdf").decode("ascii")
        response = client.post("/wizard/salvar", json=_save_body("tok", [_file(data=bad)]))
        self.assertEqual(response.status_code, 400)
        self.mark.assert_not_called()
        self.assertIn("tok", wizard._candidates)

    # --- C2B: filename / override injection -------------------------------------------

    def test_salvar_rejects_crafted_names_before_any_write(self):
        crafted = ["10000039 - C:evil.pdf", "10000039 - ..\\evil.pdf", "10000039 - ../evil.pdf",
                   "10000039 - a..b.pdf", "10000039 - x.pdf:stream", "evil.pdf", "10000039 - x.exe",
                   "10000039 - x.pdf.exe", "10000039 - a\nb.pdf", "10000039 - a\x00.pdf",
                   "10000039 - a/b.pdf", "10000039 - a\\b.pdf", " 10000039 - x.pdf", "10000039 - x.pdf ",
                   "C:\\Windows\\evil.pdf", "\\\\server\\share\\10000039 - x.pdf",
                   "10000039 - " + "x" * 300 + ".pdf", ""]
        with patch("app.wizard._save_exclusive") as save:
            for name in crafted:
                with self.subTest(name=name):
                    response = client.post("/wizard/salvar", json=_save_body("tok", [_file(name)]))
                    self.assertEqual(response.status_code, 400)
                    self.assertEqual(response.json()["detail"], "Arquivo inválido.")
        save.assert_not_called()
        self.assertEqual(self.all_files(), [])
        self.mark.assert_not_called()

    def test_a_single_bad_name_blocks_the_whole_batch(self):
        response = client.post("/wizard/salvar", json=_save_body(
            "tok", [_file(NAME_F), _file("10000039 - C:evil.pdf")]))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.all_files(), [])

    def test_salvar_rejects_unsafe_override_paths(self):
        with tempfile.TemporaryDirectory() as real:
            unsafe = ["relativo\\pasta", "C:relativo", "\\\\?\\C:\\pasta", "\\\\.\\C:\\pasta",
                      real + "\\..\\fora", real + "\\x:stream", "C:\\nao\\existe\\pasta-xyz", "",
                      "D:\\a\nb", 123, ["C:\\"]]
            with patch("app.wizard._save_exclusive") as save:
                for override in unsafe:
                    with self.subTest(override=override):
                        response = client.post("/wizard/salvar", json=_save_body("tok", [_file()], override=override))
                        self.assertEqual(response.status_code, 400)
                        self.assertIn("pasta alternativa", response.json()["detail"].lower())
            save.assert_not_called()
            self.assertEqual(list(Path(real).iterdir()), [])
        self.mark.assert_not_called()

    def test_destination_escaping_the_folder_is_refused_even_if_the_name_check_had_a_gap(self):
        with patch("app.wizard._valid_pdf_name", return_value=True), \
             patch("app.wizard._save_exclusive") as save:
            response = client.post("/wizard/salvar", json=_save_body("tok", [_file("..\\..\\fora.pdf")]))
        self.assertEqual(response.status_code, 400)
        self.assertIn("Nome de arquivo inválido", response.json()["detail"])
        save.assert_not_called()

    # --- I1: BASE_PATH must exist ------------------------------------------------------

    def test_missing_base_path_is_a_503_naming_it_and_creates_nothing(self):
        missing = self.base / "nao-existe" / "BASE"
        with patch.object(archive_paths, "BASE_PATH", missing):
            response = client.post("/wizard/salvar", json=_save_body("tok", [_file()]))
        self.assertEqual(response.status_code, 503)
        self.assertIn(str(missing), response.json()["detail"])
        self.assertEqual(list(self.base.iterdir()), [])
        self.mark.assert_not_called()
        self.assertIn("tok", wizard._candidates)

    def test_new_year_folder_under_an_existing_base_is_created(self):
        response = client.post("/wizard/salvar", json=_save_body("tok", [_file()]))
        self.assertEqual(response.status_code, 200)
        self.assertTrue((self.base / "2026").is_dir())

    # --- I2: atomic, exclusive writes --------------------------------------------------

    def test_write_failure_leaves_no_partial_file_under_the_final_name(self):
        def half_write(path, content):
            with open(path, "xb") as handle:
                handle.write(content[: len(content) // 2])
            raise OSError(5, "Erro de rede simulado")

        with patch("app.wizard._write_temp", side_effect=half_write):
            response = client.post("/wizard/salvar", json=_save_body("tok", [_file()]))
        self.assertEqual(response.status_code, 503)
        detail = response.json()["detail"]
        self.assertIn(NAME_F, detail)
        self.assertIn("Erro de rede simulado", detail)
        self.assertEqual(self.all_files(), [])  # neither the final name nor the temp copy
        self.mark.assert_not_called()
        self.assertIn("tok", wizard._candidates)
        # The retry then succeeds normally.
        retry = client.post("/wizard/salvar", json=_save_body("tok", [_file()]))
        self.assertEqual(retry.json()["saved"], [NAME_F])

    def test_a_concurrent_writer_that_wins_the_race_is_never_overwritten(self):
        real_write = wizard._write_temp
        destination = archive_paths.target_dir("2026-10", "2026-09", "faturamento", None) / NAME_F

        def racing_write(path, content):
            real_write(path, content)
            destination.write_bytes(b"%PDF-OTHER-WRITER")  # appears after the exists() check

        with patch("app.wizard._write_temp", side_effect=racing_write):
            response = client.post("/wizard/salvar", json=_save_body("tok", [_file()]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["skipped"], [{"name": NAME_F, "reason": "já existe"}])
        self.assertEqual(destination.read_bytes(), b"%PDF-OTHER-WRITER")
        self.assertEqual(self.all_files(), [str(destination.relative_to(self.base))])

    # --- I3: months derived from the candidate ----------------------------------------

    def test_client_supplied_months_must_match_the_candidate(self):
        for reference, report in [("2026-08", "2026-09"), ("2026-09", "2026-11"), (None, None)]:
            with self.subTest(reference=reference, report=report):
                body = _save_body("tok", [_file()])
                body["reference"], body["report"] = reference, report
                response = client.post("/wizard/salvar", json=body)
                self.assertEqual(response.status_code, 400)
                self.assertIn("não correspondem ao pacote 09.2026.rar", response.json()["detail"])
        self.assertEqual(self.all_files(), [])

    def test_months_come_from_a_suffixed_candidate_filename(self):
        self.offer(_candidate("12.2026 reenvio.rar", "a@example.com", "fp-z"), "tok-dez")
        body = _save_body("tok-dez", [_file()])
        body["reference"], body["report"] = "2026-12", "2027-01"
        response = client.post("/wizard/salvar", json=body)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["path"], str(self.base / "2027" / "01-2027 (ref. 12-2026)"))

    # --- the month is closed by /concluir (after the send step), never by saving --------

    def test_saving_never_marks_the_month_done_in_any_mode(self):
        for mode in ("preview", "test", "live"):
            with self.subTest(mode=mode):
                self.use_mode(mode)
                self.offer(self.candidate, "tok")
                response = client.post("/wizard/salvar", json=_save_body("tok", [_file()], sendAttempted=True))
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("concluded", response.json())
        self.mark.assert_not_called()

    def test_concluir_in_live_marks_the_month_done_and_releases_the_token(self):
        self.use_mode("live")
        response = client.post("/wizard/concluir", json={"token": "tok"})
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["concluded"])
        self.mark.assert_called_once_with(self.candidate, "concluido")
        self.assertNotIn("tok", wizard._candidates)

    def test_concluir_in_preview_or_test_keeps_the_package_available(self):
        for mode in ("preview", "test"):
            with self.subTest(mode=mode):
                self.use_mode(mode)
                self.offer(self.candidate, "tok")
                response = client.post("/wizard/concluir", json={"token": "tok"})
                self.assertEqual(response.status_code, 200)
                self.assertFalse(response.json()["concluded"])
        self.mark.assert_not_called()

    def test_concluir_with_an_unknown_token_is_a_400(self):
        self.assertEqual(client.post("/wizard/concluir", json={"token": "nope"}).status_code, 400)
        self.mark.assert_not_called()

if __name__ == "__main__":
    unittest.main()


class PublishWithoutHardLinksTests(unittest.TestCase):
    """A Windows share mounted over CIFS on Linux refuses os.link: fall back, never overwrite."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        self.temporary = self.dir / "a.pdf.partial"
        self.temporary.write_bytes(b"NEW")
        self.destination = self.dir / "a.pdf"

    def _publish_without_links(self):
        no_links = OSError(errno.EPERM, "Operation not permitted")
        with patch.object(wizard.os, "name", "posix"), patch.object(wizard.os, "link", side_effect=no_links):
            return wizard._publish(self.temporary, self.destination)

    def test_falls_back_to_rename_when_links_are_refused(self):
        self.assertTrue(self._publish_without_links())
        self.assertEqual(self.destination.read_bytes(), b"NEW")

    def test_fallback_still_never_overwrites_an_existing_file(self):
        self.destination.write_bytes(b"ORIGINAL")
        self.assertFalse(self._publish_without_links())
        self.assertEqual(self.destination.read_bytes(), b"ORIGINAL")
