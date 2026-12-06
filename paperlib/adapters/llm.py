"""大模型调用（OpenAI 兼容接口）。

移植自 Sci-lib server/adapters/llm.js（317 行）。
契约名：llm.chat(messages) / llm.stream(messages)

设计要点（与 Node 版逐条对齐）：
  · 默认走「OpenAI 兼容」接口（DeepSeek / OpenAI / Kimi / 通义 / 本地 Ollama 都是这个格式），
    换模型只改 baseURL + 模型名；provider=anthropic 时切到 Claude 原生协议（/v1/messages、x-api-key）；
  · 密钥存 data/settings.json，只在本机；public_settings 绝不回传密钥（只给 hasKey/keyHint）；
  · stream() 用 urllib 直连 SSE，逐块回调 on_delta，usage 原样带回；chat() 是非流式版本；
  · 错误一律抛 LLMError，消息是中文可读文案（401/402/404/429 各有专门说法），
    api 层把它折成 502（模型调用失败）/ 400（未配置）。
"""
from __future__ import annotations

import json
import re
import socket
import time
import urllib.error
import urllib.request
from copy import deepcopy
from datetime import timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from urllib.parse import urlsplit

from paperlib.adapters import model_config as models_cfg
from paperlib.adapters.secret_store import (
    dump_with_protected_secret, load_secret_field, protect_secret, unprotect_secret,
)
from paperlib.util import read_json, write_json_atomic

# 兼容旧接口：public_settings["presets"] 仍给一份扁平预设（前端新版用 providerPresets）
PRESETS = [
    {"id": "deepseek", "label": "DeepSeek（推荐，便宜、中文好）",
     "baseURL": "https://api.deepseek.com/v1", "model": models_cfg.DEFAULT_MODEL_ID,
     "docs": "https://platform.deepseek.com/api_keys"},
    {"id": "anthropic", "label": "Claude（Anthropic，长文与推理强）",
     "baseURL": "https://api.anthropic.com/v1", "model": "claude-sonnet-4-5",
     "docs": "https://console.anthropic.com/settings/keys"},
    {"id": "openai", "label": "OpenAI", "baseURL": "https://api.openai.com/v1",
     "model": "gpt-4o-mini", "docs": "https://platform.openai.com/api-keys"},
    {"id": "moonshot", "label": "Kimi（月之暗面）", "baseURL": "https://api.moonshot.cn/v1",
     "model": "moonshot-v1-8k", "docs": "https://platform.moonshot.cn/console/api-keys"},
    {"id": "dashscope", "label": "通义千问（阿里云）",
     "baseURL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
     "model": "qwen-plus", "docs": "https://bailian.console.aliyun.com/"},
    {"id": "ollama", "label": "本地 Ollama（无需密钥、不联网）",
     "baseURL": "http://127.0.0.1:11434/v1", "model": "qwen2.5:7b",
     "docs": "https://ollama.com/"},
]

DEFAULT_MAX_TOKENS = 128000
# 出厂默认并发与允许设置的上限分开维护：放宽上限时不动默认值，
# 老版本 settings.json 里没有该字段时仍然落到默认 64。
DEFAULT_TRANSLATION_CONCURRENCY = 64
MAX_TRANSLATION_CONCURRENCY = 200

DEFAULT_SETTINGS = {
    "provider": "deepseek",
    "baseURL": "https://api.deepseek.com/v1",
    "apiKey": "",
    "model": models_cfg.DEFAULT_MODEL_ID,
    "temperature": 0.3,
    "maxTokens": DEFAULT_MAX_TOKENS,
    "translationConcurrency": DEFAULT_TRANSLATION_CONCURRENCY,
    # 翻译的「开启推理」（阅读器里「全文重译 ⋮」菜单）。默认关闭：
    # 它是**独立开关**，只决定「这次翻译要不要带推理」；具体用哪个档位、带什么参数，
    # 由当前模型自己的推理配置决定（每个模型记住自己上次选的档位）。
    "translationReasoning": False,
    # 多服务商 / 多模型：providers 是完整目录，activeModel 指向当前在用的那一个。
    # 两者都会在 load/update 里与上面的扁平字段保持同步（历史调用点仍读扁平字段）。
    "providers": [],
    "activeModel": {},
    "protocol": "",
    "promptTemplate": "\n".join([
        "你是一名严谨的科研助手。请阅读文献题录和提供的正文、补充材料，输出结构化的中文总结。",
        "",
        "要求：",
        "1. 用 Markdown，包含四个小节：**研究问题**、**方法**、**主要结论**、**对我的价值**；",
        "2. 每节 2-4 条要点，尽量具体（写清方法名、数据、指标），不要空话；",
        "3. 如果只有题录与摘要，就据此总结，并在开头说明资料来源；",
        "4. 不要编造原文没有的数据、结论或引用。",
    ]),
}

DEFAULT_TIMEOUT_MS = 180000
TIMEOUT_MESSAGE = "请求超时（可以到设置里调小 max_tokens，或换更快的模型）"
LOCAL_URL_RE = re.compile(r"^https?://(127\.0\.0\.1|localhost)", re.I)
ANTHROPIC_VERSION = "2023-06-01"


class LLMError(RuntimeError):
    """模型调用失败：消息已是中文可读文案，上层直接拼进 {ok:false,error}。

    额外带上结构化信息，供上层决定「重试 / 降档 / 直接放弃」：
      · status     HTTP 状态码（连不上时为 None）
      · retryable  是否值得重试（429/5xx/超时 为 True；401/402/404 这类为 False）
      · concurrency_limit  服务商在 429 响应里报的并发上限（拿不到就是 None）
      · quota      是否「额度/余额不足」这类不可恢复的错误
    """

    def __init__(self, message, status=None, retryable=False, concurrency_limit=None, quota=False,
                 retry_after=None):
        super().__init__(message)
        self.status = status
        self.retryable = bool(retryable)
        self.concurrency_limit = concurrency_limit
        self.quota = bool(quota)
        self.retry_after = retry_after

    @property
    def rate_limited(self):
        return self.status == 429 and not self.quota


def _retry_after(value):
    """Read either form of Retry-After without extending the request timeout."""
    if not value:
        return None
    text = str(value).strip()
    if re.fullmatch(r"[0-9]{1,10}", text):
        return int(text)
    try:
        when = parsedate_to_datetime(text)
        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)
        return max(0, when.timestamp() - time.time())
    except (TypeError, ValueError, OverflowError, OSError):
        return None


