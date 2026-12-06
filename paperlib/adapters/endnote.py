"""Read EndNote library snapshots and format tagged EndNote import files."""
from __future__ import annotations

import re
import sqlite3
import struct
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path
from urllib.parse import quote, unquote
from urllib.request import url2pathname

from paperlib.assets import asset_path


class EndNoteReadError(ValueError):
    pass


NEXUS_LABEL = "PaperLibrary Nexus:"
ENDNOTE_TYPES = {
    "journal": "Journal Article", "conference": "Conference Paper", "preprint": "Unpublished Work",
    "book": "Book", "thesis": "Thesis", "report": "Report", "web": "Web Page", "other": "Generic",
}
XML_TYPES = {"journal": 17, "conference": 47, "preprint": 34, "book": 6,
             "thesis": 32, "report": 27, "web": 12, "other": 13}
LIBRARY_TYPES = {0: "journal", 33: "conference", 37: "preprint", 1: "book",
                 2: "thesis", 10: "report", 16: "web"}


def format_endnote(papers):
    records = []
    for paper in papers:
        kind = paper.get("type")
        fields = [("0", ENDNOTE_TYPES.get(kind, "Generic")), ("T", paper.get("title"))]
        fields.extend(("A", author) for author in paper.get("authors", []))
        fields.extend((tag, paper.get(key)) for tag, key in (
            ("D", "year"), ("J" if kind == "journal" else "B", "venue"), ("V", "volume"),
            ("N", "issue"), ("P", "pages"), ("I", "publisher"), ("R", "doi"), ("U", "url"), ("X", "summary"),
        ))
        fields.extend(("K", keyword) for keyword in paper.get("keywords", []))
        if kind == "preprint":
            fields.append(("9", "Preprint"))
        fields.append(("F", NEXUS_LABEL + paper["id"]))
        # A newline could become a second tag or a separate record in the import filter.
        lines = []
        for tag, value in fields:
            cleaned = " ".join(str(value or "").replace("\0", "").splitlines()).strip()
            if cleaned:
                lines.append(f"%{tag} {cleaned}")
        records.append("\r\n".join(lines))
    return "\r\n\r\n".join(records) + "\r\n"


def write_library_import(destination, papers, pdfs):
    """Write the EndNote XML import used by the Windows desktop application."""
    def field(parent, tag, value):
        if value:
            clean = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]", "", str(value))
            if clean:
                ET.SubElement(parent, tag).text = clean

    root = ET.Element("xml")
    records = ET.SubElement(root, "records")
    for index, paper in enumerate(papers):
        record = ET.SubElement(records, "record")
        kind = paper.get("type")
        ET.SubElement(record, "ref-type", name=ENDNOTE_TYPES.get(kind, "Generic")).text = str(XML_TYPES.get(kind, 13))
        if paper.get("authors"):
            authors = ET.SubElement(ET.SubElement(record, "contributors"), "authors")
            for author in paper["authors"]:
                field(authors, "author", author)
        titles = ET.SubElement(record, "titles")
        field(titles, "title", paper["title"])
        field(titles, "secondary-title", paper.get("venue"))
        if kind == "journal" and paper.get("venue"):
            field(ET.SubElement(record, "periodical"), "full-title", paper["venue"])
        for tag, key in (("pages", "pages"), ("volume", "volume"), ("number", "issue")):
            field(record, tag, paper.get(key))
        if paper.get("keywords"):
            keywords = ET.SubElement(record, "keywords")
            for keyword in paper["keywords"]:
                field(keywords, "keyword", keyword)
        if paper.get("year"):
            field(ET.SubElement(record, "dates"), "year", paper["year"])
        field(record, "publisher", paper.get("publisher"))
        field(record, "abstract", paper.get("summary"))
        field(record, "label", NEXUS_LABEL + paper["id"])
        if kind == "preprint":
            field(record, "work-type", "Preprint")
        path = pdfs.get(paper["id"])
        if paper.get("url") or path:
            urls = ET.SubElement(record, "urls")
            if paper.get("url"):
                field(ET.SubElement(urls, "web-urls"), "url", paper["url"])
            if path:
                # 文件名里的空格、#、% 必须转义，否则 EndNote 会把后面的部分当片段或查询串截掉。
                field(ET.SubElement(urls, "pdf-urls"), "url",
                      f"internal-pdf://nexus-import-{index}/{quote(path.name, safe='')}")
        field(record, "electronic-resource-num", paper.get("doi"))
    ET.ElementTree(root).write(destination, encoding="utf-8", xml_declaration=True)


def _attachment(folder, value):
    value = str(value or "").strip()
    if value.startswith("internal-pdf://"):
        value = unquote(value.removeprefix("internal-pdf://"))
    elif value.startswith("file://"):
        # 不走 urlsplit：里面的 # 和 ? 会被当成片段/查询串，把后半段路径整段丢掉。
        rest = value.removeprefix("file://")
        if rest.lower().startswith("localhost/"):
            rest = rest[len("localhost"):]
        elif rest.startswith("/") and len(rest) > 2 and rest[2] == ":":
            rest = rest[1:]
        value = url2pathname(rest)
    if not value or "\0" in value:
        return None
    path = Path(value)
    if path.suffix.lower() != ".pdf":
        return None
    if path.is_absolute():
        return str(path)
    resolved = asset_path(folder / "PDF", value)
    return str(resolved) if resolved else None


