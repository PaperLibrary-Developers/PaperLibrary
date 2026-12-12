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

import json
import os

from paperlib.api.paper_scope import require_paper
from paperlib.assets import paper_pdf_reference
from paperlib.domain import figure_crop, figure_reading
from paperlib.legacy import figures as legacy_figures
from paperlib.legacy import lexicon
from paperlib.util import clamp_int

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

    row = None
    for candidate in store.repo.list_figures():
        if _row_id(candidate) == figure_id:
            row = candidate
            break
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
        for item, row in zip(items, rows):
            item["readingStatus"] = figure_reading.status(ctx.services.db, paper, row)
            try:
                loc = json.loads(row.get("pdf_location") or "{}")
                if isinstance(loc, dict) and loc.get("page"):
                    item["location"] = loc
            except (ValueError, TypeError):
                pass
    ctx.json(200, {"ok": True, "paperId": paper["id"], "figures": items})


def crop(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    try:
        opts, error = _read_options(ctx)
        if error:
            return ctx.fail(400, error)
        if opts.get("action") == "delete":
            with ctx.services.db.paper_writes():
                row, _ = figure_crop.require_manual(ctx.services.db, paper, opts)
                return _delete(ctx, row["id"])
        row = figure_crop.save_crop(ctx.services.db, paper, opts)
        return ctx.json(200, {"ok": True, "figure": figure_item(row, ctx.services.db.data_dir)})
    except FileNotFoundError:
        return ctx.fail(404, "找不到原文 PDF。")
    except ValueError as exc:
        return ctx.fail(400, str(exc))


def reading(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    row = ctx.services.db.repo.get_figure(paper["id"], ctx.params["figure"])
    if not row:
        return ctx.fail(404, "这张图已不存在，请重新选择。")
    try:
        if ctx.method == "POST":
            opts, error = _read_options(ctx)
            if error:
                return ctx.fail(400, error)
            result = figure_reading.generate(ctx.services, paper, row, opts.get("revision"),
                                             question=opts.get("question"), turn=opts.get("turn"),
                                             target=opts.get("target"), refresh=opts.get("refresh"))
            return ctx.json(200, {"ok": True, "reading": result})
        return ctx.json(200, {"ok": True, **figure_reading.preview(ctx.services, paper, row)})
    except FileNotFoundError as exc:
        return ctx.fail(404, str(exc))
    except ValueError as exc:
        return ctx.fail(400, str(exc))
    except Exception as exc:
        return ctx.fail(502, "解读失败：" + str(exc))


def _read_options(ctx):
    body = ctx.read_json()
    if not isinstance(body, dict):
        return None, "请求体必须是 JSON 对象"
    return body, ""


def extract_figures(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    try:
        body, error = _read_options(ctx)
    except ValueError as exc:
        return ctx.fail(400, str(exc))
    if error:
        return ctx.fail(400, error)

    services = ctx.services
    store = services.db
    paper_id = paper.get("id")
    force = bool(body.get("force"))
    data_dir = store.data_dir

    existing = store.repo.list_figures(paper_id) or []
    if existing and not force:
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
    return _delete(ctx, figure_id)


def _delete(ctx, figure_id):
    store = ctx.services.db
    row = store.repo.delete_figure(figure_id)
    if row is None:
        return ctx.fail(404, "图表不存在")

    # 图片文件只在没有任何其它图表记录引用时才删：既有记录可能共用同一张图，
    # 也不能把从 PDF 重新提取时还要复用的原图误删。
    image_path = str(row.get("image_path") or "")
    abs_path = legacy_figures.resolve_image_path(store.data_dir, image_path)
    if abs_path:
        target = os.path.normcase(os.path.abspath(abs_path))
        in_use = False
        for other in store.repo.list_figures():
            other_abs = legacy_figures.resolve_image_path(
                store.data_dir, str(other.get("image_path") or ""))
            if other_abs and os.path.normcase(os.path.abspath(other_abs)) == target:
                in_use = True
                break
        if not in_use:
            try:
                os.unlink(abs_path)
            except OSError:
                pass  # 文件删不掉不影响记录已删除的结果
    return ctx.json(200, {"ok": True, "deletedId": figure_id})
