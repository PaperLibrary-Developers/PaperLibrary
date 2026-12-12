"""Exercise workstation routing and error responses with no external model calls."""
import json
import unittest
from unittest.mock import Mock, patch

from PIL import Image

from test.test_api_smoke import ServerFixture
from paperlib.adapters.llm import LLMError
from paperlib.api import figures


class WorkstationHttpTest(unittest.TestCase):
    def setUp(self):
        self.fx = ServerFixture()
        self.addCleanup(self.fx.stop)
        for pid in ("a", "b"):
            self.fx.store.insert_paper({"id": pid, "title": "Sample " + pid})
        image = self.fx.data_dir / "images" / "crop.png"
        image.parent.mkdir(exist_ok=True)
        Image.new("RGB", (20, 20), "white").save(image)
        self.fx.store.repo.insert_figures("a", [{"imagePath": "images/crop.png", "figIndex": 1,
                                                "caption": "Fig. 1. Sample"}])
        self.figure = str(self.fx.store.repo.list_figures("a")[0]["id"])
        self.url = f"/api/papers/a/figures/{self.figure}/reading"
        self.compare = dict(paperIds=["a", "b"], workspace=True, synthesis=True,
                            template="general", fields=["question"], generate=True)
        llm = self.fx.services.llm
        config = {**llm.request_config(), "baseURL": "http://127.0.0.1", "model": "offline",
                  "protocol": "openai-chat", "inputTypes": ["text", "image"]}
        self.enterContext(patch.object(llm, "request_config", return_value=config))
        self.enterContext(patch.object(llm, "readiness", return_value={"ready": True}))
        self.chat = self.enterContext(patch.object(llm, "chat", side_effect=LLMError(
            "服务商限流 (429)", status=429, retryable=True)))

    def reading_body(self):
        status, data = self.fx.json("GET", self.url)
        self.assertEqual(status, 200, data)
        return {"revision": data["revision"], "target": data["target"]}

    def test_bad_media_type_does_not_call_model(self):
        for path, body in [(self.url, self.reading_body()), ("/api/compare", self.compare)]:
            with self.subTest(path=path):
                raw = (json.dumps(body).encode(), {"Content-Type": "text/plain"})
                status, _, _ = self.fx.call("POST", path, raw=raw)
                self.chat.assert_not_called()
                self.assertEqual(status, 415)

    def test_reading_body_limit(self):
        raw = (b"", {"Content-Type": "application/json", "Content-Length": str(1024 * 1024 + 1)})
        self.assertEqual(self.fx.call("POST", self.url, raw=raw)[0], 413)
        self.chat.assert_not_called()

    def test_malformed_json(self):
        raw = (b"{", {"Content-Type": "application/json"})
        self.assertEqual(self.fx.call("POST", self.url, raw=raw)[0], 400)
        self.chat.assert_not_called()

    def test_invalid_figure_ids(self):
        for value in (self.figure + ".0", "0", "-1", "abc"):
            with self.subTest(value=value):
                url = f"/api/papers/a/figures/{value}/reading"
                self.assertEqual(self.fx.json("GET", url)[0], 404)
        self.chat.assert_not_called()

    def test_model_diagnostics(self):
        for path, body in [(self.url, self.reading_body()), ("/api/compare", self.compare)]:
            with self.subTest(path=path):
                self.chat.reset_mock()
                status, data = self.fx.json("POST", path, body)
                self.chat.assert_called_once()
                self.assertEqual(status, 502, data)
                self.assertIn("限流", data["error"])

    def test_disconnected_client_does_not_get_second_response(self):
        ctx = Mock(method="GET", services=self.fx.services, params={"id": "a", "figure": self.figure})
        ctx.json.side_effect = BrokenPipeError
        with self.assertRaises(BrokenPipeError):
            figures.reading(ctx)
        ctx.json.assert_called_once()
        ctx.fail.assert_not_called()
