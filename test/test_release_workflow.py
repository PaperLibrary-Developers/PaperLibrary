"""Offline tests for the manual release workflow; no real key or network."""
import io
import json
import os
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

from paperlib.update import ed25519, keys, signing
from paperlib.version import ui_label
from tools import release_workflow as flow


class ReleaseWorkflowTest(unittest.TestCase):
    def test_version_monotonic_and_prior_tag(self):
        self.assertEqual(flow.prior_tag("2.2.1", ["v2.1.1", "v2.2", "dev"]), "v2.2")
        for version in ("2.1.0", "2.2.0"):
            with self.assertRaises(ValueError):
                flow.prior_tag(version, ["v2.2"])

    def test_llm_valid_json_and_fixed_endpoint(self):
        def request(req, timeout):
            self.assertEqual(req.full_url, "https://api.deepseek.com/chat/completions")
            self.assertEqual(req.get_header("Authorization"), "Bearer mock-key")
            body = json.loads(req.data)
            self.assertEqual(body["model"], "deepseek-flash")
            self.assertIn("commit example", body["messages"][1]["content"])
            return io.BytesIO(json.dumps({"choices": [{"message": {
                "content": json.dumps({"items": ["新增安装器"]})}}]}).encode())
        self.assertEqual(flow.generate_llm_notes("mock-key", "deepseek-flash", "commit example", request),
                         ["新增安装器"])

    def test_llm_absent_error_or_unsafe_output_falls_back(self):
        def error(req, timeout):
            raise OSError("secret must not be logged")
        self.assertIsNone(flow.generate_llm_notes("", "model", "", error))
        self.assertIsNone(flow.generate_llm_notes("mock", "model", "", error))
        def unsafe(req, timeout):
            return io.BytesIO(b'{"choices":[{"message":{"content":"{\\"items\\":[\\"https://evil.test\\"]}"}}]}')
        self.assertIsNone(flow.generate_llm_notes("mock", "model", "", unsafe))
        self.assertRaises(ValueError, flow.safe_bullets, ["a\nb"])
        self.assertIsNone(flow.NoRedirect().redirect_request(None, None, 302, "", {}, "https://evil.test"))

    def test_production_signature_rejects_wrong_key_and_modified_assets(self):
        version = {"product": "PaperLibrary", "version": "2.2.1", "tag": ui_label("2.2.1")}
        commit = "a" * 40
        seed = bytes(range(32))
        public = ed25519.public_key(seed)
        import base64
        with tempfile.TemporaryDirectory() as tmp, patch.object(flow, "load", return_value=version), \
                patch.object(flow, "git", return_value=commit), \
                patch.object(keys, "public_key", return_value=public):
            root = Path(tmp)
            archive, _, _, _, installer = flow.assets(root, version)
            with zipfile.ZipFile(archive, "w") as z:
                z.writestr("PaperLibrary.exe", b"MZ")
                z.writestr("version.json", json.dumps({**version, "commit": commit}))
            installer.write_bytes(b"MZ")
            with patch.dict(os.environ, {signing.KEY_ENV: ""}):
                with self.assertRaises(ValueError):
                    flow.sign_assets(root, False)
            with patch.dict(os.environ, {signing.KEY_ENV: base64.b64encode(bytes([3]) * 32).decode()}):
                with self.assertRaises(flow.pub.PublishError):
                    flow.sign_assets(root, False)
            with patch.dict(os.environ, {signing.KEY_ENV: base64.b64encode(seed).decode()}):
                flow.sign_assets(root, False)
            flow.verify_assets(root, public)
            installer.write_bytes(b"tampered")
            with self.assertRaises(ValueError):
                flow.verify_assets(root, public)

    def test_publish_refuses_stale_main(self):
        with patch.object(flow, "verify_assets"), patch.object(flow, "load", return_value={"tag": "v2.2.1"}), \
                patch.object(flow, "git", side_effect=["main", "different refs/heads/main"]), \
                patch.object(flow.pub, "publish") as publish:
            with self.assertRaisesRegex(ValueError, "main changed"):
                flow.publish(Path("."), Path("notes"), "base")
            publish.assert_not_called()


if __name__ == "__main__":
    unittest.main()
