"""EndNote sources, groups and local PDF copies."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import stat
import tempfile
import threading
import time
from pathlib import Path

from paperlib.adapters.endnote import EndNoteReadError, read_library
from paperlib.assets import asset_path, sha256_file, unique_path
from paperlib.domain.repository import normalize_paper
from paperlib.util import now_iso, sanitize_file_name, uid


class EndNote:
    def __init__(self, services, *, interval=15):
        self.services = services
        self.store = services.db
        self.state = json.loads(self.store.repo.meta_get("endnote", '{"sources":{}}'))
        self.interval = interval
        self._lock = threading.RLock()
        self._index = {}
        self._index_attempts = {}
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._worker = None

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
            prefs = set(source.get("copyGroups", []))
            groups = [{"id": group_set["id"], "name": group_set["name"], "groups": [
                {"id": group["id"], "name": group["name"], "count": len(group["papers"]),
                 "total": group.get("total", len(group["papers"])),
                 "copy": group["id"] in prefs} for group in group_set["groups"]]}
                for group_set in source.get("sets", [])]
            entry = {key: source[key] for key in ("id", "path", "name", "connected", "lastSyncedAt", "error")}
            count = len(source.get("active", []))
            hidden = source.get("hiddenCount", len(source.get("hidden", [])))
            sources.append(dict(entry, sets=groups, count=count, total=source.get("total", count + hidden), hidden=hidden))
        return {"sources": sources}

    @staticmethod
    def _library_path(value):
        if not isinstance(value, str) or not value.strip() or "\0" in value:
            raise EndNoteReadError("请填写 EndNote 的 .enl 文件路径")
        path = Path(value.strip().strip('"')).expanduser()
        if not path.is_absolute():
            raise EndNoteReadError("请填写 .enl 文件的完整路径")
        return str(path.resolve())

    def connect(self, value):
        path = self._library_path(value)
        with self._lock:
            current = next((s for s in self.state["sources"].values()
                            if os.path.normcase(s["path"]) == os.path.normcase(path)), None)
            snapshot = read_library(path)
            source = {"id": uid(), "hidden": [], "copyGroups": [], "files": {}, "identity": ""} if current is None else current
            if source["identity"] and snapshot["identity"] != source["identity"]:
                raise EndNoteReadError("这个位置的文件已换成另一个库，请为新库使用独立路径")
            return self._apply(dict(source, path=path, name=Path(path).stem, connected=True), snapshot)

    def action(self, source_id, action, **options):
        with self._lock:
            source = self.get_source(source_id)
            if action == "disconnect":
                self._save_source(dict(source, connected=False, error=""))
            elif action in ("sync", "restore"):
                if not source["connected"]:
                    raise EndNoteReadError("请先重新连接该 EndNote 库")
                self._refresh(source, restore_hidden=action == "restore")
            elif action in ("reconnect", "relocate"):
                path = self._library_path(options.get("path")) if action == "relocate" else source["path"]
                if any(s["id"] != source_id and os.path.normcase(s["path"]) == os.path.normcase(path)
                       for s in self.state["sources"].values()):
                    raise EndNoteReadError("此路径已属于另一个已登记的库")
                snapshot = read_library(path)
                if source["identity"] and source["identity"] != snapshot["identity"]:
                    raise EndNoteReadError("请选择同一个库的新位置。其他库请使用「连接 EndNote 库」。")
                self._apply(dict(source, path=path, name=Path(path).stem, connected=True), snapshot)
            elif action == "copy":
                group_id = options.get("group")
                if not any(g["id"] == group_id for gs in source["sets"] for g in gs["groups"]):
                    raise EndNoteReadError("找不到该 EndNote 分组")
                selected = set(source.get("copyGroups", []))
                if options.get("enabled") is True:
                    selected.add(group_id)
                else:
                    selected.discard(group_id)
                self._save_source(dict(source, copyGroups=sorted(selected)))
            else:
                raise EndNoteReadError("未知的 EndNote 操作")
            self._wake.set()

    @staticmethod
    def _paper_id(source_id, record_id):
        return hashlib.sha256(f"{source_id}:{record_id}".encode()).hexdigest()[:32]

    def _apply(self, source, snapshot):
        source_id = source["id"]
        records = snapshot["records"]
        hidden = set(source["hidden"])
        mapped = {rid: self._paper_id(source_id, rid) for rid in records if rid not in hidden}
        files = dict(source["files"])
        available = []
        changes = []
        with self.store.paper_writes():
            for rid, pid in mapped.items():
                item = records[rid]
                paths = item["paths"]
                files[pid] = paths
                old = self.store.find_paper(pid)
                details = {"sourceId": source_id, "recordId": rid, "library": source["name"],
                           "notes": item["notes"], "pdfName": Path(paths[0]).name if paths else ""}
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
                 "papers": [mapped[r] for r in group["records"] if r in mapped]}
                for group in gs["groups"]]} for gs in snapshot["sets"]]
            updated = dict(source, identity=snapshot["identity"], files=files, active=list(mapped.values()), available=available,
                           total=len(records), hiddenCount=len(records.keys() & hidden),
                           sets=sets, error="", lastSyncedAt=source.get("lastSyncedAt") or now_iso())
            if changes or updated != self.state["sources"].get(source_id):
                updated["lastSyncedAt"] = now_iso()
                self._save_source(updated, cards=changes)
            if changes:
                self.services.library.reindex()
        self._wake.set()
        return source_id

    def _refresh(self, source, *, restore_hidden=False):
        try:
            snapshot = read_library(source["path"])
            if source["identity"] and snapshot["identity"] != source["identity"]:
                raise EndNoteReadError("原位置出现了另一个库，请重新定位原库")
            self._apply(dict(source, hidden=[]) if restore_hidden else source, snapshot)
        except (EndNoteReadError, OSError) as exc:
            self._save_source(dict(source, error=str(exc)))

    def pdf_path(self, paper):
        source_id = (paper.get("endnote") or {}).get("sourceId")
        source = self.state["sources"].get(source_id) or {}
        paths = source.get("files", {}).get(paper["id"], [])
        if paths and self._file_stamp(Path(paths[0])):
            return paths[0]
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

    def _copy_pdf(self, paper, source_path):
        base = sanitize_file_name(Path(source_path).stem, 70) or "paper"
        folder = "EndNote 副本/" + paper["endnote"]["sourceId"]
        relative_dir = asset_path(self.store.papers_dir, folder)
        if relative_dir is None:
            raise OSError("本地副本目录不可用")
        relative_dir.mkdir(parents=True, exist_ok=True)
        dest = unique_path(relative_dir / (paper["id"] + "-" + base + ".pdf"))
        with tempfile.NamedTemporaryFile(dir=relative_dir, suffix=".tmp", delete=False) as temporary:
            staged = Path(temporary.name)
        try:
            before = Path(source_path).stat()
            shutil.copyfile(source_path, staged)
            after = Path(source_path).stat()
            if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
                raise OSError("PDF 正在更新")
            digest = sha256_file(staged)
            if not digest:
                raise OSError("无法校验 PDF 副本")
            with self.store.paper_writes():
                current = self.store.find_paper(paper["id"])
                if not current or self._has_copy(current):
                    return
                existing = next((p for p in self.store.list_papers() if p["id"] != current["id"]
                                 and p.get("pdfSha256") == digest and self._has_copy(p)), None)
                if existing:
                    self.store.patch_paper(current["id"], {"pdfFile": existing["pdfFile"],
                                                           "folder": existing.get("folder") or "", "pdfSha256": digest})
                    return
                staged.rename(dest)
                try:
                    self.store.patch_paper(paper["id"], {"pdfFile": dest.relative_to(self.store.papers_dir).as_posix(),
                                                          "folder": folder, "pdfSha256": digest, "updatedAt": now_iso()})
                except Exception:
                    dest.unlink(missing_ok=True)
                    raise
        finally:
            staged.unlink(missing_ok=True)

    def _has_copy(self, paper):
        path = self.store.path_for_paper_file(paper["pdfFile"]) if paper.get("pdfFile") else None
        return bool(path and self._file_stamp(Path(path)))

    def run_pending(self, limit=8):
        with self._lock:
            copied = 0
            for source in self.state["sources"].values():
                if not source["connected"] or not source["copyGroups"]:
                    continue
                selected = set(source["copyGroups"])
                paper_ids = {pid for gs in source["sets"] for g in gs["groups"] if g["id"] in selected for pid in g["papers"]}
                for pid in sorted(paper_ids):
                    if copied >= limit or self._stop.is_set():
                        break
                    paper = self.store.find_paper(pid)
                    pdf = self.pdf_path(paper) if paper and not self._has_copy(paper) else None
                    if pdf:
                        try:
                            self._copy_pdf(paper, pdf)
                        except OSError as exc:
                            self._save_source(dict(self.get_source(source["id"]), error="复制 PDF 失败：" + str(exc)))
                        copied += 1

            todo = [(pid, self._index.pop(pid)) for pid in list(self._index)[:limit]]
        for pid, source_id in todo:
            if self._stop.is_set() or not self.get_source(source_id)["connected"]:
                continue
            paper = self.store.find_paper(pid)
            path = self.store.original_pdf_path(paper)
            if not path:
                continue
            stamp = self._file_stamp(Path(path))
            if stamp and stamp != self._index_attempts.get(pid):
                self._index_attempts[pid] = stamp
                self.services.extract_paper_fulltext(paper)

    def start(self):
        if self._worker is None:
            self._worker = threading.Thread(target=self._run, name="endnote-sync", daemon=True)
            self._worker.start()

    def stop(self):
        self._stop.set()
        self._wake.set()
        if self._worker and self._worker is not threading.current_thread():
            self._worker.join(timeout=2)

    def _run(self):
        next_refresh = 0.0
        while not self._stop.is_set():
            try:
                if time.monotonic() >= next_refresh:
                    next_refresh = time.monotonic() + self.interval
                    with self._lock:
                        for source in self.state["sources"].values():
                            if source["connected"]:
                                self._refresh(source)
                self.run_pending()
            except Exception as exc:  # Keep the worker available after an unexpected local storage error.
                print("[endnote] " + str(exc))
            self._wake.wait(min(2, self.interval))
            self._wake.clear()
