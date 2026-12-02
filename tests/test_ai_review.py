"""ai_review: optional AI cross-check of a representative's report before sending."""

import json
import os
import unittest
from io import BytesIO
from unittest.mock import patch
from urllib.error import HTTPError, URLError

from app import ai_review


def _response(verdicts):
    body = json.dumps({"content": [{"type": "text", "text": json.dumps(verdicts, ensure_ascii=False)}]})
    return BytesIO(body.encode("utf-8"))


ITEM = {"code": "10000039", "company": "JR REPRESENTACOES", "expectedValue": "R$ 1.000,00",
        "pdfText": "Total: R$ 1.000,00", "registeredEmail": "rep@example.com", "registeredCnpj": "123",
        "orderEmail": "rep@example.com", "orderCnpj": "123"}


class AIReviewTests(unittest.TestCase):
    def setUp(self):
        env = patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"})
        env.start()
        self.addCleanup(env.stop)

    def test_raises_when_no_api_key_configured(self):
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            with self.assertRaises(ai_review.AIReviewUnavailable):
                ai_review.review_batch([ITEM])

    def test_configured_reflects_the_api_key_env_var(self):
        self.assertTrue(ai_review.configured())
        with patch.dict(os.environ, {"ANTHROPIC_API_KEY": ""}):
            self.assertFalse(ai_review.configured())

    def test_empty_batch_short_circuits_without_calling_the_api(self):
        with patch.object(ai_review, "urlopen") as urlopen:
            self.assertEqual(ai_review.review_batch([]), {})
            urlopen.assert_not_called()

    def test_batch_over_the_limit_is_refused_without_calling_the_api(self):
        items = [{**ITEM, "code": str(i)} for i in range(ai_review.MAX_ITEMS + 1)]
        with patch.object(ai_review, "urlopen") as urlopen:
            with self.assertRaises(ai_review.AIReviewUnavailable):
                ai_review.review_batch(items)
            urlopen.assert_not_called()

    def test_parses_a_clean_and_a_flagged_verdict(self):
        verdicts = [{"code": "10000039", "ok": True, "problems": []},
                    {"code": "10000040", "ok": False, "problems": ["Valor não bate com a planilha."]}]
        with patch.object(ai_review, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = _response(verdicts)
            result = ai_review.review_batch([ITEM, {**ITEM, "code": "10000040"}])
        self.assertEqual(result["10000039"], {"ok": True, "problems": []})
        self.assertEqual(result["10000040"], {"ok": False, "problems": ["Valor não bate com a planilha."]})

    def test_a_code_the_model_never_answers_fails_closed(self):
        with patch.object(ai_review, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = _response([{"code": "10000039", "ok": True, "problems": []}])
            result = ai_review.review_batch([ITEM, {**ITEM, "code": "10000040"}])
        self.assertFalse(result["10000040"]["ok"])
        self.assertTrue(result["10000040"]["problems"])

    def test_ok_true_with_nonempty_problems_is_still_flagged(self):
        with patch.object(ai_review, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = _response(
                [{"code": "10000039", "ok": True, "problems": ["Algo estranho."]}])
            result = ai_review.review_batch([ITEM])
        self.assertFalse(result["10000039"]["ok"])

    def test_http_error_from_the_api_is_reported_as_unavailable(self):
        with patch.object(ai_review, "urlopen", side_effect=HTTPError("url", 401, "unauthorized", {}, BytesIO(b"bad key"))):
            with self.assertRaises(ai_review.AIReviewUnavailable):
                ai_review.review_batch([ITEM])

    def test_network_error_is_reported_as_unavailable(self):
        with patch.object(ai_review, "urlopen", side_effect=URLError("no route")):
            with self.assertRaises(ai_review.AIReviewUnavailable):
                ai_review.review_batch([ITEM])

    def test_malformed_model_output_is_reported_as_unavailable(self):
        with patch.object(ai_review, "urlopen") as urlopen:
            urlopen.return_value.__enter__.return_value = BytesIO(
                json.dumps({"content": [{"type": "text", "text": "not json"}]}).encode("utf-8"))
            with self.assertRaises(ai_review.AIReviewUnavailable):
                ai_review.review_batch([ITEM])


if __name__ == "__main__":
    unittest.main()
