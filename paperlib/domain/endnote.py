"""EndNote sources, groups and linked PDF attachments."""
from __future__ import annotations

import copy
from filecmp import cmp
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
from pathlib import Path

from paperlib.adapters.endnote import EndNoteReadError, read_library, write_library_import
from paperlib.adapters.endnote_windows import create_native_library
from paperlib.domain.repository import normalize_paper
from paperlib.util import now_iso, uid


class EndNote:
    def __init__(self, services, *, interval=15):
        self.services = services
        self.store = services.db
        self.state = json.loads(self.store.repo.meta_get("endnote", '{"sources":{}}'))
        self.interval = interval
        self._lock = threading.RLock()
        self._create_lock = threading.Lock()
        self._index = {}
        self._index_attempts = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._worker = None
        self._index_worker = None

    def _save_source(self, source, *, cards=()):
        sources = dict(self.state["sources"], **{source["id"]: source})
        updated = dict(self.state, sources=sources)
        if updated != self.state or cards:
            self.store.upsert_papers(cards, metadata={"endnote": json.dumps(updated, ensure_ascii=False)})
            self.state = updated

    def get_source(self, source_id):
        source = self.state["sources"].get(source_id)
        if source is None:
            raise EndNoteReadError("找不到该 EndNote 库")
        return source

    def list(self):
        state = self.state
        sources = []
        for source in state["sources"].values():
            groups = [{"id": group_set["id"], "name": group_set["name"], "groups": [
                {"id": group["id"], "name": group["name"], "count": len(group["papers"]),
                 "total": group.get("total", len(group["papers"]))} for group in group_set["groups"]]}
                for group_set in source.get("sets", [])]
            entry = {key: source[key] for key in ("id", "path", "name", "connected", "lastSyncedAt", "error")}
            count = len(source.get("active", []))
            hidden = source.get("hiddenCount", len(source.get("hidden", [])))
            sources.append(dict(entry, sets=groups, count=count, total=source.get("total", count + hidden),
                                hidden=hidden, duplicates=source.get("duplicates", 0),
                                revision=source.get("revision", 0)))
        return {"sources": sources}

    def duplicate_card_ids(self):
        return {pid for source in self.state["sources"].values() for pid in source.get("duplicateCards", ())}

    @staticmethod
    def _absolute_path(value, hint="请填写 .enl 文件的完整路径"):
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise EndNoteReadError(hint)
        path = Path(value.strip().strip('"')).expanduser()
        if not path.is_absolute():
            raise EndNoteReadError(hint)
        return path.resolve()

    def connect(self, *, path=None, paths=None):
        single = False
        if paths is None:
            target = self._absolute_path(path, "请填写 .enl 文件或所在文件夹的完整路径")
            if target.is_dir():
                paths = sorted((item for item in target.iterdir() if item.suffix.lower() == ".enl" and item.is_file()),
                               key=lambda item: (item.name.casefold(), item.name))
                paths = [str(item) for item in paths]
            else:
                paths = [str(target)]
                single = True

        added, duplicates, failed = [], [], []
        with self._lock:
            sources = self.state["sources"].values()
            known_paths = {os.path.normcase(source["path"]) for source in sources}
            known_ids = {source["identity"] for source in sources if source["identity"]}
            for value in paths:
                try:
                    candidate = self._absolute_path(value)
                    key = os.path.normcase(str(candidate))
                    if key in known_paths:
                        duplicates.append(str(candidate))
                        continue
                    snapshot = read_library(candidate)
                except (EndNoteReadError, OSError, ValueError, RuntimeError) as exc:
                    if single:
                        raise
                    failed.append({"path": value, "error": str(exc)})
                    continue
                identity = snapshot["identity"]
                if identity and identity in known_ids:
                    duplicates.append(str(candidate))
                    known_paths.add(key)
                    continue
                source = {"id": uid(), "hidden": [], "files": {}, "path": str(candidate),
                          "name": candidate.stem, "connected": True}
                added.append(self._apply(source, snapshot))
                known_paths.add(key)
                if identity:
                    known_ids.add(identity)
        return {"id": added[0] if added else None, "added": added, "duplicates": duplicates, "failed": failed}

    def create_library(self, value, papers):
        if os.name != "nt":
            raise EndNoteReadError("请在装有 EndNote 2025 的 Windows 本机创建文献库")
        target = Path(value)
        if not target.is_absolute() or target.suffix.lower() != ".enl" or not target.parent.is_dir():
            raise EndNoteReadError("请选择有效的 EndNote .enl 保存位置")
        target = target.parent.resolve() / target.name
        sidecar = target.with_suffix(".Data")
        if not self._create_lock.acquire(blocking=False):
            raise EndNoteReadError("已有 EndNote 新建库任务，请稍后重试")
        try:
            return self._create_library(target, sidecar, papers)
        finally:
            self._create_lock.release()

    def _create_library(self, target, sidecar, papers):
        if os.path.lexists(target) or os.path.lexists(sidecar):
            raise EndNoteReadError("保存位置已有同名 .enl 文件或 .Data 文件夹，请换一个库名")
        if any(os.path.normcase(source["path"]) == os.path.normcase(str(target))
               for source in self.state["sources"].values()):
            raise EndNoteReadError("该路径已在 PaperLibrary 里登记，请换一个库名")

        pdfs, missing_pdfs = {}, []
        for paper in papers:
            path = self.store.original_pdf_path(paper)
            path = Path(path) if path else None
            if path and self._file_stamp(path):
                pdfs[paper["id"]] = path.resolve()
            elif paper.get("pdfFile") or (paper.get("endnote") or {}).get("pdfName"):
                missing_pdfs.append(paper["title"])

        with tempfile.TemporaryDirectory(prefix=".nexus-endnote-", dir=target.parent,
                                         ignore_cleanup_errors=True) as work:
            staged = Path(work) / target.name
            data = staged.with_suffix(".Data")
            xml = Path(work) / "references.xml"
            write_library_import(xml, papers, pdfs)
            create_native_library(staged, xml, len(papers))
            snapshot = read_library(staged)
            records = {item["nexusId"]: item for item in snapshot["records"].values()}
            if len(snapshot["records"]) != len(papers) or records.keys() != {paper["id"] for paper in papers}:
                raise EndNoteReadError("EndNote 入库核对失败，生成的题录没有完整对应到 PaperLibrary 文献")
            for pid, original in pdfs.items():
                attachments = [Path(path) for path in records[pid]["paths"]]
                if len(attachments) != 1 or not attachments[0].is_relative_to(data / "PDF"):
                    raise EndNoteReadError(f"EndNote 未生成库内附件路径：{records[pid]['paper']['title']}")
                attachment = attachments[0]
                attachment.parent.mkdir(parents=True, exist_ok=True)
                # EndNote writes the attachment entry. Fill only that reserved path in the new library.
                with original.open("rb") as source, attachment.open("xb") as destination:
                    shutil.copyfileobj(source, destination)
                if not cmp(attachment, original, shallow=False):
                    raise EndNoteReadError(f"EndNote 未保存 PDF 附件：{records[pid]['paper']['title']}")

            # Windows rename refuses an existing destination. Publish the main file last so
            # a library scan can only see it after its attachment directory is in place.
            with self._lock:
                if any(os.path.normcase(source["path"]) == os.path.normcase(str(target))
                       for source in self.state["sources"].values()):
                    raise EndNoteReadError("该路径已在 PaperLibrary 里登记，请换一个库名")
                data.rename(sidecar)
                try:
                    staged.rename(target)
                except OSError:
                    sidecar.rename(data)
                    raise
                try:
                    connection = self.connect(path=str(target))
                    if not connection["id"]:
                        raise EndNoteReadError("此库已登记，请在 EndNote 管理中查看")
                except (EndNoteReadError, OSError, RuntimeError, ValueError) as exc:
                    raise EndNoteReadError(f"EndNote 已保存新库，请手动连接 {target}。{exc}") from exc

        return {"id": connection["id"], "name": target.stem, "count": len(papers),
                "attachments": len(pdfs), "missingPdfs": missing_pdfs}

    def action(self, source_id, action, **options):
        with self._lock:
            source = self.get_source(source_id)
            if action == "disconnect":
                self._save_source(dict(source, connected=False, error=""))
            elif action in ("sync", "restore"):
                if not source["connected"]:
                    raise EndNoteReadError("请先重新连接该 EndNote 库")
                self._refresh(source, restore_hidden=action == "restore")
                # 后台同步把错误咽进 source["error"]，手动点按钮时必须让用户看到。
                failed = self.get_source(source_id).get("error")
                if failed:
                    raise EndNoteReadError("同步失败：" + failed)
            elif action in ("reconnect", "relocate"):
                path = str(self._absolute_path(options.get("path"))) if action == "relocate" else source["path"]
                if any(s["id"] != source_id and os.path.normcase(s["path"]) == os.path.normcase(path)
                       for s in self.state["sources"].values()):
                    raise EndNoteReadError("此路径已属于另一个已登记的库")
                snapshot = read_library(path)
                if source["identity"] and source["identity"] != snapshot["identity"]:
                    raise EndNoteReadError("请选择同一个库的新位置。其他库请使用「连接 EndNote 库」。")
                self._apply(dict(source, path=path, name=Path(path).stem, connected=True), snapshot)
            else:
                raise EndNoteReadError("未知的 EndNote 操作")
            self._wake.set()

    @staticmethod
    def _paper_id(source_id, record_id):
        return hashlib.sha256(f"{source_id}:{record_id}".encode()).hexdigest()[:32]

    def _legacy_export_ids(self, records, hidden):
        # Old .enw exports of EndNote cards omitted the Nexus label. Match only the
        # same bibliography in this library against an identifiable PDF-bearing export.
        anchors = {}
        for rid, item in records.items():
            pid = item["nexusId"]
            if pid and item["paths"] and rid not in hidden and self.store.find_paper(pid):
                key = json.dumps(item["paper"], sort_keys=True, ensure_ascii=False)
                anchors.setdefault(key, set()).add(pid)
        if not anchors:
            return {}
        aliases = {}
        for rid, item in records.items():
            if item["plain"]:
                key = json.dumps(item["paper"], sort_keys=True, ensure_ascii=False)
                candidates = anchors.get(key, ())
                if len(candidates) == 1:
                    aliases[rid] = next(iter(candidates))
        return aliases

    def _apply(self, source, snapshot):
        source_id = source["id"]
        records = snapshot["records"]
        hidden = set(source["hidden"])
        mapped = {}
        files = {}  # 每次同步重建，别把已删除条目的旧路径一直留在登记里
        linked_files = {}
        duplicate_cards = []
        available = []
        changes = []
        with self.store.paper_writes():
            legacy_ids = self._legacy_export_ids(records, hidden)
            for rid, item in records.items():
                if rid in hidden:
                    continue
                pid = self._paper_id(source_id, rid)
                old = self.store.find_paper(pid)
                paths = item["paths"]
                details = {"sourceId": source_id, "recordId": rid, "library": source["name"],
                           "notes": item["notes"], "pdfName": Path(paths[0]).name if paths else ""}
                reference = item["nexusId"] or legacy_ids.get(rid)
                original = self.store.find_paper(reference) if reference else None
                if original and original["id"] != pid:
                    unedited = old is None
                    if old is not None and item["plain"]:
                        baseline = normalize_paper(dict(item["paper"], id=pid, addedAt=old["addedAt"]))
                        unedited = (all(old.get(key) == value for key, value in baseline.items()
                                        if key != "updatedAt") and old.get("endnote") == details
                                    and not (old.get("folder") or old.get("arxivId")))
                    if unedited:
                        mapped[rid] = original["id"]
                        if old is not None:
                            duplicate_cards.append(pid)
                        if paths:
                            linked_files.setdefault(original["id"], []).append(paths[0])
                        continue
                mapped[rid] = pid
                files[pid] = paths
                patch = dict(normalize_paper(dict(item["paper"], id=pid), old), endnote=details)
                if old is None or any(patch.get(key) != old.get(key) for key in patch if key != "updatedAt"):
                    changes.append(patch)
                if paths:
                    stamp = self._file_stamp(Path(paths[0]))
                    if stamp:
                        available.append(pid)
                        if stamp != self._index_attempts.get(pid):
                            self._index[pid] = source_id

            sets = [{"id": gs["id"], "name": gs["name"], "groups": [
                {"id": group["id"], "name": group["name"], "total": len(group["records"]),
                 "papers": list(dict.fromkeys(mapped[r] for r in group["records"] if r in mapped))}
                for group in gs["groups"]]} for gs in snapshot["sets"]]
            updated = dict(source, identity=snapshot["identity"], files=files,
                           active=list(dict.fromkeys(mapped.values())), available=available, linkedFiles=linked_files,
                           duplicates=len(mapped) - len(set(mapped.values())), duplicateCards=duplicate_cards,
                           total=len(records), hiddenCount=len(records.keys() & hidden),
                           sets=sets, error="", lastSyncedAt=source.get("lastSyncedAt") or now_iso())
            previous = self.state["sources"].get(source_id, {})
            content_fields = ("active", "available", "files", "linkedFiles", "duplicateCards", "duplicates",
                              "sets", "total", "hiddenCount")
            if changes or any(updated[key] != previous.get(key) for key in content_fields):
                updated["revision"] = previous.get("revision", 0) + 1
            if changes or updated != previous:
                updated["lastSyncedAt"] = now_iso()
                self._save_source(updated, cards=changes)
            for paper in changes:
                self.services.library.index.set(paper)
            live = set(mapped.values())
            for pid in [pid for pid in self._index_attempts if pid not in live]:
                self._index_attempts.pop(pid, None)
        self._wake.set()
        return source_id

    def _snapshot(self, source):
        snapshot = read_library(source["path"])
        if source["identity"] and snapshot["identity"] != source["identity"]:
            raise EndNoteReadError("原位置出现了另一个库，请重新定位原库")
        return snapshot

    def _refresh(self, source, *, restore_hidden=False, snapshot=None):
        target = dict(source, hidden=[]) if restore_hidden else source
        try:
            self._apply(target, snapshot if snapshot is not None else self._snapshot(target))
        except (EndNoteReadError, OSError) as exc:
            self._save_source(dict(target, error=str(exc)))

    def pdf_path(self, paper):
        pid = paper["id"]
        source_id = (paper.get("endnote") or {}).get("sourceId")
        source = self.state["sources"].get(source_id) or {}
        for path in source.get("files", {}).get(pid, []):
            if path and self._file_stamp(Path(path)):
                return path
        for linked in self.state["sources"].values():
            if linked["connected"]:
                for path in linked.get("linkedFiles", {}).get(pid, ()):
                    if self._file_stamp(Path(path)):
                        return path
        return None

    @staticmethod
    def _file_stamp(path):
        try:
            info = path.stat()
        except OSError:
            return None
        if stat.S_ISREG(info.st_mode):
            return str(path), info.st_size, info.st_mtime_ns
        return None

    def hide(self, paper):
        entry = paper.get("endnote")
        if not entry:
            return
        with self._lock:
            pid = paper["id"]
            source = copy.deepcopy(self.state["sources"].get(entry["sourceId"]))
            if source:
                if pid in source["active"] and "hiddenCount" in source:
                    source["hiddenCount"] += 1
                source["hidden"] = list(dict.fromkeys([*source["hidden"], entry["recordId"]]))
                source["files"].pop(pid, None)
                source["active"] = [value for value in source["active"] if value != pid]
                source["available"] = [value for value in source.get("available", []) if value != pid]
                for group_set in source["sets"]:
                    for group in group_set["groups"]:
                        group["papers"] = [value for value in group["papers"] if value != pid]
                source["revision"] = source.get("revision", 0) + 1
                self._save_source(source)

    def collection_ids(self, value):
        source_id, colon, group_id = value.partition(":")
        if colon:
            source = self.get_source(source_id)
            if group_id == "all":
                return set(source["active"])
            for group_set in source["sets"]:
                if group_set["id"] == group_id:
                    return {pid for group in group_set["groups"] for pid in group["papers"]}
                for group in group_set["groups"]:
                    if group["id"] == group_id:
                        return set(group["papers"])
        raise EndNoteReadError("找不到该 EndNote 分组")

    def run_pending(self, limit=8):
        with self._lock:
            todo = [(pid, self._index.pop(pid)) for pid in list(self._index)[:limit]]
        for pid, source_id in todo:
            if self._stop.is_set() or not self.get_source(source_id)["connected"]:
                continue
            paper = self.store.find_paper(pid)
            path = self.store.original_pdf_path(paper)
            if not path:
                continue
            stamp = self._file_stamp(Path(path))
            if stamp:
                with self._lock:
                    if stamp == self._index_attempts.get(pid):
                        continue
                    self._index_attempts[pid] = stamp
                try:
                    self.services.extract_paper_fulltext(paper)
                except Exception as exc:
                    print("[endnote] PDF 索引失败：" + str(exc))

    def start(self):
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, name="endnote-sync", daemon=True)
            self._index_worker = threading.Thread(target=self._run_index, name="endnote-index", daemon=True)
            self._worker.start()
            self._index_worker.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        for worker in (self._worker, self._index_worker):
            if worker and worker is not threading.current_thread():
                worker.join(timeout=2)

    def _run(self):
        while not self._stop.is_set():
            for source_id in self.state["sources"]:
                if self._stop.is_set():
                    return
                try:
                    with self._lock:
                        source = self.get_source(source_id)
                    if not source["connected"]:
                        continue
                    # 读库可能是几十 MB 的磁盘 IO，放在锁外，否则整个 EndNote 面板都会卡住。
                    try:
                        snapshot = self._snapshot(source)
                    except (EndNoteReadError, OSError) as exc:
                        with self._lock:
                            self._save_source(dict(source, error=str(exc)))
                        continue
                    with self._lock:
                        latest = self.get_source(source_id)
                        if latest["connected"]:
                            self._refresh(latest, snapshot=snapshot)
                except Exception as exc:
                    print("[endnote] 同步文献库失败：" + str(exc))
            self._stop.wait(self.interval)

    def _run_index(self):
        while not self._stop.is_set():
            self._wake.wait()
            self._wake.clear()
            try:
                self.run_pending()
            except Exception as exc:
                print("[endnote] PDF 索引失败：" + str(exc))
            with self._lock:
                if self._index:
                    self._wake.set()
