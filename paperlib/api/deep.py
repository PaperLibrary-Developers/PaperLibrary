"""深度分析端点（合并后新增，PaperLibrary 能力）。

  GET  /api/papers/:id/deep-analysis    取已存结果（没有则 analysis: null）
  POST /api/papers/:id/deep-analysis    运行分析（无 Key 时本地降级，仍 200）

移植自 PaperLibrary/app/deep_analysis.py（字段与五维评分，见 paperlib/legacy/deep_analysis.py）。
契约：docs/合并新增端点契约-20261107.md §7-§8。
落库走 store.repo.get_analysis / save_analysis（analysis 表，kind = "deep"）。
"""
from __future__ import annotations

from concurrent.futures import Future
from threading import Lock

from paperlib.api.paper_scope import require_paper
from paperlib.legacy import deep_analysis
from paperlib.domain import workstation
from paperlib.domain.figure_reading import with_saved_readings

KIND = "deep"
_pending = {}
_pending_lock = Lock()


def get_analysis(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    payload = ctx.services.db.repo.get_analysis(paper.get("id"), KIND)
    if ctx.query("workspace") == "1":
        return ctx.json(200, {"ok": True, **workstation.deep_preview(ctx.services.db, paper, payload)})
    ctx.json(200, {"ok": True, "analysis": payload})


def run_analysis(ctx):
    paper = require_paper(ctx)
    if not paper:
        return
    try:
        body = ctx.read_json()
    except ValueError as exc:
        return ctx.fail(400, str(exc))
    if not isinstance(body, dict):
        return ctx.fail(400, "请求体必须是 JSON 对象")

    services = ctx.services
    store = services.db
    paper_id = paper.get("id")
    force = bool(body.get("force"))

    if not force:
        cached = store.repo.get_analysis(paper_id, KIND)
        if cached:
            return ctx.json(200, {"ok": True, "analysis": cached, "saved": True})

    # 同一库的同篇文献只有一个进行中的任务，强制重跑也复用尚未完成的请求。
    key = (store.data_dir.resolve(), paper_id)
    with _pending_lock:
        future = _pending.get(key)
        owner = future is None
        if owner:
            future = _pending[key] = Future()
    if owner:
        try:
            future.set_result(_analyze(services, paper, force, body.get("workspace") is True))
        except BaseException as exc:
            future.set_exception(exc)
            raise
        finally:
            with _pending_lock:
                del _pending[key]
    result = future.result()
    if result is None:
        return ctx.fail(404, "文献已被移除")
    return ctx.json(200, result)


def _analyze(services, paper, force, workspace):
    store = services.db
    paper_id = paper["id"]
    # 首次查询和注册任务之间，另一轮分析可能已经保存并退出。
    if not force:
        cached = store.repo.get_analysis(paper_id, KIND)
        if cached:
            return {"ok": True, "analysis": cached, "saved": True}

    figures = store.repo.list_figures(paper_id) or []
    try:
        full_text = store.get_text(paper_id) or ""
    except Exception:  # noqa: BLE001
        full_text = ""

    if workspace:
        full_text = workstation.model_text(store, paper, full_text)
    analysis = deep_analysis.run(services, paper, with_saved_readings(store, paper, figures), full_text)
    try:
        with store.paper_writes():
            if not store.find_paper(paper_id):
                return None
            if analysis["model"] == deep_analysis.LOCAL_MODEL:
                previous = store.repo.get_analysis(paper_id, KIND)
                if previous and previous.get("model") != deep_analysis.LOCAL_MODEL:
                    return {"ok": True, "analysis": previous, "saved": True,
                            "warning": "本次未获得模型分析，已保留原报告。"}
            store.repo.save_analysis(paper_id, KIND, analysis)
    except Exception as exc:  # noqa: BLE001 - 落库失败仍返回结果（前端能看）
        print("[deep] 分析结果落库失败：%s" % exc)
        return {"ok": True, "analysis": analysis, "saved": False}
    return {"ok": True, "analysis": analysis, "saved": True}
