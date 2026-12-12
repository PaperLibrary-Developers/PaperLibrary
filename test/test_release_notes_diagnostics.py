"""Offline acceptance at the same notes command used by the Windows release job."""
import io
import json
import http.client
import os
import ssl
import tempfile
import unittest
import urllib.error
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import Mock, patch

from tools import release_workflow as flow

API = "https://api.deepseek.com/chat/completions"
KEY = "fake-key-only-for-this-test"
RAW = "RAW_PROVIDER_DETAILS_SENTINEL"
HEADER = "PRIVATE_HEADER_SENTINEL"
LOCAL = "改进示例功能"
AI = "简化安装操作"


def response(content, *, finish="stop"):
    return io.BytesIO(json.dumps({
        "choices": [{"finish_reason": finish, "message": {"content": content}}],
        "ignored_field": RAW,
    }).encode())


def success():
    return response(json.dumps({"items": [AI]}))


def http_error(code):
    return urllib.error.HTTPError(API, code, RAW, {"X-Debug": HEADER},
                                  io.BytesIO(RAW.encode()))


class NotesDiagnosticsTest(unittest.TestCase):
    def exercise(self, outcomes, *, source, bullet, attempts, reason=None, manual="", key=KEY):
        # No provider, git history, runner credentials, or user library involved.
        opener = Mock()
        opener.open.side_effect = outcomes
        log = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            summary = Path(tmp, "summary.md")
            summary.write_text("previous step\n", encoding="utf-8")
            notes = Path(tmp, "release-notes.md")
            env = {"RELEASE_NOTES": manual, "DEEPSEEK_API_KEY": key,
                   "GITHUB_STEP_SUMMARY": str(summary)}
            with patch.dict(os.environ, env, clear=True), \
                    patch.object(flow, "load", return_value={"version": "2.2.2"}), \
                    patch.object(flow, "git", side_effect=["v2.2.1", LOCAL, "1 file changed"]), \
                    patch.object(flow.urllib.request, "build_opener", return_value=opener) as build, \
                    patch("time.sleep"), redirect_stdout(log), redirect_stderr(log):
                flow.main(["notes", "--notes", str(notes)])

            report = summary.read_text(encoding="utf-8")
            body = notes.read_text(encoding="utf-8")
            self.assertTrue(report.startswith("previous step\n"))
            for channel in (log.getvalue(), report):
                self.assertIn(f"Notes source: {source}", channel)
                if reason:
                    self.assertIn(reason, channel)
                for private in (KEY, RAW, HEADER, "Bearer "):
                    self.assertNotIn(private, channel)
            self.assertIn(f"1. {bullet}\n", body)
            self.assertIn("v2.2.1", body)
            self.assertNotIn("Notes source:", body)
            if reason:
                self.assertNotIn(reason, body)
            for private in (KEY, RAW, HEADER):
                self.assertNotIn(private, body)
            self.assertEqual(opener.open.call_count, attempts)
            for req_call in opener.open.call_args_list:
                req = req_call.args[0]
                self.assertEqual(req.full_url, API)
                self.assertEqual(req.get_header("Authorization"), f"Bearer {KEY}")
            return build.call_args_list

    def test_valid_and_manual_paths(self):
        self.exercise([success()], attempts=1, source="DeepSeek", bullet=AI)
        self.exercise([], manual="保留这条手写说明", attempts=0, source="Manual",
                      bullet="保留这条手写说明")
        self.exercise([], key="", attempts=0, source="Local fallback",
                      reason="missing_key", bullet=LOCAL)

    def test_transient_response_recovers_without_exposing_diagnostics_in_release(self):
        cases = [
            ("empty_content", lambda: response("  \t\n ")),
            ("timeout", lambda: urllib.error.URLError(TimeoutError(RAW))),
            ("network_error", lambda: http.client.IncompleteRead(RAW.encode())),
            ("http_408", lambda: http_error(408)),
            ("http_429", lambda: http_error(429)),
            ("http_503", lambda: http_error(503)),
        ]
        for reason, make in cases:
            with self.subTest(reason=reason):
                self.exercise([make(), success()], attempts=2, source="DeepSeek",
                              reason=reason, bullet=AI)

    def test_retry_limit_and_fallback(self):
        cases = [
            ("empty_content", lambda: response("")),
            ("timeout", lambda: TimeoutError(RAW)),
            ("http_429", lambda: http_error(429)),
            ("http_500", lambda: http_error(500)),
            ("http_502", lambda: http_error(502)),
            ("http_504", lambda: http_error(504)),
        ]
        for reason, make in cases:
            with self.subTest(reason=reason):
                self.exercise([make(), make(), success()], attempts=2, source="Local fallback",
                              reason=reason, bullet=LOCAL)

    def test_permanent_errors_never_retry_or_dump_raw_data(self):
        cases = [
            ("http_400", http_error(400)),
            ("http_401", http_error(401)),
            ("http_403", http_error(403)),
            ("tls_error", urllib.error.URLError(ssl.SSLError(RAW))),
            ("response_too_large", io.BytesIO((b" " * (128 * 1024)) + RAW.encode())),
            ("truncated_output", response(RAW, finish="length")),
            ("invalid_json", response("{broken " + RAW)),
            ("invalid_items", response(json.dumps({"items": ["<" + RAW + ">"]}))),
            ("invalid_response", io.BytesIO(json.dumps({"choices": [], "debug": RAW}).encode())),
        ]
        for reason, value in cases:
            with self.subTest(reason=reason):
                self.exercise([value, success()], attempts=1, source="Local fallback",
                              reason=reason, bullet=LOCAL)

    def test_redirect_is_terminal_and_opener_does_not_forward_credentials(self):
        builds = self.exercise([http_error(302), success()], attempts=1, source="Local fallback",
                               reason="http_302", bullet=LOCAL)
        self.assertTrue(any(isinstance(handler, flow.NoRedirect)
                            for call in builds for handler in call.args))
        self.assertIsNone(flow.NoRedirect().redirect_request(
            None, None, 302, "", {}, "https://example.invalid/elsewhere"))


if __name__ == "__main__":
    unittest.main()
