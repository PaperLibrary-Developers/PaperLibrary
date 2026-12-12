import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from paperlib.legacy import figure_anchor as anchors


class WorkstationAnchors(unittest.TestCase):
    def test_unknown_unicode_and_whitespace(self):
        page = Mock()
        page.get_text.return_value = {"blocks": [{"type": 0, "bbox": (0, 0, 10, 10),
            "lines": [{"spans": [
                {"text": "A\rB\vC\fD\t10", "flags": 0},
                {"text": "−2", "flags": anchors.fitz.TEXT_FONT_SUPERSCRIPT},
                {"text": "\x06\x7f\x85\x9f\ue000\uf8ff\U000f0100\U00100001", "flags": 0},
            ]}]}]}
        self.assertEqual(next(anchors.reading_blocks(page))[1], "A B C D 10⁻²" + "�" * 8)
        self.assertFalse(page.get_text.call_args.kwargs["flags"] & anchors.fitz.TEXT_CID_FOR_UNKNOWN_UNICODE)

    def test_identity_and_lists(self):
        self.assertEqual(anchors.extract_figure_identity("Figure 3(a)")["num"], "3a")
        for label, snippet, panel in [
            ("Fig. 3", "Figure 3(a)", "a"), ("图3", "见图3（b）", "b"),
            ("表1", "如表1所示", ""), ("Table 3", "Tables 2 and 3", ""),
            ("Table 2", "Tables 1–2", ""), ("Fig. 3", "Figs. 1, 3(a)", "a"), ("Scheme 3", "Schemes 3 and 4", ""),
            ("Chart 3", "Charts 2 or 3b", "b"), ("Fig. 3-2", "Fig. 3-2", ""),
        ]:
            with self.subTest(snippet=snippet):
                pattern = anchors.extract_figure_identity(label)["pattern"]
                self.assertEqual(pattern.search(snippet).groups(), (panel,))
        self.assertFalse(anchors.extract_figure_identity("代表1组"))
        self.assertNotRegex("代表1组", anchors.extract_figure_identity("表1")["pattern"])
        for text in ("Fig. 3-2", "Fig 3.2", "Fig 31", "Fig 1, 3 samples", "Fig 1 and 3 h"):
            self.assertNotRegex(text, anchors.extract_figure_identity("Fig 3")["pattern"])

    def test_abbreviations(self):
        line = "Smith et al. found e.g. ca. 3.2 vs. 4 in Fig. 2 (cf. Eq. 4)."
        self.assertEqual(anchors._split_sentences(line + " Next sentence.")[0], line)

    def test_shared_index_and_rotated_highlight(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "paper.pdf").resolve()
            with anchors.fitz.open() as doc:
                page = doc.new_page(width=360, height=250)
                page.insert_text((30, 60), "As Figs. 1 and 3(a) show, the value rises.")
                page.set_rotation(90)
                doc.save(path)
            st = path.stat()
            stamp = (str(path), st.st_mtime_ns, st.st_size, st.st_ctime_ns)
            with patch.object(anchors, "reading_blocks", wraps=anchors.reading_blocks) as read:
                rows = anchors.indexed_blocks(stamp)
                self.assertIsInstance(rows, tuple)
                page_no, bounds, text, rect = rows[0]
                self.assertEqual(page_no, 1)
                self.assertIsInstance(bounds, tuple)
                self.assertIn("3(a)", text)
                self.assertTrue(all(0 <= v <= 1 for v in rect))
                hit, = anchors.find_figure_mentions_in_paper(str(path), "Fig 3a")
                self.assertEqual(hit["match"], "Figs. 1 and 3(a)")
                self.assertLess(hit["rect"][3] - hit["rect"][1], rect[3] - rect[1])
                self.assertFalse(anchors.find_figure_mentions_in_paper(str(path), "Fig 3b"))
                self.assertEqual(read.call_count, 1)
                anchors.indexed_blocks((*stamp[:-1], stamp[-1] + 1))
                self.assertEqual(read.call_count, 2)

    def test_clip_and_degenerate_viewport(self):
        page = Mock(rect=anchors.fitz.Rect(0, 0, 100, 100), rotation_matrix=anchors.fitz.Matrix(1, 1))
        self.assertEqual(anchors._normalized_rect(page, (-10, 0, 120, 80)), (0, 0, 1, .8))
        self.assertIsNone(anchors._normalized_rect(page, (-10, 0, -1, 80)))
        page.rect = anchors.fitz.Rect(0, 0, 0, 100)
        self.assertIsNone(anchors._normalized_rect(page, (0, 0, 10, 10)))
