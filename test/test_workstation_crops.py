import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pymupdf

from paperlib.data.store import Store
from paperlib.domain import figure_crop as crops


class WorkstationCrops(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.db = Store(folder.name)
        self.addCleanup(self.db.repo.close)
        self.db.load(migrate_legacy_dirs=False)
        self.paper = {"id": "p", "title": "example", "pdfFile": "book.pdf"}
        self.db.insert_paper(self.paper)
        self.pdf = self.db.papers_dir / "book.pdf"
        with pymupdf.open() as doc:
            doc.new_page(width=200, height=200).insert_text((20, 40), "A sample")
            doc.save(self.pdf)
        self.area = {"page": 1, "rect": [.1, .1, .8, .8]}
        self.first = self.save(**self.area, caption="Initial", name="A", note="private", number="Fig 1")
        self.image = self.db.data_dir / self.first["image_path"]

    def save(self, **opts):
        return crops.save_crop(self.db, self.paper, opts)

    def edit(self, row, **opts):
        version = crops.load_location(row["pdf_location"])["version"]
        return self.save(id=row["id"], version=version, **opts)

    def test_partial_edit_and_recrop(self):
        key = crops.inputs(self.db, self.paper, self.first)[0]
        self.db.repo.save_analysis("p", crops.VERSION + ":" + key, {"text": "previous"})
        edited = self.edit(self.first, number="Fig 2")
        self.assertEqual(edited["caption"], "Initial")
        self.assertEqual(crops.load_location(edited["pdf_location"])["previousReading"], key)

        def outside(fn):
            def checked(*args, **kwargs):
                self.assertFalse(self.db.paper_writes()._is_owned())
                return fn(*args, **kwargs)
            return checked

        with (patch.object(crops, "file_hash", outside(crops.file_hash)),
              patch.object(crops, "inputs", outside(crops.inputs)),
              patch.object(crops, "cleanup_images", outside(crops.cleanup_images)),
              patch.object(pymupdf.Pixmap, "save", outside(pymupdf.Pixmap.save))):
            final = self.edit(edited, page=1, rect=[0, 0, .5, .5], caption="New")
        self.assertEqual(final["caption"], "New")
        self.assertEqual(final["id"], self.first["id"])
        loc = crops.load_location(final["pdf_location"])
        self.assertEqual((loc["name"], loc["number"], loc["note"]), ("A", "Fig 2", "private"))
        self.assertEqual(loc["previousReading"], key)
        self.assertFalse(self.image.exists())
        self.assertTrue((self.db.data_dir / final["image_path"]).is_file())
        cleared = self.edit(final, note="")
        self.assertEqual(crops.load_location(cleared["pdf_location"])["note"], "")

    def test_conflict_after_render_discards_only_new_file(self):
        save = pymupdf.Pixmap.save

        def concurrent_edit(pix, path):
            save(pix, path)
            self.edit(self.first, note="other editor")

        with patch.object(pymupdf.Pixmap, "save", concurrent_edit), self.assertRaises(crops.CropConflict):
            self.edit(self.first, **self.area)
        self.assertEqual(list(self.image.parent.iterdir()), [self.image])
        current = self.db.repo.get_figure("p", self.first["id"])
        self.assertEqual(crops.load_location(current["pdf_location"])["note"], "other editor")
        with patch.object(crops, "_render") as render, self.assertRaises(crops.CropConflict):
            self.edit(self.first, **self.area)
        render.assert_not_called()

    def test_pdf_changed_before_or_during_render(self):
        save = pymupdf.Pixmap.save

        def replace_pdf(pix, path):
            save(pix, path)
            self.pdf.write_bytes(b"changed")

        with patch.object(pymupdf.Pixmap, "save", replace_pdf), self.assertRaises(ValueError):
            self.edit(self.first, **self.area)
        self.assertEqual(list(self.image.parent.iterdir()), [self.image])
        with patch.object(crops, "_render") as render, self.assertRaises(ValueError):
            self.edit(self.first, **self.area)
        render.assert_not_called()

    def test_existing_file_is_never_overwritten_or_removed(self):
        original = self.image.read_bytes()
        with patch.object(crops.uuid, "uuid4") as make_uuid:
            make_uuid.return_value.hex = self.image.stem.removeprefix("crop_")
            with self.assertRaises(FileExistsError):
                self.edit(self.first, page=1, rect=[0, 0, .5, .5])
        self.assertEqual(self.image.read_bytes(), original)

    def test_partial_save_failure(self):
        def fail(pix, path):
            Path(path).write_bytes(b"partial")
            raise OSError("interrupted")

        with patch.object(pymupdf.Pixmap, "save", fail), self.assertRaises(OSError):
            self.edit(self.first, **self.area)
        self.assertEqual(list(self.image.parent.iterdir()), [self.image])

    def test_preserve_crops_filters_invalid_or_stale_locations(self):
        extracted = [{"figIndex": 1}]
        digest = crops.load_location(self.first["pdf_location"])["pdfHash"]
        manual = [self.first, dict(self.first, pdf_location="[]"), dict(self.first, pdf_location="bad")]
        self.assertEqual(crops.preserve_crops(manual, extracted, None), extracted)
        self.assertEqual(crops.preserve_crops(manual, extracted, "changed"), extracted)
        kept = crops.preserve_crops(manual, extracted, digest)
        self.assertEqual(len(extracted), 1)
        self.assertEqual(len(kept), 2)
        self.assertEqual(kept[1]["_manualId"], self.first["id"])
        self.assertEqual(kept[1]["figIndex"], 2)
