"""T4 自测：大模型适配器 + AI 总结编排 + Exa 网络检索。

覆盖：LLM 配置/打码/readiness、strip_echoed_material、SSE 流解析（本地假 OpenAI 服务）、
错误映射（401/402/404/429/500/超时/连不上）、domain 的 summary_zh/summarize_sync/summarize_stream、
api 层的状态码与「校验先于开流」、WebSearch 的预算护栏/缓存/条目映射。
跑法：python -m unittest test.test_ai -v
"""
from __future__ import annotations

import json
import shutil
import socket
import tempfile
import threading
import time
import unittest
from urllib.error import HTTPError
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from paperlib.adapters.llm import LLM, LLMError, PRESETS, Readiness, strip_echoed_material
from paperlib.api import ai as ai_api
from paperlib.data.store import Store
from paperlib.domain import ai as ai_domain
from paperlib.domain.repository import normalize_paper
from paperlib.services import create_services


# ---------------------------------------------------------------- 本地假模型服务
def delta(text):
    return {"choices": [{"delta": {"content": text}}]}


def _sse_bytes(chunks):
    out = [b"data: " + json.dumps(c, ensure_ascii=False).encode("utf-8") + b"\n\n" for c in chunks]
    out.append(b": keep-alive\n\n")
    out.append(b"data: [DONE]\n\n")
    return b"".join(out)


class _FakeHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(length) if length else b""
        self.server.last_body = json.loads(raw.decode("utf-8") or "{}")
        self.server.last_path = self.path
        self.server.last_headers = {k.lower(): v for k, v in self.headers.items()}
        spec = self.server.spec or {}
        if spec.get("sleep"):
            time.sleep(spec["sleep"])
        if spec.get("sse") is not None:
            try:
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream; charset=utf-8")
                self.end_headers()
                self.wfile.write(_sse_bytes(spec["sse"]))
                self.wfile.flush()
            except OSError:
                pass
            return
        body = json.dumps(spec.get("json") or {}, ensure_ascii=False).encode("utf-8")
        try:
            self.send_response(int(spec.get("status") or 200))
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except OSError:
            pass

    def log_message(self, *args):
        return


class FakeOpenAI:
    """一次性假模型 / 假 Exa 服务：设定 spec 后把 base_url 指过去。"""

    def __init__(self, spec=None):
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), _FakeHandler)
        self.server.spec = spec or {}
        self.server.last_body = None
        self.server.last_headers = None
        self.server.last_path = None
        self.thread = threading.Thread(target=self.server.serve_forever,
                                       kwargs={"poll_interval": 0.02}, daemon=True)
        self.thread.start()

    @property
    def base_url(self):
        return "http://127.0.0.1:%d/v1" % self.server.server_address[1]

    def set(self, spec):
        self.server.spec = spec or {}

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class FakeCtx:
    """api 层测试用的最小 ctx（只实现 api 模块用到的那几件事）。"""

    def __init__(self, services, params=None, query=None, body=None, method="POST"):
        self.services = services
        self.method = method
        self.params = params or {}
        self._query = dict(query or {})
        self._body = body
        self.status = None
        self.payload = None
        self.chunks = []
        self.headers = {}
        self.started = False
        self.ended = False

    def query(self, name, default=""):
        return self._query.get(name, default)

    def has_query(self, name):
        return name in self._query

    def read_json(self, limit=None):
        if isinstance(self._body, Exception):
            raise self._body
        return self._body if self._body is not None else {}

    def json(self, status, data):
        self.status = status
        self.payload = data
        return self

    def fail(self, status, message, extra=None):
        body = {"ok": False, "error": message}
        if extra:
            body.update(extra)
        return self.json(status, body)

    def start_stream(self, status, headers):
        self.started = True
        self.status = status
        self.headers = dict(headers)

    def write_chunk(self, data):
        self.chunks.append(data)

    def end_stream(self):
        self.ended = True

    def frames(self):
        out = []
        for chunk in self.chunks:
            for block in chunk.decode("utf-8").split("\n\n"):
                if block.startswith("data: "):
                    out.append(json.loads(block[6:]))
        return out


class AiTestBase(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="helix-t4-ai-"))
        self.fake = FakeOpenAI()

    def tearDown(self):
        self.fake.close()
        services = getattr(self, "services", None)
        if services is not None:
            try:
                services.db.repo.close()
            except Exception:  # noqa: BLE001
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)

    def make_services(self, api_key="", base_url=None):
        config = SimpleNamespace(
            root=Path(__file__).resolve().parents[1], data_dir=self.tmp, port=4393,
            host="127.0.0.1", app="literature-vault", started_at=time.time())
        store = Store(config.data_dir)
        store.load()
        services = create_services(config, store)
        # 没给密钥时用「非本地」地址：本地地址（127.0.0.1/localhost）按 Node 语义免密钥，
        # 那样就测不到「还没配置大模型」的分支了。
        target = base_url or (self.fake.base_url if api_key else "https://api.example.invalid/v1")
        services.llm.update({"baseURL": target, "model": "fake-model",
                             "apiKey": api_key or None})
        self.services = services
        return services

    def add_paper(self, **fields):
        paper = normalize_paper(dict({"title": "A Paper", "authors": ["Li"], "year": 2024}, **fields))
        self.services.db.insert_paper(paper)
        self.services.library.reindex()
        return self.services.library.get(paper["id"])


