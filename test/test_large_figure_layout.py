import os
import tempfile
import unittest

import pymupdf

from paperlib.legacy.figures import extract_pdf_figures

W, H, TOL = 600.0, 800.0, 2.0
BODY_BOX, BODY_INK = (70, 348, 530, 396), (70, 348, 530, 370)
SPECS = [
    (1, (50, 90, 275, 390), (50, 404, 275, 428), "Fig. 1. Left synthetic vector panel.", (0.2, 0.4, 0.8)),
    (1, (325, 90, 550, 390), (325, 404, 550, 428), "Fig. 2. Right synthetic vector panel.", (0.8, 0.3, 0.2)),
    (2, (70, 70, 530, 290), (70, 302, 530, 326), "Fig. 3. Top synthetic vector panel.", (0.2, 0.7, 0.4)),
    (2, (70, 420, 530, 640), (70, 652, 530, 676), "Fig. 4. Bottom synthetic vector panel.", (0.7, 0.4, 0.8)),
]


class TestLargeFigureLayout(unittest.TestCase):
    def test_large_figure_layout(self):
        def covers(a, b):
            return a[0] <= b[0] + TOL and a[1] <= b[1] + TOL and a[2] >= b[2] - TOL and a[3] >= b[3] - TOL

        def excludes(a, b):
            return a[2] <= b[0] + TOL or a[0] >= b[2] - TOL or a[3] <= b[1] + TOL or a[1] >= b[3] - TOL

        with tempfile.TemporaryDirectory() as tmpdir:
            path = os.path.join(tmpdir, "layout.pdf")
            with pymupdf.open() as doc:
                doc.new_page(width=W, height=H)
                doc.new_page(width=W, height=H)
                pages = {1: doc[0], 2: doc[1]}
                for pg, rect, cap, text, col in SPECS:
                    pages[pg].draw_rect(pymupdf.Rect(rect), color=col, fill=col)
                    pages[pg].insert_textbox(pymupdf.Rect(cap), text, fontsize=10, align=1)
                paragraph = ("Short body paragraph separating the upper and lower panels on page two, "
                             "providing ordinary prose between both stacked diagrams.")
                self.assertGreaterEqual(pages[2].insert_textbox(BODY_BOX, paragraph, fontsize=10), 0)
                doc.save(path)
            rows = extract_pdf_figures(path, "test", tmpdir)["figures"]
        self.assertEqual(len(rows), 4)
        found = {row["caption"]: row["pdfLocation"] for row in rows}
        for pg, rect, _, text, _ in SPECS:
            with self.subTest(figure=text):
                location = found[text]
                self.assertEqual(location["page"], pg)
                box = tuple(v * s for v, s in zip(location["rect"], (W, H, W, H)))
                self.assertTrue(covers(box, rect), box)
                for page, other, caption, label, _ in SPECS:
                    if page == pg:
                        self.assertTrue(excludes(box, caption), box)
                        if text != label:
                            self.assertTrue(excludes(box, other), box)
                if pg == 2:
                    self.assertTrue(excludes(box, BODY_INK), box)
