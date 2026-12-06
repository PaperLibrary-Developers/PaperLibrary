"""Native extraction: a visible micro sign can be encoded as a perfectly valid ASCII m.

The ordinary tests create a small PDF locally. To also run the original regression:
  PAPERLIB_MOSQUERA_PDF=/path/to/ncomms14882.pdf python -m unittest test.test_pdf_native_glyphs
The optional fixture is the Strathclyde published copy, DOI 10.1038/ncomms14882.
Neither test downloads papers, runs OCR, nor calls a model.
"""
import os
import re
import tempfile
import unittest
from collections import Counter
from hashlib import sha256
from pathlib import Path
from unittest.mock import patch

import pymupdf as fitz

from paperlib.adapters import pdf_glyphs
from paperlib.adapters.pdf_translate import blocks_from_pdf, repair_sources, selected_source_blocks


FACE = "NimbusSans-Regular"
FIXTURE_ENV = "PAPERLIB_MOSQUERA_PDF"
MOSQUERA_SHA = "8196ae6e224a0439cccb75865633f815c9c96c4b9cd97a9ce5473c47198d6f45"
PREFIX = "Measured sample concentration: 30 "
TAIL = "M, compared with genuine 2 mM in the control."
BEFORE = "A paragraph preceding the measurement with normal text."
AFTER = "A paragraph following the measurement with normal text."


def encoded_pdf(path, *, ambiguous=False):
    """Embed MuPDF's bundled font, then deliberately mislabel its real micro glyph in ToUnicode."""
    font = fitz.Font("helv")
    with fitz.open() as doc:
        page = doc.new_page()
        ref = page.insert_font(fontname="Sample", fontbuffer=font.buffer)
        # Match the conventional subset naming of the regression PDF. The font name
        # is shared by all forms of this fixture; it is deliberately not proof of identity.
        doc.xref_set_key(ref, "BaseFont", "/ABCDEF+" + FACE)
        pg_size = 10
        page.insert_text((30, 40), BEFORE, fontsize=pg_size)
        page.insert_text((30, 80), PREFIX + "µ" + TAIL, fontsize=pg_size, fontname="Sample")
        page.insert_text((30, 120), AFTER, fontsize=pg_size)
        if ambiguous:
            # Trace reports a font name, not the resource xref. Another resource
            # declaring that name makes even an otherwise verified match unsafe.
            decoy = page.insert_font(fontname="Other", fontbuffer=fitz.Font("tiro").buffer)
            doc.xref_set_key(decoy, "BaseFont", "/UVWXYZ+" + FACE)
        code = font.has_glyph(ord("µ"))
        cmap = int(doc.xref_get_key(ref, "ToUnicode")[1].split()[0])
        table = doc.xref_stream(cmap)
        key = (f"<{code:04x}> <00b5>").encode("ascii")
        if table.lower().count(key) != 1:
            raise AssertionError("test font does not have the expected micro sign mapping")
        doc.update_stream(cmap, re.sub(key, f"<{code:04x}> <006d>".encode("ascii"), table, flags=re.I))
        doc.save(path)
        return sha256(font.buffer).hexdigest(), code


