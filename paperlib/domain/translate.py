"""原文 / 译文切换式翻译任务：状态、产物与编排。

任务目录 data/translations/<paper_id>/
    state.json        状态（idle / running / done / failed / cancelled + 阶段与进度）
    report.json       块级报告（替换数、XObject 兜底数、未译块数）
    region.json       阅读器中尚未关闭或应用的框选重译草稿
    review/           与当前译文 PDF 指纹配对的分块与回填数据
    mineru/           按原文和解析选项指纹保留的 MinerU 原始 ZIP

产物按文献存于 data/article/TranslatedPDF/<paper_id>/。
同一篇文档同时只跑一个任务；取消通过内存标记 + 每页/每块轮询实现。
MinerU 不可用（未配 token、超时、业务错误）时自动降级到 PyMuPDF 自带块。
"""
from __future__ import annotations

import re
import time
from collections import Counter, OrderedDict
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory
from threading import Condition, RLock, Thread
from uuid import uuid4

from paperlib.adapters.llm import DEFAULT_TRANSLATION_CONCURRENCY, valid_translation_concurrency
from paperlib.adapters.pdf_translate import (
    _font_dir,
    apply_text_budgets,
    blocks_from_content_list_v2,
    blocks_from_layout,
    blocks_from_pdf,
    dedupe_hierarchy,
    normalize_mineru_layout,
    prepare_caption_translations,
    read_mineru_result,
    recover_region_captions,
    region_note_anchor,
    relink,
    relocate_by_text,
    render_geometry,
    render_translated,
    repair_sources,
    report_uncovered_captions,
    review_frames,
    selected_source_blocks,
    supplement_mineru_frames,
    translate_blocks,
    uncovered_caption_frames,
)
from paperlib.assets import asset_path, paper_pdf_reference, sha256_file
from paperlib.util import read_json, sanitize_file_name, write_json_atomic

MINERU_CACHE_LIMIT = 3
PROGRESS_CHECKPOINT_SECONDS = 0.5
SOURCE_DIGEST_TTL = 30  # Backstop for filesystems with coarse or preserved timestamps.
OUTPUT_WARNINGS = {
    "stale": "原文已更换，旧译文已保留。请按当前原文重新翻译。",
    "unverified": "无法核对旧译文的原文版本，旧译文已保留。请重新翻译以确认对应关系。",
}
_HASH = re.compile(r"[a-f0-9]{64}")


def _file_stamp(path):
    if path:
        try:
            st = Path(path).stat()
            return (str(path), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)
        except OSError:
            pass
    return None

NON_RETRYABLE_ISSUES = {
    "overlapping_graphic", "missing_native_text_frame", "overlapping_frames", "missing_source",
    "source_concentration_conflict",
}
REGION_FIT_MESSAGES = {
    "overlapping_graphic": "选区与图表或图片重叠，无法安全写回。",
    "overlapping_frames": "选区与其他文本块重叠，无法安全写回。",
    "missing_native_text_frame": "无法核对选区的原文坐标，无法安全写回。",
    "draw_failed": "PDF 无法绘制这段译文，无法安全写回。",
    "no_safe_fit": "新译文无法安全放入原版式。",
    "source_concentration_conflict": "原 PDF 文字层与识别结果的浓度数据不一致，已保留原文。",
    "concentration_mismatch": "模型未能保留原文浓度数值或单位，已保留原文。",
}


class TranslateError(RuntimeError):
    pass


class RegionFitError(TranslateError):
    pass


def translated_pdf_name(paper):
    stem = Path(paper_pdf_reference(paper)).stem
    if not stem:
        stem = sanitize_file_name(paper.get("title") or "", 80) or str(paper.get("id"))
    stem = re.sub(r"^\[Translated\]\s*", "", stem)
    return "[Translated]" + stem + ".pdf"


