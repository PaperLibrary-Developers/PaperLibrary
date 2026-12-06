"""模型服务商与模型目录（多协议）。

大模型页要支持「多个服务商 + 每个服务商多个模型 + 每个模型自己的推理档位」，
这些配置不能继续塞进 settings.json 的扁平字段里（provider/baseURL/model/apiKey
只能描述「当前这一个」）。这里集中处理：

  · 协议的枚举与规整（OpenAI Chat Completions / OpenAI Responses /
    Anthropic Messages / Gemini API）；
  · 服务商、模型的规范化与校验（前端传来的脏数据一律收敛成可落盘的形状）；
  · 预设服务商（一键添加）；
  · 「谁是当前在用的模型」→ 解析成一次调用真正需要的 endpoint 参数；
  · 把 endpoint 回写到 settings 的扁平字段，让历史调用点（总结/问答/翻译）
    继续按 `llm.settings["model"]` 这类写法工作，不用全仓改。

约定：内存中的 apiKey 一律是明文；落盘加密由 adapters/llm.py 统一处理，
public_* 系列函数绝不回传密钥原文，只给 hasKey / keyHint。
"""
from __future__ import annotations

import re
import urllib.error
import urllib.parse
import urllib.request
import json

PROTOCOLS = [
    {"id": "openai-chat", "label": "OpenAI Chat Completions"},
    {"id": "openai-responses", "label": "OpenAI Responses"},
    {"id": "anthropic-messages", "label": "Anthropic Messages"},
    {"id": "gemini", "label": "Gemini API"},
]
PROTOCOL_IDS = {item["id"] for item in PROTOCOLS}

# 推理档位的常见取值：档位名只影响界面排序，真正发给服务商的是「API 参数值」
REASONING_LEVELS = ["off", "minimal", "low", "medium", "high", "max"]

PROVIDER_ID_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
INPUT_TYPES = ("text", "image")

# 开局默认模型：第一次启动、或老配置里只有「默认值」时用它。
# 以前默认 deepseek-chat（64K 上下文 / 8K 输出，纯文本），现在换成 flash：
# 1M 上下文、384K 输出、支持图片。参数按 DeepSeek 官方模型页的数值填。
DEFAULT_MODEL_ID = "deepseek-flash"
DEFAULT_MODEL = "deepseek-flash"
DEFAULT_DEEPSEEK_BASE_URL = "https://api.deepseek.com/v1"
# 出厂默认的档位表：off/low/high/max 四档，档位名直接就是该协议认的参数值。
# 默认「开启推理、用 high」——deepseek-flash 是推理型模型，开局就用它擅长的模式。
DEFAULT_DEEPSEEK_REASONING = {
    "enabled": True,
    "level": "high",
    "levels": [
        {"level": "off", "value": "none"},
        {"level": "low", "value": "low"},
        {"level": "high", "value": "high"},
        {"level": "max", "value": "max"},
    ],
}
DEFAULT_DEEPSEEK_MODEL = {
    "id": "deepseek-flash", "name": "deepseek-flash",
    "contextWindow": 1048576, "maxOutput": 393216,
    "inputTypes": ["text", "image"],
    "reasoning": DEFAULT_DEEPSEEK_REASONING,
}
# 出厂带两个模型：flash（快、便宜，默认选中）与 pro（更强）。参数同 flash，
# 显式的 name 让列表里两个条目不会因为 id 不同却同名而看起来像重复。
DEFAULT_DEEPSEEK_PRO_MODEL = {
    "id": "deepseek-v4-pro", "name": "deepseek-v4-pro",
    "contextWindow": 1048576, "maxOutput": 393216,
    "inputTypes": ["text", "image"],
    "reasoning": DEFAULT_DEEPSEEK_REASONING,
}
DEFAULT_DEEPSEEK_MODELS = [DEFAULT_DEEPSEEK_MODEL, DEFAULT_DEEPSEEK_PRO_MODEL]
# 上一版的默认模型：只在「用户完全没动过默认配置」时替换，不要覆盖用户自己选的模型
LEGACY_DEFAULT_MODELS = {"deepseek-chat"}


