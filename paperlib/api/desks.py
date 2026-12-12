"""Named reading snapshots live in the library. No copies of papers or PDF files."""
import json
import uuid

from paperlib.util import now_iso

KEY = "workstation.projects.v1"


def _validate(data):
    if not isinstance(data, dict) or data.get("tab") not in ("figures", "deep", "compare"):
        raise ValueError("无效的阅读模式。")
    ids = data.get("ids")
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 8
            or not all(isinstance(i, str) and i and len(i) <= 200 for i in ids)
            or len(set(ids)) != len(ids) or data.get("active") not in ids):
        raise ValueError("请选择 1–8 篇文献。")
    if not isinstance(data.get("template"), str):
        raise ValueError("无效的对比模板。")
    for field in ("views", "selected", "positions", "layouts", "compare"):
        if not isinstance(data.get(field), dict):
            raise ValueError("工作区设置无效。")
    if len(json.dumps(data, ensure_ascii=False)) > 500000:
        raise ValueError("工作区设置过大。")
    return {k: data[k] for k in ("ids", "active", "tab", "template", "views", "selected",
                                 "positions", "layouts", "compare")}


def projects(ctx):
    db = ctx.services.db
    try:
        body = ctx.read_json() if ctx.method == "POST" else None
        if ctx.method == "POST" and not isinstance(body, dict):
            return ctx.fail(400, "无效的工作区操作。")
        with db.paper_writes():
            records = json.loads(db.repo.meta_get(KEY, "[]"))
            if body is not None:
                action = body.get("action")
                previous = next((r for r in records if r["id"] == body.get("id")), None)
                if action not in ("save", "rename", "delete"):
                    return ctx.fail(400, "未知的工作区操作。")
                if not previous and (body.get("id") or action != "save"):
                    return ctx.fail(404, "工作区不存在。")
                if previous and previous["revision"] != body.get("revision"):
                    return ctx.fail(409, "工作区已更新，请刷新后重试。")
                records = [r for r in records if r is not previous]
                if action != "delete":
                    name = body.get("name")
                    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
                        return ctx.fail(400, "名称须为 1–100 字。")
                    if any(r["name"] == name.strip() for r in records):
                        return ctx.fail(409, "已有同名工作区，请换一个名称。")
                    snapshot = previous["snapshot"] if action == "rename" else _validate(body.get("snapshot"))
                    if action == "save" and not all(db.find_paper(i) for i in snapshot["ids"]):
                        return ctx.fail(404, "有文献已被移除，请重新选择。")
                    records.insert(0, {"id": previous["id"] if previous else uuid.uuid4().hex,
                                       "revision": uuid.uuid4().hex, "name": name.strip(),
                                       "updatedAt": now_iso(), "snapshot": snapshot})
                db.repo.meta_set(KEY, json.dumps(records, ensure_ascii=False))
        return ctx.json(200, {"ok": True, "projects": records, "library": db.meta["createdAt"]})
    except ValueError as exc:
        return ctx.fail(400, str(exc))
