"""PR review regressions using temporary libraries, real PDF pages and offline model doubles."""
import base64
import io
import json
import random
import threading
import unittest
from unittest.mock import Mock, patch

import pymupdf
from PIL import Image

from paperlib.domain import figure_reading as reading, workstation
from paperlib.legacy import compare_engine as compare
from test.test_api_smoke import ServerFixture


class DeskRegression(unittest.TestCase):
    def setUp(self):
        self.fx = ServerFixture()
        self.addCleanup(self.fx.stop)
        self.db = self.fx.store
        self.services = self.fx.services
        self.papers = [{"id": p, "title": "Title " + p, "notes": "private-notes"} for p in "abcd"]
        for paper in self.papers:
            self.db.insert_paper(paper)
        self.endpoint = {"model": "first", "providerId": "demo", "baseURL": "http://127.0.0.1",
                         "protocol": "openai-chat", "inputTypes": ["text", "image"]}
        self.services.llm.request_config = Mock(return_value=self.endpoint)
        self.chat = self.services.llm.chat = Mock(return_value={"text": "First answer"})
        self.paper = self.papers[0]

    def pdf(self, *lines):
        with pymupdf.open() as doc:
            for text in lines:
                doc.new_page().insert_text((32, 80), text)
            doc.save(self.db.papers_dir / "sample.pdf")
        self.paper = self.db.patch_paper("a", {"pdfFile": "sample.pdf"})

    def add_image(self, *, manual=False):
        path = self.db.data_dir / "images/a/fig_001.png"
        path.parent.mkdir(exist_ok=True, parents=True)
        Image.new("RGB", (64, 64), "blue").save(path)
        self.db.repo.insert_figures("a", [{"imagePath": "images/a/fig_001.png", "figIndex": 1,
                                           "figureType": "manual" if manual else "raster", "caption": "Fig 3"}])
        self.row, = self.db.repo.list_figures("a")
        self.url = f"/api/papers/a/figures/{self.row['id']}/reading"
        return path

    def test_reextract_changed_plate_keeps_old_reading_as_history_only(self):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.draw_rect((40, 70, 555, 520), fill=(.3, .4, .8))
            caption = "Fig. 1. " + "A long synthetic description of a diagram. " * 10
            page.insert_textbox((40, 540, 555, 690), caption, fontsize=9)
            doc.save(self.db.papers_dir / "sample.pdf")
        self.paper = self.db.patch_paper("a", {"pdfFile": "sample.pdf"})
        self.add_image()
        self.db.repo.insert_figures("a", [{"imagePath": self.row["image_path"], "figIndex": 1,
                                           "figureType": "vector_render", "caption": caption[:350].rstrip(),
                                           "pdfLocation": {"page": 1}}])
        old, = self.db.repo.list_figures("a")
        key = reading.inputs(self.db, self.paper, old)[0]
        self.db.repo.save_analysis("a", reading.VERSION + ":" + key, {"text": "Old cropped image"})
        for _ in range(2):
            row, = self.services.extract_paper_figures(self.paper, force=True)
            self.assertEqual(row["caption"], caption.strip())
            self.assertEqual(list(reading.statuses(self.db, self.paper, [row])), ["stale"])
            preview = reading.preview(self.services, self.paper, row)
            self.assertIsNone(preview["reading"])
            self.assertEqual(preview["previous"]["text"], "Old cropped image")
            self.assertNotIn("saved_reading", reading.with_saved_readings(self.db, self.paper, [row])[0])
        self.chat.assert_not_called()
        self.pdf("A different PDF.")
        self.assertFalse(reading.auto_reading_history(self.db, self.paper, [row],
                                                     reading.file_stamp(self.db.original_pdf_path(self.paper))))

    def test_watermark_does_not_replace_ocr_or_hide_abstract(self):
        self.pdf("Downloaded via University Library. Personal use only.")
        self.paper = self.db.patch_paper("a", {"summary": "A real abstract."})
        stored = "We report the measured OCR signal is 25 nm. " * 80
        self.db.set_text("a", stored)
        self.assertIn("OCR signal", workstation.model_text(self.db, self.paper, stored))
        sources = workstation.excerpts(self.db, self.paper)
        self.assertTrue(any("OCR signal" in s["snippet"] for s in sources))
        self.assertFalse(any(s.get("page") for s in sources))
        self.chat.return_value = {"text": '{"method":"measured"}'}
        workstation.comparison(self.services, [self.paper], "general", True)
        prompt = self.chat.call_args.args[0][-1]["content"]
        self.assertIn("A real abstract", prompt)
        self.assertIn("OCR signal", prompt)
        self.assertNotIn("private-notes", prompt)
        with patch.object(workstation, "_pdf_material", return_value=("A�" * len(stored), ())):
            self.assertEqual(workstation.model_text(self.db, self.paper, stored), stored.strip())

    def test_body_budget_and_references_before_methods(self):
        self.pdf("We report an important scientific conclusion.", "References",
                 "We report an unrelated finding from an earlier article.", "Methods",
                 "We employed a high precision instrument in this study.")
        text = workstation.model_text(self.db, self.paper, "")
        self.assertNotIn("unrelated", text)
        self.assertIn("scientific conclusion", text)
        self.assertIn("instrument", text)
        self.assertEqual([s["page"] for s in workstation.excerpts(self.db, self.paper)], [1, 5])
        figures = [{"caption": "Fig. 3", "saved_reading": "Z" * 1200}] * 20
        blob = compare._paper_blob({"title": "x" * 3500}, "INTRO" + "B" * 20000 + "END", figures,
                                   include_readings=True)
        self.assertLessEqual(len(blob), compare.PROMPT_CHARS)
        for term in ("INTRO", "END", "已有 AI 解读"):
            self.assertIn(term, blob)
        self.assertGreater(blob.count("B"), 6600)

    def test_synthesis_is_scoped_by_order_fields_provider_and_normalized_template(self):
        def run(ids="ab", template="general", key="question", generate=False):
            papers = [self.papers[ord(i) - ord("a")] for i in ids]
            return workstation.synthesis(self.services, papers, template, [key], generate)
        first = run(generate=True)
        self.chat.return_value = {"text": "Other"}
        run("ac", generate=True)
        run(key="method", generate=True)
        self.assertEqual(run(template="General"), first)
        self.assertEqual(run(template="unknown"), first)
        self.assertIsNone(run("ba"))
        self.endpoint["providerId"] = "changed"
        self.assertIsNone(run())
        self.assertEqual(self.chat.call_count, 3)
        self.db.repo.trim_syntheses("a", keep=2)
        self.assertEqual(len(self.db.repo.list_analysis()), 2)

    def test_only_valid_all_missing_answers_are_cached(self):
        def run(response):
            self.chat.return_value = response
            return workstation.comparison(self.services, self.papers[:1], "general", True)["columns"][0]["mode"]
        answer = {f["key"]: "未提及" for f in compare.get_template("general")["fields"]}
        for obj in ({"wrong": "未提及"}, {"method": "未提及"}, {}):
            self.assertEqual(run({"text": json.dumps(obj)}), "failed")
        self.assertEqual(run({"text": json.dumps(answer), "finish_reason": "length"}), "failed")
        self.assertEqual(run({"text": json.dumps(answer)}), "generated")
        self.assertEqual(run(None), "cached")
        self.assertEqual(self.chat.call_count, 5)

    def test_parallel_model_work_preserves_order_targets_and_frozen_provider(self):
        barrier = threading.Barrier(2)
        def respond(messages, options, *, endpoint):
            self.endpoint["model"] = "second"
            self.assertEqual(endpoint["model"], "first")
            self.assertGreater(options["maxTokens"], 1400)
            barrier.wait(4)
            return {"text": '{"question":"yes"}'}
        self.chat.side_effect = respond
        result = workstation.comparison(self.services, self.papers, "general", True, ["b", "d"])
        self.assertEqual([c["paperId"] for c in result["columns"]], list("abcd"))
        self.assertEqual([c["mode"] for c in result["columns"]], ["local", "generated", "local", "generated"])
        self.assertEqual(self.chat.call_count, 2)
        self.assertEqual(self.services.llm.request_config.call_count, 1)
        self.assertEqual(self.db.repo.get_analysis("b", "desk-compare-v1:general")["model"], "first")

    def test_dirty_location_is_isolated_and_followup_blocks_stale_refresh(self):
        self.add_image(manual=True)
        for raw in ("", "{", "[]", "null", '{"number": 1, "previousReading": []}'):
            with self.db.repo.conn as conn:
                conn.execute("UPDATE figures SET pdf_location=? WHERE paper_id='a'", (raw,))
            for url in (self.url, "/api/papers/a/figures?workspace=1", "/api/papers/a/deep-analysis?workspace=1"):
                self.assertEqual(self.fx.json("GET", url)[0], 200)
        rev = self.fx.json("GET", self.url)[1]["revision"]
        def post(**opts):
            code, data = self.fx.json("POST", self.url, {"revision": rev, **opts})
            self.assertEqual(code, 200, data)
            return data["reading"]
        # Windows clocks can return the same millisecond for both mocked calls.
        with patch.object(reading, "now_iso", return_value="2026-12-12T09:45:23.999Z"):
            original = post()
            latest = post(question="why?", turn=0)
            self.assertEqual(latest["updatedAt"], "2026-12-12T09:45:24.000Z")
            self.assertEqual(post(refresh=original["updatedAt"]), latest)
        self.db.patch_paper("a", {"title": "Corrected title"})
        self.assertEqual(self.fx.json("GET", self.url)[1]["reading"], latest)
        self.assertEqual(self.chat.call_count, 2)
        with patch.object(reading, "MAX_TURNS", 1):
            self.assertEqual(self.fx.json("POST", self.url, {"revision": rev, "question": "more", "turn": 1})[0], 400)
        self.assertEqual(self.chat.call_count, 2)

    def test_refresh_is_idempotent_with_a_stopped_or_rewound_clock(self):
        self.add_image()
        revision = reading.preview(self.services, self.paper, self.row)["revision"]
        def generate(refresh=None):
            return reading.generate(self.services, self.paper, self.row, revision, refresh=refresh)
        with patch.object(reading, "now_iso", return_value="2026-12-31T23:59:59.999Z"):
            first = generate()
            replacement = generate(first["updatedAt"])
            self.assertEqual(replacement["updatedAt"], "2027-01-01T00:00:00.000Z")
            self.assertEqual(generate(first["updatedAt"]), replacement)
            next_read = generate(replacement["updatedAt"])
            self.assertGreater(next_read["updatedAt"], replacement["updatedAt"])
            self.assertEqual(generate(replacement["updatedAt"]), next_read)
        self.assertEqual(self.chat.call_count, 3)

    def test_catalog_and_prompt_do_not_load_full_conversations_per_figure(self):
        self.add_image()
        revision = reading.preview(self.services, self.paper, self.row)["revision"]
        reading.generate(self.services, self.paper, self.row, revision)
        with patch.object(self.db.repo, "get_analysis", side_effect=AssertionError), patch.object(
                self.db.repo, "figure_readings", wraps=self.db.repo.figure_readings) as lookup:
            rows = [self.row] * 10
            self.assertEqual(list(reading.statuses(self.db, self.paper, rows)), ["saved"] * 10)
            result = reading.with_saved_readings(self.db, self.paper, rows)
            self.assertEqual([r["saved_reading"] for r in result], ["First answer"] * 10)
            self.assertEqual(lookup.call_count, 2)

    def test_manual_only_does_not_skip_extraction_and_dropped_files_are_cleaned(self):
        self.pdf("Example with a long sentence to render.")
        path = "/api/papers/a/figures"
        code, saved = self.fx.json("POST", path + "/crop", {"page": 1, "rect": [0, 0, .8, .2]})
        self.assertEqual(code, 200)
        crop = self.db.data_dir / saved["figure"]["imagePath"]
        def digest(stamp):
            self.assertFalse(self.db.paper_writes()._is_owned())
            return reading.file_hash(stamp)
        with patch("paperlib.services.file_hash", side_effect=digest), patch(
                "paperlib.services.figures.extract_pdf_figures", return_value={"figures": []}) as extract:
            self.assertEqual(self.fx.json("POST", path + "/extract", {})[0], 200)
            extract.assert_called_once()
            self.assertTrue(crop.exists())
            self.pdf("A different file.")
            self.services.extract_paper_figures(self.paper, force=True)
            self.assertFalse(crop.exists())
        shared = self.add_image()
        self.db.repo.insert_figures("b", [{"imagePath": "images/a/fig_001.png", "figIndex": 1}])
        self.services.library.remove("a")
        self.assertTrue(shared.exists())
        item, = self.db.repo.list_figures("b")
        self.assertEqual(self.fx.json("DELETE", f"/api/figures/{item['id']}")[0], 200)
        self.assertFalse(shared.exists())

    def test_cleanup_keeps_unrelated_images_and_malformed_crop_files(self):
        self.pdf("Figure data with damaged metadata.")
        crop = self.db.data_dir / "images/a" / ("crop_" + "1" * 32 + ".png")
        crop.parent.mkdir(exist_ok=True, parents=True)
        crop.write_bytes(b"unidentified crop")
        self.db.repo.insert_figures("a", [{"imagePath": "images/a/" + crop.name, "figureType": "manual"}])
        self.services.extract_paper_figures(self.paper)
        self.assertTrue(crop.exists())
        image = self.add_image()
        unrelated = image.with_name("user.png")
        unrelated.write_bytes(b"user supplied")
        self.services.library.remove("a")
        self.assertFalse(image.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(crop.exists())

    def test_large_high_detail_image_is_bounded_and_decodable(self):
        path = self.add_image()
        pixels = random.Random(1).randbytes(2000 * 2000 * 3)
        Image.frombytes("RGB", (2000, 2000), pixels).save(path)
        url = reading._image_url(reading.file_stamp(path))
        self.assertLess(len(url), 5_000_000)
        self.assertTrue(url.startswith("data:image/jpeg;base64,"))
        with Image.open(io.BytesIO(base64.b64decode(url.split(",", 1)[1]))) as result:
            self.assertEqual(result.size, (2000, 2000))
            result.load()
        url = reading._image_url(reading.file_stamp(path), {"baseURL": "https://api.deepseek.com/v1"})
        self.assertTrue(url.startswith("data:image/png;base64,"))
        self.assertTrue(reading._official({"baseURL": "https://API.DeepSeek.CoM/v1/"}))
        self.assertFalse(reading._official({"baseURL": "https://api.deepseek.com.fake.org/"}))