def is_default_model_id(model_id):
    """模型名是否就是「出厂默认」（上一版的或这一版的）。"""
    return str(model_id or "").strip() in LEGACY_DEFAULT_MODELS | {DEFAULT_MODEL_ID, ""}


def is_untouched_default(model_id, base_url):
    """配置是否仍是出厂默认（用户从没改过模型）。

    判据：模型名是默认的其中一个，且地址还是 DeepSeek 官方地址。
    这样升级能自动用上新默认模型，而真正自己选了模型 / 换了地址的人不会被悄悄改掉。
    """
    return (is_default_model_id(model_id)
            and str(base_url or "").strip().rstrip("/") == DEFAULT_DEEPSEEK_BASE_URL)

# 预设服务商：只提供「地址 + 协议 + 一个能跑的默认模型」，密钥仍然要用户自己填。
# models 里的字段与自定义模型同构，添加预设时直接抄过去即可。
PROVIDER_PRESETS = [
    {
        "id": "deepseek", "name": "DeepSeek", "protocol": "openai-chat",
        "baseURL": "https://api.deepseek.com/v1",
        "docs": "https://platform.deepseek.com/api_keys",
        "models": [dict(m) for m in DEFAULT_DEEPSEEK_MODELS],
    },
    {
        "id": "anthropic", "name": "Claude（Anthropic）", "protocol": "anthropic-messages",
        "baseURL": "https://api.anthropic.com/v1",
        "docs": "https://console.anthropic.com/settings/keys",
        "models": [{"id": "claude-sonnet-4-5", "name": "Claude Sonnet 4.5",
                    "contextWindow": 200000, "maxOutput": 8192,
                    "inputTypes": ["text", "image"]}],
    },
    {
        "id": "openai", "name": "OpenAI", "protocol": "openai-chat",
        "baseURL": "https://api.openai.com/v1",
        "docs": "https://platform.openai.com/api-keys",
        "models": [{"id": "gpt-4o-mini", "name": "gpt-4o-mini",
                    "contextWindow": 128000, "maxOutput": 16384,
                    "inputTypes": ["text", "image"]}],
    },
    {
        "id": "moonshot", "name": "Kimi（月之暗面）", "protocol": "openai-chat",
        "baseURL": "https://api.moonshot.cn/v1",
        "docs": "https://platform.moonshot.cn/console/api-keys",
        "models": [{"id": "moonshot-v1-8k", "name": "moonshot-v1-8k",
                    "contextWindow": 8192, "maxOutput": 4096,
                    "inputTypes": ["text"]}],
    },
    {
        "id": "dashscope", "name": "通义千问（阿里云）", "protocol": "openai-chat",
        "baseURL": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "docs": "https://bailian.console.aliyun.com/",
        "models": [{"id": "qwen-plus", "name": "qwen-plus",
                    "contextWindow": 131072, "maxOutput": 8192,
                    "inputTypes": ["text"]}],
    },
    {
        "id": "gemini", "name": "Gemini（Google）", "protocol": "gemini",
        "baseURL": "https://generativelanguage.googleapis.com/v1beta",
        "docs": "https://aistudio.google.com/app/apikey",
        "models": [{"id": "gemini-2.5-flash", "name": "Gemini 2.5 Flash",
                    "contextWindow": 1048576, "maxOutput": 65536,
                    "inputTypes": ["text", "image"]}],
    },
    {
        "id": "ollama", "name": "本地 Ollama（无需密钥）", "protocol": "openai-chat",
        "baseURL": "http://127.0.0.1:11434/v1",
        "docs": "https://ollama.com/",
        "models": [{"id": "qwen2.5:7b", "name": "qwen2.5:7b",
                    "contextWindow": 32768, "maxOutput": 4096,
                    "inputTypes": ["text"]}],
    },
]
PRESET_BY_ID = {item["id"]: item for item in PROVIDER_PRESETS}


def _text(value, limit=200):
    return str(value if value is not None else "").strip()[:limit]


