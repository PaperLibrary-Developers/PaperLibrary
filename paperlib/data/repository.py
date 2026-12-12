"""领域数据访问（SQL 只在这里出现）。

对上层暴露「论文全量记录」：papers.data 是完整卡片 JSON，attachments/chat/tags 从
各自的表装配回来（它们在库里是规范化的，在 API 形状里是内嵌数组）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
from collections import defaultdict, deque
from itertools import islice
from pathlib import Path

from paperlib.data import schema
from paperlib.util import ensure_dir, now_iso


def _loads(text, fallback):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return fallback


class Repository:
    def __init__(self, data_dir):
        self.data_dir = Path(data_dir)
        ensure_dir(self.data_dir)
        self.db_path = self.data_dir / "library.db"
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA foreign_keys=ON")
        schema.init_schema(self.conn)
        self._body_revision = 0
        self._body_changes = deque(maxlen=1024)
        self._body_count_cursor = None
        self._body_count = 0
        self._body_ids_cursor = None
        self._body_ids_cache = frozenset()

    # ------------------------------------------------------------------ 基础
    def close(self):
        with self._lock:
            self.conn.close()

    def meta_get(self, key, default=None):
        with self._lock:
            row = self.conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
        if row is None:
            return default
        return row["value"]

    def meta_set(self, key, value):
        with self._lock, self.conn:
            self._set_meta(key, value)

    def _set_meta(self, key, value):
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES(?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, "" if value is None else str(value)),
        )

    # ------------------------------------------------------------------ 论文
    def _assemble(self, row, tags, attachments, chat):
        paper = _loads(row["data"], {})
        paper["id"] = row["id"]
        paper["title"] = row["title"]
        paper["year"] = row["year"]
        paper["venue"] = row["venue"] or paper.get("venue", "")
        paper["type"] = row["type"]
        paper["status"] = row["status"]
        paper["rating"] = row["rating"]
        paper["starred"] = bool(row["starred"])
        if row["folder"]:
            paper["folder"] = row["folder"]
        else:
            # folder 列是唯一真源：列空了就必须把 JSON 里的旧值删掉，
            # 否则「移动到根目录」会被 data JSON 里的旧路径盖回去。
            paper.pop("folder", None)
        if row["arxiv_id"]:
            paper["arxivId"] = row["arxiv_id"]
        paper["doi"] = row["doi"]
        paper["pdfFile"] = row["pdf_file"]
        paper["addedAt"] = row["added_at"]
        paper["updatedAt"] = row["updated_at"]
        stored_tags = paper.get("tags")
        paper["tags"] = [str(t) for t in stored_tags] if isinstance(stored_tags, list) and stored_tags else tags
        paper["attachments"] = attachments
        paper["chat"] = chat
        return paper

    def _load_relations(self, paper_id=None):
        where = "" if paper_id is None else " WHERE paper_id = ?"
        params = () if paper_id is None else (paper_id,)
        tags = defaultdict(list)
        attachments = defaultdict(list)
        chat = defaultdict(list)
        for r in self.conn.execute(
                "SELECT paper_id, tag FROM paper_tags" + where + " ORDER BY paper_id, tag", params):
            tags[r["paper_id"]].append(r["tag"])
        for r in self.conn.execute(
                "SELECT paper_id, file, original_name, size, kind, has_text, text_chars, added_at "
                "FROM attachments" + where + " ORDER BY rowid", params):
            attachments[r["paper_id"]].append({
                "file": r["file"], "originalName": r["original_name"], "size": r["size"],
                "kind": r["kind"], "hasText": bool(r["has_text"]), "textChars": r["text_chars"],
                "addedAt": r["added_at"],
            })
        for r in self.conn.execute(
                "SELECT paper_id, role, content, at, model, sources, images, usage "
                "FROM chat_messages" + where + " ORDER BY id", params):
            chat[r["paper_id"]].append({
                "role": r["role"], "content": r["content"], "at": r["at"],
                "model": r["model"], "sources": _loads(r["sources"], []),
                "images": int(r["images"] or 0),
                "usage": _loads(r["usage"], None) if r["usage"] else None,
            })
        return tags, attachments, chat

    def list_papers(self):
        with self._lock:
            rows = self.conn.execute("SELECT * FROM papers ORDER BY added_at DESC, rowid DESC").fetchall()
            if not rows:
                return []
            tags, attachments, chat = self._load_relations()
            return [self._assemble(row, tags[row["id"]], attachments[row["id"]], chat[row["id"]])
                    for row in rows]

    def get_paper(self, paper_id):
        with self._lock:
            row = self.conn.execute("SELECT * FROM papers WHERE id = ?", (paper_id,)).fetchone()
            if not row:
                return None
            tags, attachments, chat = self._load_relations(row["id"])
            return self._assemble(row, tags[row["id"]], attachments[row["id"]], chat[row["id"]])

    def save_paper(self, paper):
        self.write_papers((paper,))

    def write_papers(self, papers=(), removed=(), updated_at=None, *, previous=None, previous_by_id=None,
                     folder_relocation=None, metadata=None):
        """Commit card records, related rows and library metadata together."""
        removed = tuple(removed)
        with self._lock:
            with self.conn:
                for paper in papers:
                    self._save_paper(paper, previous_by_id.get(paper["id"]) if previous_by_id is not None else previous)
                for paper_id in removed:
                    self._delete_paper(paper_id)
                if folder_relocation is not None:
                    self._relocate_folder_order(*folder_relocation)
                if updated_at is not None:
                    self._set_meta("updatedAt", updated_at)
                for key, value in (metadata or {}).items():
                    self._set_meta(key, value)
            for paper_id in removed:
                self._record_body_change(paper_id)

    def folder_order(self):
        with self._lock:
            return dict(self.conn.execute("SELECT path, sort FROM folders WHERE sort > 0").fetchall())

    def _save_folder_order(self, paths_and_ranks):
        self.conn.executemany(
            "INSERT INTO folders (path, name, parent, sort) VALUES (?,?,?,?) "
            "ON CONFLICT(path) DO UPDATE SET sort=excluded.sort",
            ((path, path.rpartition("/")[2], path.rpartition("/")[0], rank) for path, rank in paths_and_ranks),
        )

    def set_folder_order(self, paths):
        with self._lock, self.conn:
            self._save_folder_order((path, rank) for rank, path in enumerate(paths, 1))

    def _relocate_folder_order(self, path, new_path):
        predicate = "path = ? OR substr(path, 1, length(?)) = ?"
        params = (path, path + "/", path + "/")
        rows = self.conn.execute("SELECT path, sort FROM folders WHERE " + predicate, params).fetchall()
        self.conn.execute("DELETE FROM folders WHERE " + predicate, params)
        if new_path is not None:
            self._save_folder_order((new_path + row["path"][len(path):], row["sort"]) for row in rows)

    def _save_paper(self, paper, previous=None):
        data = dict(paper)
        data.pop("attachments", None)
        data.pop("chat", None)
        self.conn.execute(
            "INSERT INTO papers(id,title,year,venue,journal,type,status,rating,starred,folder,"
            "arxiv_id,doi,pdf_file,added_at,updated_at,data) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(id) DO UPDATE SET title=excluded.title, year=excluded.year, "
            "venue=excluded.venue, journal=excluded.journal, type=excluded.type, "
            "status=excluded.status, rating=excluded.rating, starred=excluded.starred, "
            "folder=excluded.folder, arxiv_id=excluded.arxiv_id, doi=excluded.doi, "
            "pdf_file=excluded.pdf_file, added_at=excluded.added_at, "
            "updated_at=excluded.updated_at, data=excluded.data",
            (
                paper.get("id"), paper.get("title") or "", paper.get("year"),
                paper.get("venue") or "", paper.get("journal") or "",
                paper.get("type") or "journal", paper.get("status") or "unread",
                int(paper.get("rating") or 0), 1 if paper.get("starred") else 0,
                paper.get("folder") or "", paper.get("arxivId") or "",
                paper.get("doi") or "", paper.get("pdfFile") or "",
                paper.get("addedAt") or "", paper.get("updatedAt") or "",
                json.dumps(data, ensure_ascii=False),
            ),
        )
        paper_id = paper["id"]
        if previous is None or paper.get("tags") != previous.get("tags"):
            self._save_tags(paper_id, paper.get("tags") or [])
        if previous is None or paper.get("attachments") != previous.get("attachments"):
            self._save_attachments(paper_id, paper.get("attachments") or [])
        if "chat" in paper and (previous is None or paper["chat"] != previous.get("chat")):
            self._save_chat(paper_id, paper["chat"] or [])

    def _save_tags(self, paper_id, tags):
        self.conn.execute("DELETE FROM paper_tags WHERE paper_id = ?", (paper_id,))
        seen = set()
        for tag in tags:
            name = str(tag or "").strip()
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            self.conn.execute("INSERT OR IGNORE INTO tags(name) VALUES(?)", (name,))
            self.conn.execute("INSERT OR IGNORE INTO paper_tags(paper_id, tag) VALUES(?,?)", (paper_id, name))

    def _save_attachments(self, paper_id, attachments):
        self.conn.execute("DELETE FROM attachments WHERE paper_id = ?", (paper_id,))
        for att in attachments:
            self.conn.execute(
                "INSERT OR REPLACE INTO attachments(paper_id,file,original_name,size,kind,has_text,"
                "text_chars,added_at) VALUES(?,?,?,?,?,?,?,?)",
                (paper_id, att.get("file") or "", att.get("originalName") or "",
                 int(att.get("size") or 0), att.get("kind") or "other",
                 1 if att.get("hasText") else 0, int(att.get("textChars") or 0),
                 att.get("addedAt") or ""),
            )

    def save_chat(self, paper_id, messages):
        with self._lock, self.conn:
            self._save_chat(paper_id, messages)

    def _save_chat(self, paper_id, messages):
        self.conn.execute("DELETE FROM chat_messages WHERE paper_id = ?", (paper_id,))
        for msg in messages:
            self.conn.execute(
                "INSERT INTO chat_messages(paper_id,role,content,at,model,sources,images,usage) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (paper_id, msg.get("role") or "user", msg.get("content") or "",
                 msg.get("at") or "", msg.get("model") or "",
                 json.dumps(msg.get("sources") or [], ensure_ascii=False),
                 int(msg.get("images") or 0),
                 json.dumps(msg.get("usage"), ensure_ascii=False) if msg.get("usage") else ""),
            )

    def delete_paper(self, paper_id):
        self.write_papers(removed=(paper_id,))

    def _delete_paper(self, paper_id):
        self.conn.execute("DELETE FROM papers WHERE id = ?", (paper_id,))
        self.conn.execute("DELETE FROM paper_tags WHERE paper_id = ?", (paper_id,))
        self.conn.execute("DELETE FROM attachments WHERE paper_id = ?", (paper_id,))
        self.conn.execute("DELETE FROM chat_messages WHERE paper_id = ?", (paper_id,))
        self.conn.execute("DELETE FROM figures WHERE paper_id = ?", (paper_id,))
        self.conn.execute("DELETE FROM analysis WHERE paper_id = ?", (paper_id,))
        self.conn.execute("DELETE FROM paper_text WHERE paper_id = ?", (paper_id,))

    def count_papers(self):
        with self._lock:
            return int(self.conn.execute("SELECT COUNT(*) FROM papers").fetchone()[0])

    def updated_at(self):
        with self._lock:
            row = self.conn.execute("SELECT MAX(updated_at) AS t FROM papers").fetchone()
        return (row["t"] if row and row["t"] else "") or now_iso()

    # ------------------------------------------------------------------ 全文
    def get_text(self, key):
        with self._lock:
            row = self.conn.execute("SELECT text FROM paper_text WHERE paper_id = ?", (key,)).fetchone()
        return row["text"] if row else ""

    def set_text(self, key, text, updated_at=None):
        text = str(text or "")
        with self._lock:
            with self.conn:
                self.conn.execute(
                    "INSERT INTO paper_text(paper_id,text,chars,updated_at) VALUES(?,?,?,?) "
                    "ON CONFLICT(paper_id) DO UPDATE SET text=excluded.text, chars=excluded.chars, "
                    "updated_at=excluded.updated_at",
                    (key, text, len(text), updated_at or now_iso()),
                )
            self._record_body_change(key)

    def delete_text(self, key):
        with self._lock:
            with self.conn:
                self.conn.execute("DELETE FROM paper_text WHERE paper_id = ?", (key,))
            self._record_body_change(key)

    def _record_body_change(self, key):
        if not str(key).startswith("att-"):
            self._body_revision += 1
            self._body_changes.appendleft(str(key))

    def _body_state(self):
        external = self.conn.execute("PRAGMA data_version").fetchone()[0]
        return self._body_revision, external

    def body_index_changes(self, cursor):
        """返回索引游标、是否重建及待更新的正文 ID（含已删除项）。"""
        with self._lock:
            current = self._body_state()
            if cursor is not None and cursor[1] == current[1]:
                pending = self._body_revision - cursor[0]
                if pending <= len(self._body_changes):
                    return current, False, tuple(dict.fromkeys(islice(self._body_changes, pending)))
            rows = self.conn.execute(
                "SELECT paper_id FROM paper_text WHERE substr(paper_id,1,4) != 'att-' AND chars > 0"
            )
            return current, True, tuple(row["paper_id"] for row in rows)

    def read_body_batch(self, keys, char_limit=None):
        if not keys:
            return {}
        placeholders = ",".join("?" for _ in keys)
        with self._lock:
            rows = self.conn.execute(
                "SELECT paper_id, text FROM paper_text WHERE chars > 0 AND paper_id IN (" + placeholders + ")",
                keys,
            )
            if char_limit is None:
                return {row["paper_id"]: row["text"] for row in rows}
            return {row["paper_id"]: row["text"][:char_limit] for row in rows}

    def body_text_ids(self):
        with self._lock:
            current = self._body_state()
            if self._body_ids_cursor != current:
                rows = self.conn.execute(
                    "SELECT paper_id FROM paper_text WHERE substr(paper_id,1,4) != 'att-' AND chars > 0"
                )
                self._body_ids_cache = frozenset(row["paper_id"] for row in rows)
                self._body_ids_cursor = current
            return self._body_ids_cache

    def count_body_texts(self):
        with self._lock:
            current = self._body_state()
            if self._body_count_cursor != current:
                self._body_count = self.conn.execute(
                    "SELECT COUNT(*) FROM paper_text WHERE substr(paper_id,1,4) != 'att-' AND chars > 0"
                ).fetchone()[0]
                self._body_count_cursor = current
            return self._body_count

    def text_chars(self, key):
        with self._lock:
            row = self.conn.execute("SELECT chars FROM paper_text WHERE paper_id = ?", (key,)).fetchone()
        return int(row["chars"]) if row else 0

    def list_text_keys(self):
        with self._lock:
            return [r["paper_id"] for r in self.conn.execute("SELECT paper_id FROM paper_text")]

    # ------------------------------------------------------------------ 图表
    def list_figures(self, paper_id=None):
        with self._lock:
            if paper_id:
                rows = self.conn.execute(
                    "SELECT * FROM figures WHERE paper_id = ? ORDER BY fig_index, id", (paper_id,)).fetchall()
            else:
                rows = self.conn.execute("SELECT * FROM figures ORDER BY paper_id, fig_index, id").fetchall()
        return [dict(r) for r in rows]

    def count_figures(self):
        with self._lock:
            return int(self.conn.execute("SELECT COUNT(*) FROM figures").fetchone()[0])

    def get_figure_by_id(self, figure_id):
        with self._lock:
            row = self.conn.execute("SELECT * FROM figures WHERE id=?", (figure_id,)).fetchone()
        return dict(row) if row else None

    def figure_image_paths(self):
        with self._lock:
            return [row[0] for row in self.conn.execute("SELECT DISTINCT image_path FROM figures")]

    def get_figure(self, paper_id, figure_id):
        with self._lock:
            row = self.conn.execute(
                "SELECT * FROM figures WHERE paper_id = ? AND id = ?", (paper_id, figure_id)
            ).fetchone()
        return dict(row) if row is not None else None

    def insert_figures(self, paper_id, figures, replace=True):
        with self._lock, self.conn:
            if replace:
                self.conn.execute("DELETE FROM figures WHERE paper_id = ?", (paper_id,))
            for fig in figures:
                # Only the re-extractor can restore a manual row's original primary key.
                if replace and fig.get("_manualId") and fig.get("figureType") == "manual":
                    self.conn.execute(
                        "INSERT INTO figures(id,paper_id,fig_index,image_path,caption,figure_type,pdf_location,created_at)"
                        " VALUES(?,?,?,?,?,'manual',?,?)",
                        (fig["_manualId"], paper_id, fig["figIndex"], fig["imagePath"], fig["caption"],
                         json.dumps(fig["pdfLocation"]), fig["createdAt"]))
                    continue
                self.conn.execute(
                    "INSERT INTO figures(paper_id,fig_index,image_path,caption,context_text,"
                    "ai_description,figure_type,ai_conclusion,pdf_location,created_at) VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (paper_id, int(fig.get("figIndex") or 0), fig.get("imagePath") or "",
                     fig.get("caption") or "", fig.get("contextText") or "",
                     fig.get("aiDescription") or "", fig.get("figureType") or "",
                     fig.get("aiConclusion") or "", json.dumps(fig.get("pdfLocation") or {}),
                     fig.get("createdAt") or now_iso()),
                )

    def edit_crop(self, original, caption, location, image_path):
        with self._lock, self.conn:
            cur = self.conn.execute(
                "UPDATE figures SET caption=?,pdf_location=?,image_path=? WHERE id=? AND paper_id=? "
                "AND figure_type='manual' AND pdf_location=? AND image_path=?",
                (caption, json.dumps(location), image_path, original["id"], original["paper_id"],
                 original["pdf_location"], original["image_path"]))
            if not cur.rowcount:
                raise ValueError("图片已变化，请重新打开。")

    def delete_figure(self, figure_id):
        """删一条图表记录，返回被删的行（找不到返回 None）。"""
        with self._lock, self.conn:
            row = self.conn.execute(
                "SELECT * FROM figures WHERE id = ?", (figure_id,)).fetchone()
            if row is None:
                return None
            deleted = dict(row)
            self.conn.execute("DELETE FROM figures WHERE id = ?", (figure_id,))
        return deleted

    def figures_for_export(self):
        return self.list_figures()

    # ------------------------------------------------------------------ 分析
    def figure_readings(self, paper_id, *, include_text=False):
        # The gallery only needs keys. For model context, never deserialize entire chat histories.
        columns = ("kind, CASE WHEN json_valid(payload) THEN substr(json_extract(payload, '$.text'), 1, 1200) END"
                   if include_text else "kind, NULL")
        with self._lock:
            rows = self.conn.execute(
                f"SELECT {columns} FROM analysis WHERE paper_id=? AND kind GLOB 'figure-reading-v1:*'",
                (paper_id,)).fetchall()
        return {row[0]: row[1] for row in rows}

    def trim_syntheses(self, paper_id, keep):
        with self._lock, self.conn:
            self.conn.execute(
                "DELETE FROM analysis WHERE paper_id=? AND kind IN ("
                "SELECT kind FROM analysis WHERE paper_id=? AND kind GLOB 'desk-synthesis-v2:*' "
                "ORDER BY updated_at DESC, rowid DESC LIMIT -1 OFFSET ?)", (paper_id, paper_id, keep))

    def get_analysis(self, paper_id, kind):
        with self._lock:
            row = self.conn.execute(
                "SELECT payload FROM analysis WHERE paper_id = ? AND kind = ?", (paper_id, kind)).fetchone()
        return _loads(row["payload"], None) if row else None

    def save_analysis(self, paper_id, kind, payload):
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO analysis(paper_id,kind,payload,updated_at) VALUES(?,?,?,?) "
                "ON CONFLICT(paper_id,kind) DO UPDATE SET payload=excluded.payload, "
                "updated_at=excluded.updated_at",
                (paper_id, kind, json.dumps(payload, ensure_ascii=False), now_iso()),
            )

    def rename_analysis(self, paper_id, old_kind, new_kind):
        with self._lock, self.conn:
            self.conn.execute("UPDATE OR REPLACE analysis SET kind = ? WHERE paper_id = ? AND kind = ?",
                              (new_kind, paper_id, old_kind))

    def delete_analysis(self, paper_id, kind):
        with self._lock, self.conn:
            self.conn.execute("DELETE FROM analysis WHERE paper_id = ? AND kind = ?", (paper_id, kind))

    def list_analysis(self, kind=None, limit=100):
        with self._lock:
            if kind:
                rows = self.conn.execute(
                    "SELECT paper_id, kind, payload, updated_at FROM analysis WHERE kind = ? "
                    "ORDER BY updated_at DESC LIMIT ?", (kind, limit)).fetchall()
            else:
                rows = self.conn.execute(
                    "SELECT paper_id, kind, payload, updated_at FROM analysis "
                    "ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        return [{"paperId": r["paper_id"], "kind": r["kind"],
                 "payload": _loads(r["payload"], None), "updatedAt": r["updated_at"]} for r in rows]

    # ------------------------------------------------------------------ 旧 id / 任务
    def set_legacy_id(self, legacy_id, paper_id, source="paperlibrary"):
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT OR REPLACE INTO legacy_ids(legacy_id,paper_id,source) VALUES(?,?,?)",
                (str(legacy_id), paper_id, source),
            )

    def get_legacy_id(self, legacy_id):
        with self._lock:
            row = self.conn.execute(
                "SELECT paper_id FROM legacy_ids WHERE legacy_id = ?", (str(legacy_id),)).fetchone()
        return row["paper_id"] if row else None

    def save_job(self, job_id, kind, status, payload=None):
        with self._lock, self.conn:
            self.conn.execute(
                "INSERT INTO jobs(id,kind,status,payload,created_at,updated_at) VALUES(?,?,?,?,?,?) "
                "ON CONFLICT(id) DO UPDATE SET status=excluded.status, payload=excluded.payload, "
                "updated_at=excluded.updated_at",
                (job_id, kind, status, json.dumps(payload or {}, ensure_ascii=False),
                 now_iso(), now_iso()),
            )

    def get_job(self, job_id):
        with self._lock:
            row = self.conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            return None
        data = dict(row)
        data["payload"] = _loads(data.get("payload"), {})
        return data

    def list_jobs(self, limit=50):
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM jobs ORDER BY updated_at DESC LIMIT ?", (limit,)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = _loads(d.get("payload"), {})
            out.append(d)
        return out
