"""图表端点（合并后新增，PaperLibrary 能力）。

  GET  /api/figures                      图表画廊（q / paperId / type / page / pageSize）
  GET  /api/figures/:id/image            图表图片流（Range/ETag，复用 ctx.send_file）
  DELETE /api/figures/:id                删除画廊里的一条图表记录
  GET  /api/papers/:id/figures           某篇文献的图表
  POST /api/papers/:id/figures/extract   从 PDF 重新提取（PyMuPDF 渲染 + 图注 bbox 匹配）

移植自 PaperLibrary/app/parser.py（extract_figures）+ figure_anchor.py（图注锚定）；
提取与匹配算法在 paperlib/legacy/{figures,caption_matcher,figure_anchor}.py。
契约：docs/合并新增端点契约-20261107.md §1-§4（形状/状态码/错误文案逐字段对齐）。
数据访问一律经 store / store.repo（figures 表），本文件不出现 SQL。
"""
from __future__ import annotations

import os

from paperlib.adapters.llm import LLMError
from paperlib.api.paper_scope import require_paper
from paperlib.assets import paper_pdf_reference
from paperlib.domain import figure_crop, figure_reading
from paperlib.domain.figure_files import cleanup_images
from paperlib.legacy import figures as legacy_figures
from paperlib.legacy import lexicon
from paperlib.util import RequestTooLargeError, clamp_int

DEFAULT_PAGE_SIZE = 48
MAX_PAGE_SIZE = 100


def _row_id(row):
    try:
        return int(row.get("id") or 0)
    except (TypeError, ValueError):
        return 0


def _figure_kind(row):
    """把行归一成 figure/table/scheme/chart 之一（图表类型筛选与展示用）。"""
    declared = str(row.get("figure_type") or "").strip().lower()
    for kind in ("table", "scheme", "chart", "figure"):
        if kind in declared:
            return kind
    caption = str(row.get("caption") or "").strip().lower()
    if caption.startswith("table"):
        return "table"
    if caption.startswith("scheme"):
        return "scheme"
    if caption.startswith("chart"):
        return "chart"
    if caption.startswith(("fig", "图")):
        return "figure"
    return declared or ""


def _has_image(data_dir, image_path):
    return bool(legacy_figures.resolve_image_path(data_dir, image_path))


def figure_item(row, data_dir, paper_title=""):
    """契约 §1 的图表项（paperTitle 由调用方决定是否带）。"""
    image_path = str(row.get("image_path") or "")
    item = {
        "id": _row_id(row),
        "paperId": str(row.get("paper_id") or ""),
        "figIndex": int(row.get("fig_index") or 0),
        "caption": str(row.get("caption") or ""),
        "contextText": str(row.get("context_text") or ""),
        "aiDescription": str(row.get("ai_description") or ""),
        "figureType": str(row.get("figure_type") or ""),
        "aiConclusion": str(row.get("ai_conclusion") or ""),
        "imagePath": image_path,
        "hasImage": _has_image(data_dir, image_path),
    }
    if paper_title != "":
        item["paperTitle"] = paper_title
    return item


def _match_query(row, needle, extra_forms):
    if not needle and not extra_forms:
        return True
    haystack = " ".join(str(row.get(key) or "") for key in
                        ("caption", "context_text", "ai_description",
                         "ai_conclusion", "figure_type")).lower()
    if needle and needle in haystack:
        return True
    for form in extra_forms:
        if form and form.lower() in haystack:
            return True
    return False


def list_figures(ctx):
    services = ctx.services
    store = services.db
    data_dir = store.data_dir
    q = str(ctx.query("q") or "").strip()
    paper_id = str(ctx.query("paperId") or "").strip()
    kind = str(ctx.query("type") or "").strip().lower()
    page = clamp_int(ctx.query("page"), 1, 100000, 1)
    page_size = clamp_int(ctx.query("pageSize"), 1, MAX_PAGE_SIZE, DEFAULT_PAGE_SIZE)

    titles = {p.get("id"): str(p.get("title") or "") for p in store.list_papers()}
    rows = store.repo.list_figures(paper_id or None)
    needle = q.lower()
    extra_forms = []
    if q:
        for form in lexicon.english_forms(q):
            if form and form.lower() not in extra_forms:
                extra_forms.append(form.lower())

    filtered = []
    for row in rows:
        if paper_id and str(row.get("paper_id")) != paper_id:
            continue
        if kind:
            declared = str(row.get("figure_type") or "").lower()
            if kind not in declared and _figure_kind(row) != kind:
                continue
        if not _match_query(row, needle, extra_forms):
            continue
        filtered.append(row)

    total = len(filtered)
    start = (page - 1) * page_size
    window = filtered[start:start + page_size]
    items = [figure_item(row, data_dir, titles.get(row.get("paper_id"), "")) for row in window]
    page_count = (total + page_size - 1) // page_size if total else 1
    ctx.json(200, {
        "ok": True,
        "items": items,
        "total": total,
        "page": page,
        "pageSize": page_size,
        "pageCount": page_count,
    })