# 429 响应里形如「your concurrency limit of 5」：把服务商的并发上限抠出来用于自动降档
_CONCURRENCY_LIMIT_RE = re.compile(r"concurrency limit of\s*(\d+)", re.I)
# 「额度不足」类文案：这些重试也没用，直接失败并把原因说出来
_QUOTA_HINTS = (
    "insufficient balance", "insufficient_quota", "quota exceeded", "exceeded your current quota",
    "余额不足", "额度不足", "欠费",
)


def _concurrency_limit_of(text):
    match = _CONCURRENCY_LIMIT_RE.search(str(text or ""))
    if not match:
        return None
    try:
        value = int(match.group(1))
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _is_quota_error(text):
    low = str(text or "").lower()
    return any(hint in low for hint in _QUOTA_HINTS)


class Readiness(dict):
    """{ready, reason}：前端要对象（ready.ready），旧调用点按布尔判断也行。"""

    def __bool__(self):
        return bool(self.get("ready"))


def _num(value, fallback=0.0):
    try:
        return float(value)
    except (TypeError, ValueError):
        return float(fallback)


def _content_blocks(content):
    """把 OpenAI 风格的 content 拆成 (文本, 图片 URL 列表)。

    调用方（如 chat 的识图提问）给的是 ``[{"type":"text",...}, {"type":"image_url",...}]``；
    老代码直接 ``str(content)``，换成 Anthropic / Gemini / Responses 协议时整段内容就变成了
    一堆 Python 字典字面量，模型读到的是乱码。这里统一拆开，各协议再各自拼自己的格式。
    """
    if content is None:
        return "", []
    if isinstance(content, str):
        return content, []
    if not isinstance(content, list):
        return str(content), []
    texts = []
    images = []
    for block in content:
        if isinstance(block, str):
            texts.append(block)
            continue
        if not isinstance(block, dict):
            texts.append(str(block))
            continue
        kind = str(block.get("type") or "")
        if kind in ("text", "input_text"):
            texts.append(str(block.get("text") or ""))
        elif kind in ("image_url", "input_image", "image"):
            url = block.get("image_url")
            if isinstance(url, dict):
                url = url.get("url")
            if not url:
                url = block.get("url") or block.get("image") or ""
            url = str(url or "").strip()
            if url:
                images.append(url)
        elif block.get("text"):
            texts.append(str(block.get("text")))
    return "\n\n".join(t for t in texts if t), images


DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.S)


def _data_url(value):
    """``data:image/png;base64,xxxx`` → ``(mime, payload)``；不是 data URL 时返回空串对。"""
    match = DATA_URL_RE.match(str(value or "").strip())
    if not match:
        return "", ""
    return match.group(1).strip().lower(), match.group(2).strip()


def _is_http_url(value):
    return urlsplit(str(value or "").strip()).scheme.lower() in ("http", "https")


def _require_http(url):
    """接口地址只接受 http/https：file:// 之类会让 urllib 去读本地文件。"""
    scheme = urlsplit(str(url or "").strip()).scheme.lower()
    if scheme not in ("http", "https"):
        raise LLMError("接口地址必须以 http:// 或 https:// 开头：" + str(url or "")[:80])
    return str(url)


def _url_origin(url):
    """提取 (scheme, hostname, port)，用于判断 baseURL 是否切换了目标服务源。"""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return ("", "", None)
    scheme = (parts.scheme or "").lower()
    host = (parts.hostname or "").lower()
    try:
        port = parts.port
    except ValueError:
        port = None
    if port is None:
        if scheme == "https":
            port = 443
        elif scheme == "http":
            port = 80
    return (scheme, host, port)


def _detail_of(text):
    """从错误响应体里抠出可读的 detail（与 Node 的 j.error.message || j.error.type 一致）。"""
    raw = str(text or "")
    try:
        parsed = json.loads(raw)
    except ValueError:
        return raw[:300]
    if isinstance(parsed, dict):
        err = parsed.get("error")
        if isinstance(err, dict):
            return str(err.get("message") or err.get("type") or raw[:300])
        if isinstance(err, str) and err:
            return err[:300]
    return raw[:300]


def _status_message(status, text):
    detail = _detail_of(text)
    if status == 401:
        return "密钥无效或未授权（HTTP 401）：" + detail
    if status == 402:
        return "账户余额不足（HTTP 402）：" + detail
    if status == 404:
        return "接口或模型名不对（HTTP 404）：" + detail
    if status == 429:
        if _is_quota_error(text):
            return "服务商额度或余额不足（HTTP 429）：" + detail
        return "请求太频繁或超出限额（HTTP 429）：" + detail
    return "模型接口返回 %d：%s" % (status, detail)


def _empty_llm_message(finish_reason, reasoning):
    """空回复的可诊断原因：区分「输出预算被思考吃光」与「模型只回了思考」。"""
    if finish_reason == "length":
        return ("模型输出被 max_tokens 截断（finish_reason=length），没有可用的正文。"
                "该模型可能先输出思考内容、把输出预算用光了；请到「设置 → API服务 → 大模型」"
                "请检查模型的输出限制，或在模型支持的范围内提高 max_tokens。")
    if str(reasoning or "").strip():
        return ("模型只返回了思考内容、没有正文（finish_reason=%s）。"
                "请把 max_tokens 调大，或改用不输出思考过程的模型。" % (finish_reason or "无"))
    return ("模型没有返回内容（finish_reason=%s）。请检查该模型在服务商控制台是否可用，"
            "或稍后重试。" % (finish_reason or "无"))


def _delta_text(chunk):
    """一条 SSE JSON 里的增量文本：优先 choices[0].delta.content，退到 message.content。"""
    if not isinstance(chunk, dict):
        return ""
    choices = chunk.get("choices")
    if not isinstance(choices, list) or not choices:
        return ""
    choice = choices[0]
    if not isinstance(choice, dict):
        return ""
    delta = choice.get("delta")
    if isinstance(delta, dict):
        return delta.get("content") or ""
    message = choice.get("message")
    if isinstance(message, dict):
        return message.get("content") or ""
    return ""


def paper_metadata(paper):
    paper = paper or {}
    head = [
        "标题：" + str(paper.get("title") or "(无)"),
        "作者：" + (", ".join(paper.get("authors") or []) or "(未填)"),
        "年份：" + str(paper.get("year") or "(未填)"),
        "期刊/会议：" + str(paper.get("venue") or "(未填)"),
        "DOI：" + str(paper.get("doi") or "(未填)"),
        ("原文关键词：" + ", ".join(paper.get("keywords") or [])) if paper.get("keywords") else "",
        ("我写的一句话总结：" + str(paper.get("summary"))) if paper.get("summary") else "",
        ("我的笔记：\n" + str(paper.get("notes"))[:2000]) if paper.get("notes") else "",
    ]
    return "\n".join(line for line in head if line)