def _int(value, fallback=0, low=0, high=100_000_000):
    try:
        number = int(float(value))
    except (TypeError, ValueError):
        return fallback
    return max(low, min(high, number))


def default_reasoning(model_id="", protocol="openai-chat"):
    """新建模型时的推理档位：默认关闭，档位值按协议给一份能直接用的样例。"""
    if protocol == "anthropic-messages":
        values = {"off": "0", "low": "2048", "medium": "8192", "high": "16384"}
    elif protocol == "gemini":
        values = {"off": "0", "low": "2048", "medium": "8192", "high": "16384"}
    else:
        values = {"off": "none", "low": "low", "medium": "medium", "high": "high"}
    return {
        "enabled": False,
        # level：这个模型「当前选中」的档位，跟着模型记，切换模型不会互相覆盖
        "level": "high",
        "levels": [{"level": name, "value": values[name]} for name in ("off", "low", "medium", "high")],
    }


def normalize_reasoning(raw, model_id="", protocol="openai-chat"):
    """推理配置的规范化：档位表去重、当前档位必须落在档位表里。"""
    if not isinstance(raw, dict):
        raw = default_reasoning(model_id, protocol)
    levels = []
    seen = set()
    for item in raw.get("levels") or []:
        if not isinstance(item, dict):
            continue
        level = _text(item.get("level"), 24).lower()
        if not level or level in seen:
            continue
        seen.add(level)
        levels.append({"level": level, "value": _text(item.get("value"), 64)})
    if not levels:
        levels = default_reasoning(model_id, protocol)["levels"]
    names = {item["level"] for item in levels}
    level = _text(raw.get("level"), 24).lower()
    if level not in names:
        # 没指定 / 指向已删除的档位：退到排序里最高的、不是 off 的那一档
        level = next((name for name in ("max", "high", "medium", "low", "minimal") if name in names), "off")
        if level not in names:
            level = levels[0]["level"]
    return {"enabled": bool(raw.get("enabled")), "level": level, "levels": levels}


def normalize_model(raw, protocol="openai-chat"):
    """模型条目的规范化：id 必填，其余给合理默认值。"""
    raw = raw if isinstance(raw, dict) else {}
    model_id = _text(raw.get("id") or raw.get("model"), 120)
    input_types = raw.get("inputTypes")
    if not isinstance(input_types, list):
        input_types = ["text"] + (["image"] if raw.get("vision") else [])
    input_types = [t for t in INPUT_TYPES if t in {str(x).lower() for x in input_types}]
    return {
        "id": model_id,
        "name": _text(raw.get("name") or model_id, 120) or model_id,
        "contextWindow": _int(raw.get("contextWindow"), 0, 0, 50_000_000),
        "maxOutput": _int(raw.get("maxOutput") or raw.get("maxTokens"), 0, 0, 5_000_000),
        "inputTypes": input_types or ["text"],
        "reasoning": normalize_reasoning(raw.get("reasoning"), model_id, protocol),
    }


def normalize_provider(raw, index=0):
    """服务商规范化。apiKey 传空串表示「不改」，由上层决定是否覆盖。"""
    raw = raw if isinstance(raw, dict) else {}
    pid = _text(raw.get("id"), 64).lower()
    if not PROVIDER_ID_RE.match(pid or ""):
        pid = _text(raw.get("id"), 64).lower().replace(" ", "-")
    if not PROVIDER_ID_RE.match(pid or ""):
        pid = "provider-%d" % (index + 1)
    protocol = _text(raw.get("protocol"), 32)
    if protocol not in PROTOCOL_IDS:
        protocol = "openai-chat"
    models = []
    seen = set()
    for item in raw.get("models") or []:
        model = normalize_model(item, protocol)
        if not model["id"] or model["id"] in seen:
            continue
        seen.add(model["id"])
        models.append(model)
    return {
        "id": pid,
        "name": _text(raw.get("name") or pid, 80) or pid,
        "preset": _text(raw.get("preset"), 32),
        "protocol": protocol,
        "baseURL": _text(raw.get("baseURL"), 500),
        "apiKey": str(raw.get("apiKey") or ""),
        "docs": _text(raw.get("docs"), 500),
        "models": models,
    }


