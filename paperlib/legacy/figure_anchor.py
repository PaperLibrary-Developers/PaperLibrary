# -*- coding: utf-8 -*-
"""图文双向锚定：图表身份识别 + 正文讨论定位 + 离线结论提炼。

移植自 旧 PaperLibrary 工程\\figure_anchor.py
契约名：figure_anchor（extract_figure_identity / find_figure_mentions_in_paper /
        extract_offline_conclusion）

工作站用 find_figure_mentions_in_paper 从 PDF 提取可回查页码的图号引用。

与旧版的差异（去 Streamlit / 去直连 sqlite3 / 去在线依赖）：
  · 删除 summarize_figure_with_llm 与 save_figure_conclusion（在线调用归 services.llm，
    落库归 store.repo.save_analysis / insert_figures，由 api 层决定）；
  · 保留「离线学术谓语规则」提炼核心论断 —— 这是无 Key 时（G2 离线目标）唯一可用的路径。
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

try:  # PyMuPDF 发行版同时提供 pymupdf 与 fitz 两个入口
    import pymupdf as fitz
except ImportError:  # pragma: no cover - 兼容老版本 PyMuPDF
    import fitz  # type: ignore

# 常见学术结论性动词与标记（离线提取核心句用）
CONCLUSION_PATTERNS = [
    r"\b(?:demonstrates?|reveals?|indicates?|shows? that|confirms?|suggests?|proves?)\b",
    r"\b(?:exhibits?|leads? to|results? in|attributed to|as a result)\b",
    r"\b(?:significantly|compared (?:to|with)|highest|lowest|superior)\b",
    r"\b(?:increased?|decreased?|enhanced?|improved?|peak at)\b",
]
_CONCLUSION_REGEX = re.compile("|".join(CONCLUSION_PATTERNS), re.IGNORECASE)
_QUANTITY_REGEX = re.compile(r"\b\d+(?:\.\d+)?\s*(?:%|V|mA|eV|nm|°C|K|h|min|s)\b")

MAX_MENTIONS = 8
SNIPPET_CHARS = 320


def normalize_academic_text(text: str) -> str:
    """清理学术 PDF 中常见的合字与非标字符（fi/fl/ff 等连字）。"""
    if not text:
        return ""
    text = text.replace("\ufb01", "fi").replace("\ufb02", "fl").replace("\ufb00", "ff")
    return text.replace("\ufb03", "ffi").replace("\ufb04", "ffl")


_MARKERS = {
    "Fig": r"(?:\bFig(?:ure)?s?\.?|图)",
    "Scheme": r"\bSchemes?",
    "Table": r"(?:\bTables?|(?<!代)表)",
    "Chart": r"\bCharts?",
}
_PLURALS = {"Fig": r"\bFig(?:ure)?s\.?", "Scheme": r"\bSchemes",
            "Table": r"\bTables", "Chart": r"\bCharts"}
_MARKER = "(?:" + "|".join(_MARKERS.values()) + ")"
_BASE = r"S?\d+(?:[.\-]\d+)?"
_END = r"(?![a-z0-9]|[.\-]\d)"
# Keep a single panel group even for an unqualified reference (group 1 == "").
_PANEL = r"(?:\s*[(（](?=[a-z][)）]))?([a-z]?)(?:(?<=[a-z])[)）])?" + _END
_LABEL = re.compile(r"(" + _MARKER + r")\s*\(?(" + _BASE + ")" + _PANEL, re.I)
_CAPTION = re.compile(_MARKER + r"\s*\(?" + _BASE + _PANEL + r"\s*(?:[：:]|\.(?!\d))", re.I)


def extract_figure_identity(caption: str, figure_type: str = "") -> dict:
    """从图注/类型里识别图表身份，识别不出返回 {}。"""
    cap = normalize_academic_text(caption or "").strip()
    ftype = normalize_academic_text(figure_type or "").strip()
    label = _LABEL.search(cap)
    if label:
        marker, base_num, panel = label.groups()
    else:
        # 省略 Figure 单词的图注，如 "1.3 Schematic diagram ..."
        lead = re.match(r"^(" + _BASE + ")" + _PANEL + r"\s+[A-Z]", cap)
        fallback = lead or re.search("(" + _BASE + ")" + _PANEL, ftype, re.I)
        if not fallback:
            return {}
        marker = ftype
        base_num, panel = fallback.groups()
    prefix = next((key for key, expr in _MARKERS.items() if re.search(expr, marker, re.I)), "Fig")
    num = base_num + panel
    # A bare number is only a list item following an explicit plural marker.
    first = _BASE + r"(?:[a-z]|\s*\([a-z]\))?"
    separator = r"(?:\s*,\s*(?:(?:and|or)\s+)?|\s+(?:and|or)\s+|\s*–\s*)"
    listed = _PLURALS[prefix] + r"\s*" + first + separator
    pattern = re.compile("(?:" + _MARKERS[prefix] + r"\s*\(?|" + listed + ")"
                         + re.escape(base_num) + _PANEL, re.I)
    return {"prefix": prefix, "num": num, "base_num": base_num,
            "label": prefix + ". " + num, "pattern": pattern}


_ABBREVIATION = re.compile(
    r"\b(?:figs?|eqs?|refs?|nos?|secs?|vols?|dr|prof|mr|mrs|ms|vs|ca|cf|e\.g|i\.e|et\s+al)\.(?=\s+\S)",
    re.I,
)


def _split_sentences(text: str):
    text = _ABBREVIATION.sub(lambda m: m[0][:-1] + "․", text)
    parts = re.split(r"(\.(?=\s|$)|[。?!！？；;\n\r]{1,2})", text)
    parts = [part.replace("․", ".") for part in parts]
    return ["".join(parts[i:i + 2]) for i in range(0, len(parts), 2)]


_SUPERSCRIPTS = str.maketrans("0123456789-−+", "⁰¹²³⁴⁵⁶⁷⁸⁹⁻⁻⁺")
_MISSING = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x9f\ue000-\uf8ff\U000f0000-\U000ffffd\U00100000-\U0010fffd]")


def reading_blocks(page):
    """Preserve explicit superscript digits. A missing glyph is never guessed."""
    # Ask MuPDF for U+FFFD, not a CID that can look like a valid digit.
    flags = fitz.TEXTFLAGS_DICT & ~(fitz.TEXT_PRESERVE_IMAGES | fitz.TEXT_CID_FOR_UNKNOWN_UNICODE)
    for block in page.get_text("dict", flags=flags)["blocks"]:
        if block["type"] != 0:
            continue
        lines = []
        for line in block["lines"]:
            spans = []
            for span in line["spans"]:
                value = _MISSING.sub("�", span["text"])
                if span["flags"] & fitz.TEXT_FONT_SUPERSCRIPT:
                    value = value.translate(_SUPERSCRIPTS)
                spans.append(value)
            lines.append("".join(spans).strip())
        text = re.sub(r"(?<=[a-z])(?:-|\u00ad)\n(?=[a-z])", "", "\n".join(lines))
        yield block["bbox"], normalize_academic_text(re.sub(r"\s+", " ", text)).strip()


def _normalized_rect(page, bounds):
    viewport = page.rect
    if viewport.is_empty:
        return None
    box = (fitz.Rect(bounds) * page.rotation_matrix) & viewport
    if box.is_empty:
        return None
    rect = tuple(round(v / d, 5) for v, d in zip(box, (viewport.width, viewport.height) * 2))
    return rect if rect[0] < rect[2] and rect[1] < rect[3] else None


@lru_cache(maxsize=8)
def indexed_blocks(stamp):
    """Cache immutable text and coordinates only, keyed by path, mtime_ns, size, ctime_ns."""
    if not stamp:
        return ()
    rows = []
    with fitz.open(stamp[0]) as doc:
        for number, page in enumerate(doc, 1):
            for bounds, text in reading_blocks(page):
                rect = _normalized_rect(page, bounds)
                if text and rect:
                    rows.append((number, tuple(bounds), text, rect))
    return tuple(rows)


def find_figure_mentions_in_paper(pdf_path: str, caption: str, figure_type: str = "",
                                  max_mentions: int = MAX_MENTIONS) -> list:
    """在全文中检索讨论该图表的段落：返回 [{'page','snippet','match','rect'}, ...]。"""
    ident = extract_figure_identity(caption, figure_type)
    if not pdf_path or not ident or max_mentions <= 0:
        return []
    try:
        path = Path(pdf_path).resolve()
        st = path.stat()
        blocks = indexed_blocks((str(path), st.st_mtime_ns, st.st_size, st.st_ctime_ns))
    except (OSError, RuntimeError, ValueError, fitz.FileDataError):
        return []

    pattern = ident["pattern"]
    panel = ident["num"][len(ident["base_num"]):].lower()
    head = re.sub(r"\s+", " ", caption or "").strip()[:30].casefold()
    mentions = []
    seen = set()
    doc = None
    try:
        for number, bounds, clean, rect in blocks:
            if _CAPTION.match(clean):
                continue
            for sentence in _split_sentences(clean):
                ctx = sentence.strip()
                if len(ctx) < 15 or (len(head) > 14 and head in ctx.casefold()):
                    continue
                match = next((m for m in pattern.finditer(ctx)
                              if not panel or m.group(1).lower() == panel), None)
                if not match or (number, ctx) in seen:
                    continue
                seen.add((number, ctx))
                # Only open a PDF for precision highlighting when a block matched.
                if doc is None:
                    doc = fitz.open(path)
                page = doc[number - 1]
                hits = page.search_for(match.group(), clip=fitz.Rect(bounds) + (-1, -1, 1, 1))
                highlight = _normalized_rect(page, hits[0]) if hits else None
                mentions.append({
                    "page": number,
                    "rect": list(highlight or rect),
                    "snippet": ctx[:SNIPPET_CHARS] + ("…" if len(ctx) > SNIPPET_CHARS else ""),
                    "match": match.group(),
                })
                if len(mentions) >= max_mentions:
                    return mentions
    finally:
        if doc is not None:
            doc.close()
    return mentions


def extract_offline_conclusion(mentions: list, caption: str = "") -> str:
    """离线提炼核心论断：学术谓语规则打分，取最高分句（无 Key 也可用）。"""
    if not mentions:
        return "原文正文中未检测到明显讨论段落，请参考原作者图注。"

    best, best_score = "", 0
    for mention in mentions:
        snippet = mention.get("snippet", "")
        score = len(_CONCLUSION_REGEX.findall(snippet))
        if _QUANTITY_REGEX.search(snippet):
            score += 1
        if score > best_score:
            best, best_score = snippet, score
    if not best:
        best = mentions[0].get("snippet", "")
    return ("💡 **【正文核心论断】**：\n> “" + best + "”\n\n"
            "*(注：本结论由本地学术语义规则从正文自动提炼，无需连接在线大模型)*")


def anchor_figure(pdf_path: str, caption: str, figure_type: str = "") -> dict:
    """组合入口（api 层只用这个）：返回 {identity, mentions, conclusion}；失败不抛异常。"""
    try:
        ident = extract_figure_identity(caption, figure_type)
        mentions = find_figure_mentions_in_paper(pdf_path, caption, figure_type)
        conclusion = extract_offline_conclusion(mentions, caption) if mentions else ""
        return {"identity": ident, "mentions": mentions, "conclusion": conclusion}
    except Exception as exc:  # noqa: BLE001
        return {"identity": {}, "mentions": [], "conclusion": "", "error": str(exc)}
