"""各版本更新说明（GitHub Release 正文）的拉取、结构化与缓存。

数据源：GitHub Release 的 Atom feed `<repo>/releases.atom`。
- 不调用 api.github.com：匿名额度只有 60 次/小时（见 RELEASING §1），atom 由网页 CDN 提供，
  不消耗 API 额度，也不需要 token；
- 每个 `<entry>` 的 `<content>` 就是该版本 Release 正文渲染后的 HTML（标题/列表都在里面）。

安全约束：
- 只用 stdlib HTMLParser 提取纯文本，第三方 HTML 绝不进入前端（公告只渲染 textContent）；
- 只允许 https + 允许主机（与更新清单同一份白名单，复用 fetch 的重定向链校验）；
- 响应体上限 1 MB、超时 6 秒；首次失败后 30 分钟内不再重试；任何失败都降级到缓存 /
  内置公告，不阻塞启动。

缓存：`<data>/notice-cache.json` 按 tag 累积（feed 只返回最近 10 条，累积后不会丢历史），
TTL 6 小时；同一进程内命中 TTL 不再请求网络。
"""
from __future__ import annotations

import re
import threading
import time
import xml.etree.ElementTree as ET
from html.parser import HTMLParser
from pathlib import Path

from paperlib.update import fetch as fetch_mod
from paperlib.update import release
from paperlib.util import ensure_dir, read_json, write_json_atomic

ATOM_URL = "https://github.com/%s/releases.atom" % release.REPO
ATOM_NS = "{http://www.w3.org/2005/Atom}"
CACHE_NAME = "notice-cache.json"
CACHE_VERSION = 1
CACHE_TTL_SECONDS = 6 * 3600
MAX_FEED_BYTES = 1024 * 1024
# 首次拉取失败后 30 分钟内不再重试（被墙/断网时不让每次启动都等满超时）
FAIL_BACKOFF_SECONDS = 1800
# 公告是启动路径上的旁支，超时比更新清单更短：正常 1 秒内返回，失败快速降级
ATOM_TIMEOUT_SECONDS = 6.0
MAX_ENTRIES = 50
MAX_BULLETS = 8
MAX_TEXT_CHARS = 600
_TAG_RE = re.compile(r"/releases/tag/([A-Za-z0-9._-]+)/?$")
_VERSION_RE = re.compile(r"^v?(\d+)\.(\d+)(?:\.(\d+))?")
_DATE_AT_START = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_DATE_ANY = re.compile(r"(\d{4}-\d{2}-\d{2})")
_WS_RE = re.compile(r"\s+")


# 进程级失败时间戳：避免每次打开公告都重复等满超时
_last_failure_ts = 0.0
_failure_lock = threading.Lock()


def reset_failure_backoff() -> None:
    """清除更新说明拉取失败退避标记，供手动重试或恢复联网后立即拉取。"""
    global _last_failure_ts
    with _failure_lock:
        _last_failure_ts = 0.0


class NotesError(Exception):
    """更新说明拉取/解析失败；code 便于排查（不直接暴露给公告 UI）。"""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


# ---------- HTML → 纯文本块 ----------

