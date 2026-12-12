"""Named reading snapshots live in the library. No copies of papers or PDF files."""
import json
import uuid

from paperlib.util import RequestTooLargeError, now_iso

KEY = "workstation.projects.v1"
MAX_PROJECTS = 100


def _validate(data, *, stored=False):
    if not isinstance(data, dict) or data.get("tab") not in ("figures", "deep", "compare"):
        raise ValueError("无效的阅读模式。")
    ids = data.get("ids")
    if (not isinstance(ids, list) or not 1 <= len(ids) <= 8
            or not all(isinstance(i, str) and i and len(i) <= 200 for i in ids)
            or len(set(ids)) != len(ids) or data.get("active") not in ids):
        raise ValueError("请选择 1–8 篇文献。")
    if not isinstance(data.get("template"), str) or (not stored and len(data["template"]) > 80):
        raise ValueError("无效的对比模板。")
    for field in ("views", "selected", "positions", "layouts", "compare"):
        if not isinstance(data.get(field), dict):
            raise ValueError("工作区设置无效。")
    for field in ("views", "layouts"):
        if not all(isinstance(value, dict) for value in data[field].values()):
            raise ValueError("工作区视图无效。")
    for options in data["compare"].values():
        if (not isinstance(options, dict) or not isinstance(options.get("widths"), dict)
                or not isinstance(options.get("hidden"), list)
                or not isinstance(options.get("exclude"), list)):
            raise ValueError("工作区对比设置无效。")
    if len(json.dumps(data, ensure_ascii=False)) > 500000:
        raise ValueError("工作区设置过大。")
    return {k: data[k] for k in ("ids", "active", "tab", "template", "views", "selected",
                                 "positions", "layouts", "compare")}


def _load(db):
    """Read valid entries independently, but never persist a partial recovery."""
    raw = db.repo.meta_get(KEY, "[]")
    try:
        items = json.loads(raw)
    except (TypeError, ValueError, RecursionError):
        return [], True
    if not isinstance(items, list):
        return [], True
    records = []
    seen = set()
    for item in items:
        if not isinstance(item, dict) or not all(
                isinstance(item.get(k), str) and item[k].strip()
                for k in ("id", "name", "revision", "updatedAt")):
            continue
        if item["id"] in seen:
            continue
        try:
            _validate(item.get("snapshot"), stored=True)
            # Browser JSON.parse and UTF-8 responses require finite numbers and valid Unicode.
            json.dumps(item, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (ValueError, RecursionError):
            continue
        seen.add(item["id"])
        records.append(item)
    return records, len(records) != len(items)


def _change(db, body):
    records, damaged = _load(db)
    if damaged:
        return 409, "工作区数据损坏，已暂停写入，请检查文献库。"
    action = body.get("action")
    previous = next((r for r in records if r["id"] == body.get("id")), None)
    if action not in ("save", "rename", "delete"):
        return 400, "未知的工作区操作。"
    if not previous and (body.get("id") or action != "save"):
        return 404, "工作区不存在。"
    if previous and previous["revision"] != body.get("revision"):
        return 409, "工作区已更新，请刷新后重试。"
    if not previous and len(records) >= MAX_PROJECTS:
        return 409, f"最多可保存 {MAX_PROJECTS} 个工作区。"
    records = [r for r in records if r is not previous]
    if action != "delete":
        name = body.get("name")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 100:
            return 400, "名称须为 1–100 字。"
        if any(r["name"] == name.strip() for r in records):
            return 409, "已有同名工作区，请换一个名称。"
        snapshot = previous["snapshot"] if action == "rename" else _validate(body.get("snapshot"))
        if action == "save" and not all(db.find_paper(i) for i in snapshot["ids"]):
            return 404, "有文献已被移除，请重新选择。"
        records.insert(0, {"id": previous["id"] if previous else uuid.uuid4().hex,
                           "revision": uuid.uuid4().hex, "name": name.strip(),
                           "updatedAt": now_iso(), "snapshot": snapshot})
    encoded = json.dumps(records, ensure_ascii=False, allow_nan=False)
    encoded.encode("utf-8")
    db.repo.meta_set(KEY, encoded)
    return 200, records


def projects(ctx):
    db = ctx.services.db
    if ctx.method == "POST":
        try:
            body = ctx.read_json(limit=1024 * 1024)
        except (ValueError, RecursionError) as exc:
            return ctx.fail(413 if isinstance(exc, RequestTooLargeError) else 400, str(exc))
        if not isinstance(body, dict):
            return ctx.fail(400, "无效的工作区操作。")
        try:
            with db.paper_writes():
                status, records = _change(db, body)
        except (ValueError, RecursionError) as exc:
            return ctx.fail(400, str(exc))
        if status != 200:
            return ctx.fail(status, records)
    else:
        records, _ = _load(db)
    return ctx.json(200, {"ok": True, "projects": records, "library": db.meta["createdAt"]})