def valid_translation_concurrency(value):
    return type(value) is int and 1 <= value <= MAX_TRANSLATION_CONCURRENCY


class LLM:
    def __init__(self, data_dir):
        self.file = Path(data_dir) / "settings.json"
        self.settings = dict(DEFAULT_SETTINGS)
        self._settings_lock = Lock()
        self.load()

    # ---------- 配置 ----------
    def load(self):
        raw = read_json(self.file, {})
        self.settings = dict(DEFAULT_SETTINGS)
        if isinstance(raw, dict):
            self.settings.update(raw)
        if not valid_translation_concurrency(self.settings["translationConcurrency"]):
            self.settings["translationConcurrency"] = DEFAULT_TRANSLATION_CONCURRENCY
        self.settings["translationReasoning"] = bool(self.settings.get("translationReasoning"))
        # 兼容旧数据：以前推理档位是全局的 translationReasoningLevel，现在每个模型各记一份，
        # 升级时把它写进当前模型的 reasoning.level，用户不用重新选。
        legacy_level = str(self.settings.pop("translationReasoningLevel", "") or "").lower()

        # 1) 服务商目录：逐个解密密钥；脏数据一律规整
        providers = []
        needs_migration = False
        for index, item in enumerate(self.settings.get("providers") or []):
            provider = models_cfg.normalize_provider(item, index)
            if provider["apiKey"]:
                plain, migrate = unprotect_secret(provider["apiKey"])
                provider["apiKey"] = plain
                needs_migration = needs_migration or migrate
            providers.append(provider)
        # 2) 老配置只有扁平字段：造一个服务商条目，升级后列表里能看到当前模型
        if not providers:
            legacy = models_cfg.provider_from_legacy(self.settings)
            if legacy:
                providers = [legacy]
                plain, migrate = unprotect_secret(providers[0]["apiKey"])
                providers[0]["apiKey"] = plain
                needs_migration = needs_migration or migrate
                self.settings["activeModel"] = {"provider": legacy["id"], "model": legacy["id"]}
        # 旧版全局档位 → 写进当前模型的 reasoning.level（normalize 已经保证 level 合法）
        if legacy_level and legacy_level in models_cfg.REASONING_LEVELS:
            for provider in providers:
                for model in provider.get("models") or []:
                    model["reasoning"]["level"] = legacy_level
        self.settings["providers"] = providers
        # 3) activeModel 指向不存在的条目时，回退到第一个可用模型
        pid, mid = models_cfg.active_ids(self.settings)
        if not models_cfg.find_model(models_cfg.find_provider(self.settings, pid), mid):
            fallback = next((p for p in providers if p.get("models")), None)
            if fallback:
                self.settings["activeModel"] = {"provider": fallback["id"],
                                                "model": fallback["models"][0]["id"]}
            else:
                self.settings["activeModel"] = {}
        pid, mid = models_cfg.active_ids(self.settings)
        if models_cfg.find_model(models_cfg.find_provider(self.settings, pid), mid):
            models_cfg.apply_active(self.settings, pid, mid)
        else:
            models_cfg.sync_flat(self.settings)

        if load_secret_field(self.settings, "apiKey") and self.file.is_file():
            needs_migration = True
        if needs_migration and self.file.is_file():
            try:
                self.save()
            except OSError:
                pass
        return self.settings

    def save(self):
        self._save_settings(self.settings)

    def _save_settings(self, settings):
        # providers[].apiKey 也要加密：浅拷贝不够，先整体复制再逐个替换
        out = json.loads(json.dumps(settings, ensure_ascii=False, default=str))
        for provider in out.get("providers") or []:
            if isinstance(provider, dict) and provider.get("apiKey"):
                provider["apiKey"] = protect_secret(str(provider["apiKey"]))
        write_json_atomic(self.file, dump_with_protected_secret(out, "apiKey"))

    def public_settings(self):
        """给前端用的配置：密钥打码，只回传是否已配置。"""
        settings = self.settings
        endpoint = models_cfg.resolve_endpoint(settings)
        key = str(settings.get("apiKey") or "")
        base_url = str(settings.get("baseURL") or "")
        pid, mid = models_cfg.active_ids(settings)
        return {
            "provider": settings.get("provider"),
            "baseURL": base_url,
            "model": settings.get("model"),
            "protocol": endpoint["protocol"],
            "temperature": settings.get("temperature"),
            "maxTokens": settings.get("maxTokens"),
            "translationConcurrency": settings["translationConcurrency"],
            "translationReasoning": bool(settings.get("translationReasoning")),
            # 当前模型自己记住的推理档位（每个模型各一份，切换模型不会串）
            "reasoningLevel": models_cfg.current_reasoning_level(settings),
            # 当前模型能不能真的推理（推理开关 + 档位不是 off）
            "reasoningAvailable": self.reasoning_available(),
            "promptTemplate": settings.get("promptTemplate"),
            "autoSummaryZh": settings.get("autoSummaryZh") is not False,
            "hasKey": bool(key),
            "keyHint": (key[:4] + "…" + key[-4:]) if key else "",
            "presets": PRESETS,
            "isLocal": bool(LOCAL_URL_RE.match(base_url)),
            # 多服务商目录（密钥已打码）+ 协议枚举 + 预设，模型页直接用
            "providers": [models_cfg.public_provider(p) for p in settings.get("providers") or []],
            "activeModel": {"provider": pid, "model": mid},
            "protocols": models_cfg.PROTOCOLS,
            "providerPresets": models_cfg.PROVIDER_PRESETS,
        }

    def update(self, patch):
        """更新配置；apiKey 传空串=不改，传 null(None)=清空。

        provider/baseURL/model/promptTemplate 的空串也按「不改」处理：设置页加载失败时表单
        是空的，用户点「保存并测试」会把它们整体写空，模型直接不可用（Node 版踩过这个坑）。

        providers / activeModel 是新增的多模型目录：providers 是整体替换（前端编辑完一次提交），
        activeModel 只切换指针。两者都会回写扁平字段，历史调用点不受影响。
        """
        with self._settings_lock:
            return self._update(patch or {})

    def _update(self, patch):
        old_origin = _url_origin(self.settings.get("baseURL"))
        nxt = deepcopy(self.settings)
        for key in ("provider", "baseURL", "model", "promptTemplate"):
            if key not in patch:
                continue
            value = patch.get(key)
            if value is None:
                nxt[key] = ""
            elif str(value).strip() != "":
                nxt[key] = str(value)
        if patch.get("temperature") is not None:
            nxt["temperature"] = _num(patch.get("temperature"), nxt.get("temperature") or 0.3)
        if patch.get("maxTokens") is not None:
            nxt["maxTokens"] = int(_num(patch.get("maxTokens"), nxt.get("maxTokens") or DEFAULT_MAX_TOKENS))
        if "translationConcurrency" in patch:
            value = patch["translationConcurrency"]
            if not valid_translation_concurrency(value):
                raise ValueError(f"翻译最高并发数须为 1–{MAX_TRANSLATION_CONCURRENCY} 的整数")
            nxt["translationConcurrency"] = value
        if "translationReasoning" in patch:
            value = patch["translationReasoning"]
            if not isinstance(value, bool):
                raise ValueError("开启推理只接受 true / false")
            nxt["translationReasoning"] = value
        if "reasoningLevel" in patch:
            # 只改「当前模型」的档位：这是模型自己的属性，不是全局设置
            level = str(patch.get("reasoningLevel") or "").lower()
            if level not in models_cfg.REASONING_LEVELS:
                raise ValueError("推理档位只能是 " + " / ".join(models_cfg.REASONING_LEVELS))
            pid, mid = models_cfg.active_ids(nxt)
            provider = models_cfg.find_provider(nxt, pid)
            model = models_cfg.find_model(provider, mid)
            if model is None:
                raise ValueError("还没有选择模型，无法设置推理档位")
            model["reasoning"]["level"] = level
        if patch.get("autoSummaryZh") is not None:
            nxt["autoSummaryZh"] = bool(patch.get("autoSummaryZh"))

        explicit_new_key = False
        if "apiKey" in patch:
            value = patch.get("apiKey")
            if value is None:
                nxt["apiKey"] = ""
                explicit_new_key = True
            elif isinstance(value, str) and value.strip() and "…" not in value:
                nxt["apiKey"] = value.strip()
                explicit_new_key = True

        providers_patched = "providers" in patch
        if providers_patched:
            nxt["providers"] = self._merge_providers(patch.get("providers"))

        # 扁平字段被改（老接口 / 兼容调用）时，同步进当前服务商，别让两处配置打架
        if not providers_patched:
            pid, mid = models_cfg.active_ids(nxt)
            provider = models_cfg.find_provider(nxt, pid)
            if provider is not None:
                if "baseURL" in patch and nxt.get("baseURL"):
                    provider["baseURL"] = nxt["baseURL"]
                if "apiKey" in patch and explicit_new_key:
                    provider["apiKey"] = nxt["apiKey"]
                if "provider" in patch and nxt.get("provider"):
                    # 老接口只传 provider 时，协议跟着预设走（anthropic 走原生 Messages）
                    pid = str(nxt["provider"]).lower()
                    preset = models_cfg.PRESET_BY_ID.get(pid)
                    provider["protocol"] = ("anthropic-messages" if pid == "anthropic"
                                            else (preset["protocol"] if preset else provider.get("protocol")))
                if "model" in patch and nxt.get("model"):
                    if models_cfg.find_model(provider, nxt["model"]):
                        nxt["activeModel"] = {"provider": provider["id"], "model": nxt["model"]}
                    else:
                        # 手填了一个目录里没有的模型名：直接补进该服务商
                        provider["models"].append(models_cfg.normalize_model(
                            {"id": nxt["model"], "name": nxt["model"]}, provider.get("protocol")))
                        nxt["activeModel"] = {"provider": provider["id"], "model": nxt["model"]}

        if "activeModel" in patch:
            target = patch.get("activeModel")
            if not isinstance(target, dict):
                raise ValueError("activeModel 必须是 {provider, model}")
            models_cfg.apply_active(nxt, str(target.get("provider") or ""), str(target.get("model") or ""))

        # 兜底：历史数据被写空时补回默认值，避免模型彻底不可用
        for key in ("provider", "baseURL", "model", "promptTemplate"):
            if not nxt.get(key):
                nxt[key] = DEFAULT_SETTINGS[key]
        # 切换接口来源（scheme/host/port 变化）且未同时提供新密钥时，清空旧密钥，避免旧密钥发往新地址。
        # 两种例外：
        #   · 整体替换 providers 时密钥跟着服务商走，各自带着自己的密钥；
        #   · 只切 activeModel 时密钥应当取自目标服务商（apply_active 已经写好），
        #     不能按「地址变了」的规则清掉——否则每切一次模型就把那个服务商的密钥擦掉。
        if (not providers_patched and "activeModel" not in patch and not explicit_new_key
                and _url_origin(nxt.get("baseURL")) != old_origin):
            nxt["apiKey"] = ""
            provider = models_cfg.find_provider(nxt, models_cfg.active_ids(nxt)[0])
            if provider is not None:
                provider["apiKey"] = ""
        # 目录被整体替换后，当前指针可能指向已删除的服务商/模型：回退到第一个可用模型
        pid, mid = models_cfg.active_ids(nxt)
        if not models_cfg.find_model(models_cfg.find_provider(nxt, pid), mid):
            fallback = next((p for p in nxt.get("providers") or [] if p.get("models")), None)
            if fallback:
                pid, mid = fallback["id"], fallback["models"][0]["id"]
                nxt["activeModel"] = {"provider": pid, "model": mid}
        if models_cfg.find_model(models_cfg.find_provider(nxt, pid), mid):
            models_cfg.apply_active(nxt, pid, mid)
        else:
            models_cfg.sync_flat(nxt)
        self._save_settings(nxt)
        self.settings = nxt
        return self.public_settings()

    def _merge_providers(self, incoming):
        """整体替换服务商目录，但保留「前端只回传打码密钥」的那些密钥。"""
        old = {p.get("id"): p for p in self.settings.get("providers") or []}
        merged = []
        for index, raw in enumerate(incoming or []):
            provider = models_cfg.normalize_provider(raw, index)
            previous = old.get(provider["id"])
            if previous:
                origin_changed = _url_origin(previous.get("baseURL")) != _url_origin(provider.get("baseURL"))
                # 换了域名的服务商不能沿用旧密钥：那是发给旧地址的凭证，
                # 前端只回传打码密钥时尤其危险（打码值恰好能过这里的空值判断）。
                if origin_changed:
                    provider["apiKey"] = "" if "…" in str(provider["apiKey"] or "") else provider["apiKey"]
                elif not provider["apiKey"] or "…" in provider["apiKey"]:
                    provider["apiKey"] = str(previous.get("apiKey") or "")
            merged.append(provider)
        if not merged:
            raise ValueError("至少要保留一个模型服务商")
        return merged

    def readiness(self):
        """配置是否齐全（本地模型不需要密钥）。"""
        endpoint = self.request_config()
        base_url = endpoint["baseURL"]
        model = endpoint["model"]
        if not base_url or not model:
            return Readiness(ready=False, reason="还没有填写接口地址或模型名称")
        if not LOCAL_URL_RE.match(base_url) and not endpoint["apiKey"]:
            return Readiness(ready=False, reason="还没有填写 API 密钥")
        return Readiness(ready=True, reason="")

    def ready(self):
        """api/settings.py 直接把它塞进响应（前端按 ready.ready 读）。"""
        return self.readiness()

    def install_hint(self):
        return "还没有配置大模型：到「设置 → API服务 → 大模型」添加一个服务商并填入密钥"

    def translate_problem(self):
        """翻译前的大模型自检：返回不可用的原因（空串=可用）。

        只读本地配置、不发网络请求：字段缺失、接口地址不可解析或不是 http(s)、缺密钥。
        「密钥填了但被服务端拒绝」这类问题只能在真正调用后才知道，由翻译任务的失败状态带回。
        """
        endpoint = self.request_config()
        base_url = endpoint["baseURL"].strip()
        model = endpoint["model"].strip()
        if not base_url and not model:
            return "还没有填写接口地址或模型名称（设置 → API服务 → 大模型）"
        if not base_url:
            return "还没有填写接口地址（设置 → API服务 → 大模型）"
        if not model:
            return "还没有选择模型（设置 → API服务 → 大模型）"
        try:
            parts = urlsplit(base_url)
        except ValueError:
            return "接口地址无法解析（设置 → API服务 → 大模型）"
        if parts.scheme not in ("http", "https") or not parts.hostname:
            return "接口地址无效，要以 http:// 或 https:// 开头（设置 → API服务 → 大模型）"
        if not LOCAL_URL_RE.match(base_url) and not endpoint["apiKey"].strip():
            return "还没有填写 API 密钥（设置 → API服务 → 大模型）"
        return ""

    def reasoning_enabled(self):
        """翻译的「开启推理」开关（默认关闭，跟着 settings.json 持久化）。"""
        return bool(self.settings.get("translationReasoning"))

    def reasoning_available(self):
        """当前模型是否真的能开推理（模型推理开关打开、且当前档位不是 off）。

        前端用它决定「开启推理」能不能勾、以及点翻译时是否直接拒绝。
        """
        return models_cfg.model_reasoning_ready(
            models_cfg.find_model(*self._active_pair()))

    def _active_pair(self):
        pid, mid = models_cfg.active_ids(self.settings)
        return models_cfg.find_provider(self.settings, pid), mid

    # ---------- 协议分支：OpenAI Chat / OpenAI Responses / Anthropic / Gemini ----------
    def request_config(self, provider_id=None, model_id=None):
        """Capture the endpoint and model parameters used throughout one request."""
        settings = self.settings
        if provider_id or model_id:
            pid = provider_id or models_cfg.active_ids(settings)[0]
            provider = models_cfg.find_provider(settings, pid)
            if provider is None:
                raise LLMError("找不到这个模型服务商：" + str(provider_id or ""))
            model = models_cfg.find_model(provider, model_id) if model_id else None
            model = model or (provider.get("models") or [{}])[0]
            endpoint = {
                "providerId": provider.get("id"), "providerName": provider.get("name"),
                "protocol": provider.get("protocol") or "openai-chat",
                "baseURL": provider.get("baseURL") or "", "apiKey": provider.get("apiKey") or "",
                "model": model.get("id") or "", "modelName": model.get("name") or model.get("id") or "",
                "maxOutput": int(model.get("maxOutput") or 0),
                "inputTypes": model.get("inputTypes") or ["text"],
                "reasoning": model.get("reasoning") or {},
            }
        else:
            endpoint = models_cfg.resolve_endpoint(settings)
        endpoint["temperature"] = settings.get("temperature")
        endpoint["maxTokens"] = settings.get("maxTokens")
        return endpoint

    def _anthropic_parts(self, messages):
        """Anthropic 的 system 是顶层字段，且 messages 必须 user 开头、角色交替。"""
        system = []
        chat = []
        for item in messages or []:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user")
            content = item.get("content")
            if content is None:
                continue
            if role == "system":
                system.append(str(content))
                continue
            if role not in ("user", "assistant"):
                role = "user"
            if role == "system":
                system.append(str(content))
                continue
            text, images = _content_blocks(content)
            blocks = []
            for url in images:
                mime, data = _data_url(url)
                if mime and data:
                    blocks.append({"type": "image",
                                   "source": {"type": "base64", "media_type": mime, "data": data}})
                elif _is_http_url(url):
                    # 图床直链：Anthropic 支持 url source，省一次下载
                    blocks.append({"type": "image", "source": {"type": "url", "url": url}})
            if text:
                blocks.append({"type": "text", "text": text})
            if not blocks:
                continue
            # 纯文本时仍用字符串（模型侧兼容性最好、也便于阅读日志）；带图片才用 block 列表
            payload = blocks[0]["text"] if len(blocks) == 1 and blocks[0]["type"] == "text" else blocks
            if chat and chat[-1]["role"] == role:
                prev = chat[-1]["content"]
                if isinstance(prev, str) and isinstance(payload, str):
                    chat[-1]["content"] = prev + "\n\n" + payload
                else:
                    merged = prev if isinstance(prev, list) else [{"type": "text", "text": prev}]
                    merged = merged + (payload if isinstance(payload, list) else [{"type": "text", "text": payload}])
                    chat[-1]["content"] = merged
            else:
                chat.append({"role": role, "content": payload})
        while chat and chat[0]["role"] != "user":
            chat.pop(0)
        return "\n\n".join(system), chat

    def _gemini_parts(self, messages):
        """Gemini：system 走 systemInstruction，assistant 角色叫 model；parts 是 [{text}]。"""
        system = []
        contents = []
        for item in messages or []:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user")
            content = item.get("content")
            if content is None:
                continue
            if role == "system":
                system.append(str(content))
                continue
            role = "model" if role == "assistant" else "user"
            text, images = _content_blocks(content)
            parts = []
            for url in images:
                mime, data = _data_url(url)
                if mime and data:
                    parts.append({"inlineData": {"mimeType": mime, "data": data}})
                elif _is_http_url(url):
                    parts.append({"fileData": {"fileUri": url}})
            if text:
                parts.append({"text": text})
            if not parts:
                continue
            if contents and contents[-1]["role"] == role:
                contents[-1]["parts"].extend(parts)
            else:
                contents.append({"role": role, "parts": parts})
        while contents and contents[0]["role"] != "user":
            contents.pop(0)
        return "\n\n".join(system), contents

    # ---------- 拼消息 ----------
    def build_user_message(self, paper, excerpt, label="正文节选（可能被截断）"):
        """拼给模型的用户消息（题录 + 资料段）。label 由调用方决定（全文/提炼等）。"""
        if excerpt:
            body = "\n\n===== " + str(label or "正文节选（可能被截断）") + "=====\n" + str(excerpt)
        else:
            body = "\n\n（没有 PDF 正文，仅依据上面的题录与摘要总结）"
        return paper_metadata(paper) + body

    def _responses_parts(self, messages):
        """Responses API 的 input：文本块叫 input_text，图片块叫 input_image。"""
        system, chat = [], []
        for item in messages or []:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role") or "user")
            content = item.get("content")
            if content is None:
                continue
            if role == "system":
                system.append(str(content))
                continue
            if role not in ("user", "assistant"):
                role = "user"
            text, images = _content_blocks(content)
            blocks = [{"type": "input_image", "image_url": url} for url in images if url]
            if text:
                blocks.append({"type": "input_text", "text": text})
            if not blocks:
                continue
            payload = blocks[0]["text"] if len(blocks) == 1 and blocks[0]["type"] == "input_text" else blocks
            if chat and chat[-1]["role"] == role:
                prev = chat[-1]["content"]
                if isinstance(prev, str) and isinstance(payload, str):
                    chat[-1]["content"] = prev + "\n\n" + payload
                else:
                    merged = prev if isinstance(prev, list) else [{"type": "input_text", "text": prev}]
                    merged = merged + (payload if isinstance(payload, list) else [{"type": "input_text", "text": payload}])
                    chat[-1]["content"] = merged
            else:
                chat.append({"role": role, "content": payload})
        while chat and chat[0]["role"] != "user":
            chat.pop(0)
        return "\n\n".join(system), chat

    def _payload(self, opts, messages, stream, endpoint=None):
        endpoint = endpoint if endpoint is not None else self.request_config()
        protocol = endpoint["protocol"]
        temperature = _num(endpoint.get("temperature"), 0.3)
        max_tokens = (_num(opts.get("maxTokens"), 0) or _num(endpoint.get("maxOutput"), 0)
                      or _num(endpoint.get("maxTokens"), 0) or DEFAULT_MAX_TOKENS)
        model = endpoint.get("model")
        if protocol == "anthropic-messages":
            system, chat = self._anthropic_parts(messages)
            payload = {
                "model": model,
                "stream": bool(stream),
                # Anthropic 的 temperature 只接受 0–1：设置里填 1.5 这类值直接 clamp
                "temperature": min(1.0, max(0.0, temperature if temperature else 0.3)),
                "max_tokens": int(max_tokens),
                "messages": chat,
            }
            if system:
                payload["system"] = system
        elif protocol == "gemini":
            system, contents = self._gemini_parts(messages)
            payload = {
                "contents": contents,
                "generationConfig": {
                    "temperature": temperature if temperature else 0.3,
                    "maxOutputTokens": int(max_tokens),
                },
            }
            if system:
                payload["systemInstruction"] = {"parts": [{"text": system}]}
        elif protocol == "openai-responses":
            instructions, chat = self._responses_parts(messages)
            payload = {
                "model": model,
                "stream": bool(stream),
                "input": chat,
                "max_output_tokens": int(max_tokens),
            }
            if instructions:
                payload["instructions"] = instructions
            if temperature:
                payload["temperature"] = temperature
        else:
            payload = {
                "model": model,
                "stream": bool(stream),
                "temperature": temperature if temperature else 0.3,
                "max_tokens": int(max_tokens),
                "messages": list(messages or []),
            }
        # 推理的两种入口：
        #   · 默认（总结 / 问答 / 识图）：跟模型配置走——模型开了推理就带上它记住的档位，
        #     关了就一个字段都不发。用户不用每次单独勾。
        #   · opts["reasoning"]=True：翻译的独立开关。它不影响模型配置，只是「这次请求要推理」，
        #     档位仍用当前模型记住的那一档；模型自己没开推理时不发（前端已提前拒绝）。
        #   · opts["reasoning"]=False：显式要求这次不带（内部/测试用）。
        mode = opts.get("reasoning")
        enabled, value = (models_cfg.reasoning_param(endpoint.get("reasoning") or {})
                          if mode is None or mode else (False, ""))
        if enabled and value:
            if protocol == "gemini":
                payload.setdefault("generationConfig", {})["thinkingConfig"] = {
                    "thinkingBudget": int(_num(value, 8192))
                }
            elif protocol == "anthropic-messages":
                payload.update(self._reasoning_fields(protocol, value))
                # Anthropic 开 thinking 时 temperature 必须是 1
                payload["temperature"] = 1
            else:
                payload.update(self._reasoning_fields(protocol, value))
        return payload

    def _reasoning_fields(self, protocol, value):
        """把一个推理档位翻译成该协议的请求字段。

        档位值来自模型配置（「档位 → API 参数值」）：OpenAI 系列是 effort 字符串，
        Anthropic / Gemini 是思考预算（token 数）。off / none / 0 一律不下发字段。
        """
        text = str(value or "").strip()
        if not text or text.lower() in ("off", "none", "0"):
            return {}
        if protocol == "openai-chat":
            return {"reasoning_effort": text}
        if protocol == "openai-responses":
            return {"reasoning": {"effort": text}}
        if protocol == "anthropic-messages":
            return {"thinking": {"type": "enabled", "budget_tokens": int(_num(text, 4096))}}
        return {}

    def _open(self, payload, timeout_ms, *, endpoint, stream=False):
        """POST 到对应协议的对话端点，返回可读的响应对象；错误统一折成 LLMError。"""
        protocol = endpoint["protocol"]
        base = str(endpoint.get("baseURL") or "").rstrip("/")
        key = str(endpoint.get("apiKey") or "")
        if protocol == "anthropic-messages":
            url = base + "/messages"
            headers = {"Content-Type": "application/json", "anthropic-version": ANTHROPIC_VERSION}
            if key:
                headers["x-api-key"] = key
        elif protocol == "gemini":
            model = str(endpoint.get("model") or "")
            action = "streamGenerateContent?alt=sse" if stream else "generateContent"
            url = base + "/models/" + model + ":" + action
            # 密钥放请求头而不是 URL：地址会进日志/报错文案，不该带明文 key
            headers = {"Content-Type": "application/json"}
            if key:
                headers["x-goog-api-key"] = key
        elif protocol == "openai-responses":
            url = base + "/responses"
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = "Bearer " + key
        else:
            url = base + "/chat/completions"
            headers = {"Content-Type": "application/json"}
            if key:
                headers["Authorization"] = "Bearer " + key
        _require_http(url)
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        request = urllib.request.Request(url, data=data, headers=headers, method="POST")
        timeout = max(1.0, _num(timeout_ms, DEFAULT_TIMEOUT_MS) / 1000.0)
        try:
            return urllib.request.urlopen(request, timeout=timeout)
        except urllib.error.HTTPError as exc:
            try:
                body = exc.read().decode("utf-8", "replace")
            except Exception:  # noqa: BLE001
                body = ""
            try:
                exc.close()
            except Exception:  # noqa: BLE001
                pass
            # 429：把服务商报的并发上限带出去，上层据此自动降档；5xx 视为临时故障可重试
            raise LLMError(
                _status_message(exc.code, body),
                status=exc.code,
                retryable=exc.code == 429 or exc.code >= 500,
                concurrency_limit=_concurrency_limit_of(body) if exc.code == 429 else None,
                quota=exc.code == 402 or (exc.code == 429 and _is_quota_error(body)),
                retry_after=_retry_after(exc.headers.get("Retry-After"))
                if exc.code == 429 and exc.headers is not None else None,
            ) from None
        except urllib.error.URLError as exc:
            reason = getattr(exc, "reason", exc)
            if isinstance(reason, (socket.timeout, TimeoutError)):
                raise LLMError(TIMEOUT_MESSAGE, retryable=True) from None
            raise LLMError("连不上模型接口：" + str(reason) + "（请检查 baseURL 与网络）",
                           retryable=True) from None
        except (socket.timeout, TimeoutError):
            raise LLMError(TIMEOUT_MESSAGE, retryable=True) from None

    # ---------- 调用 ----------
    def _delta_of(self, chunk, protocol):
        """一条 SSE JSON 里的增量文本（四种协议）。"""
        if not isinstance(chunk, dict):
            return ""
        if protocol == "anthropic-messages":
            if chunk.get("type") != "content_block_delta":
                return ""
            delta = chunk.get("delta")
            return str(delta.get("text") or "") if isinstance(delta, dict) else ""
        if protocol == "gemini":
            candidates = chunk.get("candidates")
            if not isinstance(candidates, list) or not candidates:
                return ""
            content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
            parts = (content or {}).get("parts") if isinstance(content, dict) else None
            return "".join(str(p.get("text") or "") for p in parts or [] if isinstance(p, dict))
        if protocol == "openai-responses":
            event = str(chunk.get("type") or "")
            if event == "response.output_text.delta":
                return str(chunk.get("delta") or "")
            return ""
        return _delta_text(chunk)

    def stream(self, on_delta=None, options=None, *, endpoint=None):
        """流式对话：on_delta(text_chunk) 反复调用；返回 {"text", "usage"}。

        兼容旧的 stream(messages) 调用形式（第一个参数是消息列表时自动识别）。
        """
        opts = dict(options or {})
        if isinstance(on_delta, (list, tuple)):
            opts.setdefault("messages", list(on_delta))
            on_delta = None
        endpoint = endpoint if endpoint is not None else self.request_config()
        payload = self._payload(opts, opts.get("messages"), True, endpoint)
        response = self._open(payload, opts.get("timeoutMs") or DEFAULT_TIMEOUT_MS, endpoint=endpoint, stream=True)
        pieces = []
        usage = None
        finish_reason = None
        reasoning_chars = 0
        protocol = endpoint["protocol"]
        try:
            for raw in response:
                line = raw.decode("utf-8", "replace").strip() if isinstance(raw, (bytes, bytearray)) else str(raw).strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                chunk_text = line[5:].strip()
                if not chunk_text or chunk_text == "[DONE]":
                    continue
                try:
                    chunk = json.loads(chunk_text)
                except ValueError:
                    continue
                delta = self._delta_of(chunk, protocol)
                if delta:
                    pieces.append(delta)
                    if on_delta:
                        on_delta(delta)
                if not isinstance(chunk, dict):
                    continue
                if protocol == "anthropic-messages" and chunk.get("type") == "message_delta":
                    stop = (chunk.get("delta") or {}).get("stop_reason")
                    if stop:
                        finish_reason = "length" if stop == "max_tokens" else str(stop)
                elif protocol == "gemini":
                    candidates = chunk.get("candidates")
                    if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
                        reason = str(candidates[0].get("finishReason") or "")
                        if reason:
                            finish_reason = "length" if reason == "MAX_TOKENS" else reason
                    if chunk.get("usageMetadata"):
                        usage = chunk["usageMetadata"]
                elif protocol == "openai-responses":
                    if chunk.get("type") == "response.completed":
                        final = chunk.get("response") if isinstance(chunk.get("response"), dict) else {}
                        usage = final.get("usage") or usage
                        status = str(final.get("status") or "")
                        if status == "incomplete":
                            finish_reason = "length"
                    elif chunk.get("type") == "response.incomplete":
                        finish_reason = "length"
                else:
                    choices = chunk.get("choices")
                    if isinstance(choices, list) and choices and isinstance(choices[0], dict):
                        choice = choices[0]
                        if choice.get("finish_reason"):
                            finish_reason = str(choice["finish_reason"])
                        part = choice.get("delta")
                        if isinstance(part, dict):
                            reasoning_chars += len(str(part.get("reasoning_content") or ""))
                    if chunk.get("usage"):
                        usage = chunk["usage"]
        except (socket.timeout, TimeoutError):
            # 读超时是暂时性的（网络抖动 / 长上下文慢）：标 retryable，调用方才会重试
            raise LLMError(TIMEOUT_MESSAGE, retryable=True) from None
        finally:
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
        text = "".join(pieces)
        if not text.strip() and (finish_reason == "length" or reasoning_chars):
            raise LLMError(_empty_llm_message(finish_reason, "reasoning" if reasoning_chars else ""))
        return {"text": text, "usage": usage, "finish_reason": finish_reason}

    def _parse_text(self, data, protocol):
        """非流式响应 → (正文, 思考, finish_reason)。"""
        if not isinstance(data, dict):
            return "", "", None
        if protocol == "gemini":
            candidates = data.get("candidates")
            if not isinstance(candidates, list) or not candidates:
                return "", "", None
            first = candidates[0] if isinstance(candidates[0], dict) else {}
            content = first.get("content") if isinstance(first.get("content"), dict) else {}
            text = "".join(str(p.get("text") or "") for p in content.get("parts") or []
                           if isinstance(p, dict))
            reason = str(first.get("finishReason") or "")
            return text, "", ("length" if reason == "MAX_TOKENS" else (reason or None))
        if protocol == "openai-responses":
            pieces = []
            reasoning = ""
            for item in data.get("output") or []:
                if not isinstance(item, dict):
                    continue
                if item.get("type") == "reasoning":
                    reasoning += str(item.get("summary") or "")
                    continue
                for part in item.get("content") or []:
                    if isinstance(part, dict) and part.get("type") in ("output_text", "text"):
                        pieces.append(str(part.get("text") or ""))
            status = str(data.get("status") or "")
            return ("".join(pieces), reasoning,
                    "length" if status == "incomplete" else (status or None))
        if protocol == "anthropic-messages":
            parts = []
            for block in data.get("content") or []:
                if isinstance(block, dict) and block.get("type") == "text":
                    parts.append(str(block.get("text") or ""))
            stop = str(data.get("stop_reason") or "")
            return "".join(parts), "", ("length" if stop == "max_tokens" else (stop or None))
        choices = data.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
        message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
        text = str(message.get("content") or choice.get("text") or "")
        reasoning = str(message.get("reasoning_content") or message.get("reasoning") or "")
        return text, reasoning, str(choice.get("finish_reason") or "") or None

    def chat(self, messages=None, options=None, *, endpoint=None):
        """非流式对话（脚本/测试用）：返回 {"text", "usage"}。"""
        opts = dict(options or {})
        msgs = messages if messages is not None else (opts.get("messages") or [])
        endpoint = endpoint if endpoint is not None else self.request_config()
        payload = self._payload(opts, msgs, False, endpoint)
        response = self._open(payload, opts.get("timeoutMs") or DEFAULT_TIMEOUT_MS, endpoint=endpoint)
        try:
            raw = response.read()
        except (socket.timeout, TimeoutError):
            # 读超时是暂时性的（网络抖动 / 长上下文慢）：标 retryable，调用方才会重试
            raise LLMError(TIMEOUT_MESSAGE, retryable=True) from None
        finally:
            try:
                response.close()
            except Exception:  # noqa: BLE001
                pass
        text = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
        try:
            data = json.loads(text)
        except ValueError:
            raise LLMError("模型接口返回的内容不是 JSON：" + text[:200]) from None
        content, reasoning, finish_reason = self._parse_text(data, endpoint["protocol"])
        body = str(content)
        # 思考型模型把「思考」放在 reasoning_content：正文可能为空，但思考不是回答，
        # 不能拿来顶替；这里只用于给出可诊断的错误。
        if not body.strip() and (finish_reason == "length" or reasoning.strip()):
            raise LLMError(_empty_llm_message(finish_reason, reasoning))
        return {"text": body, "usage": data.get("usage") if isinstance(data, dict) else None,
                "finish_reason": finish_reason}

    def chat_stream(self, on_delta=None, options=None):
        """与文献对话用的别名（Node 的 chatStream 就是 stream）。"""
        return self.stream(on_delta, options)

    def discover_models(self, provider=None):
        """拉某个服务商的可用模型（模型页的「获取可用模型」）。"""
        return models_cfg.discover_models(provider or {})

    def test(self, provider_id=None, model_id=None):
        """保存并测试连接：发一句最短的话，看能否拿到回复。

        可以指定 provider_id / model_id，用来在模型页里单独测某个还没设为当前的服务商。
        """
        try:
            endpoint = self.request_config(provider_id, model_id)
        except LLMError as exc:
            return {"ok": False, "message": str(exc)}
        base_url = endpoint["baseURL"]
        if not base_url or not endpoint["model"]:
            return {"ok": False, "message": "还没有填写接口地址或模型名称"}
        if not LOCAL_URL_RE.match(base_url) and not endpoint["apiKey"]:
            return {"ok": False, "message": "还没有填写 API 密钥"}
        started = time.time()
        try:
            result = self.stream(None, {
                "messages": [
                    {"role": "system", "content": "你是一个测试用的助手，只回复四个字。"},
                    {"role": "user", "content": "请回复：连接正常"},
                ],
                "timeoutMs": 30000,
                # 连通性测试只要一句回复：不限制输出上限时，推理模型会白烧几十秒 tokens
                "maxTokens": 32,
            }, endpoint=endpoint)
        except Exception as exc:  # noqa: BLE001 - reflect remote and transport errors in the probe result
            return {"ok": False, "message": str(exc), "ms": int((time.time() - started) * 1000)}
        return {
            "ok": True,
            "message": "连接正常，模型回复：" + str(result.get("text") or "").strip()[:60],
            "ms": int((time.time() - started) * 1000),
            "model": endpoint["model"],
        }


# 分节头：总结/翻译时喂给模型的「资料」段（不是它该输出的内容）
MATERIAL_SECTION = re.compile(r"^={3,}\s*(?:正文节选|全文|论文正文|补充材料)", re.M)
SECTION_HEAD = re.compile(r"^={3,}\s*\S")


def strip_echoed_material(text):
    """去掉模型「把资料原文抄回来」的那一段（正文节选 / 补充材料），保留题录与原文摘要。"""
    s = "" if text is None else str(text)
    if not MATERIAL_SECTION.search(s):
        return s.strip()
    out = []
    skipping = False
    for line in s.split("\n"):
        if MATERIAL_SECTION.search(line):
            skipping = True
            continue
        if skipping and SECTION_HEAD.match(line):
            skipping = False
        if not skipping:
            out.append(line)
    joined = "\n".join(out)
    joined = re.sub(r"\n*…*（中间略）…*\s*$", "", joined)
    joined = re.sub(r"\n{3,}", "\n\n", joined)
    return joined.strip()