class NativeGlyphTests(unittest.TestCase):
    def test_identity_and_glyph_repair_native_region_and_caption(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "encoded.pdf"
            digest, gid = encoded_pdf(pdf)
            with fitz.open(pdf) as doc:
                original = doc[0].get_text("blocks")
                self.assertEqual(original[1][4].strip(), PREFIX + "m" + TAIL)
                # Both the real m and the visually different µ map to ASCII m in this very face.
                trace_ids = {c[1] for span in doc[0].get_texttrace() if span["font"] == FACE
                             for c in span["chars"] if c[0] == ord("m")}
                self.assertIn(gid, trace_ids)
                self.assertGreaterEqual(len(trace_ids), 2)
            expected = PREFIX + "μ" + TAIL
            rule = {digest: {(ord("m"), gid): "μ"}}
            with patch.dict(pdf_glyphs.FONT_GLYPH_REPAIRS, {FACE: rule}):
                native = blocks_from_pdf(pdf)
                self.assertEqual([b["source"] for b in native], [BEFORE, expected, AFTER])
                self.assertEqual([b["bbox"] for b in native], [list(row[:4]) for row in original])
                self.assertEqual([b["id"] for b in native], ["p1b0", "p1b1", "p1b2"])
                self.assertEqual(native[0]["next"], expected)
                self.assertEqual(native[2]["prev"], expected)
                region = selected_source_blocks(pdf, 1, [0, 0, 1, 1], [], {})
                self.assertIn(expected, [b["source"] for b in region])
                caption = dict(native[1], type="caption", source=expected)
                repair_sources([caption], pdf)
                self.assertFalse(caption.get("source_concentration_conflict"))
                self.assertEqual(caption["source"], expected)

    def test_same_font_name_without_verified_program_must_not_rewrite(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "unknown.pdf"
            _, gid = encoded_pdf(pdf)
            with patch.dict(pdf_glyphs.FONT_GLYPH_REPAIRS, {FACE: {"0" * 64: {(ord("m"), gid): "μ"}}}):
                self.assertEqual(blocks_from_pdf(pdf)[1]["source"], PREFIX + "m" + TAIL)
                region = selected_source_blocks(pdf, 1, [0, 0, 1, 1], [], {})
                self.assertIn(PREFIX + "m" + TAIL, [b["source"] for b in region])

    def test_same_page_resources_with_the_same_face_are_ambiguous(self):
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "ambiguous.pdf"
            digest, gid = encoded_pdf(pdf, ambiguous=True)
            with fitz.open(pdf) as doc:
                candidates = {rec[0] for rec in doc[0].get_fonts(full=True) if rec[3].endswith("+" + FACE)}
                self.assertEqual(len(candidates), 2)
            with patch.dict(pdf_glyphs.FONT_GLYPH_REPAIRS, {FACE: {digest: {(ord("m"), gid): "μ"}}}):
                self.assertEqual(blocks_from_pdf(pdf)[1]["source"], PREFIX + "m" + TAIL)
                region = selected_source_blocks(pdf, 1, [0, 0, 1, 1], [], {})
                self.assertIn(PREFIX + "m" + TAIL, [b["source"] for b in region])


@unittest.skipUnless(os.environ.get(FIXTURE_ENV), "set " + FIXTURE_ENV + " to run the published-PDF regression")
class MosqueraNativeTests(unittest.TestCase):
    def test_complete_fallback_and_selection_with_genuine_unit_controls(self):
        path = Path(os.environ[FIXTURE_ENV])
        self.assertEqual(sha256(path.read_bytes()).hexdigest(), MOSQUERA_SHA, "requires Strathclyde PDF")
        blocks = blocks_from_pdf(path)
        for page, expected in {2: ["30", "900"], 3: ["104", "20", "9"],
                               5: ["1.5", "1", "20", "6", "12", "72"]}.items():
            with self.subTest(page=page):
                source = " ".join(b["source"] for b in blocks if b["page"] == page)
                self.assertEqual(Counter(re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*[µμ]M\b", source)),
                                 Counter(expected))
                self.assertNotRegex(source, r"\d\s*mM\b")
        page5 = " ".join(b["source"] for b in blocks if b["page"] == 5)
        for value in (r"55\s*[µμ]l", r"1 [µμ]M \(3 ml\)", r"150 mm, 3\.5 [µμ]m", r"0\.2 M NaCl"):
            self.assertRegex(page5, value)
        region = selected_source_blocks(path, 2, [0, 0, 1, 1], [], {})
        self.assertTrue(any(re.search(r"30 [µμ]M in acetonitrile and 900 [µμ]M in 1:1", b["source"])
                            for b in region), "region fallback should recover the units in their original contexts")
        # Page 4 table headers are short: the native paragraph filter can omit them,
        # so check the actual selection API instead of asserting against a raw PDF text dump.
        table = selected_source_blocks(path, 4, [0, 0, 1, 1], [], {})
        with patch.dict(pdf_glyphs.FONT_GLYPH_REPAIRS, clear=True):
            original_table = selected_source_blocks(path, 4, [0, 0, 1, 1], [], {})
        # MuPDF versions can group overlapping table glyphs differently.
        # The existing table headers must survive this repair byte-for-byte.
        headers = [b["source"] for b in table if "(µM)" in b["source"]]
        self.assertTrue(headers)
        self.assertEqual(headers, [b["source"] for b in original_table if "(µM)" in b["source"]])
