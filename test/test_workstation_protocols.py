"""Offline checks for workstation model requests."""

import io
import json
import tempfile
import unittest
from unittest.mock import patch

from paperlib.adapters import model_config
from paperlib.adapters.llm import LLM


class WorkstationProtocols(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.llm = LLM(tmp.name)
        self.messages = [{"role": "user", "content": "read"}]

    def test_readiness_uses_snapshot(self):
        endpoint = {"model": "x", "baseURL": "https://example.invalid", "apiKey": "key"}
        with patch.object(self.llm, "request_config", return_value={**endpoint, "apiKey": ""}) as config:
            self.assertTrue(self.llm.readiness(endpoint)["ready"])
            config.assert_not_called()
            self.assertFalse(self.llm.readiness()["ready"])

    def test_thinking_output_limits(self):
        for cap, budget, requested, expected, total in [
            (0, 8192, 1200, 8192, 9392),
            (4096, 8192, 1200, 2896, 4096),
            (2048, 8192, 4096, 1024, 2048),
            (1025, 8192, 1200, None, 1025),
            (1024, 8192, 1200, None, 1024),
            (4096, 256, 512, 1024, 1536),
            (16384, 4096, 12000, 4096, 12000),
        ]:
            with self.subTest(cap=cap, budget=budget):
                endpoint = {"protocol": "anthropic-messages", "model": "x", "maxOutput": cap,
                            "reasoning": {"enabled": True, "levels": [{"level": "high", "value": str(budget)}]}}
                opts = {"maxTokens": requested}
                payload = self.llm._payload(opts, self.messages, False, endpoint)
                self.assertEqual(payload["max_tokens"], total)
                self.assertEqual(self.llm.output_limit(endpoint, requested), total)
                self.assertEqual(payload.get("thinking", {}).get("budget_tokens"), expected)
                self.assertEqual(payload["temperature"], 1 if expected else 0.3)
                plain = self.llm._payload({**opts, "reasoning": False}, self.messages, True, endpoint)
                self.assertNotIn("thinking", plain)
                self.assertEqual(plain["max_tokens"], requested)

    def test_responses_role_merge(self):
        messages = self.messages + [
            {"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}}]},
            {"role": "assistant", "content": "a"},
            {"role": "assistant", "content": [{"type": "text", "text": "b"}]},
            {"role": "assistant", "content": "c"},
        ]
        chat = self.llm._payload({}, messages, False, {"protocol": "openai-responses"})["input"]
        self.assertEqual([m["role"] for m in chat], ["user", "assistant"])
        self.assertEqual([p["type"] for p in chat[0]["content"]], ["input_text", "input_image"])
        self.assertEqual(chat[1]["content"], [{"type": "output_text", "text": t} for t in "abc"])

    def test_responses_rejects_invalid_images(self):
        for url in ["https://example.invalid/img", "data:text/plain;base64,QUJD",
                    "data:image/png;base64,", "data:image/png;base64,?!", None]:
            with self.subTest(url=url), self.assertRaises(ValueError):
                self.llm._vision_parts([{"type": "image_url", "image_url": {"url": url}}], "openai-responses")

    def test_gemini_usage(self):
        usage = {"promptTokenCount": 10, "candidatesTokenCount": 5}
        data = {"usageMetadata": usage, "candidates": [{"content": {"parts": [{"text": "ok"}]}}]}
        with patch.object(self.llm, "_open", return_value=io.BytesIO(json.dumps(data).encode())):
            result = self.llm.chat(self.messages, endpoint={"protocol": "gemini"})
        self.assertEqual(result["usage"], usage)
        self.assertEqual(result["text"], "ok")

    def test_pro_custom_capabilities_survive(self):
        pro = model_config.DEFAULT_DEEPSEEK_PRO_MODEL
        self.assertEqual(pro["inputTypes"], ["text"])
        custom = model_config.normalize_model({**pro, "inputTypes": ["text", "image"]})
        self.assertEqual(custom["inputTypes"], ["text", "image"])