# ---------------------------------------------------------------- LLM 配置
class LLMSettingsTests(AiTestBase):
    def test_public_settings_masks_key(self):
        llm = LLM(self.tmp)
        public = llm.public_settings()
        self.assertEqual(public["hasKey"], False)
        self.assertEqual(public["keyHint"], "")
        self.assertNotIn("apiKey", public)
        self.assertEqual(len(public["presets"]), len(PRESETS))
        self.assertIs(public["isLocal"], False)
        self.assertIs(public["autoSummaryZh"], True)

    def test_update_semantics_and_persistence(self):
        llm = LLM(self.tmp)
        default_model = llm.settings["model"]
        llm.update({"apiKey": "sk-1234567890abcd", "model": default_model})
        public = llm.public_settings()
        self.assertTrue(public["hasKey"])
        self.assertEqual(public["keyHint"], "sk-1…abcd")
        # 空串=不改；打码值也不能覆盖
        llm.update({"model": "", "apiKey": "sk-1…abcd", "baseURL": ""})
        self.assertEqual(llm.settings["model"], default_model)
        self.assertEqual(llm.settings["apiKey"], "sk-1234567890abcd")
        # None=清空，落盘
        llm.update({"apiKey": None})
        self.assertEqual(llm.settings["apiKey"], "")
        on_disk = json.loads((self.tmp / "settings.json").read_text(encoding="utf-8"))
        self.assertEqual(on_disk["apiKey"], "")

        # 清空后兜底补回默认值，模型不至于彻底不可用
        llm.update({"model": None, "baseURL": None})
        self.assertEqual(llm.settings["model"], default_model)
        self.assertEqual(llm.settings["baseURL"], "https://api.deepseek.com/v1")

    def test_anthropic_preset_is_offered(self):
        ids = [item["id"] for item in PRESETS]
        self.assertIn("anthropic", ids)
        self.assertIn("deepseek", ids)

    def test_fresh_install_uses_deepseek_flash_default(self):
        """出厂默认：deepseek-flash + 1M 上下文 / 384K 输出 / 支持图片 + 开推理 high 档。"""
        llm = LLM(self.tmp)
        public = llm.public_settings()
        self.assertEqual(public["model"], "deepseek-flash")
        model = public["providers"][0]["models"][0]
        self.assertEqual((model["contextWindow"], model["maxOutput"]), (1048576, 393216))
        self.assertEqual(model["inputTypes"], ["text", "image"])
        self.assertTrue(model["reasoning"]["enabled"])
        self.assertEqual(model["reasoning"]["level"], "high")
        self.assertEqual([x["level"] for x in model["reasoning"]["levels"]],
                         ["off", "low", "high", "max"])
        # 出厂带 flash + pro 两个模型，当前选中的仍是 flash
        self.assertEqual([m["id"] for m in public["providers"][0]["models"]],
                         ["deepseek-flash", "deepseek-v4-pro"])
        self.assertEqual(public["activeModel"], {"provider": "deepseek", "model": "deepseek-flash"})
        pro = public["providers"][0]["models"][1]
        self.assertEqual((pro["contextWindow"], pro["maxOutput"]), (1048576, 393216))
        self.assertEqual(pro["inputTypes"], ["text", "image"])
        # 输出上限跟着当前模型走，不再是旧的 128000
        self.assertEqual(public["maxTokens"], 393216)
        self.assertTrue(public["reasoningAvailable"])
        payload = llm._payload({}, [{"role": "user", "content": "hi"}], False)
        self.assertEqual(payload["reasoning_effort"], "high")

    def test_upgrade_swaps_untouched_default_but_keeps_user_choice(self):
        """升级只替换「完全没动过」的出厂默认，用户自己选的模型 / 换过的地址都保留。"""
        cases = [
            # (落盘配置, 期望模型, 期望地址)
            ({"model": "deepseek-chat", "baseURL": "https://api.deepseek.com/v1"},
             "deepseek-flash", "https://api.deepseek.com/v1"),
            # 填了密钥但仍用默认模型：也算没动过模型，跟着升级（密钥保留）
            ({"model": "deepseek-chat", "baseURL": "https://api.deepseek.com/v1", "apiKey": "sk-user-1"},
             "deepseek-flash", "https://api.deepseek.com/v1"),
            # 自己换过模型：保留
            ({"model": "deepseek-reasoner", "baseURL": "https://api.deepseek.com/v1"},
             "deepseek-reasoner", "https://api.deepseek.com/v1"),
            # 自己换过地址：保留
            ({"model": "deepseek-chat", "baseURL": "https://proxy.example.com/v1"},
             "deepseek-chat", "https://proxy.example.com/v1"),
        ]
        for raw, model, base_url in cases:
            with self.subTest(raw=raw):
                path = self.tmp / "settings.json"
                path.write_text(json.dumps(dict({"provider": "deepseek"}, **raw)), encoding="utf-8")
                llm = LLM(self.tmp)
                self.assertEqual(llm.settings["model"], model)
                self.assertEqual(llm.settings["baseURL"], base_url)
                if model == "deepseek-flash":
                    self.assertEqual(llm.settings["maxTokens"], 393216)
                if raw.get("apiKey"):
                    self.assertTrue(llm.settings["apiKey"])


class LLMHardeningTests(AiTestBase):
    """密钥与地址的几处加固：换域名不沿用旧 key、Gemini key 走头、非 http 拒绝、测试调用限量。"""

    ACME = {"id": "acme", "name": "ACME", "protocol": "openai-chat",
            "baseURL": "https://a.example/v1", "apiKey": "sk-real-acme",
            "models": [{"id": "acme-1"}]}

    def test_masked_key_kept_on_same_domain(self):
        llm = LLM(self.tmp)
        llm.update({"providers": [dict(self.ACME)], "activeModel": {"provider": "acme", "model": "acme-1"}})
        llm.update({"providers": [dict(self.ACME, apiKey="sk-…cme")]})
        self.assertEqual(llm.settings["providers"][0]["apiKey"], "sk-real-acme")

    def test_new_domain_does_not_inherit_old_key(self):
        llm = LLM(self.tmp)
        llm.update({"providers": [dict(self.ACME)], "activeModel": {"provider": "acme", "model": "acme-1"}})
        moved = dict(self.ACME, baseURL="https://gateway.other/v1", apiKey="sk-…cme")
        llm.update({"providers": [moved]})
        self.assertEqual(llm.settings["providers"][0]["apiKey"], "")

    def test_gemini_key_goes_in_header_not_url(self):
        fake = FakeOpenAI()
        try:
            llm = LLM(self.tmp)
            llm.update({"provider": "gemini", "baseURL": fake.base_url,
                        "model": "gemini-test", "apiKey": "AIza-secret"})
            fake.set({"sse": []})
            try:
                llm.stream(None, {"messages": [{"role": "user", "content": "hi"}]}, endpoint={
                    "protocol": "gemini", "baseURL": fake.base_url, "apiKey": "AIza-secret",
                    "model": "gemini-test", "maxOutput": 0, "temperature": 0.3,
                })
            except LLMError:
                pass
            path = fake.server.last_path
            self.assertNotIn("key=", path or "")
            self.assertEqual(fake.server.last_headers.get("x-goog-api-key"), "AIza-secret")
        finally:
            fake.close()

    def test_non_http_base_url_is_rejected(self):
        llm = LLM(self.tmp)
        with self.assertRaises(LLMError):
            llm.stream(None, {"messages": [{"role": "user", "content": "hi"}]}, endpoint={
                "protocol": "openai-chat", "baseURL": "file:///C:/secret", "apiKey": "sk-x",
                "model": "m", "maxOutput": 0, "temperature": 0.3,
            })

    def test_connection_probe_caps_output(self):
        fake = FakeOpenAI()
        try:
            fake.set({"sse": [delta("连接正常")]})
            llm = LLM(self.tmp)
            llm.update({"provider": "deepseek", "baseURL": fake.base_url,
                        "model": "deepseek-chat", "apiKey": "sk-test"})
            result = llm.test()
            self.assertTrue(result["ok"])
            self.assertEqual(fake.server.last_body.get("max_tokens"), 32)
        finally:
            fake.close()


