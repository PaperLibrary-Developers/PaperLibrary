import random
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from paperlib.legacy import figures
from paperlib.legacy.figures import fitz


class FigureLocations(unittest.TestCase):
    def test_short_caption_in_gutter_and_neighboring_prose(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "panels.pdf")
            with fitz.open() as doc:
                for angle in (0, 90, 180, 270):
                    page = doc.new_page(width=612, height=792)
                    for x in (42, 325):
                        for y in (70, 270, 470):
                            page.draw_rect((x, y, x + 240, y + 175), fill=(.3, .4, .8))
                    page.insert_text((286, 672), "Fig. 1. A.", fontsize=9)
                    page.set_rotation(angle)
                page = doc.new_page(width=612, height=792)
                page.draw_rect((42, 120, 284, 356), fill=(.3, .4, .8))
                caption = "Fig. 2. Signals observed in this experiment."
                page.insert_text((42, 378), caption, fontsize=9)
                page.insert_text((325, 378), "These data were recorded using standard procedures.", fontsize=9)
                doc.save(path)
            rows = figures.extract_pdf_figures(path, "test", folder)["figures"]
            self.assertEqual(len(rows), 5)
            with fitz.open(path) as doc:
                for i, row in enumerate(rows[:4]):
                    page = doc[i]
                    loc = row["pdfLocation"]
                    self.assertEqual(loc, figures.locate_legacy_caption(path, row["caption"], i + 1))
                    box = fitz.Rect([v * d for v, d in zip(loc["rect"], (page.rect.width, page.rect.height) * 2)])
                    self.assertTrue((box * page.derotation_matrix).contains(fitz.Rect(42, 70, 565, 645)))
            self.assertEqual(rows[-1]["caption"], caption)
            self.assertLess(rows[-1]["pdfLocation"]["rect"][2], .5)

    def test_two_column_caption_and_old_truncated_anchor(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "caption.pdf")
            with fitz.open() as doc:
                page = doc.new_page(width=600, height=800)
                page.draw_rect((40, 100, 560, 415), fill=(.2, .5, .9))
                # A bitmap within the right panel must not replace the whole plate.
                noise = random.Random(1).randbytes(80 * 80 * 3)
                page.insert_image((455, 310, 535, 390), pixmap=fitz.Pixmap(fitz.csRGB, 80, 80, noise, False))
                left = "Fig. 1. " + ("A long caption introducing a multi-panel figure. " * 9).strip()
                right = ("Further details on the other panels and their labels. " * 8).strip()
                for x, content in ((40, left), (310, right)):
                    for i, line in enumerate(content.split(". ")):
                        if x == 40:
                            break
                    page.insert_textbox((x, 430, x + 250, 630), content, fontsize=8)
                doc.save(path)
            row, = figures.extract_pdf_figures(path, "test", folder)["figures"]
            self.assertEqual(row["figureType"], "vector_render")
            self.assertEqual(row["caption"], left + " " + right)
            self.assertEqual(figures.locate_legacy_caption(path, left[:350], 1), row["pdfLocation"])

    def test_rotation_and_legacy_lookup(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "figures.pdf")
            for angle in (0, 90, 180, 270):
                with self.subTest(angle=angle):
                    with fitz.open() as doc:
                        page = doc.new_page(width=400, height=600)
                        noise = random.Random(1).randbytes(120 * 120 * 3)
                        pix = fitz.Pixmap(fitz.csRGB, 120, 120, noise, False)
                        page.insert_image((-10, 80, 190, 280), pixmap=pix)
                        page.insert_text((40, 300), "Fig. 1. Raster image shown above.")
                        page.set_rotation(angle)
                        page = doc.new_page(width=400, height=600)
                        page.draw_rect((80, 330, 190, 440), color=(0, 0, 0), fill=(.2, .5, .9))
                        page.insert_text((60, 480), "Fig. 2. Vector image shown above.")
                        page.set_rotation(angle)
                        doc.save(path)

                    rows = figures.extract_pdf_figures(path, "test", folder)["figures"]
                    self.assertEqual([r["figureType"] for r in rows], ["raster", "vector_render"])
                    with fitz.open(path) as doc:
                        for number, row in enumerate(rows, 1):
                            location = row["pdfLocation"]
                            self.assertTrue(location["image"])
                            self.assertEqual(location["page"], number)
                            self.assertEqual(location, figures.locate_legacy_caption(path, row["caption"]))
                            page = doc[number - 1]
                            width, height = page.rect.width, page.rect.height
                            self.assertTrue(all(0 <= v <= 1 for v in location["rect"]))
                            coords = [v * d for v, d in zip(location["rect"], (width, height) * 2)]
                            original = fitz.Rect(coords) * page.derotation_matrix
                            if number == 1:
                                for actual, expected in zip(original, (0, 80, 190, 280)):
                                    self.assertAlmostEqual(actual, expected, places=3)
                            else:
                                self.assertTrue(original.contains(fitz.Rect(80, 330, 190, 440)))
                                self.assertLess(original.y1, 480)
                                png = fitz.Pixmap(str(Path(folder, row["imagePath"])))
                                scale = figures.RENDER_DPI / 72
                                pixels = [round(v * scale) for v in coords]
                                self.assertEqual(pixels[2] - pixels[0], png.width)
                                self.assertEqual(pixels[3] - pixels[1], png.height)
                                center = fitz.Point(135, 385) * page.rotation_matrix
                                color = png.pixel(round(center.x * scale - pixels[0]),
                                                  round(center.y * scale - pixels[1]))
                                for value, expected in zip(color, (51, 127, 229)):
                                    self.assertAlmostEqual(value, expected, delta=1)

    def test_no_image_without_valid_box(self):
        page = Mock(number=0, rect=fitz.Rect(), rotation_matrix=fitz.Matrix(1, 1))
        caption = (10, 50, 90, 70)
        self.assertEqual(figures._location(page, caption), {"page": 1})
        page.rect = fitz.Rect(0, 0, 100, 100)
        for box in (None, fitz.Rect(), fitz.Rect(-50, 10, -20, 70)):
            self.assertEqual(figures._location(page, caption, box), {"page": 1, "y": .5})
        self.assertEqual(figures._location(page, caption, fallback_caption=True),
                         {"page": 1, "y": .5, "rect": [.1, .5, .9, .7]})
