"""Save a local, page-addressable crop without replacing extracted figures."""
from __future__ import annotations

import uuid
from pathlib import Path

import pymupdf

from paperlib.domain.figure_files import cleanup_images
from paperlib.domain.figure_reading import VERSION, file_hash, file_stamp, inputs, load_location
from paperlib.legacy.figures import images_dir, relative_image_path


class CropConflict(ValueError):
    """The editor is based on an older version of this crop."""


def _fields(opts):
    result = {}
    for key, limit in (("name", 150), ("number", 60), ("note", 4000), ("caption", 1000)):
        if "id" in opts and key not in opts:
            continue
        value = opts.get(key, "")
        if not isinstance(value, str) or len(value) > limit:
            raise ValueError("图片信息格式不正确或内容过长。")
        result[key] = value.strip()
    return result


def require_manual(db, paper, opts):
    if type(opts.get("id")) is not int or not 1 <= opts["id"] < 2 ** 63:
        raise ValueError("图片编号无效。")
    row = db.repo.get_figure(paper["id"], opts["id"])
    if not row or row["figure_type"] != "manual":
        raise ValueError("只能编辑当前文献的手动裁图。")
    loc = load_location(row["pdf_location"])
    if loc.get("version", "") != opts.get("version", ""):
        raise CropConflict("图片已在其他窗口修改，请刷新后重试。")
    return row, loc


def _render(stamp, page_no, rect):
    with pymupdf.open(stamp[0]) as doc:
        if page_no > len(doc):
            raise ValueError("页码超出原文范围。")
        page = doc[page_no - 1]
        w, h = page.rect.width, page.rect.height
        clip = pymupdf.Rect(rect[0] * w, rect[1] * h, rect[2] * w, rect[3] * h)
        if clip.is_empty:
            raise ValueError("选区过小，请重新框选。")
        scale = min(3, 2400 / max(clip.width, clip.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, annots=False)
        if min(pix.width, pix.height) < 8:
            raise ValueError("选区过小，请重新框选。")
        return pix


def _prepare_image(db, paper, opts, old):
    page_no, rect = opts.get("page"), opts.get("rect")
    if (type(page_no) is not int or page_no < 1 or not isinstance(rect, list) or len(rect) != 4
            or not all(type(v) in (float, int) and 0 <= v <= 1 for v in rect)
            or rect[2] - rect[0] < .005 or rect[3] - rect[1] < .005):
        raise ValueError("请在同一页内框选有效区域。")
    stamp = file_stamp(db.original_pdf_path(paper))
    if not stamp:
        raise FileNotFoundError("文献没有原文 PDF。")
    digest = file_hash(stamp)
    if old is not None and old.get("pdfHash") != digest:
        raise ValueError("原文已更换，请另存为新图片。")
    if opts.get("pdfHash") and opts["pdfHash"] != digest:
        raise ValueError("原文已变化，无法恢复选区。")
    folder = images_dir(db.data_dir, paper["id"]).resolve()
    if folder.parent != Path(db.data_dir).resolve() / "images":
        raise ValueError("无效的文献目录。")
    pix = _render(stamp, page_no, rect)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("crop_" + uuid.uuid4().hex + ".png")
    location = {"page": page_no, "rect": rect, "y": rect[1], "pdfHash": digest}
    return stamp, location, path, pix


def save_crop(db, paper, opts):
    pid = paper["id"]
    fields = _fields(opts)
    row, old = require_manual(db, paper, opts) if "id" in opts else (None, None)
    caption = fields.pop("caption", row["caption"] if row else "")
    stamp, location, path = None, {}, None
    if not row or "rect" in opts:
        stamp, location, path, pix = _prepare_image(db, paper, opts, old)

    previous = None
    if row and (path or caption != row["caption"] or
                ("number" in fields and fields["number"] != old.get("number", ""))):
        try:
            previous = inputs(db, paper, row)[0]
        except OSError:
            pass

    # Rollback may unlink only a file exclusively created by this request.
    if path:
        path.touch(exist_ok=False)
    committed = False
    try:
        if path:
            pix.save(str(path))
        with db.paper_writes():
            current = db.find_paper(pid)
            if not current or (stamp and file_stamp(db.original_pdf_path(current)) != stamp):
                raise ValueError("原文已变更，请重新打开。")
            if row:
                row, old = require_manual(db, current, opts)
                if stamp and old.get("pdfHash") != location["pdfHash"]:
                    raise ValueError("原文已更换，请另存为新图片。")
                if previous and db.repo.get_analysis(pid, VERSION + ":" + previous):
                    location["previousReading"] = previous
                updated = {**old, **location, **fields, "version": uuid.uuid4().hex}
                image_path = relative_image_path(pid, path.name) if path else row["image_path"]
                db.repo.edit_crop(row, caption, updated, image_path)
                committed = True
                result = db.repo.get_figure(pid, row["id"])
            else:
                index = max((r["fig_index"] for r in db.repo.list_figures(pid)), default=0) + 1
                image_path = relative_image_path(pid, path.name)
                location.update(fields, version=uuid.uuid4().hex)
                item = {"figIndex": index, "imagePath": image_path, "figureType": "manual",
                        "caption": caption, "pdfLocation": location}
                db.repo.insert_figures(pid, [item], replace=False)
                committed = True
                result = next(r for r in db.repo.list_figures(pid) if r["image_path"] == image_path)
    finally:
        if path and not committed:
            path.unlink(missing_ok=True)
    if row and path:
        cleanup_images(db, pid, [row])
    return result


def preserve_crops(manual, extracted, digest):
    """Merge a fresh manual-row snapshot with extractions from the same PDF."""
    rows = list(extracted)
    for row in manual:
        location = load_location(row["pdf_location"])
        if digest and location.get("pdfHash") == digest:
            rows.append({"_manualId": row["id"], "figIndex": len(rows) + 1, "imagePath": row["image_path"],
                         "figureType": "manual", "caption": row["caption"],
                         "pdfLocation": location, "createdAt": row["created_at"]})
    return rows
