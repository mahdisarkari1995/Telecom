from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from traffic_replay_system.agents.decoding_agent import DecodingAgent
from traffic_replay_system.analysis.samplelogin_guide import score_guide
from traffic_replay_system.eligibility import prompt_eligible
from traffic_replay_system.http_batch import run_http_batch
from traffic_replay_system.analysis.dependency_analyzer import analyze_dependencies
from traffic_replay_system.capture.flow_exporter import load_flow_dir
from traffic_replay_system.config.settings import SAMPLE_FLOWS
from traffic_replay_system.mock_server import serve
from traffic_replay_system.reconstruction.request_builder import build_request, redact_headers
from traffic_replay_system.replay.replay_engine import replay_flows
from traffic_replay_system.validation.response_comparator import compare_all


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self.flows = load_flow_dir(SAMPLE_FLOWS)
        self.decoded = DecodingAgent().run(self.flows)

    def test_decode_json(self) -> None:
        self.assertEqual(self.decoded[0]["decoded_response"]["data"]["token"], "abc123")

    def test_dependency_token(self) -> None:
        graph = analyze_dependencies(self.decoded)
        self.assertTrue(any(edge["from_order"] == 1 and edge["to_order"] == 2 for edge in graph["dependencies"]))

    def test_redact_cookie(self) -> None:
        redacted = redact_headers(self.decoded[1]["request_headers"])
        self.assertEqual(redacted["Cookie"], "[redacted]")

    def test_skip_protected_header(self) -> None:
        built = build_request(self.decoded[1])
        self.assertIn("X-Gorgon", built["skipped_protected_headers"])
        self.assertNotIn("X-Gorgon", built["headers"])

    def test_mock_replay_matches(self) -> None:
        server = serve()
        try:
            results = replay_flows(self.decoded, mode="mock")
            comparisons = compare_all(results)
        finally:
            server.shutdown()
            server.server_close()
        self.assertTrue(all(row["verdict"] == "match" for row in comparisons))
        self.assertEqual(results[1]["replay_status"], 200)

    def test_samplelogin_guide_matches_document_urls(self) -> None:
        flows = [
            {"method": "GET", "url": "https://www.tiktok.com/", "path": "/", "status_code": 200, "response_body": "Sign up"},
            {"method": "GET", "url": "https://www.tiktok.com/login", "path": "/login", "status_code": 200, "response_body": "Sign up"},
            {"method": "GET", "url": "https://www.tiktok.com/signup/phone-or-email/phone", "path": "/signup/phone-or-email/phone", "status_code": 200, "response_body": "Use phone or email"},
        ]
        rows = {row["name"]: row for row in score_guide(flows)}
        self.assertEqual(rows["homepage"]["status"], "ok")
        self.assertEqual(rows["login_surface"]["status"], "ok")
        self.assertIn("/signup/phone-or-email/phone", rows["signup_link"]["evidence"])
        self.assertEqual(rows["use_phone"]["status"], "ui_only")
        self.assertEqual(rows["send_code"]["status"], "not_replayed")

    def test_prompt_eligible_counts_customers(self) -> None:
        customer = MagicMock(customer_id=5001, full_name="Dalel Trabelsi")
        answers = iter(["Tunisia", "TestCo"])
        connection = MagicMock()
        with (
            patch("traffic_replay_system.eligibility.open_sql", return_value=(connection, {"table": "dimcustomer"}, {"password": "x"})),
            patch(
                "traffic_replay_system.eligibility.load_choice_lists",
                return_value=(["Tunisia"], [(1, "TestCo")], ["Firefox"]),
            ),
            patch("traffic_replay_system.eligibility.load_eligible_customers", return_value=[customer]),
        ):
            result = prompt_eligible(input_func=lambda _prompt: next(answers))
        self.assertEqual(result["country"], "Tunisia")
        self.assertEqual(result["company"], "TestCo")
        self.assertEqual(result["count"], 1)
        self.assertEqual(result["customer_ids"], [5001])
        self.assertEqual(result["customers"], [customer])
        connection.close.assert_called_once()

    def test_http_batch_is_count_only(self) -> None:
        customer = MagicMock(customer_id=5001, full_name="Dalel Trabelsi")
        answers = iter(["Tunisia", "TestCo"])
        connection = MagicMock()
        with (
            patch("traffic_replay_system.eligibility.open_sql", return_value=(connection, {"table": "dimcustomer"}, {"password": "x"})),
            patch(
                "traffic_replay_system.eligibility.load_choice_lists",
                return_value=(["Tunisia"], [(1, "TestCo")], ["Firefox"]),
            ),
            patch("traffic_replay_system.eligibility.load_eligible_customers", return_value=[customer]),
        ):
            code = run_http_batch(input_func=lambda _prompt: next(answers), fetch_pages=False)
        self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
