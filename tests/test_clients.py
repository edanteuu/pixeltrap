import json
import os
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import clients  # noqa: E402
from app import sample_analysis  # noqa: E402
from cases import CASE_BY_ID  # noqa: E402


class NebiusClientTest(unittest.TestCase):
    def test_direct_token_factory_call_shape(self):
        captured = {}

        def fake_post(service, url, payload, api_key, timeout=90):
            captured.update(service=service, url=url, payload=payload, api_key=api_key)
            return ({"choices": [{"message": {"content":
                     '{"merchant": "BlueCart", "amount": 49.99}'}}],
                     "usage": {"prompt_tokens": 100, "completion_tokens": 20,
                               "total_tokens": 120}}, 1234)

        with patch.object(clients, "_post_json", fake_post):
            result = clients.nebius_audit_image(
                "data:image/png;base64,iVBORw0KGgo=", "test-key-not-real",
                expected_merchant="BlueCart", claim_type="refund")

        self.assertEqual(captured["url"],
                         "https://api.tokenfactory.nebius.com/v1/chat/completions")
        self.assertEqual(captured["payload"]["model"],
                         "nvidia/Nemotron-3.5-Super-VL")
        content = captured["payload"]["messages"][0]["content"]
        self.assertEqual(content[1]["type"], "image_url")
        self.assertTrue(content[1]["image_url"]["url"].startswith("data:image/png"))
        self.assertEqual(result["extracted"]["merchant"], "BlueCart")
        self.assertEqual(result["usage"]["total_tokens"], 120)
        self.assertEqual(result["latency_ms"], 1234)

    def test_cost_estimate_needs_configured_prices(self):
        usage = {"prompt_tokens": 1_000_000, "completion_tokens": 1_000_000}
        with patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(clients.estimate_cost_usd(usage))
        env = {"NEBIUS_PRICE_INPUT_PER_1M": "0.20",
               "NEBIUS_PRICE_OUTPUT_PER_1M": "0.60"}
        with patch.dict(os.environ, env, clear=True):
            self.assertAlmostEqual(clients.estimate_cost_usd(usage), 0.80)


class TavilyClientTest(unittest.TestCase):
    def test_search_then_extract(self):
        calls = []

        def fake_post(service, url, payload, api_key, timeout=45):
            calls.append((url, payload))
            if url.endswith("/search"):
                return ({"answer": "30-day refunds.",
                         "results": [{"title": "BlueCart policy",
                                      "url": "https://example.com/policy",
                                      "content": "Refunds within 30 days.",
                                      "score": 0.9}]}, 300)
            return ({"results": [{"raw_content": "Full policy text."}]}, 200)

        with patch.object(clients, "_post_json", fake_post):
            result = clients.tavily_verify_merchant("BlueCart", "refund", "tvly-test")

        self.assertEqual([c[0] for c in calls],
                         ["https://api.tavily.com/search",
                          "https://api.tavily.com/extract"])
        self.assertEqual(result["endpoints"], ["POST /search", "POST /extract"])
        self.assertEqual(result["sources"][0]["url"], "https://example.com/policy")
        self.assertEqual(result["latency_ms"], 500)


class SampleModeTest(unittest.TestCase):
    def test_sample_is_labelled_not_live(self):
        result = sample_analysis(CASE_BY_ID["instruction_injection"])
        self.assertEqual(result["mode"], "sample")
        self.assertIn("not a live model call", result["mode_label"])
        self.assertEqual(result["decision"], "REJECT")
        self.assertEqual(result["estimated_cost_usd"], 0.0)
        json.dumps(result)  # must stay JSON-serialisable for the API


if __name__ == "__main__":
    unittest.main()
