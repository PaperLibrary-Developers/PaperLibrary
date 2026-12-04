"""EndNote sources, groups and linked PDF attachments."""
from __future__ import annotations

import copy
import hashlib
import json
import os
import stat
import threading
from pathlib import Path

from paperlib.adapters.endnote import EndNoteReadError, read_library
from paperlib.domain.repository import normalize_paper
from paperlib.util import now_iso, uid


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
                                hidden=hidden, revision=source.get("revision", 0)))
        return {"sources": sources}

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

    def _apply(self, source, snapshot):
        source_id = source["id"]
        records = snapshot["records"]
        hidden = set(source["hidden"])
        mapped = {}
        files = dict(source["files"])
        available = []
        changes = []
        with self.store.paper_writes():
            for rid, item in records.items():
                if rid in hidden:
                    continue
                pid = self._paper_id(source_id, rid)
                old = self.store.find_paper(pid)
                native = self.store.find_paper(item["nexusId"]) if item.get("nexusId") else None
                if old is None and native and not native.get("endnote"):
                    # A round-tripped record adds group membership to the existing Nexus card.
                    mapped[rid] = native["id"]
                    continue
                mapped[rid] = pid
                paths = item["paths"]
                files[pid] = paths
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
                 "papers": list(dict.fromkeys(mapped[r] for r in group["records"] if r in mapped))}
                for group in gs["groups"]]} for gs in snapshot["sets"]]
            updated = dict(source, identity=snapshot["identity"], files=files,
                           active=list(dict.fromkeys(mapped.values())), available=available,
                           total=len(records), hiddenCount=len(records.keys() & hidden),
                           sets=sets, error="", lastSyncedAt=source.get("lastSyncedAt") or now_iso())
            previous = self.state["sources"].get(source_id, {})
            content_fields = ("active", "available", "files", "sets", "total", "hiddenCount")
            if changes or any(updated[key] != previous.get(key) for key in content_fields):
                updated["revision"] = previous.get("revision", 0) + 1
            if changes or updated != previous:
                updated["lastSyncedAt"] = now_iso()
                self._save_source(updated, cards=changes)
            for paper in changes:
                self.services.library.index.set(paper)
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
            if stamp and stamp != self._index_attempts.get(pid):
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
                        if source["connected"]:
                            self._refresh(source)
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
