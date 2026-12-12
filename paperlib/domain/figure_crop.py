"""Save a local, page-addressable crop without replacing extracted figures."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

import pymupdf

from paperlib.domain.figure_reading import file_hash, file_stamp
from paperlib.legacy.figures import images_dir, relative_image_path


def save_crop(db, paper, opts):
    page_no, rect, caption = opts.get("page"), opts.get("rect"), opts.get("caption", "")
    if (type(page_no) is not int or page_no < 1 or not isinstance(rect, list) or len(rect) != 4
            or not all(type(v) in (float, int) and 0 <= v <= 1 for v in rect)
            or rect[2] - rect[0] < .005 or rect[3] - rect[1] < .005):
        raise ValueError("请在同一页内框选有效区域。")
    if not isinstance(caption, str) or len(caption) > 1000:
        raise ValueError("图注最多 1000 字。")
    pid = paper["id"]
    stamp = file_stamp(db.original_pdf_path(paper))
    if not stamp:
        raise FileNotFoundError("文献没有原文 PDF。")
    with pymupdf.open(stamp[0]) as doc:
        if page_no > len(doc):
            raise ValueError("页码超出原文范围。")
        page = doc[page_no - 1]
        w, h = page.rect.width, page.rect.height
        clip = pymupdf.Rect(rect[0] * w, rect[1] * h, rect[2] * w, rect[3] * h)
        scale = min(3, 2400 / max(clip.width, clip.height))
        pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), clip=clip, annots=False)
        if min(pix.width, pix.height) < 8:
            raise ValueError("选区过小，请重新框选。")
    location = {"page": page_no, "rect": rect, "y": rect[1], "pdfHash": file_hash(stamp)}
    folder = images_dir(db.data_dir, pid).resolve()
    if folder.parent != Path(db.data_dir).resolve() / "images":
        raise ValueError("无效的文献目录。")
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ("crop_" + uuid.uuid4().hex + ".png")
    with db.paper_writes():
        if file_stamp(db.original_pdf_path(db.find_paper(pid))) != stamp:
            raise ValueError("原文已变更，请重新打开。")
        rows = db.repo.list_figures(pid)
        index = max((r["fig_index"] for r in rows), default=0) + 1
        item = {"figIndex": index, "imagePath": relative_image_path(pid, path.name),
                "figureType": "manual", "caption": caption.strip(), "pdfLocation": location}
        try:
            pix.save(str(path))
            db.repo.insert_figures(pid, [item], replace=False)
        except Exception:
            path.unlink(missing_ok=True)
            raise
        return next(r for r in db.repo.list_figures(pid) if r["image_path"] == item["imagePath"])


def preserve_crops(db, paper, extracted):
    """A re-extraction may also follow a PDF replacement. Only retain matching crops."""
    manual = [r for r in db.repo.list_figures(paper["id"]) if r["figure_type"] == "manual"]
    if not manual:
        return extracted
    stamp = file_stamp(db.original_pdf_path(paper))
    if not stamp:
        return extracted
    digest = file_hash(stamp)
    rows = list(extracted)
    for row in manual:
        try:
            location = json.loads(row["pdf_location"])
        except (ValueError, TypeError):
            continue
        if isinstance(location, dict) and location.get("pdfHash") == digest:
            rows.append({"figIndex": len(rows) + 1, "imagePath": row["image_path"],
                         "figureType": "manual", "caption": row["caption"],
                         "pdfLocation": location, "createdAt": row["created_at"]})
    return rows