class AnthropicProtocolTests(AiTestBase):
    """Claude 走的是 /v1/messages + x-api-key，不是 OpenAI 的 chat/completions。"""

    def make_llm(self):
        llm = LLM(self.tmp)
        llm.update({
            "provider": "anthropic",
            "baseURL": self.fake.base_url,
            "model": "claude-test",
            "apiKey": "sk-ant-123",
        })
        return llm

    def test_stream_moves_system_to_top_level_and_parses_native_events(self):
        self.fake.set({"sse": [
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "你好"}},
            {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "，世界"}},
        ]})
        llm = self.make_llm()
        seen = []
        result = llm.stream(seen.append, {"messages": [
            {"role": "system", "content": "规则 A"},
            {"role": "system", "content": "材料 B"},
            {"role": "assistant", "content": "上一轮回答"},
            {"role": "user", "content": "这一轮问题"},
        ]})
        self.assertEqual(result["text"], "你好，世界")
        self.assertEqual(seen, ["你好", "，世界"])

        self.assertEqual(self.fake.server.last_path, "/v1/messages")
        headers = self.fake.server.last_headers
        self.assertEqual(headers.get("x-api-key"), "sk-ant-123")
        self.assertTrue(headers.get("anthropic-version"))
        self.assertNotIn("authorization", headers)

        body = self.fake.server.last_body
        self.assertIn("规则 A", body["system"])
        self.assertIn("材料 B", body["system"])
        # messages 里不能再有 system；开头若是 assistant 会被丢掉（Anthropic 要求 user 开头）
        self.assertEqual([m["role"] for m in body["messages"]], ["user"])
        self.assertEqual(body["messages"][0]["content"], "这一轮问题")
        self.assertTrue(body["stream"])

    def test_non_stream_reads_content_blocks(self):
        self.fake.set({"json": {"content": [{"type": "text", "text": "连接正常"}],
                                "usage": {"input_tokens": 3, "output_tokens": 2}}})
        llm = self.make_llm()
        result = llm.chat([{"role": "user", "content": "在吗"}])
        self.assertEqual(result["text"], "连接正常")
        self.assertEqual(result["usage"]["input_tokens"], 3)

    def test_openai_provider_still_uses_chat_completions(self):
        self.fake.set({"sse": [delta("好")]})
        llm = LLM(self.tmp)
        llm.update({"provider": "deepseek", "baseURL": self.fake.base_url,
                    "model": "deepseek-chat", "apiKey": "sk-test"})
        llm.stream(None, {"messages": [{"role": "user", "content": "在吗"}]})
        self.assertEqual(self.fake.server.last_path, "/v1/chat/completions")

    def test_readiness(self):
        llm = LLM(self.tmp)
        self.assertIsInstance(llm.readiness(), Readiness)
        self.assertFalse(llm.readiness()["ready"])
        self.assertEqual(llm.readiness()["reason"], "还没有填写 API 密钥")
        llm.update({"baseURL": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b"})
        self.assertTrue(llm.readiness()["ready"])      # 本地 Ollama 不需要密钥
        self.assertTrue(llm.ready()["ready"])          # 前端按 ready.ready 读

    def test_build_user_message(self):
        llm = LLM(self.tmp)
        text = llm.build_user_message({"title": "T", "authors": ["A", "B"], "year": 2020}, "正文")
        self.assertIn("标题：T", text)
        self.assertIn("A, B", text)
        self.assertIn("===== 正文节选（可能被截断）=====", text)
        self.assertIn("（没有 PDF 正文，仅依据上面的题录与摘要总结）",
                      llm.build_user_message({"title": "T"}, ""))


class MultimodalPartsTests(AiTestBase):
    """识图提问给的是 OpenAI 风格 content blocks；换成各家协议时不能把字典 str() 出去。"""

    IMAGE = "data:image/png;base64,iVBORw0KGgo="
    BLOCKS = [
        {"type": "text", "text": "这张图里有什么？"},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,iVBORw0KGgo="}},
    ]

    def anthropic_llm(self):
        llm = LLM(self.tmp)
        llm.update({"provider": "anthropic", "baseURL": "http://127.0.0.1:9/v1",
                    "model": "claude-test", "apiKey": "sk-ant-123"})
        return llm

    def test_anthropic_converts_image_to_base64_source(self):
        llm = self.anthropic_llm()
        payload = llm._payload({}, [{"role": "user", "content": list(self.BLOCKS)}], False)
        content = payload["messages"][0]["content"]
        self.assertIsInstance(content, list)
        image = [b for b in content if b["type"] == "image"][0]
        self.assertEqual(image["source"], {"type": "base64", "media_type": "image/png",
                                          "data": "iVBORw0KGgo="})
        self.assertEqual([b["text"] for b in content if b["type"] == "text"], ["这张图里有什么？"])
        # 同一角色的两条消息合并成一条、block 列表不丢图片
        merged = llm._payload({}, [
            {"role": "user", "content": list(self.BLOCKS)},
            {"role": "user", "content": "再补充一句"},
        ], False)["messages"]
        self.assertEqual(len(merged), 1)
        self.assertEqual([b["type"] for b in merged[0]["content"]], ["image", "text", "text"])

    def test_gemini_uses_inline_data(self):
        llm = LLM(self.tmp)
        llm.update({"provider": "gemini", "baseURL": "http://127.0.0.1:9/v1beta",
                    "model": "gemini-test", "apiKey": "AIza-test"})
        contents = llm._payload({}, [{"role": "user", "content": list(self.BLOCKS)}],
                                False)["contents"]
        parts = contents[0]["parts"]
        self.assertEqual(parts[0], {"inlineData": {"mimeType": "image/png", "data": "iVBORw0KGgo="}})
        self.assertEqual(parts[1], {"text": "这张图里有什么？"})

    def test_responses_uses_input_blocks(self):
        llm = LLM(self.tmp)
        endpoint = {"protocol": "openai-responses", "model": "gpt-test",
                    "temperature": 0.3, "maxTokens": 0, "maxOutput": 0}
        payload = llm._payload({}, [{"role": "user", "content": list(self.BLOCKS)}], False, endpoint)
        blocks = payload["input"][0]["content"]
        self.assertEqual(blocks[0], {"type": "input_image", "image_url": self.IMAGE})
        self.assertEqual(blocks[1], {"type": "input_text", "text": "这张图里有什么？"})

    def test_plain_text_stays_a_string(self):
        llm = self.anthropic_llm()
        payload = llm._payload({}, [{"role": "user", "content": "纯文字"}], False)
        self.assertEqual(payload["messages"][0]["content"], "纯文字")


class StripEchoedMaterialTests(unittest.TestCase):
    def test_removes_material_sections(self):
        text = "\n".join(["标题：X", "===== 原文摘要 =====", "摘要内容", "===== 正文节选 =====",
                          "一大段 PDF 原文", "（中间略）", "===== 补充材料：SI.pdf =====", "SI 原文"])
        out = strip_echoed_material(text)
        self.assertIn("摘要内容", out)
        self.assertNotIn("一大段 PDF 原文", out)
        self.assertNotIn("SI 原文", out)
        self.assertNotIn("（中间略）", out)
        self.assertEqual(strip_echoed_material("  只有总结  "), "只有总结")
        self.assertEqual(strip_echoed_material(None), "")

class LLMCallTests(AiTestBase):
    def client(self, api_key="sk-test"):
        llm = LLM(self.tmp)
        llm.update({"baseURL": self.fake.base_url, "model": "fake-model", "apiKey": api_key})
        return llm

    def test_stream_collects_deltas_and_usage(self):
        self.fake.set({"sse": [delta("你"), delta("好"),
                               {"choices": [], "usage": {"prompt_tokens": 3, "total_tokens": 5}}]})
        seen = []
        result = self.client().stream(seen.append, {"messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(seen, ["你", "好"])
        self.assertEqual(result["text"], "你好")
        self.assertEqual(result["usage"], {"prompt_tokens": 3, "total_tokens": 5})
        body = self.fake.server.last_body
        self.assertEqual((body["model"], body["stream"], body["messages"]),
                         ("fake-model", True, [{"role": "user", "content": "hi"}]))
        self.assertEqual(self.fake.server.last_headers.get("authorization"), "Bearer sk-test")
        # 兼容 stream(messages) 的旧调用形式
        self.fake.set({"sse": [delta("ok")]})
        self.assertEqual(self.client().stream([{"role": "user", "content": "hi"}])["text"], "ok")

    def test_chat_non_stream(self):
        self.fake.set({"json": {"choices": [{"message": {"content": "非流式"}}],
                                "usage": {"total_tokens": 2}}})
        result = self.client().chat([{"role": "user", "content": "hi"}])
        self.assertEqual((result["text"], result["usage"]["total_tokens"]), ("非流式", 2))
        self.assertIs(self.fake.server.last_body["stream"], False)

    def test_error_mapping(self):
        llm = self.client()
        cases = [
            (401, {"error": {"message": "Invalid API key"}}, "密钥无效或未授权（HTTP 401）：Invalid API key"),
            (402, {"error": {"message": "no money"}}, "账户余额不足（HTTP 402）：no money"),
            (404, {"error": {"message": "model not found"}}, "接口或模型名不对（HTTP 404）：model not found"),
            (429, {"error": {"message": "rate limit"}}, "请求太频繁或超出限额（HTTP 429）：rate limit"),
            (500, {"error": {"message": "boom"}}, "模型接口返回 500：boom"),
        ]
        for status, body, expected in cases:
            self.fake.set({"status": status, "json": body})
            with self.assertRaises(Exception) as ctx:
                llm.stream(None, {"messages": []})
            self.assertEqual(str(ctx.exception), expected)

    def test_rate_limit_reads_retry_after_header(self):
        llm = LLM(self.tmp)
        for header, expected in (("12", 12), ("Thu, 01 Jan 1970 00:00:28 GMT", 20), ("invalid", None)):
            error = HTTPError("https://example.invalid", 429, "Too many requests",
                              {"Retry-After": header}, BytesIO(b"rate limited"))
            with patch("paperlib.adapters.llm.urllib.request.urlopen", side_effect=error):
                with patch("paperlib.adapters.llm.time.time", return_value=8):
                    with self.assertRaises(LLMError) as failure:
                        llm.chat([{"role": "user", "content": "sample"}])
            self.assertTrue(failure.exception.rate_limited)
            self.assertEqual(failure.exception.retry_after, expected)

    def test_timeout_and_connection_errors(self):
        self.fake.set({"sleep": 2, "json": {}})
        with self.assertRaises(Exception) as ctx:
            self.client().stream(None, {"messages": [], "timeoutMs": 1})
        self.assertIn("请求超时", str(ctx.exception))
        probe = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        probe.bind(("127.0.0.1", 0))
        dead_port = probe.getsockname()[1]
        probe.close()
        llm = self.client()
        llm.update({"baseURL": "http://127.0.0.1:%d/v1" % dead_port})
        with self.assertRaises(Exception) as ctx:
            llm.stream(None, {"messages": []})
        self.assertIn("连不上模型接口", str(ctx.exception))

    def test_empty_reply_with_length_is_actionable(self):
        """思考型模型把输出预算用光时，要给出可诊断原因，不能只回空字符串。"""
        self.fake.set({"json": {"choices": [{
            "finish_reason": "length",
            "message": {"role": "assistant", "content": "",
                        "reasoning_content": "想了很多，但预算用完了"}}]}})
        with self.assertRaises(Exception) as ctx:
            self.client().chat([{"role": "user", "content": "hi"}])
        self.assertIn("max_tokens", str(ctx.exception))
        self.assertIn("截断", str(ctx.exception))

    def test_empty_reply_with_reasoning_only_is_actionable(self):
        self.fake.set({"json": {"choices": [{
            "finish_reason": "stop",
            "message": {"role": "assistant", "content": "",
                        "reasoning_content": "只有思考"}}]}})
        with self.assertRaises(Exception) as ctx:
            self.client().chat([{"role": "user", "content": "hi"}])
        self.assertIn("思考内容", str(ctx.exception))

    def test_chat_reports_finish_reason(self):
        self.fake.set({"json": {"choices": [{
            "finish_reason": "stop", "message": {"content": "正文"}}]}})
        result = self.client().chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result["finish_reason"], "stop")
        self.assertEqual(result["text"], "正文")

    def test_stream_empty_with_length_is_actionable(self):
        self.fake.set({"sse": [
            {"choices": [{"delta": {"reasoning_content": "想了很久"}}]},
            {"choices": [{"delta": {}, "finish_reason": "length"}]},
        ]})
        with self.assertRaises(Exception) as ctx:
            self.client().stream(None, {"messages": [{"role": "user", "content": "hi"}]})
        self.assertIn("max_tokens", str(ctx.exception))

    def test_test_endpoint_helper(self):
        self.fake.set({"sse": [delta("连接正常")]})
        result = self.client().test()
        self.assertTrue(result["ok"])
        self.assertIn("连接正常", result["message"])
        self.assertEqual(result["model"], "fake-model")
        bare = LLM(self.tmp)
        bare.update({"apiKey": None, "baseURL": "https://api.example.invalid/v1"})
        self.assertFalse(bare.test()["ok"])            # 没配置 → 不联网，直接给原因
        self.assertIn("API 密钥", bare.test()["message"])


# ---------------------------------------------------------------- domain/ai
class DomainAiTests(AiTestBase):
    def test_summary_zh_requires_llm_but_chinese_needs_no_model(self):
        services = self.make_services()
        blocked = ai_domain.summary_zh(services, self.add_paper(summary="An English abstract."), {})
        self.assertEqual((blocked["ok"], blocked["status"]), (False, 400))
        self.assertIn("还没有配置大模型", blocked["error"])
        paper = self.add_paper(summary="这是一段中文摘要。")
        result = ai_domain.summary_zh(services, paper, {"mode": "translate"})
        self.assertTrue(result["ok"])
        self.assertFalse(result["translated"])
        self.assertEqual(result["reason"], "原文已经是中文")
        saved = services.library.get(paper["id"])
        self.assertEqual(saved["summaryZh"], "这是一段中文摘要。")
        self.assertEqual(saved["summaryZhModel"], "（原文已是中文）")

    def test_summary_zh_translate_and_strip(self):
        self.fake.set({"status": 500, "json": {"error": {"message": "boom"}}})
        services = self.make_services(api_key="sk-test")
        bad = ai_domain.summary_zh(services, self.add_paper(summary="An English abstract."),
                                   {"mode": "translate"})
        self.assertEqual(bad["status"], 502)          # 模型失败 → 502
        self.assertIn("翻译失败", bad["error"])
        no_title = ai_domain.summary_zh(services, {"id": "x", "title": ""}, {"mode": "generate"})
        self.assertEqual(no_title["status"], 400)     # 无题录素材 → 400
        self.assertIn("还没有标题", no_title["error"])
        self.fake.set({"sse": [delta("中文翻译"), delta("如下")]})
        paper = self.add_paper(summary="An English abstract.")
        result = ai_domain.summary_zh(services, paper, {"mode": "translate"})
        self.assertTrue(result["translated"])
        self.assertEqual((result["mode"], result["chars"]), ("translate", len("中文翻译如下")))
        saved = services.library.get(paper["id"])
        self.assertEqual((saved["summaryZh"], saved["summaryZhModel"]), ("中文翻译如下", "fake-model"))
        self.assertIn("原文摘要", self.fake.server.last_body["messages"][1]["content"])



    def test_summarize_stream_frames_and_save(self):
        self.fake.set({"sse": [delta("总"), delta("结"), {"choices": [], "usage": {"total_tokens": 4}}]})
        services = self.make_services(api_key="sk-test")
        paper = self.add_paper(summary="abs")
        services.fulltext.save(paper["id"], "正文内容" * 100)
        ctx = FakeCtx(services)
        self.assertTrue(ai_domain.summarize_stream(
            services, paper, {}, ai_api.StreamOpener(ctx))["ok"])
        frames = ctx.frames()
        self.assertEqual(frames[0]["type"], "start")
        self.assertTrue(frames[0]["usedFulltext"])
        self.assertGreater(frames[0]["chars"], 0)
        self.assertEqual([f["text"] for f in frames if f["type"] == "delta"], ["总", "结"])
        done = [f for f in frames if f["type"] == "done"][0]
        self.assertEqual((done["text"], done["saved"], done["usage"]),
                         ("总结", True, {"total_tokens": 4}))
        self.assertEqual(services.library.get(paper["id"])["aiSummary"], "总结")

    def test_summarize_stream_error_frame(self):
        self.fake.set({"status": 500, "json": {"error": {"message": "boom"}}})
        services = self.make_services(api_key="sk-test")
        paper = self.add_paper()
        ctx = FakeCtx(services)
        ai_domain.summarize_stream(services, paper, {}, ai_api.StreamOpener(ctx))
        frames = ctx.frames()
        self.assertEqual((frames[0]["type"], frames[-1]["type"]), ("start", "error"))
        self.assertIn("boom", frames[-1]["message"])
        self.assertIsNone(services.library.get(paper["id"])["aiSummary"] or None)

    def test_summarize_stream_no_key_does_not_open_stream(self):
        services = self.make_services()
        ctx = FakeCtx(services)
        result = ai_domain.summarize_stream(services, self.add_paper(), {},
                                            ai_api.StreamOpener(ctx))
        self.assertEqual(result["status"], 400)
        self.assertFalse(ctx.started)

    def test_summarize_sync(self):
        self.fake.set({"status": 500, "json": {"error": {"message": "boom"}}})
        services = self.make_services(api_key="sk-test")
        self.assertEqual(ai_domain.summarize_sync(services, self.add_paper(), {})["status"], 502)
        self.fake.set({"sse": [delta("同步总结")]})
        paper = self.add_paper(title="Sync")
        services.fulltext.save(paper["id"], "正文")
        result = ai_domain.summarize_sync(services, paper, {})
        self.assertEqual((result["text"], result["usedFulltext"], result["usage"]),
                         ("同步总结", True, None))
        self.assertEqual(services.library.get(paper["id"])["aiSummary"], "同步总结")
        other = self.add_paper(title="No Save")       # save=false 不落库
        self.assertTrue(ai_domain.summarize_sync(services, other, {"save": False})["ok"])
        self.assertFalse(services.library.get(other["id"])["aiSummary"])


    def test_summary_zh_batch(self):
        services = self.make_services()
        self.add_paper(summary="abs")
        self.assertEqual(ai_domain.summary_zh_batch(services)["status"], 400)   # 未配置
        self.fake.set({"sse": [delta("中文总结")]})
        services = self.make_services(api_key="sk-test")
        self.add_paper(summary="abs")
        self.add_paper(title="Has zh", summary="abs", summaryZh="已有")
        result = ai_domain.summary_zh_batch(services)
        self.assertEqual((result["total"], result["succeeded"], result["failed"]), (2, 2, 0))
        self.assertNotIn("Has zh", [r["title"] for r in result["results"]])   # 已有中文的跳过

class ApiAiTests(AiTestBase):
    def test_summarize_exit_codes(self):
        services = self.make_services()
        probe = FakeCtx(services)
        ai_api.test(probe)
        self.assertEqual((probe.status, probe.payload["ok"]), (400, False))
        missing = FakeCtx(services, body={"paperId": "nope"})
        ai_api.summarize(missing)
        self.assertEqual((missing.status, missing.payload["error"], missing.started),
                         (404, "找不到这条文献", False))
        no_key = FakeCtx(services, body={"paperId": self.add_paper()["id"]})
        ai_api.summarize_sync(no_key)
        self.assertEqual(no_key.status, 400)
        self.assertIn("还没有配置大模型", no_key.payload["error"])

    def test_summarize_streams_sse_frames(self):
        self.fake.set({"sse": [delta("A"), delta("B")]})
        services = self.make_services(api_key="sk-test")
        ctx = FakeCtx(services, body={"paperId": self.add_paper()["id"]})
        ai_api.summarize(ctx)
        self.assertTrue(ctx.started and ctx.ended)
        self.assertEqual(ctx.headers["Content-Type"], "text/event-stream; charset=utf-8")
        raw = b"".join(ctx.chunks).decode("utf-8")
        self.assertEqual(raw.count("data: "), 4)      # start + 2 delta + done
        self.assertTrue(raw.endswith("\n\n"))
        for block in raw.split("\n\n"):
            if block:
                self.assertTrue(block.startswith("data: "))
                json.loads(block[6:])

    def test_summary_zh_exit_codes(self):
        services = self.make_services()
        missing = FakeCtx(services, params={"id": "nope"}, body={})
        ai_api.summary_zh(missing)
        self.assertEqual(missing.status, 404)
        # 坏 JSON 被吞成 {}（Node 的 .catch(() => ({}))），没配置 → 400 而不是 500
        bad = FakeCtx(services, params={"id": self.add_paper(summary="An English abstract.")["id"]},
                      body=ValueError("坏 JSON"))
        ai_api.summary_zh(bad)
        self.assertEqual(bad.status, 400)
        self.assertIn("还没有配置大模型", bad.payload["error"])
        # 原文已是中文：不调模型，直接回 200 + translated:false
        zh = FakeCtx(services, params={"id": self.add_paper(summary="中文摘要")["id"]},
                     body={"mode": "translate"})
        ai_api.summary_zh(zh)
        self.assertEqual((zh.status, zh.payload["ok"], zh.payload["translated"]), (200, True, False))
        batch = FakeCtx(services)
        ai_api.summary_zh_batch(batch)
        self.assertEqual(batch.status, 400)



# ---------------------------------------------------------------- WebSearch（Exa）
class WebSearchTests(AiTestBase):
    def setUp(self):
        super().setUp()
        from paperlib.adapters import websearch as websearch_module
        self.module = websearch_module
        self.origin_base = websearch_module.API_BASE
        websearch_module.API_BASE = self.fake.base_url[: -len("/v1")]
        self.ws = websearch_module.WebSearch(self.tmp)
        self.ws.update({"exaApiKey": "exa-secret-key"})

    def tearDown(self):
        self.module.API_BASE = self.origin_base
        super().tearDown()

    @staticmethod
    def results_body():
        return {"results": [
            {"title": "Paper A", "url": "https://www.example.org/a", "score": 0.8123,
             "publishedDate": "2025-03-04T00:00:00.000Z", "author": "Li",
             "highlights": ["片段一", "", "片段二", "片段三"]},
            {"title": "", "url": "https://b.example.org/b", "highlights": []},
            {"title": "没有 url 的条目", "url": ""},
        ]}

    def test_public_settings_and_price(self):
        public = self.ws.public_settings()
        self.assertTrue(public["hasKey"])
        self.assertEqual(public["keyHint"], "exa-…-key")
        self.assertNotIn("exaApiKey", public)
        self.assertEqual((public["useInChat"], public["allowDeep"], public["numResults"]),
                         (True, False, 4))
        self.assertEqual(public["price"]["perSearchEstimate"], 0.011)
        self.assertEqual(public["usage"]["searches"], 0)
        self.assertEqual(len(public["usage"]["month"]), 7)
        self.assertTrue(self.ws.readiness()["ready"])

    def test_update_clamps_and_masks(self):
        self.assertFalse(self.module.WebSearch(self.tmp / "empty2").ready()["ready"])
        self.ws.update({"numResults": 99, "monthlyCapUsd": 1000})
        self.assertEqual((self.ws.settings["numResults"], self.ws.settings["monthlyCapUsd"]), (10, 100))
        self.ws.update({"numResults": 0, "monthlyCapUsd": 0})
        self.assertEqual((self.ws.settings["numResults"], self.ws.settings["monthlyCapUsd"]), (4, 3))
        self.ws.update({"exaApiKey": "exa…-key"})      # 打码值不覆盖
        self.assertEqual(self.ws.settings["exaApiKey"], "exa-secret-key")
        self.ws.update({"exaApiKey": None})            # None 清空
        self.assertEqual(self.ws.settings["exaApiKey"], "")


    def test_search_maps_items_and_records_usage(self):
        empty = self.module.WebSearch(self.tmp / "nokey")
        self.assertIn("还没有配置 Exa API Key", empty.search("晶体", {})["error"])
        self.assertEqual(self.ws.search("   ", {})["error"], "查询词是空的")
        self.fake.set({"json": self.results_body()})
        result = self.ws.search("超分子", {"numResults": 4})
        self.assertTrue(result["ok"])
        self.assertFalse(result["cached"])
        items = result["items"]
        self.assertEqual(len(items), 2)                    # 没有 url 的条目被丢掉
        self.assertEqual(items[0]["domain"], "example.org")  # www. 去掉
        self.assertEqual((items[0]["score"], items[0]["published"]), (0.81, "2025-03-04"))
        self.assertEqual(items[0]["highlights"], ["片段一", "片段二", "片段三"])
        self.assertEqual(items[1]["title"], "https://b.example.org/b")   # 空标题回退成 url
        body = self.fake.server.last_body
        self.assertEqual((body["query"], body["numResults"]), ("超分子", 4))
        self.assertIn("highlights", body["contents"])
        self.assertNotIn("text", body["contents"])
        self.assertEqual(self.fake.server.last_headers.get("x-api-key"), "exa-secret-key")
        usage = self.ws.public_settings()["usage"]
        self.assertEqual((usage["searches"], usage["pages"], usage["estCostUsd"]), (1, 2, 0.009))

    def test_cache_and_budget_guard_skip_calls(self):
        self.fake.set({"json": self.results_body()})
        self.assertTrue(self.ws.search("超分子", {"numResults": 2})["ok"])
        self.fake.server.last_body = None
        self.assertTrue(self.ws.search("超分子", {"numResults": 2})["cached"])
        self.assertIsNone(self.fake.server.last_body)      # 命中缓存，没有再发请求
        self.assertEqual(self.ws.public_settings()["usage"]["searches"], 1)
        self.ws.update({"monthlyCapUsd": 0.1})
        self.ws.record_usage(200)                          # 估算花费已超上限
        self.fake.server.last_body = None
        result = self.ws.search("超分子", {})
        self.assertFalse(result["ok"])
        self.assertIn("本月 Exa 估算花费已达上限", result["error"])
        self.assertIsNone(self.fake.server.last_body)

    def test_answer_default_off_then_enabled(self):
        off = self.ws.answer("超分子进展")
        self.assertFalse(off["ok"])
        self.assertIn("默认关闭", off["error"])
        self.ws.update({"allowDeep": True})
        self.fake.set({"json": {"answer": "  有进展  ", "citations": [
            {"title": "c1", "url": "https://www.x.org/p", "publishedDate": "2024-01-02"},
            {"url": ""}]}})
        deep = self.ws.answer("超分子进展")
        self.assertEqual(deep["answer"], "有进展")
        citation = deep["citations"][0]
        self.assertEqual((citation["title"], citation["domain"], citation["published"]),
                         ("c1", "x.org", "2024-01-02"))
        self.assertTrue(self.ws.answer("超分子进展")["cached"])

    def test_http_error_mapping_and_test_helper(self):
        for status, hint in ((401, "API Key 不对或没有权限"), (429, "额度用尽或触发限流")):
            self.fake.set({"status": status, "json": {"error": "nope"}})
            result = self.ws.search("超分子", {})
            self.assertIn("Exa 返回 HTTP %d" % status, result["error"])
            self.assertIn(hint, result["error"])
        self.fake.set({"json": self.results_body()})
        ok = self.ws.test()
        self.assertTrue(ok["ok"])
        self.assertIn("返回 2 条示例结果", ok["message"])
        self.assertEqual(len(ok["sample"]), 2)


class ReasoningFlowTests(AiTestBase):
    """推理的四条链路：模型各记档位、总结/问答自动带、翻译独立开关、模型未开则拒。"""

    def make(self, enabled=True, level='low'):
        llm = LLM(self.tmp)
        providers = json.loads(json.dumps(llm.public_settings()["providers"]))
        providers[0]["apiKey"] = "sk-test"
        providers[0]["models"][0]["reasoning"] = {
            "enabled": enabled, "level": level,
            "levels": [{"level": "off", "value": "none"}, {"level": "low", "value": "low"},
                       {"level": "high", "value": "high"}],
        }
        llm.update({"providers": providers})
        return llm

    def msgs(self):
        return [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}]

    def test_summary_and_chat_follow_model_config(self):
        llm = self.make()
        # 调用方完全不知道推理这回事，也照样带上（取决于模型配置）
        self.assertEqual(llm._payload({}, self.msgs(), True)["reasoning_effort"], "low")
        llm.update({"reasoningLevel": "high"})
        self.assertEqual(llm._payload({}, self.msgs(), True)["reasoning_effort"], "high")
        # 模型关掉：谁都不带
        llm.update({"reasoningLevel": "off"})
        self.assertNotIn("reasoning_effort", llm._payload({}, self.msgs(), True))

    def test_translation_switch_does_not_touch_model_config(self):
        llm = self.make(level="low")
        llm.update({"translationReasoning": True})
        # 开关只决定「这次翻译要不要」，档位仍是模型自己那一档
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")
        self.assertEqual(llm._payload({"reasoning": True}, self.msgs(), False)["reasoning_effort"], "low")
        llm.update({"translationReasoning": False})
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")
        # 关掉开关只影响翻译那一路，总结/问答照旧
        self.assertEqual(llm._payload({}, self.msgs(), True)["reasoning_effort"], "low")

    def test_explicit_false_suppresses_even_when_model_enabled(self):
        llm = self.make()
        self.assertNotIn("reasoning_effort", llm._payload({"reasoning": False}, self.msgs(), False))

    def test_each_model_keeps_its_own_level(self):
        llm = self.make(level="low")
        providers = json.loads(json.dumps(llm.public_settings()["providers"]))
        providers.append({"id": "acme", "name": "ACME", "protocol": "openai-chat",
                          "baseURL": "https://gw.example/v1", "apiKey": "sk-acme",
                          "models": [{"id": "acme-1", "reasoning": {
                              "enabled": True, "level": "high",
                              "levels": [{"level": "low", "value": "low"},
                                         {"level": "high", "value": "high"}]}}]})
        llm.update({"providers": providers})
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")
        llm.update({"activeModel": {"provider": "acme", "model": "acme-1"}})
        self.assertEqual(llm.public_settings()["reasoningLevel"], "high")
        deepseek_model = llm.settings["providers"][0]["models"][0]["id"]
        llm.update({"activeModel": {"provider": "deepseek", "model": deepseek_model}})
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")

    def test_reasoning_available_reflects_switch_and_level(self):
        llm = self.make(enabled=False)
        self.assertFalse(llm.public_settings()["reasoningAvailable"])
        llm = self.make(enabled=True, level="off")
        self.assertFalse(llm.public_settings()["reasoningAvailable"])
        llm = self.make(enabled=True, level="low")
        self.assertTrue(llm.public_settings()["reasoningAvailable"])


class ModelCatalogTests(AiTestBase):
    """多服务商 / 多模型目录：providers + activeModel，以及各协议的请求字段。"""

    def presets(self, llm):
        return json.loads(json.dumps(llm.public_settings()["providers"]))

    def test_legacy_flat_config_becomes_one_provider(self):
        llm = LLM(self.tmp)
        public = llm.public_settings()
        self.assertEqual([p["id"] for p in public["providers"]], ["deepseek"])
        self.assertEqual(public["activeModel"], {"provider": "deepseek", "model": llm.settings["model"]})
        # 扁平字段仍然镜像当前模型，历史调用点不用改
        self.assertEqual((llm.settings["model"], llm.settings["protocol"]),
                         (llm.settings["model"], "openai-chat"))

    def test_providers_roundtrip_masks_keys_and_keeps_them(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers[0]["apiKey"] = "sk-deep-1111"
        providers.append({
            "id": "acme", "name": "ACME", "protocol": "openai-responses",
            "baseURL": "https://gw.example/v1", "apiKey": "sk-acme-2222",
            "models": [{"id": "acme-1", "maxOutput": 384000,
                        "inputTypes": ["text", "image"],
                        "reasoning": {"enabled": True, "levels": [{"level": "high", "value": "high"}]}}],
        })
        public = llm.update({"providers": providers})
        self.assertEqual([p["id"] for p in public["providers"]], ["deepseek", "acme"])
        self.assertTrue(public["providers"][1]["hasKey"])
        self.assertEqual(public["providers"][1]["keyHint"], "sk-a…2222")
        self.assertNotIn("sk-acme-2222", json.dumps(public))
        # 打码值回传不会覆盖真实密钥
        masked = json.loads(json.dumps(public["providers"]))
        llm.update({"providers": masked})
        self.assertEqual(llm.settings["providers"][1]["apiKey"], "sk-acme-2222")
        # 落盘是密文
        raw = (self.tmp / "settings.json").read_text(encoding="utf-8")
        self.assertNotIn("sk-acme-2222", raw)

    def test_switching_active_model_moves_flat_fields_and_keeps_keys(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers[0]["apiKey"] = "sk-deep-1111"
        providers.append({
            "id": "anthropic", "name": "Claude", "protocol": "anthropic-messages",
            "baseURL": "https://api.anthropic.com/v1", "apiKey": "sk-ant-2222",
            "models": [{"id": "claude-test", "maxOutput": 8192}],
        })
        llm.update({"providers": providers})
        llm.update({"activeModel": {"provider": "anthropic", "model": "claude-test"}})
        self.assertEqual((llm.settings["model"], llm.settings["apiKey"]), ("claude-test", "sk-ant-2222"))
        # 切回去：两个服务商的密钥都还在，没有被「换地址就清密钥」误伤
        llm.update({"activeModel": {"provider": "deepseek", "model": providers[0]["models"][0]["id"]}})
        self.assertEqual(llm.settings["apiKey"], "sk-deep-1111")
        self.assertEqual([p["apiKey"] for p in llm.settings["providers"]],
                         ["sk-deep-1111", "sk-ant-2222"])

    def test_active_model_falls_back_when_removed(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers.append({"id": "acme", "name": "ACME", "protocol": "openai-chat",
                          "baseURL": "https://gw.example/v1", "apiKey": "sk-1",
                          "models": [{"id": "acme-1"}]})
        llm.update({"providers": providers})
        llm.update({"activeModel": {"provider": "acme", "model": "acme-1"}})
        # 删掉 acme 后，activeModel 自动回退到还剩的那个服务商的第一个模型
        public = llm.update({"providers": [p for p in providers if p["id"] != "acme"]})
        self.assertEqual(public["activeModel"],
                         {"provider": "deepseek", "model": providers[0]["models"][0]["id"]})

    def test_unknown_active_model_is_rejected(self):
        llm = LLM(self.tmp)
        with self.assertRaises(ValueError):
            llm.update({"activeModel": {"provider": "nope", "model": "x"}})

    def test_providers_cannot_be_emptied(self):
        llm = LLM(self.tmp)
        with self.assertRaises(ValueError):
            llm.update({"providers": []})

    def test_model_remembers_its_own_reasoning_level(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers[0]["apiKey"] = "sk-test"
        providers[0]["models"][0]["reasoning"] = {
            "enabled": True,
            "levels": [{"level": "off", "value": "none"},
                       {"level": "low", "value": "low"},
                       {"level": "high", "value": "high"}],
        }
        providers.append({"id": "acme", "name": "ACME", "protocol": "openai-chat",
                          "baseURL": "https://gw.example/v1", "apiKey": "sk-acme",
                          "models": [{"id": "acme-1", "reasoning": {
                              "enabled": True, "level": "low",
                              "levels": [{"level": "low", "value": "low"},
                                         {"level": "high", "value": "high"}]}}]})
        public = llm.update({"providers": providers})
        # 默认档位：normalize 会挑最高的非 off 档
        self.assertEqual(public["reasoningLevel"], "high")
        self.assertTrue(public["reasoningAvailable"])

        # 总结/问答：不带 reasoning 标记也自动带推理（取决于模型配置）
        payload = llm._payload({}, [{"role": "user", "content": "hi"}], False)
        self.assertEqual(payload["reasoning_effort"], "high")

        # 给当前模型换成 low
        public = llm.update({"reasoningLevel": "low"})
        self.assertEqual(public["reasoningLevel"], "low")
        payload = llm._payload({}, [{"role": "user", "content": "hi"}], False)
        self.assertEqual(payload["reasoning_effort"], "low")

        # 切到另一个模型：它记着自己的 low，切回来还是 low（互不影响）
        llm.update({"activeModel": {"provider": "acme", "model": "acme-1"}})
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")
        deepseek_model = llm.settings["providers"][0]["models"][0]["id"]
        llm.update({"activeModel": {"provider": "deepseek", "model": deepseek_model}})
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")
        llm.update({"reasoningLevel": "high"})
        llm.update({"activeModel": {"provider": "acme", "model": "acme-1"}})
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")   # acme 没被改成 high

        # off 档：一个推理字段都不发（但模型仍然是「可用」的）
        llm.update({"activeModel": {"provider": "deepseek", "model": deepseek_model}})
        llm.update({"reasoningLevel": "off"})
        payload = llm._payload({}, [{"role": "user", "content": "hi"}], False)
        self.assertNotIn("reasoning_effort", payload)
        self.assertFalse(llm.public_settings()["reasoningAvailable"])

    def test_translation_switch_is_independent_of_model_reasoning(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers[0]["apiKey"] = "sk-test"
        providers[0]["models"][0]["reasoning"] = {
            "enabled": True, "level": "low",
            "levels": [{"level": "low", "value": "low"}, {"level": "high", "value": "high"}],
        }
        llm.update({"providers": providers})
        # 翻译开关默认关：但翻译请求走 reasoning=True 时才带（此时模型档位是 low）
        llm.update({"translationReasoning": True})
        self.assertFalse(llm.settings.get("translationReasoning") is None)
        payload = llm._payload({"reasoning": True}, [{"role": "user", "content": "hi"}], False)
        self.assertEqual(payload["reasoning_effort"], "low")
        self.assertEqual(llm.public_settings()["reasoningLevel"], "low")  # 开关不改模型档位
        # 显式 False：这次不带（内部用）
        payload = llm._payload({"reasoning": False}, [{"role": "user", "content": "hi"}], False)
        self.assertNotIn("reasoning_effort", payload)

    def test_reasoning_unavailable_when_model_has_no_levels(self):
        llm = LLM(self.tmp)
        # 出厂默认是「开推理、high 档」，先把它关掉再验证「不可用」分支
        providers = self.presets(llm)
        providers[0]["models"][0]["reasoning"] = {
            "enabled": False, "level": "off", "levels": [{"level": "off", "value": "none"}]}
        llm.update({"providers": providers})
        self.assertFalse(llm.public_settings()["reasoningAvailable"])
        payload = llm._payload({"reasoning": True}, [{"role": "user", "content": "hi"}], False)
        self.assertNotIn("reasoning_effort", payload)
        self.assertNotIn("thinking", payload)

    def test_bad_reasoning_level_is_rejected(self):
        llm = LLM(self.tmp)
        with self.assertRaises(ValueError):
            llm.update({"reasoningLevel": "extreme"})

    def test_legacy_global_level_migrates_into_model(self):
        (self.tmp / "settings.json").write_text(json.dumps({
            "provider": "deepseek", "baseURL": "https://api.deepseek.com/v1",
            "model": "deepseek-chat", "apiKey": "sk-legacy",
            "translationReasoningLevel": "low",
        }), encoding="utf-8")
        llm = LLM(self.tmp)
        model = llm.settings["providers"][0]["models"][0]
        self.assertEqual(model["reasoning"]["level"], "low")
        self.assertNotIn("translationReasoningLevel", llm.settings)

    def test_anthropic_thinking_uses_budget_and_temperature_one(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers.append({
            "id": "anthropic", "name": "Claude", "protocol": "anthropic-messages",
            "baseURL": "https://api.anthropic.com/v1", "apiKey": "sk-ant",
            "models": [{"id": "claude-x", "reasoning": {"enabled": True, "levels": [
                {"level": "high", "value": "16384"}]}}],
        })
        llm.update({"providers": providers,
                    "activeModel": {"provider": "anthropic", "model": "claude-x"}})
        payload = llm._payload({"reasoning": True},
                               [{"role": "system", "content": "s"}, {"role": "user", "content": "hi"}], True)
        self.assertEqual(payload["thinking"], {"type": "enabled", "budget_tokens": 16384})
        self.assertEqual(payload["temperature"], 1)
        self.assertEqual(payload["system"], "s")

    def test_gemini_payload_shape(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers.append({
            "id": "gemini", "name": "Gemini", "protocol": "gemini",
            "baseURL": "https://generativelanguage.googleapis.com/v1beta", "apiKey": "g-key",
            "models": [{"id": "gemini-x", "reasoning": {"enabled": True, "levels": [
                {"level": "medium", "value": "8192"}]}}],
        })
        llm.update({"providers": providers, "activeModel": {"provider": "gemini", "model": "gemini-x"}})
        payload = llm._payload({"reasoning": True},
                               [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}], False)
        self.assertEqual(payload["contents"], [{"role": "user", "parts": [{"text": "hi"}]}])
        self.assertEqual(payload["systemInstruction"], {"parts": [{"text": "sys"}]})
        self.assertEqual(payload["generationConfig"]["thinkingConfig"], {"thinkingBudget": 8192})
        self.assertNotIn("messages", payload)

    def test_openai_responses_payload_shape(self):
        llm = LLM(self.tmp)
        providers = self.presets(llm)
        providers.append({
            "id": "acme", "name": "ACME", "protocol": "openai-responses",
            "baseURL": "https://gw.example/v1", "apiKey": "sk-acme",
            "models": [{"id": "acme-1", "maxOutput": 1024,
                        "reasoning": {"enabled": True, "levels": [{"level": "high", "value": "high"}]}}],
        })
        llm.update({"providers": providers, "activeModel": {"provider": "acme", "model": "acme-1"}})
        payload = llm._payload({"reasoning": True},
                               [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}], False)
        self.assertEqual(payload["max_output_tokens"], 1024)
        self.assertEqual(payload["instructions"], "sys")
        self.assertEqual(payload["reasoning"], {"effort": "high"})
        self.assertNotIn("messages", payload)

    def test_test_connection_can_target_other_provider(self):
        self.fake.set({"sse": [delta("连接正常")]})
        llm = LLM(self.tmp)
        llm.update({"provider": "deepseek", "baseURL": self.fake.base_url,
                    "model": "deepseek-chat", "apiKey": "sk-test"})
        providers = self.presets(llm)
        providers.append({"id": "acme", "name": "ACME", "protocol": "openai-chat",
                          "baseURL": self.fake.base_url, "apiKey": "sk-acme",
                          "models": [{"id": "acme-1"}]})
        llm.update({"providers": providers})
        result = llm.test("acme", "acme-1")
        self.assertTrue(result["ok"])
        self.assertEqual(result["model"], "acme-1")
        # 测完不影响当前选择
        self.assertEqual(llm.settings["activeModel"], {"provider": "deepseek", "model": "deepseek-chat"})

    def test_concurrent_connection_tests_keep_request_destinations_and_protocols_separate(self):
        llm = LLM(self.tmp)
        providers = [
            {"id": name, "protocol": protocol, "baseURL": "https://" + name + ".example",
             "apiKey": "sk-" + name, "models": [{"id": name + "-model"}]}
            for name, protocol in (("active", "openai-chat"), ("probe", "anthropic-messages"),
                                   ("other", "openai-responses"))
        ]
        llm.update({"providers": providers, "activeModel": {"provider": "active", "model": "active-model"}})
        messages = [{"role": "user", "content": "sample"}]
        entered = {name: threading.Event() for name in ("probe", "other")}
        release = threading.Event()

        def open_response(request, **kwargs):
            host = request.host.split(".")[0]
            body = json.loads(request.data)
            self.assertEqual(body["model"], host + "-model")
            if host == "active":
                self.assertEqual(request.full_url, "https://active.example/chat/completions")
                self.assertEqual(request.get_header("Authorization"), "Bearer sk-active")
                self.assertEqual(body["messages"], messages)
                llm.update({"activeModel": {"provider": "other", "model": "other-model"}})
                return BytesIO(b'{"choices":[{"message":{"content":"active reply"}}]}')
            if host == "probe":
                self.assertEqual(request.full_url, "https://probe.example/messages")
                self.assertEqual(request.get_header("X-api-key"), "sk-probe")
                data = {"type": "content_block_delta", "delta": {"text": "probe reply"}}
            else:
                self.assertEqual(request.full_url, "https://other.example/responses")
                self.assertEqual(request.get_header("Authorization"), "Bearer sk-other")
                data = {"type": "response.output_text.delta", "delta": "other reply"}
            self.assertTrue(body["stream"])
            entered[host].set()
            self.assertTrue(release.wait(5))
            return BytesIO(("data: " + json.dumps(data) + "\n\n").encode())

        with patch("paperlib.adapters.llm.urllib.request.urlopen", side_effect=open_response):
            with ThreadPoolExecutor(max_workers=2) as pool:
                probe = pool.submit(llm.test, "probe", "probe-model")
                other = pool.submit(llm.test, "other", "other-model")
                try:
                    self.assertTrue(all(event.wait(5) for event in entered.values()))
                    self.assertEqual(llm.chat(messages)["text"], "active reply")
                finally:
                    release.set()
                self.assertIn("probe reply", probe.result()["message"])
                self.assertIn("other reply", other.result()["message"])
        self.assertEqual(llm.settings["activeModel"], {"provider": "other", "model": "other-model"})

    def test_model_normalization_drops_junk(self):
        llm = LLM(self.tmp)
        public = llm.update({"providers": [{
            "id": "Weird Id!", "name": "", "protocol": "not-a-protocol",
            "baseURL": "https://x.example/v1", "apiKey": "sk-1",
            "models": [{"id": "a"}, {"id": "a"}, {"id": ""}, {"id": "b", "inputTypes": ["image", "bogus"]}],
        }]})
        provider = public["providers"][0]
        self.assertEqual(provider["protocol"], "openai-chat")   # 未知协议退回默认
        self.assertEqual([m["id"] for m in provider["models"]], ["a", "b"])  # 去重、丢空 id
        self.assertEqual(provider["models"][1]["inputTypes"], ["image"])
        self.assertEqual(provider["name"], provider["id"])       # 没名字就用 id


if __name__ == "__main__":
    unittest.main()