class TranslationSlots:
    """Share the user limit across jobs and expire each provider's temporary cap."""

    def __init__(self, limit):
        self.limit = limit
        self.active = 0
        self._active_by_scope = Counter()
        self._caps = {}
        self.condition = Condition()

    def _configured_limit(self):
        return max(1, int(self.limit() or 1))

    def _cap(self, scope, now):
        cap, expires = self._caps.get(scope, (None, 0))
        if expires <= now:
            self._caps.pop(scope, None)
            return None
        return cap

    def lower_cap(self, scope, reported_limit, duration):
        with self.condition:
            now = time.monotonic()
            configured = self._configured_limit()
            current = self._cap(scope, now) or configured
            target = reported_limit or max(1, min(configured, current) // 2)
            self._caps[scope] = (min(current, target), now + duration)
            self.condition.notify_all()
            return min(configured, current, target)

    def acquire(self, scope, *, timeout):
        with self.condition:
            def available():
                cap = self._cap(scope, time.monotonic())
                return self.active < self._configured_limit() and (cap is None or self._active_by_scope[scope] < cap)

            if not self.condition.wait_for(available, timeout):
                return False
            self.active += 1
            self._active_by_scope[scope] += 1
            return True

    def release(self, scope):
        with self.condition:
            self.active -= 1
            self._active_by_scope[scope] -= 1
            if not self._active_by_scope[scope]:
                del self._active_by_scope[scope]
            self.condition.notify_all()


class Translator:
    def __init__(self, services):
        self.services = services
        self.root = Path(services.runtime.data_dir) / "translations"
        self.article_dir = Path(services.runtime.data_dir) / "article" / "TranslatedPDF"
        self._lock = RLock()
        self._running = set()
        self._cancel = set()
        self._translation_slots = TranslationSlots(self._translation_limit)
        self._region_previews = set()
        self._source_digests = OrderedDict()

    def _translation_limit(self):
        settings = getattr(self.services.llm, "settings", None)
        value = settings.get("translationConcurrency") if isinstance(settings, dict) else None
        return value if valid_translation_concurrency(value) else DEFAULT_TRANSLATION_CONCURRENCY

    def _note_throttle(self, paper_id, limit):
        """服务商限流后并发被压到了 limit：只写状态给前端提示，不改用户设置。"""
        print("[translate] 服务商限流，本次并发降为 %d" % limit)
        self._write_state(
            paper_id, throttledLimit=limit, throttledNote="服务商限流，已暂时将并发降为 %d" % limit)

    def _model_label(self):
        """当前翻译要用的模型名（给按钮上的「deepseek-flash 翻译中 3/12」用）。

        只读配置、不发请求；取不到就给空串，前端退化成「翻译中」。
        """
        settings = getattr(getattr(self.services, "llm", None), "settings", None)
        if not isinstance(settings, dict):
            return ""
        return str(settings.get("model") or "")

    def _reasoning(self):
        """「全文重译 ⋮ → 开启推理」：默认关闭，勾选后每个文本块的请求都会带上 reasoning。"""
        check = getattr(getattr(self.services, "llm", None), "reasoning_enabled", None)
        return bool(check()) if callable(check) else False

    def preflight(self):
        """翻译前置条件自检（只读本地配置，不发网络请求）。

        分两档：
          · `ok/reason`：硬条件（大模型不可用）。前端据此直接拒绝执行并弹 toast。
          · `warning`：软条件（MinerU 没配）。仍然翻译，只是改用本地 PyMuPDF 版面，
            前端在任务真正开始时提示一次「已降级为本地版面」。
        """
        llm = getattr(self.services, "llm", None)
        check = getattr(llm, "translate_problem", None)
        reason = ""
        if callable(check):
            reason = str(check() or "")
        elif llm is not None and not getattr(llm, "ready", lambda: True)():
            reason = "还没有配置可用的大模型（设置 → API服务 → 大模型）"
        # 「开启推理」是翻译自己的独立开关：勾了但当前模型没开推理，直接拒绝，
        # 免得跑一遍才发现请求里根本没带推理参数（白花时间，还以为是模型不支持）。
        if not reason and self._reasoning():
            ready = getattr(llm, "reasoning_available", None)
            if callable(ready) and not ready():
                reason = ("已勾选「开启推理」，但当前模型没有启用推理"
                          "（设置 → API服务 → 大模型 → 编辑该模型 → 推理等级）")
        mineru = getattr(self.services, "mineru", None)
        warning = ""
        if mineru is not None and not mineru.ready():
            warning = "没有配置 MinerU APIKey（设置 → API服务 → MinerU API），降级为本地版面"
        elif mineru is not None and not mineru.settings.get("enabled"):
            warning = "MinerU 已关闭，降级为本地版面"
        return {"ok": not reason, "reason": reason, "warning": warning}

    # ---------------- 路径与状态 ----------------

    def dir_for(self, paper_id):
        path = self.root / str(paper_id)
        path.mkdir(parents=True, exist_ok=True)
        return path

    def pdf_path(self, paper):
        return asset_path(self.article_dir, f"{paper['id']}/{translated_pdf_name(paper)}")

    def _original_pdf(self, paper):
        if paper.get("endnote"):
            return self.services.db.original_pdf_path(paper)
        return self.services.db.path_for_paper_file(paper.get("pdfFile"))

    def _state_path(self, paper_id):
        return self.root / str(paper_id) / "state.json"

    def _read_state(self, paper_id):
        raw = read_json(self._state_path(paper_id), {})
        return raw if isinstance(raw, dict) else {}

    def _stored_pdf(self, paper, data):
        """Ownership only: never infer which version of the original these bytes translate."""
        if not paper_pdf_reference(paper):
            return None
        target = self.pdf_path(paper)
        if target is None:
            return None
        if "outputSource" in data:
            return target if data["outputSource"] == paper_pdf_reference(paper) and target.is_file() else None
        # 旧版把各目录的译文放在同一目录，只有归属唯一的旧产物才可复用。
        legacy = asset_path(self.article_dir, target.name)
        if legacy is None or not legacy.is_file() or "translated" not in data:
            return None
        if any(other.get("id") != paper.get("id") and paper_pdf_reference(other)
               and translated_pdf_name(other).casefold() == target.name.casefold()
               for other in self.services.db.list_papers()):
            return None
        return legacy

    def _source_digest(self, path, *, verify):
        # Polls use metadata only after a stable content hash. A normal open/cache-hit
        # decision re-reads bytes even on filesystems with coarse/unchanged timestamps.
        stamp = _file_stamp(path)
        if not stamp:
            return ""
        with self._lock:
            cached = self._source_digests.get(stamp)
            if not verify and cached and time.monotonic() - cached[0] < SOURCE_DIGEST_TTL:
                self._source_digests.move_to_end(stamp)
                return cached[1]
        digest = sha256_file(path)
        if not digest or _file_stamp(path) != stamp:
            return ""
        with self._lock:
            self._source_digests[stamp] = (time.monotonic(), digest)
            if len(self._source_digests) > 128:
                self._source_digests.popitem(last=False)
        return digest

    def _output_source_hash(self, paper_id, target, data):
        if "outputSourceHash" in data:
            return data["outputSourceHash"]
        # Previous releases paired each review with the hash of the translated PDF.
        # Never manufacture historical provenance from today's original.
        rev = data.get("outputRevision")
        if not isinstance(rev, str) or not _HASH.fullmatch(rev):
            return ""
        review_path = self._review_dir(paper_id) / f"{rev}.json"
        if not review_path.is_file() or sha256_file(target) != rev:
            return ""
        snapshot = read_json(review_path)
        digest = snapshot.get("sourceHash") if isinstance(snapshot, dict) and snapshot.get("schema") == 1 else None
        if not isinstance(digest, str) or not _HASH.fullmatch(digest):
            return ""
        with self._lock:
            latest = self._read_state(paper_id)
            if latest.get("outputRevision") == rev and latest.get("outputSource") == data.get("outputSource"):
                try:
                    self._write_state(paper_id, outputSourceHash=digest)
                except OSError:
                    pass  # Read-only storage: the verified snapshot still supplies provenance.
        return digest

    def output(self, paper, data=None, *, verify=False):
        """Return (owned artifact, relationship to original); only 'current' is reusable."""
        if data is None:
            with self._lock:
                data = self._read_state(paper["id"])
        target = self._stored_pdf(paper, data)
        if not target:
            return None, "missing"
        expected = self._output_source_hash(paper["id"], target, data)
        if not isinstance(expected, str) or not _HASH.fullmatch(expected):
            return target, "unverified"
        actual = self._source_digest(self._original_pdf(paper), verify=verify)
        if not actual:
            return target, "unverified"
        return target, "current" if actual == expected else "stale"

    def existing_pdf(self, paper, data=None):
        target, status = self.output(paper, data)
        return target if status == "current" else None

    def state(self, paper, *, verify=False):
        paper_id = str(paper.get("id"))
        with self._lock:
            data = self._read_state(paper_id)
            if data.get("state") == "running" and paper_id not in self._running:
                data.update(state="failed", stage="failed", error="翻译任务已中断，请重新翻译")
        target, status = self.output(paper, data, verify=verify)
        has_pdf = status == "current"
        data["outputStatus"] = status
        data["outputWarning"] = OUTPUT_WARNINGS.get(status, "")
        data["previousUrl"] = (f"/api/papers/{paper_id}/translation.pdf?previous=1"
                               if target and not has_pdf else "")
        if not has_pdf and target and data.get("state") == "done":
            data.update(state="idle", stage="", progress=0, total=0)
        data.pop("outputSource", None)
        data.pop("outputSourceHash", None)
        data.setdefault("state", "idle")
        data.setdefault("stage", "")
        data.setdefault("progress", 0)
        data.setdefault("total", 0)
        data.setdefault("pagesDone", 0)
        data.setdefault("pages", 0)
        data.setdefault("error", "")
        data.setdefault("updatedAt", "")
        data.setdefault("reasoning", False)
        data.setdefault("modelName", "")
        data.setdefault("layoutEngine", "")
        data.setdefault("mineruCacheHit", False)
        data.setdefault("throttledLimit", 0)
        data.setdefault("throttledNote", "")
        data["exists"] = has_pdf
        data["url"] = ("/api/papers/%s/translation.pdf" % paper_id) if has_pdf else ""
        # 前置条件自检跟着状态一起回给前端：配置改好后再拉一次状态，提示会自己消失。
        data["preflight"] = self.preflight()
        return data

    def _write_state(self, paper_id, **patch):
        with self._lock:
            current = self._read_state(paper_id)
            current.pop("exists", None)
            current.pop("url", None)
            current.update(patch)
            if paper_id in self._cancel and current.get("state") == "running":
                current["stage"] = "cancelling"
            current["updatedAt"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            write_json_atomic(self._state_path(paper_id), current)

    def cancel(self, paper):
        paper_id = str(paper.get("id"))
        with self._lock:
            if self._read_state(paper_id).get("state") == "running" and paper_id in self._running:
                self._cancel.add(paper_id)
                self._write_state(paper_id, stage="cancelling")
        return {"cancelled": True, "state": self.state(paper)}

    def remove(self, paper):
        paper_id = str(paper.get("id"))
        with self._lock:
            if paper_id in self._running:
                raise TranslateError("翻译正在运行，请先取消或等待完成")
            target = self._stored_pdf(paper, self._read_state(paper_id))
            if target is not None:
                target.unlink(missing_ok=True)
            self._write_state(paper_id, state="idle", stage="", progress=0, total=0,
                              pages=0, pagesDone=0, error="", translated=0, preservedOriginal=0, renderedCaptions=0,
                              uncoveredCaptions=0, uncoveredCaptionPages=[], concentrationReview={},
                              warning="", seconds=0, outputSource=None, outputSourceHash=None, outputRevision="",
                              retryBlock=None, reasoning=False)
            self._clear_review(paper_id)
        return self.state(paper)

    def _should_cancel(self, paper_id):
        with self._lock:
            return paper_id in self._cancel

    # ---------------- 启动 ----------------

    def start(self, paper, *, force=False, reparse=False):
        paper_id = str(paper.get("id"))
        while True:
            # A large external PDF must not block checkpoints/cancellation of unrelated jobs.
            state = self.state(paper, verify=not (force or reparse))
            with self._lock:
                if paper_id in self._running:
                    result = {"started": False, "reason": "running"}
                    break
                if state.get("outputRevision") != self._read_state(paper_id).get("outputRevision"):
                    continue  # Another job published/removed an artifact during verification.
                if state["exists"] and not (force or reparse):
                    return {"started": False, "reason": "cached", "state": state}
                self._launch(paper, self._run, reparse)
                result = {"started": True}
                break
        return {**result, "state": self.state(paper)}

    def _launch(self, paper, run, *args, block_id=None, region_token=None):
        paper_id = str(paper["id"])
        self._write_state(paper_id, state="running", stage="queued", progress=0, total=int(block_id is not None),
                          pages=0, pagesDone=0, error="", retryBlock=block_id, regionToken=region_token,
                          throttledLimit=0, throttledNote="", mineruCacheHit=False)
        self._running.add(paper_id)
        try:
            Thread(target=run, args=(paper, *args), daemon=True).start()
        except RuntimeError as exc:
            self._running.discard(paper_id)
            self._write_state(paper_id, state="failed", stage="failed", error=str(exc))
            raise

    def _review_dir(self, paper_id):
        return self.root / str(paper_id) / "review"

    def _clear_review(self, paper_id, keep=None):
        for old in self._review_dir(paper_id).glob("*.json"):
            if old != keep:
                try:
                    old.unlink(missing_ok=True)
                except OSError:
                    pass

    def _review_snapshot(self, paper, *, legacy_review=False):
        target, status = self.output(paper)
        if status != "current" and not (legacy_review and status == "unverified"):
            return None, "", None
        revision = sha256_file(target)
        snapshot = read_json(self._review_dir(paper["id"]) / f"{revision}.json") if revision else None
        return target, revision, snapshot if isinstance(snapshot, dict) and snapshot.get("schema") == 1 else None

    def review(self, paper):
        with self._lock:
            target, revision, snapshot = self._review_snapshot(paper, legacy_review=True)
            if snapshot:
                return {"revision": revision, "pages": snapshot["frames"]}
            # Older translations may have problem locations but lack replayable translations.
            report = read_json(self.root / str(paper["id"]) / "report.json", {}) or {}
            pages = review_frames(target, report.get("pages", []), set()) if target and report.get("pages") else {}
            return {"revision": revision, "pages": pages, "legacy": bool(target)}

    def retry(self, paper, block_id, revision):
        paper_id = str(paper["id"])
        with self._lock:
            if paper_id in self._running:
                raise TranslateError("这篇文献正在翻译，请稍后再试")
            target, current, snapshot = self._review_snapshot(paper)
            if not target:
                status = self.output(paper)[1]
                if status in OUTPUT_WARNINGS:
                    raise TranslateError(OUTPUT_WARNINGS[status])
            if current != revision:
                raise TranslateError("译文已更新，请重新打开译文后再试")
            if not snapshot:
                raise TranslateError("这份旧译文没有保存分块数据，请先重新生成译文")
            pages = snapshot["frames"]
            if not any(frame["id"] == block_id and frame["retryable"]
                       for frames in pages.values() for frame in frames):
                raise TranslateError("当前文本块无法单独重译")
            pdf_path = self._original_pdf(paper)
            if not pdf_path or sha256_file(pdf_path) != snapshot["sourceHash"]:
                raise TranslateError("原文已更换，请重新生成译文")
            self._launch(paper, self._run_retry, pdf_path, snapshot, block_id, (target, current), block_id=block_id)
        return {"started": True, "state": self.state(paper)}

    def inspect_region(self, paper, revision, page, rect):
        paper_id = str(paper["id"])
        with self._lock:
            if self.region_status(paper):
                raise TranslateError("请先应用或关闭已有的框选重译")
            _, current, snapshot = self._review_snapshot(paper)
            if not current or revision != current:
                raise TranslateError("译文已更新，请重新打开译文后框选")
            pdf_path = self._original_pdf(paper)
            source_hash = sha256_file(pdf_path) if pdf_path else ""
            if not source_hash or (snapshot and source_hash != snapshot["sourceHash"]):
                raise TranslateError("原文已变更或无法读取，请重新生成译文")
            known = [block for block in snapshot["blocks"] if block["page"] == page] if snapshot else []
            placed = snapshot["report"]["pages"][page - 1]["placed"] if snapshot and 1 <= page <= len(
                snapshot["report"]["pages"]) else {}
            candidates = selected_source_blocks(pdf_path, page, rect, known, placed)
            if not candidates:
                raise TranslateError("框选位置没有可提取的原文文字，请重新框选")
            if len(candidates) > 8 or sum(len(block["source"]) for block in candidates) > 12000:
                raise TranslateError("框选内容较长，请按段落或栏拆开重译")
            context = {block["id"]: block for block in (*known, *candidates)}
            relink(sorted(context.values(), key=lambda block: (block["bbox"][1], block["bbox"][0])))
            apply_text_budgets(pdf_path, candidates, snapshot["layout"] if snapshot else None)
            draft = {
                "token": uuid4().hex, "sourceHash": source_hash, "sourceFile": paper_pdf_reference(paper),
                "revision": revision, "blocks": candidates, "canApply": bool(snapshot), "phase": "selected",
                "rect": rect,
            }
            write_json_atomic(self._region_path(paper_id), draft)
            return self._region_public(draft)

    def _region_path(self, paper_id):
        return self.root / str(paper_id) / "region.json"

    def _read_region(self, paper_id):
        draft = read_json(self._region_path(paper_id))
        return draft if isinstance(draft, dict) else None

    def _region_draft(self, paper_id, token):
        draft = self._read_region(paper_id)
        if not draft or draft["token"] != token:
            raise TranslateError("框选预览已失效，请重新框选")
        return draft

    def _region_public(self, draft, *, phase=None, message=None):
        phase = phase or draft["phase"]
        translations = draft.get("translations", [])
        issue = draft.get("writebackIssue", "")
        return {
            "token": draft["token"],
            "source": [block.get("translation_source", block["source"]) for block in draft["blocks"]],
            "translations": translations, "phase": phase,
            "canApply": phase == "ready" and draft["canApply"] and not issue and bool(translations) and all(translations),
            "canSaveNote": phase == "ready" and any(translations),
            "message": (draft.get("error") if message is None else message) or issue,
        }

    def region_status(self, paper):
        paper_id = str(paper["id"])
        if not self._region_path(paper_id).is_file():
            return None
        target = self.existing_pdf(paper)
        with self._lock:
            draft = self._read_region(paper_id)
            if not draft:
                return None
            token = draft["token"]
            state = self._read_state(paper_id)
            owns_writeback = state.get("regionToken") == token
            if owns_writeback and state.get("state") == "done":
                published = sha256_file(target) if target else ""
                if published and state.get("outputRevision") == published:
                    return None
                if published == draft["revision"]:
                    return self._region_public(draft, message="上次写回已中断，可重新应用。")
                return self._region_public(draft, phase="stale", message="译文已更新。可复制已有译文，关闭后可重新框选。")
            if owns_writeback and state.get("state") == "running" and paper_id in self._running:
                return self._region_public(draft, phase="applying")
            revision = state.get("outputRevision")
            if (paper_pdf_reference(paper) != draft["sourceFile"]
                    or not target
                    or (revision and revision != draft["revision"] and not owns_writeback)):
                return self._region_public(draft, phase="stale", message="原文或译文已更新。可复制已有译文，关闭后可重新框选。")
            if draft["phase"] == "ready" and "writebackIssue" not in draft:
                # Check a saved preview from earlier versions without requesting another translation.
                draft["writebackIssue"] = self._check_region_writeback(paper, draft)
                write_json_atomic(self._region_path(paper_id), draft)
            if owns_writeback:
                message = {
                    "failed": state.get("error") or "写回失败，可重新应用。",
                    "cancelled": "已取消写回，可重新应用。",
                    "running": "上次写回已中断，可重新应用。",
                }.get(state["state"], "")
                if message == "新译文无法安全放入原版式，已保留当前内容" and "writebackIssue" in draft:
                    message = ""
                return self._region_public(draft, message=message)
            if draft["phase"] == "previewing" and token not in self._region_previews:
                return self._region_public(draft, phase="selected", message="上次重译已中断，可重新重译选区。")
            return self._region_public(draft)

    def close_region(self, paper, token):
        paper_id = str(paper["id"])
        with self._lock:
            draft = self._read_region(paper_id)
            if not draft:
                return
            if draft["token"] != token:
                raise TranslateError("当前框选已更新，请重新打开详情页")
            self._region_path(paper_id).unlink(missing_ok=True)
            self._region_previews.discard(token)
            if self._read_state(paper_id).get("regionToken") == token:
                self.cancel(paper)

    def _preview_active(self, token):
        with self._lock:
            return token in self._region_previews

    def preview_region(self, paper, token):
        paper_id = str(paper["id"])
        with self._lock:
            draft = self._region_draft(paper_id, token)
            if token in self._region_previews:
                return self._region_public(draft)
            if draft["phase"] == "ready":
                return self.region_status(paper)
            target = self.existing_pdf(paper)
            pdf_path = self._original_pdf(paper)
            if (not target or sha256_file(target) != draft["revision"]
                    or not pdf_path or sha256_file(pdf_path) != draft["sourceHash"]):
                raise TranslateError("原文或译文已更新，请重新框选")
            draft.update(phase="previewing", error="")
            write_json_atomic(self._region_path(paper_id), draft)
            self._region_previews.add(token)
            try:
                Thread(target=self._run_region_preview, args=(paper, draft), daemon=True).start()
            except RuntimeError as exc:
                self._region_previews.discard(token)
                draft.update(phase="selected", error="无法启动重译，请重试。")
                write_json_atomic(self._region_path(paper_id), draft)
                raise TranslateError(draft["error"]) from exc
            return self._region_public(draft)

    def _run_region_preview(self, paper, draft):
        paper_id = str(paper["id"])
        token = draft["token"]
        try:
            candidates = [dict(block, translation="") for block in draft["blocks"]]
            # Protected content can still be read in a preview. The renderer retains that protection.
            for block in candidates:
                block.pop("protected_layout", None)
            translate_blocks(self.services.llm, candidates, workers=self._translation_limit(),
                             slots=self._translation_slots, should_cancel=lambda: not self._preview_active(token),
                             on_throttle=lambda limit: self._note_throttle(paper_id, limit))
            translations = []
            for block in candidates:
                text = block.get("translation") or ""
                translations.append("" if text == block["source"] else text)
            if not any(translations):
                raise TranslateError("本次没有获得可用的译文，可重新框选后再试")
            draft.update(phase="ready", translations=translations)
            if self._preview_active(token):
                draft["writebackIssue"] = self._check_region_writeback(paper, draft)
        except Exception as exc:  # noqa: BLE001 - return preview errors through the saved draft
            draft.update(phase="selected", error=str(exc)[:400])
        finally:
            with self._lock:
                if token in self._region_previews:
                    self._region_previews.discard(token)
                    write_json_atomic(self._region_path(paper_id), draft)

    def apply_region(self, paper, token):
        paper_id = str(paper["id"])
        with self._lock:
            draft = self._region_draft(paper_id, token)
            if paper_id in self._running or token in self._region_previews:
                raise TranslateError("这篇文献正在翻译，请稍后再试")
            target, revision, snapshot = self._review_snapshot(paper)
            pdf_path = self._original_pdf(paper)
            if not snapshot or not draft.get("translations") or not all(draft["translations"]):
                raise TranslateError("当前预览无法写回，可在预览中阅读或复制译文")
            if revision != draft["revision"] or not pdf_path or sha256_file(pdf_path) != draft["sourceHash"]:
                raise TranslateError("原文或译文已更新，请重新打开译文后框选")
            issue = draft.get("writebackIssue")
            if issue is None:
                issue = self._check_region_writeback(paper, draft)
            if issue:
                raise TranslateError(issue)
            self._launch(paper, self._run_region_apply, pdf_path, snapshot, draft, (target, revision),
                         block_id="region", region_token=token)
        return {"started": True, "state": self.state(paper)}

    def _region_render_inputs(self, pdf_path, snapshot, draft):
        blocks = {block["id"]: block for block in snapshot["blocks"]}
        selected = []
        for block, translation in zip(draft["blocks"], draft["translations"]):
            replacement = dict(block, translation=translation)
            replacement.pop("translation_issue", None)
            blocks[block["id"]] = replacement
            selected.append(replacement)
        layout = recover_region_captions(pdf_path, snapshot["layout"], selected)
        return layout, list(blocks.values()), selected

    def _check_region_writeback(self, paper, draft):
        if not draft.get("translations") or not all(draft["translations"]):
            return "部分选区未取得译文，可保存已有译文为旁注。"
        _, revision, snapshot = self._review_snapshot(paper)
        if not snapshot:
            return "当前译文缺少可回填的版面记录，可保存为旁注。"
        pdf_path = self._original_pdf(paper)
        if revision != draft["revision"] or not pdf_path or sha256_file(pdf_path) != draft["sourceHash"]:
            return "原文或译文已更新，请重新框选。"
        try:
            layout, blocks, selected = self._region_render_inputs(pdf_path, snapshot, draft)
            previous = snapshot["report"]["pages"]
            number = selected[0]["page"]
            ids = {block["id"] for block in selected}
            font_dir, font_name = _font_dir()
            pages = render_translated(pdf_path=pdf_path, layout=layout, translations=blocks, out_pdf=None,
                                      font_dir=font_dir, font_name=font_name,
                                      retry={"ids": ids, "page": number, "pages": previous, "region": True})
            page = pages[number - 1]
            missing = ids - page["placed"].keys()
            if missing:
                reason = next((issue["reason"] for issue in page["issues"] if issue["id"] in missing), "")
                return REGION_FIT_MESSAGES.get(reason, "新译文无法安全放入原版式。")
            if previous[number - 1]["placed"].keys() - page["placed"].keys():
                return "写回会影响其他已翻译段落。"
            return ""
        except (OSError, ValueError, RuntimeError) as exc:
            print("[translate] 无法试排框选译文：%s" % exc)
            return "暂时无法检查原版式，可保存为旁注。"

    def save_region_note(self, paper, token, append_note):
        paper_id = str(paper["id"])
        with self._lock:
            draft = self._region_draft(paper_id, token)
            if paper_id in self._running or token in self._region_previews:
                raise TranslateError("选区正在处理，请稍后再试")
            target, revision, snapshot = self._review_snapshot(paper)
            pdf_path = self._original_pdf(paper)
            if (not target or revision != draft["revision"] or not pdf_path
                    or sha256_file(pdf_path) != draft["sourceHash"]):
                raise TranslateError("原文或译文已更新，请重新框选")
            if draft["phase"] != "ready" or not any(draft.get("translations", ())):
                raise TranslateError("还没有可保存的选区译文")
            block = draft["blocks"][0]
            number = block["page"]
            rect = draft.get("rect")
            if not rect:
                placed = snapshot["report"]["pages"][number - 1]["placed"] if snapshot else {}
                bbox = placed.get(block["id"], block)["bbox"]
                rect = region_note_anchor(target, number, bbox)
            if not rect:
                raise TranslateError("无法定位这条旁注")
            result = append_note(number, rect, draft["blocks"], draft["translations"])
            self.close_region(paper, token)
            return result

    def _run_region_apply(self, paper, pdf_path, snapshot, draft, retry_base):
        paper_id = str(paper["id"])
        started = time.time()
        error = None
        try:
            layout, blocks, selected = self._region_render_inputs(pdf_path, snapshot, draft)
            self._render(paper, pdf_path, draft["sourceHash"], layout, blocks,
                         snapshot["report"], started, 0, retry_blocks=selected, retry_base=retry_base, region=True)
            with self._lock:
                saved = self._read_region(paper_id)
                if saved and saved["token"] == draft["token"] and self._read_state(paper_id).get("state") == "done":
                    try:
                        self._region_path(paper_id).unlink(missing_ok=True)
                    except OSError:
                        # A completed writeback is also recognized by its published PDF revision.
                        pass
        except Exception as exc:  # noqa: BLE001 - report back without publishing an unsafe rewrite
            error = exc
            if isinstance(exc, RegionFitError):
                with self._lock:
                    saved = self._read_region(paper_id)
                    if saved and saved["token"] == draft["token"]:
                        saved["writebackIssue"] = str(exc)
                        write_json_atomic(self._region_path(paper_id), saved)
        finally:
            self._finish_job(paper_id, error)

    def _finish_job(self, paper_id, error=None):
        with self._lock:
            try:
                if paper_id in self._cancel and self._read_state(paper_id).get("state") == "running":
                    self._write_state(paper_id, state="cancelled", stage="cancelled")
                elif error:
                    self._write_state(paper_id, state="failed", stage="failed", error=str(error)[:400])
            finally:
                self._cancel.discard(paper_id)
                self._running.discard(paper_id)

    def _run_retry(self, paper, pdf_path, snapshot, block_id, retry_base):
        paper_id = str(paper["id"])
        started = time.time()
        error = None
        try:
            blocks = snapshot["blocks"]
            block = next(item for item in blocks if item["id"] == block_id)
            self._write_state(paper_id, stage="translate")
            previous = snapshot["report"]
            page = previous["pages"][block["page"] - 1]
            reason = next((issue["reason"] for issue in page["issues"] if issue["id"] == block_id), "")
            # Keep the shorter budget local to this attempt. Subsequent attempts start from the original budget.
            candidate = dict(block)
            if reason == "no_safe_fit" and candidate.get("text_budget"):
                candidate["text_budget"] = max(6, round(candidate["text_budget"] * 0.80))
            translate_blocks(self.services.llm, [candidate], slots=self._translation_slots,
                             should_cancel=lambda: self._should_cancel(paper_id),
                             on_throttle=lambda limit: self._note_throttle(paper_id, limit))
            if self._should_cancel(paper_id):
                return
            translated = candidate.get("translation")
            if not translated or translated == block["source"]:
                raise TranslateError("这次没有获得可用的译文，已保留当前内容")
            block["translation"] = translated
            block.pop("translation_issue", None)
            self._write_state(paper_id, progress=1)
            self._render(paper, pdf_path, snapshot["sourceHash"], snapshot["layout"], blocks,
                         previous, started, round(time.time() - started, 2),
                         retry_blocks=[block], retry_base=retry_base)
        except Exception as exc:  # noqa: BLE001 - surface retry failure through the existing job state
            error = exc
        finally:
            self._finish_job(paper_id, error)

    # ---------------- 管线 ----------------

    @staticmethod
    def _read_mineru_layout(zip_path):
        layout, content_v2 = read_mineru_result(zip_path)
        pages = layout.get("pdf_info")
        if pages is not None and (not isinstance(pages, list) or not all(isinstance(page, dict) for page in pages)):
            raise ValueError("MinerU 版面页数据格式错误")
        if not pages and not content_v2:
            raise ValueError("MinerU 版面缺少有效的页数据")

        blocks = []
        warning = ""
        normalization = {"format": "native_pdf"}
        if layout:
            try:
                layout, recovery = normalize_mineru_layout(layout)
            except ValueError as exc:
                warning = "MinerU 跨页归位失败，已使用备用分块：" + str(exc)
            else:
                blocks = blocks_from_layout(layout, physical_pages=True)
                normalization = {"format": "middle", **recovery}
        if content_v2:
            page_sizes = [page.get("page_size") or [595.0, 841.0] for page in layout.get("pdf_info") or []]
            physical_frames = blocks_from_content_list_v2(content_v2, page_sizes, layout)
            if blocks:
                blocks, supplemented = supplement_mineru_frames(blocks, physical_frames)
                normalization["supplementedFrameIds"] = supplemented
            else:
                blocks = physical_frames
                normalization = {"format": "content_list_v2"}
        return layout, content_v2, blocks, normalization, warning

    @staticmethod
    def _prune_mineru_cache(current):
        """Keep the latest successful parse and at most two older cache entries."""
        try:
            older = sorted((path for path in current.parent.glob("result-v1-*.zip") if path != current),
                           key=lambda path: path.stat().st_mtime_ns, reverse=True)
            for path in older[MINERU_CACHE_LIMIT - 1:]:
                path.unlink(missing_ok=True)
        except OSError as exc:
            print("[translate] MinerU 缓存未能清理：%s" % exc)

    def _mineru_layout(self, mineru, paper_id, pdf_path, source_hash, reparse):
        options = mineru.parse_options()
        cache_dir = self.dir_for(paper_id) / "mineru"
        fingerprint = mineru.parse_fingerprint(source_hash, options)
        cache_path = cache_dir / ("result-v1-" + fingerprint + ".zip")
        if not reparse and cache_path.is_file():
            try:
                result = self._read_mineru_layout(cache_path)
            except Exception as exc:  # Invalid or unreadable archives are cache misses.
                print("[translate] MinerU 缓存不可用，将重新解析：%s" % exc)
            else:
                return result, True

        cache_dir.mkdir(parents=True, exist_ok=True)
        with TemporaryDirectory(prefix=".parse-", dir=cache_dir) as working:
            working = Path(working)
            # Pin the exact bytes sent to MinerU; an EndNote PDF can be replaced outside PaperLibrary.
            source = working / "input" / Path(pdf_path).name
            source.parent.mkdir()
            copyfile(pdf_path, source)
            if sha256_file(source) != source_hash:
                raise TranslateError("关联原文已变更，已停止解析")
            if self._should_cancel(paper_id):
                return None, False
            batch_id, upload_url = mineru.submit(str(source), data_id=paper_id, options=options)
            if self._should_cancel(paper_id):
                return None, False
            mineru.upload(upload_url, str(source))
            item = mineru.wait(batch_id, should_cancel=lambda: self._should_cancel(paper_id))
            if self._should_cancel(paper_id):
                return None, False
            zip_path = mineru.download(item.get("full_zip_url"), working / "result.zip")
            result = self._read_mineru_layout(zip_path)
            with self._lock:
                if self._should_cancel(paper_id):
                    return None, False
                try:
                    zip_path.replace(cache_path)
                except OSError as exc:
                    print("[translate] MinerU 解析可用，但缓存未能保存：%s" % exc)
                else:
                    self._prune_mineru_cache(cache_path)
            return result, False

    def _run(self, paper, reparse=False):
        paper_id = str(paper.get("id"))
        started = time.time()
        mineru_warning = ""
        error = None
        try:
            pdf_path = self._original_pdf(paper)
            source_hash = sha256_file(pdf_path) if pdf_path else ""
            if not source_hash:
                raise TranslateError("这条文献没有关联 PDF，先上传原文")

            # 1) 版面解析
            phase_started = time.monotonic()
            mineru = getattr(self.services, "mineru", None)
            use_mineru = bool(mineru and mineru.ready() and mineru.settings.get("enabled"))
            if reparse and not use_mineru:
                raise TranslateError("MinerU 未启用或未配置 API Key，无法重新解析")
            self._write_state(paper_id, stage="parse",
                              layoutEngine="mineru" if use_mineru else "pymupdf", mineruCacheHit=False)
            layout = None
            content_v2 = None
            blocks = []
            cache_hit = False
            normalization = {"format": "native_pdf"}
            if self._should_cancel(paper_id):
                return
            if use_mineru:
                try:
                    result, cache_hit = self._mineru_layout(mineru, paper_id, pdf_path, source_hash, reparse)
                    if result is None:  # Cancelled before the cache could be published.
                        return
                    layout, content_v2, blocks, normalization, mineru_warning = result
                    if cache_hit:
                        self._write_state(paper_id, mineruCacheHit=True)
                except TranslateError:
                    raise
                except Exception as exc:  # noqa: BLE001 - 普通翻译降级而不是整单失败
                    if not self._should_cancel(paper_id):
                        if reparse:
                            raise TranslateError("MinerU 重新解析失败：" + str(exc)) from exc
                        self._write_state(paper_id, layoutEngine="pymupdf")
                        mineru_warning = "MinerU 不可用，已改用本地版面：" + str(exc)
                        print("[translate] " + mineru_warning)

            if self._should_cancel(paper_id):
                return

            if blocks:
                source_frames = {block["id"]: {"id": block["id"], "page": block["page"], "bbox": block["bbox"]}
                                 for block in blocks}
                blocks = repair_sources(blocks, pdf_path)
                missing = sorted(source_frames.keys() - {block["id"] for block in blocks})
                normalization["emptySourceIds"] = missing
                normalization["emptySourceFrames"] = [source_frames[key] for key in missing]
                if (normalization["format"] == "middle" and not content_v2
                        and not normalization.get("cross_page_recovered_block_count")):
                    blocks = relocate_by_text(blocks, pdf_path)
                blocks = prepare_caption_translations(dedupe_hierarchy(blocks, pdf_path))
            if not blocks:
                blocks = blocks_from_pdf(pdf_path)
                normalization["format"] = "native_pdf"
            if not blocks:
                raise TranslateError("没有可翻译的文本块（可能是扫描件或图片版 PDF）")
            normalization["uncoveredCaptionFrames"] = uncovered_caption_frames(layout, blocks)

            parse_seconds = round(time.monotonic() - phase_started, 2)
            # 2) 并发翻译文本块，所有文献共享 LLM 请求上限
            phase_started = time.monotonic()
            # 「开启推理」只在这一刻读一次：任务跑起来后改开关不影响本次
            reasoning = self._reasoning()
            self._write_state(paper_id, stage="translate", total=len(blocks), progress=0,
                              reasoning=reasoning, modelName=self._model_label())
            apply_text_budgets(pdf_path, blocks, layout)
            # 服务商限流时使用有期限的并发上限，由状态向前端提示。
            translate_blocks(
                self.services.llm, blocks,
                should_cancel=lambda: self._should_cancel(paper_id),
                on_block=lambda done, total: self._write_state(
                    paper_id, stage="translate", progress=done, total=total),
                progress_interval=PROGRESS_CHECKPOINT_SECONDS,
                workers=self._translation_limit(), slots=self._translation_slots,
                reasoning=reasoning, on_throttle=lambda limit: self._note_throttle(paper_id, limit),
            )
            if self._should_cancel(paper_id):
                return

            if not any(block.get("translation") and block["translation"] != block["source"] for block in blocks):
                raise TranslateError("本次没有获得可用的译文，请检查模型配置或稍后重试")

            translate_seconds = round(time.monotonic() - phase_started, 2)
            self._render(paper, pdf_path, source_hash, layout, blocks, {
                "normalization": normalization, "warning": mineru_warning, "mineruCacheHit": cache_hit,
                "stageSeconds": {"parse": parse_seconds}, "reasoning": reasoning,
            }, started, translate_seconds)
            if self._should_cancel(paper_id):
                return
            legacy_pdf = self.root / paper_id / "translated.pdf"
            if legacy_pdf.is_file():     # 旧版本把产物放在 translations/<id>/，成功后清掉
                try:
                    legacy_pdf.unlink()
                except OSError:
                    pass
        except Exception as exc:  # noqa: BLE001 - 失败写进状态，前端可读
            print("[translate] 任务失败：%s" % exc)
            error = exc
        finally:
            self._finish_job(paper_id, error)

    def _render(self, paper, pdf_path, source_hash, layout, blocks, previous, started, translate_seconds,
                retry_blocks=(), retry_base=None, region=False):
        paper_id = str(paper["id"])
        phase_started = time.monotonic()
        self._write_state(paper_id, stage="render")
        out_pdf = self.pdf_path(paper)
        if out_pdf is None:
            raise TranslateError("译文保存路径无效")
        out_pdf.parent.mkdir(parents=True, exist_ok=True)
        font_dir, font_name = _font_dir()

        def on_page(done, total):
            if self._should_cancel(paper_id):
                raise TranslateError("任务已取消")
            self._write_state(paper_id, pagesDone=done, pages=total)

        with TemporaryDirectory(prefix=".translate-", dir=out_pdf.parent) as work_dir:
            staged_pdf = Path(work_dir) / "translated.pdf"
            retry = None
            if retry_blocks:
                base_path, base_revision = retry_base
                staged_base = Path(work_dir) / "base.pdf"
                copyfile(base_path, staged_base)
                if sha256_file(staged_base) != base_revision:
                    raise TranslateError("译文已更新，已停止写回")
                retry = {"ids": {block["id"] for block in retry_blocks}, "page": retry_blocks[0]["page"],
                         "pages": previous["pages"], "base_pdf": staged_base, "region": region}
            pages = render_translated(pdf_path=pdf_path, layout=layout, translations=blocks,
                                      out_pdf=staged_pdf, font_dir=font_dir, font_name=font_name,
                                      on_page=on_page, retry=retry)
            if retry:
                page = pages[retry["page"] - 1]
                if retry["ids"] - page["placed"].keys():
                    raise RegionFitError("新译文无法安全放入原版式，已保留当前内容")
                if any(old["placed"].keys() - new["placed"].keys() for old, new in zip(previous["pages"], pages)):
                    raise RegionFitError("新译文会影响其他段落，已保留当前内容")

            normalization = previous["normalization"]
            for frame in normalization.get("emptySourceFrames", ()):
                if 1 <= frame["page"] <= len(pages) and (not retry or retry["page"] == frame["page"]):
                    pages[frame["page"] - 1]["issues"].append({**frame, "reason": "missing_source"})
            report_uncovered_captions(pages, normalization.get("uncoveredCaptionFrames"), blocks,
                                      retry["page"] if retry else None)
            uncovered = [page["page"] for page in pages for issue in page["issues"]
                         if issue["reason"] == "caption_not_queued"]
            preserved = (sum(page["preserved_original"] for page in pages)
                         + len(normalization.get("emptySourceIds", ())) + len(uncovered))
            concentration_pages = {
                reason: sorted({
                    page["page"] for page in pages if any(issue["reason"] == reason for issue in page["issues"])
                })
                for reason in ("source_concentration_conflict", "concentration_mismatch")
            }
            report = {
                "blocks": len(blocks),
                "translated": sum(1 for block in blocks if block.get("translation")),
                "pages": pages,
                "mineru": bool(layout),
                "mineruCacheHit": bool(previous.get("mineruCacheHit")),
                "preservedOriginal": preserved,
                "normalization": normalization,
                "stageSeconds": {"parse": 0 if retry else previous["stageSeconds"]["parse"],
                                 "translate": translate_seconds, "render": round(time.monotonic() - phase_started, 2)},
                "captions": sum(block["type"] == "caption" for block in blocks),
                "renderedCaptions": sum(page["caption_replaced"] for page in pages),
                "uncoveredCaptions": len(uncovered),
                "uncoveredCaptionPages": sorted(set(uncovered)),
                "concentrationReview": concentration_pages,
                "warning": previous["warning"],
                "reasoning": bool(previous.get("reasoning")),
                "seconds": round(time.time() - started, 1),
            }
            retryable = {block["id"] for block in blocks if not block.get("protected_layout")}
            retryable.difference_update(issue["id"] for page in pages for issue in page["issues"]
                                        if issue["reason"] in NON_RETRYABLE_ISSUES)
            # 渲染已完成，接下来是收尾：抽复核帧（逐页取图）、算哈希、原子替换文件。
            # 这一步在大文档上要几秒，之前状态一直停在「render + 满页数」，看起来像卡死。
            self._write_state(paper_id, stage="publish")
            frames = review_frames(staged_pdf, pages, retryable)
            revision = sha256_file(staged_pdf)
            if not revision:
                raise TranslateError("译文无法读取，已停止保存")
            review_path = self._review_dir(paper_id) / f"{revision}.json"
            source_stamp = _file_stamp(pdf_path)
            if not source_stamp or self._source_digest(pdf_path, verify=True) != source_hash:
                raise TranslateError("关联原文已变更，已停止保存")
            with self._lock:
                if self._should_cancel(paper_id):
                    return
                library = getattr(self.services, "library", None)
                current = library.get(paper_id) if library is not None else paper
                if (not current or paper_pdf_reference(current) != paper_pdf_reference(paper)
                        or (paper.get("endnote") and self._original_pdf(current) != pdf_path)
                        or _file_stamp(pdf_path) != source_stamp):
                    raise TranslateError("关联原文已变更，已停止保存")
                if retry and sha256_file(base_path) != base_revision:
                    raise TranslateError("译文已更新，已停止写回")
                # Publish the review data before replacing the file. Only a matching PDF can activate it.
                write_json_atomic(review_path, {"schema": 1, "sourceHash": source_hash, "blocks": blocks,
                                                "layout": render_geometry(layout), "frames": frames, "report": report})
                old_state = self._read_state(paper_id)
                total = len(retry_blocks) if retry else len(blocks)
                self._write_state(
                    paper_id, state="done", stage="done", error="", progress=total, total=total,
                    pages=len(pages), pagesDone=len(pages), translated=report["translated"], preservedOriginal=preserved,
                    renderedCaptions=report["renderedCaptions"], warning=report["warning"],
                    uncoveredCaptions=report["uncoveredCaptions"], uncoveredCaptionPages=report["uncoveredCaptionPages"],
                    concentrationReview=concentration_pages,
                    reasoning=report["reasoning"],
                    seconds=report["seconds"], outputSource=paper_pdf_reference(paper), outputRevision=revision,
                    outputSourceHash=source_hash,
                )
                try:
                    staged_pdf.replace(out_pdf)
                except OSError:
                    write_json_atomic(self._state_path(paper_id), old_state)
                    raise
                try:
                    write_json_atomic(self.dir_for(paper_id) / "report.json", report)
                except OSError as exc:
                    print("[translate] 诊断报告副本未能写入：%s" % exc)
                self._clear_review(paper_id, keep=review_path)