def _groups(db, active_ids):
    groups = {}
    for spec, members in db.execute("SELECT spec, members FROM groups ORDER BY group_id"):
        try:
            group = ET.fromstring(spec)
        except (ET.ParseError, ValueError, TypeError):
            continue  # 单条坏分组不该让整库读不出来
        # EndNote writes its Online Search favorites into this same table.
        if any(rule.text == "TYPE;6" for rule in group.findall("rules/rule")):
            continue
        group_id = group.findtext("ids/id")
        name = group.findtext("ids/name")
        if not group_id or not name or group_id in groups:
            raise EndNoteReadError("EndNote 分组标识无效")
        members = members or b""
        if members and (len(members) < 8 or len(members) != 8 + 4 * int.from_bytes(members[4:8], "little")):
            raise EndNoteReadError("此 EndNote 分组成员格式暂未支持")
        record_ids = [str(rid) for (rid,) in struct.iter_unpack("<I", members[8:]) if str(rid) in active_ids]
        groups[group_id] = {"id": group_id, "name": name, "records": record_ids}

    sets = []
    assigned = set()
    for (value,) in db.execute("SELECT value FROM misc WHERE code = 17 ORDER BY subcode"):
        try:
            group_set = ET.fromstring(value)
        except (ET.ParseError, ValueError, TypeError):
            continue
        group_ids = [node.text for node in group_set.findall("members/member") if node.text in groups]
        assigned.update(group_ids)
        sets.append({"id": group_set.findtext("ids/id"), "name": group_set.findtext("ids/name") or "分组",
                     "groups": [groups[gid] for gid in group_ids]})
    unassigned = [group for gid, group in groups.items() if gid not in assigned]
    if unassigned:
        sets.append({"id": "unassigned", "name": "其他分组", "groups": unassigned})
    return sets


def _records(db, folder):
    paths = {}
    has_attachments = set()
    for row in db.execute("SELECT refs_id, file_path FROM file_res ORDER BY refs_id, file_pos"):
        rid = str(row["refs_id"])
        if row["file_path"]:
            has_attachments.add(rid)
        path = _attachment(folder, row["file_path"])
        if path:
            paths.setdefault(rid, []).append(path)

    records = {}
    columns = {row[1] for row in db.execute("PRAGMA table_info(refs)")}
    label = "label" if "label" in columns else "NULL"
    notes = "notes" if "notes" in columns else "NULL"
    ref_type = "reference_type" if "reference_type" in columns else "NULL"
    query = f"""SELECT id, title, author, year, secondary_title, volume, number, pages, publisher,
                      electronic_resource_number, url, keywords, abstract, research_notes, {label} AS label,
                      {ref_type} AS reference_type, {notes} AS notes
               FROM refs WHERE trash_state = 0 ORDER BY id"""
    for row in db.execute(query):
        rid = str(row["id"])
        year = re.search(r"\b[12][0-9]{3}\b", str(row["year"] or ""))
        paper = {key: row[key] or "" for key in ("title", "volume", "pages", "publisher")}
        if row["reference_type"] is not None:
            paper["type"] = LIBRARY_TYPES.get(row["reference_type"], "other")
        paper.update({"authors": (row["author"] or "").splitlines(), "year": year[0] if year else "",
                      "venue": row["secondary_title"] or "", "issue": row["number"] or "",
                      "doi": row["electronic_resource_number"] or "", "url": ((row["url"] or "").splitlines() or [""])[0].strip(),
                      "keywords": (row["keywords"] or "").splitlines(), "summary": row["abstract"] or ""})
        label_value = str(row["label"] or "")
        nexus_id = label_value.removeprefix(NEXUS_LABEL) if label_value.startswith(NEXUS_LABEL) else ""
        research_notes = str(row["research_notes"] or "")
        attachments = paths.get(rid, [])
        records[rid] = {"paper": paper, "notes": research_notes, "paths": attachments, "nexusId": nexus_id,
                        "plain": not (label_value or row["notes"] or research_notes or rid in has_attachments)}
    return records


def _connect_readonly(database):
    """只读打开；某些介质上 URI 只读会失败，退一步用普通连接兜底。"""
    try:
        return sqlite3.connect(database.resolve().as_uri() + "?mode=ro", uri=True, timeout=1.5)
    except sqlite3.Error:
        return sqlite3.connect(str(database), timeout=1.5)


def read_library(path):
    library = Path(path)
    if not library.is_absolute() or library.suffix.lower() != ".enl" or not library.is_file():
        raise EndNoteReadError("请选择可访问的 EndNote .enl 文件")
    folder = library.with_suffix(".Data")
    sidecar = folder / "sdb" / "sdb.eni"
    if not folder.is_dir():
        raise EndNoteReadError("找不到与 .enl 同名的 .Data 目录")

    try:
        # EndNote can update the .Data database while the .enl still holds an older
        # snapshot. Use the live database as a unit for records, groups and links.
        database = sidecar if sidecar.is_file() else library
        with closing(_connect_readonly(database)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only = ON")
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("BEGIN")
            serial = db.execute("SELECT value FROM misc WHERE code = 14 AND subcode = 0").fetchone()
            raw_identity = serial[0] if serial else ""
            identity = (raw_identity.decode("utf-8", "replace") if isinstance(raw_identity, bytes)
                        else str(raw_identity or ""))
            records = _records(db, folder)
            groups = _groups(db, records.keys())
    except EndNoteReadError:
        raise
    except (OSError, sqlite3.Error, ET.ParseError, ValueError, TypeError) as exc:
        raise EndNoteReadError("无法读取 EndNote 库。库可能正在写入，或采用了暂未支持的格式。") from exc
    return {"identity": identity, "records": records, "sets": groups}