def figure_image(ctx):
    services = ctx.services
    store = services.db
    try:
        figure_id = int(str((ctx.params or {}).get("id") or "").strip())
    except (TypeError, ValueError):
        return ctx.fail(404, "图表不存在")

    if not 1 <= figure_id < 2 ** 63:
        return ctx.fail(404, "图表不存在")
    row = store.repo.get_figure_by_id(figure_id)
    if row is None:
        return ctx.fail(404, "图表不存在")

    abs_path = legacy_figures.resolve_image_path(store.data_dir, row.get("image_path"))
    if not abs_path:
        return ctx.fail(404, "图表文件不存在")
    cache = "no-cache" if row.get("figure_type") == "manual" else "public, max-age=86400"
    return ctx.send_file(abs_path, cache=cache)


def paper_figures(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    data_dir = ctx.services.db.data_dir
    rows = ctx.services.db.repo.list_figures(paper.get("id")) or []
    items = [figure_item(row, data_dir) for row in rows]
    if ctx.query("workspace") == "1":
        statuses = figure_reading.statuses(ctx.services.db, paper, rows)
        for item, row, status in zip(items, rows, statuses):
            item["readingStatus"] = status
            loc = figure_reading.load_location(row.get("pdf_location"))
            if loc.get("page"):
                item["location"] = loc
    ctx.json(200, {"ok": True, "paperId": paper["id"], "figures": items})


def crop(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    opts = _read_options(ctx)
    if opts is None:
        return
    try:
        if opts.get("action") == "delete":
            return _delete(ctx, opts.get("id"), paper=paper, opts=opts)
        row = figure_crop.save_crop(ctx.services.db, paper, opts)
    except figure_crop.CropConflict as exc:
        return ctx.fail(409, str(exc))
    except FileNotFoundError:
        return ctx.fail(404, "找不到原文 PDF。")
    except ValueError as exc:
        return ctx.fail(400, str(exc))
    return ctx.json(200, {"ok": True, "figure": figure_item(row, ctx.services.db.data_dir)})


def reading(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    raw = ctx.params["figure"]
    if not (raw.isascii() and raw.isdecimal() and len(raw) <= 18 and int(raw) > 0):
        return ctx.fail(404, "图表不存在")
    row = ctx.services.db.repo.get_figure(paper["id"], int(raw))
    if not row:
        return ctx.fail(404, "这张图已不存在，请重新选择。")
    opts = _read_options(ctx) if ctx.method == "POST" else None
    if ctx.method == "POST" and opts is None:
        return
    try:
        if opts is not None:
            result = figure_reading.generate(ctx.services, paper, row, opts.get("revision"),
                                             question=opts.get("question"), turn=opts.get("turn"),
                                             target=opts.get("target"), refresh=opts.get("refresh"))
            payload = {"reading": result}
        else:
            payload = figure_reading.preview(ctx.services, paper, row)
    except FileNotFoundError as exc:
        return ctx.fail(404, str(exc))
    except ValueError as exc:
        return ctx.fail(400, str(exc))
    except LLMError as exc:
        return ctx.fail(502, "解读失败：" + str(exc))
    return ctx.json(200, {"ok": True, **payload})


def _read_options(ctx):
    try:
        body = ctx.read_json(limit=1024 * 1024)
    except (ValueError, RecursionError) as exc:
        ctx.fail(413 if isinstance(exc, RequestTooLargeError) else 400, str(exc))
        return None
    if not isinstance(body, dict):
        ctx.fail(400, "请求体必须是 JSON 对象")
        return None
    return body


def extract_figures(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    body = _read_options(ctx)
    if body is None:
        return

    services = ctx.services
    store = services.db
    paper_id = paper.get("id")
    force = bool(body.get("force"))
    data_dir = store.data_dir

    existing = store.repo.list_figures(paper_id) or []
    if not force and any(row.get("figure_type") != "manual" for row in existing):
        items = [figure_item(row, data_dir) for row in existing]
        return ctx.json(200, {"ok": True, "extracted": len(items), "figures": items})

    pdf_file = paper_pdf_reference(paper)
    if not pdf_file:
        return ctx.fail(400, "这条文献没有关联 PDF")
    abs_pdf = store.original_pdf_path(paper)
    if not abs_pdf or not os.path.isfile(abs_pdf):
        return ctx.fail(400, "PDF 文件不存在：" + pdf_file)

    try:
        saved = services.extract_paper_figures(paper, force=force)
    except Exception as exc:  # noqa: BLE001 - 契约 §4：提取失败 500 且带原因
        return ctx.fail(500, "图表提取失败：" + (str(exc) or type(exc).__name__))

    items = [figure_item(row, data_dir) for row in saved]
    ctx.json(200, {"ok": True, "extracted": len(items), "figures": items})


def delete_figure(ctx):
    """DELETE /api/figures/:id —— 只删画廊里的一条图表记录，不碰文献与 PDF（契约 §11）。"""
    try:
        figure_id = int(str((ctx.params or {}).get("id") or "").strip())
    except (TypeError, ValueError):
        return ctx.fail(404, "图表不存在")
    if not 1 <= figure_id < 2 ** 63:
        return ctx.fail(404, "图表不存在")
    return _delete(ctx, figure_id)


def _delete(ctx, figure_id, *, paper=None, opts=None):
    store = ctx.services.db
    with store.paper_writes():
        if paper is not None:
            figure_crop.require_manual(store, paper, opts)
        row = store.repo.delete_figure(figure_id)
    if row is None:
        return ctx.fail(404, "图表不存在")
    cleanup_images(store, row["paper_id"], [row], explicit=True)
    return ctx.json(200, {"ok": True, "deletedId": figure_id})