def preset_provider(preset_id, existing_ids=()):
    """把预设转成一个可编辑的服务商条目（id 冲突时加后缀）。"""
    preset = PRESET_BY_ID.get(str(preset_id or ""))
    if not preset:
        return None
    pid = preset["id"]
    if pid in set(existing_ids):
        suffix = 2
        while "%s-%d" % (pid, suffix) in set(existing_ids):
            suffix += 1
        pid = "%s-%d" % (pid, suffix)
    return normalize_provider({
        "id": pid,
        "name": preset["name"] if pid == preset["id"] else "%s %d" % (preset["name"], 2),
        "preset": preset["id"],
        "protocol": preset["protocol"],
        "baseURL": preset["baseURL"],
        "docs": preset["docs"],
        # 预设自带推理配置时用它（DeepSeek 预设默认开 high），否则给该协议的通用档位
        "models": [dict(item, reasoning=item.get("reasoning")
                        or default_reasoning(item["id"], preset["protocol"]))
                   for item in preset["models"]],
    })


def mask_key(key):
    key = str(key or "")
    return (key[:4] + "…" + key[-4:]) if key else ""


def public_provider(provider):
    """给前端的服务商：密钥打码，只回传是否已配置。"""
    provider = provider if isinstance(provider, dict) else {}
    key = str(provider.get("apiKey") or "")
    return {
        "id": provider.get("id"),
        "name": provider.get("name"),
        "preset": provider.get("preset") or "",
        "protocol": provider.get("protocol"),
        "baseURL": provider.get("baseURL"),
        "docs": provider.get("docs") or "",
        "models": [dict(model) for model in (provider.get("models") or [])],
        "hasKey": bool(key),
        "keyHint": mask_key(key),
        "isLocal": is_local_url(provider.get("baseURL")),
    }


def is_local_url(url):
    try:
        from urllib.parse import urlsplit
        host = (urlsplit(str(url or "")).hostname or "").lower()
    except ValueError:
        return False
    return host in ("127.0.0.1", "localhost", "::1")


def active_ids(settings):
    active = settings.get("activeModel") if isinstance(settings.get("activeModel"), dict) else {}
    return str(active.get("provider") or ""), str(active.get("model") or "")


def find_provider(settings, provider_id):
    for provider in settings.get("providers") or []:
        if provider.get("id") == provider_id:
            return provider
    return None


def find_model(provider, model_id):
    for model in (provider or {}).get("models") or []:
        if model.get("id") == model_id:
            return model
    return None


def resolve_endpoint(settings):
    """当前调用要用的 endpoint：协议、地址、密钥、模型名、输出上限、推理配置。

    优先读 providers 注册表；读不到时退回扁平字段（老配置 / 迁移中的状态）。
    """
    pid, mid = active_ids(settings)
    provider = find_provider(settings, pid) if pid else None
    model = find_model(provider, mid) if provider else None
    protocol = str(settings.get("protocol") or "").strip()
    if provider:
        protocol = provider.get("protocol") or protocol or "openai-chat"
    elif str(settings.get("provider") or "").strip().lower() == "anthropic":
        protocol = "anthropic-messages"
    if protocol not in PROTOCOL_IDS:
        protocol = "openai-chat"
    return {
        "providerId": provider.get("id") if provider else str(settings.get("provider") or ""),
        "providerName": provider.get("name") if provider else str(settings.get("provider") or ""),
        "protocol": protocol,
        # 扁平字段始终镜像「当前模型所属服务商」（apply_active / sync_flat 维护），
        # 调用侧以它为准：老接口直接改 settings["baseURL"/"apiKey"/"model"] 也能立刻生效。
        "baseURL": str(settings.get("baseURL") or ""),
        "apiKey": str(settings.get("apiKey") or ""),
        "model": str(settings.get("model") or ""),
        "modelName": str((model or {}).get("name") or settings.get("model") or ""),
        "maxOutput": int((model or {}).get("maxOutput") or 0),
        "inputTypes": list((model or {}).get("inputTypes") or ["text"]),
        "reasoning": (model or {}).get("reasoning") or {"enabled": False, "levels": []},
    }