class _BlockParser(HTMLParser):
    """把 Release 正文 HTML 拆成 (kind, text) 块；只留文字，丢掉全部标签与属性。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[tuple[str, str]] = []
        self._buf: list[str] = []
        self._kind: str | None = None
        self._skip = 0

    def _flush(self):
        text = _WS_RE.sub(" ", "".join(self._buf)).strip()
        self._buf = []
        if text:
            self.blocks.append((self._kind or "p", text))
        self._kind = None

    def handle_starttag(self, tag, attrs):  # noqa: D102 - stdlib 回调
        if tag in ("script", "style"):
            self._skip += 1
            return
        if tag in ("h1", "h2", "h3", "h4"):
            self._flush()
            self._kind = "h" + tag[1]
        elif tag == "li":
            self._flush()
            self._kind = "li"
        elif tag == "p":
            self._flush()
            self._kind = "p"
        elif tag in ("br", "div", "tr"):
            if self._buf:
                self._buf.append(" ")

    def handle_endtag(self, tag):  # noqa: D102 - stdlib 回调
        if tag in ("script", "style"):
            self._skip = max(0, self._skip - 1)
            return
        if tag in ("h1", "h2", "h3", "h4", "li", "p"):
            self._flush()

    def handle_data(self, data):  # noqa: D102 - stdlib 回调
        if not self._skip:
            self._buf.append(data)

    def close(self):  # noqa: D102 - stdlib 回调
        super().close()
        self._flush()


def html_to_blocks(html_text: str) -> list[tuple[str, str]]:
    """HTML → [(kind, text)]，kind ∈ h1/h2/h3/li/p；解析器异常时按纯文本兜底。"""
    parser = _BlockParser()
    try:
        parser.feed(str(html_text or ""))
        parser.close()
    except Exception:  # noqa: BLE001 - 第三方 HTML 不可信，绝不能因此 500
        return [("p", _WS_RE.sub(" ", re.sub(r"<[^>]+>", " ", str(html_text or ""))).strip())]
    return [(kind, text) for kind, text in parser.blocks if text]


# ---------- 单条 entry → 公告结构 ----------

def _semver(text: str):
    match = _VERSION_RE.match(str(text or "").strip())
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3) or 0))


def tag_from_entry(entry) -> str:
    """entry 的 tag：优先 link 的 /releases/tag/<tag>，退回 <id> 末段。"""
    for link in entry.findall(ATOM_NS + "link"):
        href = link.get("href") or ""
        match = _TAG_RE.search(href.strip())
        if match:
            return match.group(1)
    raw_id = (entry.findtext(ATOM_NS + "id") or "").strip()
    tail = raw_id.rsplit("/", 1)[-1]
    return tail if _TAG_RE.search("/releases/tag/" + tail) else ""


def _clip(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    value = _WS_RE.sub(" ", str(text or "")).strip()
    if len(value) <= limit:
        return value
    return value[: limit - 1].rstrip() + "…"


def _split_sections(blocks):
    """按 h2 切段；h1 单独返回，h3 作为小标题丢弃（内容仍归当前段）。"""
    heading = ""
    meta: list[str] = []
    sections: list[tuple[str, list[str]]] = []
    current = None
    for kind, text in blocks:
        if kind == "h1":
            heading = text
        elif kind == "h2":
            current = (text, [])
            sections.append(current)
        elif kind == "li":
            if current is None:
                meta.append(text)
            else:
                current[1].append(text)
        elif kind == "p":
            if current is not None:
                current[1].append(text)
    return heading, meta, sections


def _looks_like_highlights(name: str) -> bool:
    return any(word in name for word in ("看点", "亮点", "概要", "摘要", "更新内容", "主要变化"))


def _badge(tag: str) -> str:
    parts = _semver(tag)
    if parts and parts[2] == 0:
        return "重大更新 · v%d.%d" % (parts[0], parts[1])
    return "版本更新 · " + tag if tag else "版本更新"


def _entry_from_xml(entry, fetched_at: str):
    tag = tag_from_entry(entry).strip()
    if not tag:
        return None
    title = _clip(entry.findtext(ATOM_NS + "title") or "", 120)
    updated = (entry.findtext(ATOM_NS + "updated") or "").strip()
    html_text = entry.findtext(ATOM_NS + "content") or ""
    blocks = html_to_blocks(html_text)
    heading, meta, sections = _split_sections(blocks)
    if not title:
        title = heading or tag

    date = ""
    compare = ""
    for line in meta:
        if not date:
            match = _DATE_AT_START.match(line) or _DATE_ANY.search(line)
            if match:
                date = match.group(1)
        if "对比版本" in line and not compare:
            compare = line.split("：", 1)[-1].split(":", 1)[-1].strip()
    if not date:
        date = (updated or fetched_at or "")[:10]

    bullets: list[str] = []
    for name, items in sections:
        if _looks_like_highlights(name):
            bullets = [_clip(item) for item in items if item]
            break
    if not bullets:
        bullets = [_clip(item) for item in (sections[0][1] if sections else meta) if item]
        bullets = bullets[:MAX_BULLETS]
    else:
        bullets = bullets[:MAX_BULLETS]

    total = sum(len(items) for _name, items in sections)
    if compare:
        body = "从 %s升级到 %s，本版共 %d 项更新。" % (compare, tag, total) if total else \
            "从 %s升级到 %s。" % (compare, tag)
    elif total:
        body = "本版共 %d 项更新。" % total
    else:
        body = ""

    return {
        "id": tag,
        "tag": tag,
        "version": tag.lstrip("vV"),
        "title": title,
        "badge": _badge(tag),
        "date": date,
        "publishedAt": updated,
        "url": "https://github.com/%s/releases/tag/%s" % (release.REPO, tag),
        "body": body,
        "bullets": bullets,
    }


def parse_feed(raw: bytes, fetched_at: str = "") -> list[dict]:
    """Atom feed 字节 → 公告条目列表（按版本倒序）。结构不对抛 NotesError。"""
    if not raw:
        raise NotesError("empty-feed", "更新说明为空")
    if b"<!DOCTYPE" in raw[:4096].upper():
        raise NotesError("bad-feed", "更新说明包含 DTD，拒绝解析")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise NotesError("bad-feed", "更新说明不是合法 XML：%s" % exc) from exc
    if root.tag != ATOM_NS + "feed":
        raise NotesError("bad-feed", "更新说明不是 Atom feed")
    entries = []
    for node in root.findall(ATOM_NS + "entry"):
        try:
            item = _entry_from_xml(node, fetched_at)
        except Exception:  # noqa: BLE001 - 单条坏了不影响其它版本
            continue
        if item:
            entries.append(item)
    return sort_entries(entries)


def sort_entries(entries) -> list[dict]:
    """按语义化版本倒序；解析不出版本的排后面（保持原顺序）。"""
    indexed = list(enumerate(entries or []))
    indexed.sort(key=lambda pair: (
        0 if _semver(pair[1].get("tag")) else 1,
        tuple(-part for part in (_semver(pair[1].get("tag")) or (0, 0, 0))),
        pair[0],
    ))
    return [item for _idx, item in indexed[:MAX_ENTRIES]]


def merge_entries(cached, fresh) -> list[dict]:
    """按 id 合并：新抓到的为准，旧缓存里 feed 已不再返回的历史版本继续保留。"""
    book: dict[str, dict] = {}
    for item in list(cached or []):
        if isinstance(item, dict) and item.get("id"):
            book[str(item["id"])] = item
    for item in list(fresh or []):
        if isinstance(item, dict) and item.get("id"):
            book[str(item["id"])] = item
    return sort_entries(list(book.values()))


# ---------- 缓存 ----------

def cache_path(data_dir) -> Path:
    return Path(data_dir) / CACHE_NAME


def read_cache(data_dir) -> dict:
    payload = read_json(cache_path(data_dir), {})
    if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
        return {"fetchedAt": "", "fetchedAtTs": 0.0, "entries": []}
    try:
        fetched_ts = float(payload.get("fetchedAtTs") or 0.0)
    except (TypeError, ValueError):
        fetched_ts = 0.0
    entries = [item for item in payload["entries"] if isinstance(item, dict) and item.get("id")]
    return {"fetchedAt": str(payload.get("fetchedAt") or ""),
            "fetchedAtTs": fetched_ts,
            "entries": sort_entries(entries)}


def write_cache(data_dir, fetched_at: str, fetched_ts: float, entries) -> None:
    ensure_dir(Path(data_dir))
    write_json_atomic(cache_path(data_dir), {
        "version": CACHE_VERSION,
        "fetchedAt": fetched_at,
        "fetchedAtTs": fetched_ts,
        "entries": sort_entries(entries),
    })


# ---------- 拉取 ----------

def fetch_atom(url: str = ATOM_URL, timeout: float = ATOM_TIMEOUT_SECONDS) -> bytes:
    """拉取 atom feed；只允许 https + 允许主机，每次重定向都校验。"""
    if not release.allowed_download_url(url):
        raise NotesError("bad-url", "更新说明地址必须是 https + 允许主机：%s" % url)
    try:
        _final, response, status = fetch_mod._open_chain(url, timeout)
    except fetch_mod.FetchError as exc:
        raise NotesError(exc.code, exc.message) from exc
    try:
        if status != 200:
            raise NotesError("network", "更新说明返回 HTTP %d" % status)
        raw = response.read(MAX_FEED_BYTES + 1)
    except NotesError:
        raise
    except OSError as exc:
        raise NotesError("network", "读取更新说明失败：%s" % exc) from exc
    finally:
        try:
            response.close()
        except Exception:  # noqa: BLE001
            pass
    if len(raw) > MAX_FEED_BYTES:
        raise NotesError("too-large", "更新说明超过 %d KB 上限" % (MAX_FEED_BYTES // 1024))
    return raw


def _now_iso(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _result(entries, source: str, fetched_at: str) -> dict:
    items = sort_entries(entries)
    return {
        "ok": bool(items),
        "source": source,
        "fetchedAt": fetched_at,
        "current": items[0] if items else None,
        "history": items,
    }


def load(data_dir, fetch=None, now=None, ttl: float = CACHE_TTL_SECONDS,
         *, force: bool = False, refresh: bool = False) -> dict:
    """读取各版更新说明：TTL 内用缓存，过期则拉取并累积；失败降级缓存。

    force/refresh=True（或 ttl<=0）表示显式手动刷新：跳过缓存 TTL 与 30 分钟失败退避。
    返回固定 5 键：{ok, source, fetchedAt, current, history}；
    source ∈ github / cache / stale-cache / none。
    """
    global _last_failure_ts
    manual = bool(force or refresh or ttl <= 0)
    now_ts = time.time() if now is None else float(now)
    cached = read_cache(data_dir)
    if not manual and cached["entries"] and cached["fetchedAtTs"] and 0 <= now_ts - cached["fetchedAtTs"] < ttl:
        return _result(cached["entries"], "cache", cached["fetchedAt"])
    # 失败退避窗口内不再自动发起网络请求（显式手动刷新除外）
    with _failure_lock:
        if manual:
            _last_failure_ts = 0.0
        in_backoff = (not manual and bool(_last_failure_ts)
                      and 0 <= now_ts - _last_failure_ts < FAIL_BACKOFF_SECONDS)
    if in_backoff:
        if cached["entries"]:
            return _result(cached["entries"], "stale-cache", cached["fetchedAt"])
        return _result([], "none", "")

    fetch_notes = fetch or fetch_atom
    try:
        raw = fetch_notes()
        fresh = parse_feed(raw, _now_iso(now_ts))
    except Exception:  # noqa: BLE001 - 网络/解析失败一律降级，不阻塞公告
        with _failure_lock:
            _last_failure_ts = now_ts
        if cached["entries"]:
            return _result(cached["entries"], "stale-cache", cached["fetchedAt"])
        return _result([], "none", "")
    with _failure_lock:
        _last_failure_ts = 0.0
    merged = merge_entries(cached["entries"], fresh)
    if not merged:
        return _result([], "none", "")
    fetched_at = _now_iso(now_ts)
    try:
        write_cache(data_dir, fetched_at, now_ts, merged)
    except OSError:
        pass  # 缓存写不进去不影响本次返回
    return _result(merged, "github", fetched_at)


def refresh(data_dir, fetch=None, now=None) -> dict:
    """手动刷新各版更新说明：绕过本地缓存 TTL 与 30 分钟失败退避窗口。"""
    return load(data_dir, fetch=fetch, now=now, force=True)
