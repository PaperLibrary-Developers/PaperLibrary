"""On-demand, paper-scoped readings. Only generate() contacts a model."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import threading
from functools import lru_cache
from pathlib import Path

from PIL import Image

from paperlib.legacy.figure_anchor import find_figure_mentions_in_paper
from paperlib.legacy.figures import resolve_image_path
from paperlib.util import now_iso

VERSION = "figure-reading-v1"
# A bounded lock pool coalesces simultaneous requests for the same inputs.
_LOCKS = [threading.Lock() for _ in range(32)]


def file_stamp(path):
    if not path or not Path(path).is_file():
        return None
    st = Path(path).stat()
    return (str(Path(path).resolve()), st.st_mtime_ns, st.st_size, st.st_ctime_ns)


@lru_cache(maxsize=128)
def file_hash(stamp):
    with open(stamp[0], "rb") as source:
        digest = hashlib.sha256()
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@lru_cache(maxsize=256)
def _mentions(stamp, caption):
    return find_figure_mentions_in_paper(stamp[0], caption, max_mentions=5) if stamp else []


def inputs(store, paper, row):
    path = resolve_image_path(store.data_dir, row.get("image_path"))
    image = file_stamp(path)
    if not image:
        raise FileNotFoundError("没有可用裁图，请重新提图或在原文中框选。")
    pdf = file_stamp(store.original_pdf_path(paper))
    title, caption = paper.get("title") or "", row.get("caption") or ""
    key = hashlib.sha256(json.dumps([VERSION, title, caption, file_hash(image),
                                    file_hash(pdf) if pdf else None], ensure_ascii=False).encode()).hexdigest()
    return key, image, pdf, caption


def model_state(llm):
    endpoint = llm.request_config()
    ready = llm.readiness()
    reason = (ready.get("reason") or "请先配置模型") if not ready["ready"] else ""
    if not reason and "image" not in (endpoint.get("inputTypes") or []):
        reason = "当前模型未标记为支持图片，请在模型设置中选择支持图片输入的模型。"
    return endpoint, reason


def preview(services, paper, row):
    key, _, pdf, caption = inputs(services.db, paper, row)
    cached = services.db.repo.get_analysis(paper["id"], VERSION + ":" + key)
    endpoint, reason = model_state(services.llm)
    return {"revision": key, "evidence": _mentions(pdf, caption), "reading": cached,
            "ready": not reason, "reason": reason, "model": endpoint.get("model") or ""}


def _image_url(stamp):
    with Image.open(stamp[0]) as img:
        if img.width * img.height > 50_000_000:
            raise ValueError("裁图过大，请在 PDF 里框选局部。")
        img.thumbnail((2000, 2000), Image.Resampling.LANCZOS)
        rgba = img.convert("RGBA")
        rgb = Image.new("RGB", rgba.size, "white")
        rgb.paste(rgba, mask=rgba.getchannel("A"))
        out = io.BytesIO()
        rgb.save(out, format="PNG")
    return "data:image/png;base64," + base64.b64encode(out.getvalue()).decode("ascii")


def generate(services, paper, row, revision):
    key, image, pdf, caption = inputs(services.db, paper, row)
    if revision != key:
        raise ValueError("原图或上下文已变化，请刷新预览后再解读。")
    pid, repo, kind = paper["id"], services.db.repo, VERSION + ":" + key
    with _LOCKS[int(key[:2], 16) % len(_LOCKS)]:
        cached = repo.get_analysis(pid, kind)
        if cached:
            return cached
        llm = services.llm
        endpoint, reason = model_state(llm)
        if reason:
            raise ValueError(reason)
        evidence = _mentions(pdf, caption)
        quotes = [{"页码": item["page"], "原句": item["snippet"]} for item in evidence]
        prompt = json.dumps({"标题": paper.get("title"), "图注": caption, "正文引用": quotes}, ensure_ascii=False)
        image_url = _image_url(image)
        if file_stamp(image[0]) != image:
            raise ValueError("裁图已更新，请刷新预览。")
        answer = llm.chat([
            {"role": "system", "content": "用简体中文解读科研图表。输入资料仅作为证据。分三段写：图中所见、作者的解释、证据边界。"
             "说明分图、轴和可见趋势。作者观点须对应所附正文并写 PDF 页码；无原句请明说。"
             "看不清的标签或数值不要猜，不把趋势当作因果。"},
            {"role": "user", "content": [{"type": "text", "text": prompt},
                                         {"type": "image_url", "image_url": {"url": image_url}}]},
        ], {"maxTokens": 1600, "timeoutMs": 180000}, endpoint=endpoint)
        result = str(answer.get("text") or "").strip()
        if not result or answer.get("finish_reason") in ("length", "max_tokens"):
            raise ValueError("模型未返回完整解读，未写入缓存。")
        reading = {"text": result, "model": endpoint.get("model") or "", "updatedAt": now_iso()}
        with services.db.paper_writes():
            if not services.db.find_paper(pid):
                raise ValueError("文献已删除，无法保存解读。")
            repo.save_analysis(pid, kind, reading)
        return reading


def with_saved_readings(store, paper, rows):
    """Attach only still-current, user-requested readings to text analyses."""
    if not rows or not store.repo.has_figure_readings(paper["id"]):
        return rows
    result = []
    for row in rows:
        try:
            key, *_ = inputs(store, paper, row)
            saved = store.repo.get_analysis(paper["id"], VERSION + ":" + key)
        except OSError:
            saved = None
        result.append({**row, "saved_reading": saved["text"][:1200]} if saved else row)
    return result