def current_reasoning_level(settings):
    """当前模型记住的推理档位（没有模型时返回 off）。"""
    reasoning = (resolve_endpoint(settings).get("reasoning") or {})
    return str(reasoning.get("level") or "off")


def reasoning_param(reasoning, level=None):
    """当前模型的推理档位 → (enabled, value)。

    enabled=False 表示这次不带推理参数（模型没开推理、或档位就是 off）。
    level 缺省时用「这个模型自己记住的档位」（reasoning.level）——每个模型各记各的，
    切换模型不会把别人的档位带过来。显式传 level 时按传入的走（翻译的独立开关用它）。
    """
    if not reasoning.get("enabled"):
        return False, ""
    levels = [item for item in reasoning.get("levels") or [] if item.get("value") != ""]
    if not levels:
        return False, ""
    wanted = str(level or reasoning.get("level") or "high").lower()
    by_name = {str(item.get("level") or "").lower(): item for item in levels}
    picked = by_name.get(wanted)
    if picked is None:
        order = ["max", "high", "medium", "low", "minimal"]
        for name in order:
            if name in by_name:
                picked = by_name[name]
                break
    if picked is None or str(picked.get("level") or "").lower() == "off":
        return False, ""
    return True, str(picked.get("value") or "")


def model_reasoning_ready(model):
    """模型是否真的能推理：开了开关，且当前档位不是 off。"""
    reasoning = (model or {}).get("reasoning") or {}
    if not reasoning.get("enabled"):
        return False
    level = str(reasoning.get("level") or "").lower()
    if level == "off":
        return False
    return any(str(item.get("level") or "").lower() == level and item.get("value") != ""
               for item in reasoning.get("levels") or [])


def sync_flat(settings):
    """把当前模型回写到扁平字段，历史调用点（settings["model"] 等）继续可用。"""
    endpoint = resolve_endpoint(settings)
    settings["protocol"] = endpoint["protocol"]
    if endpoint["providerId"]:
        settings["provider"] = endpoint["providerId"]
    if endpoint["baseURL"]:
        settings["baseURL"] = endpoint["baseURL"]
    provider = find_provider(settings, endpoint["providerId"])
    if provider is not None:
        # 密钥跟着「当前服务商」走：切模型时扁平密钥同步过去，避免拿旧服务商的密钥发请求
        settings["apiKey"] = str(provider.get("apiKey") or "")
    if endpoint["model"]:
        settings["model"] = endpoint["model"]
    if endpoint["maxOutput"]:
        settings["maxTokens"] = endpoint["maxOutput"]
    return settings


def apply_active(settings, provider_id, model_id):
    """切换当前模型：校验存在性，然后把扁平字段整体切过去。"""
    provider = find_provider(settings, provider_id)
    if not provider:
        raise ValueError("找不到这个模型服务商：" + str(provider_id or ""))
    model = find_model(provider, model_id)
    if not model:
        raise ValueError("这个服务商下没有该模型：" + str(model_id or ""))
    settings["activeModel"] = {"provider": provider["id"], "model": model["id"]}
    settings["provider"] = provider["id"]
    settings["protocol"] = provider.get("protocol") or "openai-chat"
    if provider.get("baseURL"):
        settings["baseURL"] = provider["baseURL"]
    settings["apiKey"] = str(provider.get("apiKey") or "")
    settings["model"] = model["id"]
    if model.get("maxOutput"):
        settings["maxTokens"] = model["maxOutput"]
    return settings


