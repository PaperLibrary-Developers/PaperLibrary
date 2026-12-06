"""Conservative native-text fixes for known misencoded, embedded PDF glyphs.

The face name only shortlists font resources. A correction requires a unique
resource on this page, the verified font-program bytes, the drawn glyph ID and
the original Unicode at the same character origin. Never guess from unit text.
"""
import re
from collections import defaultdict
from hashlib import sha256

import pymupdf as fitz


# Mosquera et al., doi:10.1038/ncomms14882, Strathclyde published PDF.
# This exact CFF's glyph named "m" draws a Greek mu. The same font name on
# another PDF (or the same numeric glyph ID in another subset) proves nothing.
FONT_GLYPH_REPAIRS = {
    "AdvPi1": {"a2a55ec430ddb0102d6e3e1c3aa18bd4433d8a7bd48856f37da80a6f35e631c5": {
        (ord("m"), 3): "μ",
    }},
}
_SUBSET = re.compile(r"^[A-Z]{6}\+")


def _verified_characters(page):
    """Map unambiguous (span font, exact origin, Unicode) to one correction."""
    try:
        faces = defaultdict(set)
        for xref, _ext, _kind, base, *_ in page.get_fonts(full=True):
            face = _SUBSET.sub("", base)
            if face in FONT_GLYPH_REPAIRS:
                faces[face].add(xref)
        rules = {}
        for face, refs in faces.items():
            # TextTrace does not identify the font xref. If two different
            # resources have this name (including in a form XObject), abstain.
            if len(refs) != 1 or not (xref := next(iter(refs))):
                continue
            data = page.parent.extract_font(xref)[3]
            rule = FONT_GLYPH_REPAIRS[face].get(sha256(data).hexdigest()) if data else None
            if rule:
                rules[face] = rule
        if not rules:
            return {}
        positions = {}
        for span in page.get_texttrace():
            font = span["font"]
            rule = rules.get(_SUBSET.sub("", font))
            if not rule:
                continue
            for code, glyph, origin, _bbox in span["chars"]:
                if not 0 <= code <= 0x10ffff:
                    continue
                key = (font, origin, chr(code))
                value = rule.get((code, glyph)) if span["type"] in (0, 1) else None
                # Repeated overprints may disagree about the glyph at a point.
                if key in positions and positions[key] != value:
                    value = None
                positions[key] = value
        return {key: value for key, value in positions.items() if value is not None}
    except (RuntimeError, ValueError, OSError):
        # Optional enrichment: malformed fonts must not break native parsing.
        return {}


def _span_blocks(textpage, fixes):
    blocks = textpage.extractRAWDICT()["blocks"]
    for block in blocks:
        for line in block.get("lines", ()):
            for span in line["spans"]:
                chars = span.pop("chars")
                original = "".join(ch["c"] for ch in chars)
                span["text"] = "".join(
                    fixes.get((span["font"], ch["origin"], ch["c"]), ch["c"]) for ch in chars
                )
                if span["text"] != original:
                    span["_original"] = original
    return blocks


def has_repair_candidate_font(page):
    """Fast font-table check before extracting native spans on non-suspect pages."""
    if not FONT_GLYPH_REPAIRS:
        return False
    try:
        return any(_SUBSET.sub("", base) in FONT_GLYPH_REPAIRS
                   for _xref, _ext, _kind, base, *_ in page.get_fonts(full=True))
    except (RuntimeError, ValueError, OSError):
        return False


def native_span_blocks(page):
    """DICT blocks for a native region, preserving original geometry and styling."""
    if not has_repair_candidate_font(page):
        return page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"]
    fixes = _verified_characters(page)
    if not fixes:
        return page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"]
    return _span_blocks(page.get_textpage(flags=fitz.TEXTFLAGS_TEXT), fixes)


def native_text_blocks(page):
    """Original BLOCKS tuples, changing only text with an exact span alignment."""
    if not has_repair_candidate_font(page):
        return page.get_text("blocks")
    fixes = _verified_characters(page)
    if not fixes:
        return page.get_text("blocks")
    tp = page.get_textpage(flags=fitz.TEXTFLAGS_BLOCKS)
    blocks = tp.extractBLOCKS()
    # Keep the original block IDs/order/boxes and PyMuPDF whitespace. If the
    # two native representations disagree about a block boundary, leave it.
    by_number = {block[5]: index for index, block in enumerate(blocks)}
    for group in _span_blocks(tp, fixes):
        lines = group.get("lines", ())
        if not any("_original" in s for line in lines for s in line["spans"]):
            continue
        index = by_number.get(group["number"])
        if index is None:
            continue
        raw = blocks[index]
        old = "".join("".join(s.get("_original", s["text"]) for s in line["spans"]) + "\n" for line in lines)
        if raw[4] == old and tuple(group["bbox"]) == raw[:4]:
            new = "".join("".join(s["text"] for s in line["spans"]) + "\n" for line in lines)
            blocks[index] = (*raw[:4], new, *raw[5:])
    return blocks
