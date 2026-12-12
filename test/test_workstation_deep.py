"""Deep analysis requests against local HTTP and SQLite, with no provider traffic."""

import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from types import SimpleNamespace
from unittest.mock import Mock, patch

from paperlib.api import deep
from paperlib.legacy import deep_analysis
from test.test_api_smoke import ServerFixture


class WorkstationDeepTest(unittest.TestCase):
    path = "/api/papers/sample/deep-analysis"

    def fixture(self):
        fx = ServerFixture()
        self.addCleanup(fx.stop)
        fx.store.insert_paper({"id": "sample", "title": "Sample"})
        fx.services.llm.request_config = Mock(return_value={"model": "first", "baseURL": "http://127.0.0.1"})
        fx.services.llm.chat = Mock(return_value={"text": '{"one_liner":"ok"}'})
        return fx

    def test_overlapping_success_and_failure(self):
        fx = self.fixture()
        llm = fx.services.llm
        for force, failure in [(False, False), (True, False), (True, True)]:
            joined = threading.Event()
            entered = threading.Event()

            class ObservedFuture(Future):
                def result(self, timeout=None):
                    if not self.done():
                        joined.set()
                    return super().result(timeout)

            def slow_model(*args, **kwargs):
                entered.set()
                if not joined.wait(5):
                    raise RuntimeError("no concurrent waiter")
                if failure:
                    raise RuntimeError("offline")
                return {"text": '{"one_liner":"ok"}'}

            llm.chat.reset_mock()
            llm.chat.side_effect = slow_model
            with self.subTest(force=force, failure=failure), patch.object(deep, "Future", ObservedFuture):
                with ThreadPoolExecutor(2) as pool:
                    first = pool.submit(fx.json, "POST", self.path, {"force": force})
                    self.assertTrue(entered.wait(5))
                    other = pool.submit(fx.json, "POST", self.path, {"force": True})
                    status, result = first.result(10)
                    self.assertEqual(other.result(10), (status, result))
                self.assertTrue(joined.is_set())
                self.assertEqual(status, 200)
                self.assertEqual(llm.chat.call_count, 1)
                self.assertEqual(result["analysis"]["model"], "first")
                self.assertEqual("warning" in result, failure)
        llm.chat.side_effect = None
        fx.json("POST", self.path, {})
        self.assertEqual(llm.chat.call_count, 1)
        fx.json("POST", self.path, {"force": True})
        self.assertEqual(llm.chat.call_count, 2)

    def test_same_id_different_libraries(self):
        a, b = self.fixture(), self.fixture()
        b.services.llm.request_config.return_value["model"] = "second"
        barrier = threading.Barrier(2)

        def overlap(*args, **kwargs):
            barrier.wait(5)
            return {"text": '{"one_liner":"ok"}'}

        for fx in (a, b):
            fx.services.llm.chat.side_effect = overlap
        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(lambda fx: fx.json("POST", self.path, {}), (a, b)))
        self.assertEqual([r[1]["analysis"]["model"] for r in results], ["first", "second"])

    def test_retry_keeps_model_snapshot(self):
        fx = self.fixture()
        llm = fx.services.llm
        endpoints = []

        def switch(messages, options, *, endpoint):
            endpoints.append(endpoint)
            if len(endpoints) == 1:
                llm.request_config.return_value["model"] = "second"
                return {"text": "bad JSON"}
            return {"text": '{"one_liner":"ok"}'}

        llm.chat.side_effect = switch
        status, result = fx.json("POST", self.path, {})
        self.assertEqual(status, 200)
        self.assertEqual(result["analysis"]["model"], "first")
        self.assertEqual([e["model"] for e in endpoints], ["first", "first"])
        self.assertIs(endpoints[0], endpoints[1])
        llm.request_config.assert_called_once()

    def test_legacy_chat_without_endpoint(self):
        class Legacy:
            settings = {"model": "legacy"}

            def ready(self):
                return True

            def request_config(self):
                return self.settings

            def chat(self, messages, options):
                return {"text": '{"one_liner":"ok"}'}

        result = deep_analysis.run(SimpleNamespace(llm=Legacy()), {"id": "sample"})
        self.assertEqual(result["model"], "legacy")

    def test_offline_workspace_uses_pdf_and_cleans_up_failed_task(self):
        fx = self.fixture()
        fx.services.llm.request_config.return_value.update(baseURL="https://example.invalid", apiKey="")
        ctx = SimpleNamespace(services=fx.services, params={"id": "sample"},
                              read_json=lambda: {"workspace": True}, json=Mock())
        with patch.object(deep.workstation, "model_text", side_effect=[RuntimeError("bad PDF"), "PDF body"]):
            with self.assertRaisesRegex(RuntimeError, "bad PDF"):
                deep.run_analysis(ctx)
            with patch.object(deep_analysis, "analyze_local", wraps=deep_analysis.analyze_local) as local:
                deep.run_analysis(ctx)
            self.assertEqual(local.call_args.args[2], "PDF body")
        fx.services.llm.chat.assert_not_called()
        self.assertEqual(ctx.json.call_args.args[0], 200)