def provider_from_legacy(settings):
    """老配置（只有扁平字段）→ 一个服务商条目，保证升级后列表里能看到当前模型。"""
    base_url = str(settings.get("baseURL") or "").strip()
    model_id = str(settings.get("model") or "").strip()
    if not base_url and not model_id:
        return None
    pid = str(settings.get("provider") or "default").strip().lower() or "default"
    preset = PRESET_BY_ID.get(pid)
    protocol = "anthropic-messages" if pid == "anthropic" else (preset["protocol"] if preset else "openai-chat")
    # 上一版的出厂默认 —— 说明用户从没选过模型，直接升级成新默认（参数一起换掉），
    # 而不是把 deepseek-chat 原样搬过来。用户自己配过的模型一律保留。
    if is_untouched_default(model_id, base_url):
        return normalize_provider({
            "id": pid if PROVIDER_ID_RE.match(pid) else "deepseek",
            "name": preset["name"] if preset else "DeepSeek",
            "preset": pid if preset else "deepseek",
            "protocol": preset["protocol"] if preset else "openai-chat",
            "baseURL": base_url,
            "apiKey": str(settings.get("apiKey") or ""),
            "docs": preset["docs"] if preset else "",
            "models": [dict(m) for m in DEFAULT_DEEPSEEK_MODELS],
        })
    return normalize_provider({
        "id": pid if PROVIDER_ID_RE.match(pid) else "default",
        "name": preset["name"] if preset else (pid or "默认服务商"),
        "preset": pid if preset else "",
        "protocol": protocol,
        "baseURL": base_url,
        "apiKey": str(settings.get("apiKey") or ""),
        "docs": preset["docs"] if preset else "",
        "models": [{
            "id": model_id or "default",
            "name": model_id or "默认模型",
            "maxOutput": settings.get("maxTokens") or 0,
            "inputTypes": ["text"],
            "reasoning": default_reasoning(model_id, protocol),
        }],
    })


# ---------- 模型目录：从服务商 API 拉可用模型 ----------

def _http_json(url, headers, timeout=20, data=None):
    scheme = urllib.parse.urllib.parse.urlsplit(str(url or "")).scheme.lower()
    if scheme not in ("http", "https"):
        raise ValueError("接口地址必须以 http:// 或 https:// 开头：" + str(url or "")[:80])
    request = urllib.request.Request(url, headers=headers, method="POST" if data else "GET", data=data)
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read().decode("utf-8", "replace")
    return json.loads(raw) if raw.strip() else {}


def discover_models(provider):
    """拉取服务商可用模型（只用于「获取可用模型」按钮，失败抛 LLMError 文案）。"""
    protocol = provider.get("protocol")
    base = str(provider.get("baseURL") or "").rstrip("/")
    key = str(provider.get("apiKey") or "")
    headers = {}
    if protocol in ("openai-chat", "openai-responses"):
        url = base + "/models"
        if key:
            headers["Authorization"] = "Bearer " + key
    elif protocol == "anthropic-messages":
        url = base + "/models?limit=100"
        headers["anthropic-version"] = "2023-06-01"
        if key:
            headers["x-api-key"] = key
    elif protocol == "gemini":
        url = base + "/models?pageSize=200"
        if key:
            headers["x-goog-api-key"] = key
    else:
        raise ValueError("不支持的协议：" + str(protocol))
    try:
        data = _http_json(url, headers)
    except urllib.error.HTTPError as exc:
        raise ValueError("获取模型目录失败（HTTP %d）：%s" % (exc.code, exc.read()[:200].decode("utf-8", "replace"))) from None
    except urllib.error.URLError as exc:
        raise ValueError("连不上服务商：" + str(getattr(exc, "reason", exc))) from None
    except ValueError:
        raise ValueError("服务商返回的不是 JSON，无法解析模型目录") from None
    items = []
    if isinstance(data, dict) and isinstance(data.get("data"), list):
        items = data["data"]
    elif isinstance(data, dict) and isinstance(data.get("models"), list):
        items = data["models"]
    out = []
    for item in items:
        if not isinstance(item, dict):
            continue
        mid = str(item.get("id") or item.get("name") or "").strip()
        if not mid:
            continue
        if mid.startswith("models/"):
            mid = mid[len("models/"):]
        out.append({
            "id": mid,
            "name": str(item.get("display_name") or item.get("displayName") or mid),
            "contextWindow": _int(item.get("inputTokenLimit") or item.get("context_window"), 0),
            "maxOutput": _int(item.get("outputTokenLimit") or item.get("max_output_tokens"), 0),
        })
    out.sort(key=lambda row: row["id"])
    return out
