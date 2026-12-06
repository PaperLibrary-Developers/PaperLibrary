"""Regression coverage for physical text frames and PDF translation fitting."""
import json
import tempfile
import time
import unittest
from pathlib import Path
from threading import Event, Lock, Thread
from types import SimpleNamespace
from unittest.mock import Mock, patch
from zipfile import ZipFile

import pymupdf as fitz

from paperlib.adapters import pdf_translate
from paperlib.adapters.mineru import MinerU, MinerUError
from paperlib.adapters.llm import LLMError
from paperlib.adapters.pdf_translate import (
    _block_max_tokens, _font_dir, _protected_boxes, apply_text_budgets,
    blocks_from_content_list_v2, blocks_from_layout, build_html,
    normalize_mineru_layout, prepare_caption_translations, read_mineru_result, render_translated, repair_sources,
    recover_region_captions, report_uncovered_captions, supplement_mineru_frames, translate_blocks,
    uncovered_caption_frames,
)
from paperlib.api.annotations import append_translation_notes
from paperlib.assets import sha256_file
from paperlib.domain.translate import TranslateError, TranslationSlots, Translator


class MinerUTranslationTest(unittest.TestCase):
    def test_shared_caption_on_independent_chart_panels_and_coverage_report(self):
        def caption(bbox, text):
            return {"type": "chart_caption", "bbox": bbox,
                    "lines": [{"bbox": bbox, "spans": [{"type": "text", "content": text, "bbox": bbox}]}]}

        head = caption([36, 666, 296, 747], "Fig. 3 | Gas adsorption profiles. a, An equimolar mixture")
        tail = caption([302, 666, 561, 747], "of propylene and propane was studied at 303 K.")
        stray = caption([302, 325, 561, 352], "Caption fragment without a verified adjacent chart.")
        label = caption([303, 447, 325, 457], "b")
        charts = []
        for bounds, labels in (([43, 528, 217, 660], [head, stray, label]),
                               ([218, 530, 390, 660], []),
                               ([388, 530, 560, 661], [tail])):
            charts.append({"type": "chart", "bbox": bounds,
                           "blocks": [{"type": "chart_body", "bbox": bounds}, *labels]})
        layout, _ = normalize_mineru_layout({"pdf_info": [{"page_idx": 0, "para_blocks": charts}]})
        blocks = blocks_from_layout(layout, physical_pages=True)
        self.assertEqual([b["id"] for b in blocks], ["p1b0-1", "p1b2-1"])
        self.assertEqual(blocks[1]["caption_anchor"], blocks[0]["id"])
        missing = uncovered_caption_frames(layout, blocks)
        self.assertEqual([f["id"] for f in missing], ["p1b0-2"])
        pages = [{"placed": {}, "issues": []}]
        report_uncovered_captions(pages, missing, blocks, None)
        self.assertEqual(pages[0]["issues"][0]["reason"], "caption_not_queued")
        replacement = {"id": "manual", "page": 1, "bbox": stray["bbox"]}
        pages = [{"placed": {"manual": {}}, "issues": []}]
        report_uncovered_captions(pages, missing, [*blocks, replacement], 1)
        self.assertEqual(pages[0]["issues"], [])

    def test_split_figure_caption_recovers_only_the_continuation(self):
        def graphic(kind, body, label, label_box, text):
            return {"type": kind, "bbox": body, "blocks": [
                {"type": kind + "_body", "bbox": body},
                {"type": label, "bbox": label_box, "lines": [
                    {"bbox": label_box, "spans": [{"type": "text", "content": text, "bbox": label_box}]}
                ]},
            ]}

        for prefix, continuation, figure_right, recovered in (
            ("Fig. 1 | a, The reaction is", "underdeveloped. b, Reaction development and supporting measurements.",
             555, True),
            ("Fig. 1 | a, The reaction limitations.", "b, Reaction development.", 555, True),
            ("Fig. 1 | a, The reaction is", "Fig. 2 | Reaction development.", 280, True),
            ("Fig. 1 | a, The reaction is", "source: Measurements from the archive.", 555, False),
            ("Fig. 1 | a, The reaction is", "d, A separately lettered note.", 555, False),
            ("Fig. 1 | a, The reaction is", "measurements were normalized.", 280, False),
        ):
            with self.subTest(continuation=continuation):
                image = graphic("image", [35, 40, figure_right, 165], "image_caption", [36, 173, 280, 208], prefix)
                chart_body = [416, 85, 540, 165] if continuation.startswith("Fig.") else [290, 85, 550, 165]
                chart = graphic("chart", chart_body, "chart_footnote", [300, 173, 550, 208], continuation)
                table = graphic("table", [35, 220, 275, 315], "table_footnote", [35, 319, 275, 350],
                                "a, All values are means of three replicates.")
                page = {"page_idx": 0, "para_blocks": [image, chart, table]}
                normalized, _ = normalize_mineru_layout({"pdf_info": [page]})
                blocks = blocks_from_layout(normalized, physical_pages=True)
                self.assertEqual([block["source"] for block in blocks],
                                 [prefix, continuation] if recovered else [prefix])
                self.assertEqual([block["type"] for block in blocks], ["caption"] * len(blocks))
                if recovered:
                    self.assertEqual(blocks[1]["prev"], prefix)
                    self.assertEqual(blocks[0]["next"], continuation)
                if continuation.startswith("underdeveloped."):
                    prepare_caption_translations(blocks)
                    self.assertEqual([block["source"] for block in blocks], [prefix, continuation])
                    logical_sources = [prefix + " underdeveloped.", continuation.removeprefix("underdeveloped. ")]
                    self.assertEqual([block["translation_source"] for block in blocks], logical_sources)
                    llm = Mock()
                    llm.chat.side_effect = [{"text": "图一，反应尚不成熟。"}, {"text": "反应开发与验证测量。"}]
                    translate_blocks(llm, blocks)
                    prompts = [call.args[0][-1]["content"] for call in llm.chat.call_args_list]
                    self.assertEqual([prompt.split("【本块（请翻译）】\n")[1].split("\n\n")[0]
                                      for prompt in prompts], logical_sources)
                self.assertEqual(chart["blocks"][1]["type"], "chart_footnote")

    def test_methods_prose_mislabelled_as_references_is_recovered(self):
        def block(kind, text, y):
            box = [40, y, 220, y + 22]
            return {"type": kind, "bbox": box, "lines": [
                {"bbox": [40, y + 11 * row, 220, y + 11 * (row + 1)],
                 "spans": [{"type": "text", "content": line}]}
                for row, line in enumerate(text.splitlines())
            ]}

        prose = ("Sample preparation. The solution was prepared and left to equilibrate.\n"
                 "The measurement was then recorded and compared with the control sample.")
        blocks = [block("title", "Methods", 20), block("ref_text", prose, 42),
                  block("ref_text", "1. " + prose, 64), block("title", "References", 108),
                  block("ref_text", prose, 130)]
        layout = {"pdf_info": [{"page_idx": 0, "para_blocks": blocks}]}

        normalized, report = normalize_mineru_layout(layout)
        self.assertEqual(report["methods_prose_recovered"], 1)
        self.assertEqual(blocks[1]["type"], "ref_text")
        self.assertEqual([item["type"] for item in normalized["pdf_info"][0]["para_blocks"]],
                         ["title", "text", "ref_text", "title", "ref_text"])
        self.assertIn("Sample preparation.", blocks_from_layout(normalized)[1]["source"])

    def test_only_current_archive_can_supply_layout_and_v2(self):
        with tempfile.TemporaryDirectory() as folder:
            work = Path(folder)
            (work / "old_content_list_v2.json").write_text('[[]]', encoding="utf-8")
            archive = work / "result.zip"
            layout = {"pdf_info": [{"page_idx": 0}]}
            with ZipFile(archive, "w") as stream:
                stream.writestr("new/layout.json", json.dumps(layout))
                stream.writestr("new/broken_content_list_v2.json", "invalid JSON")
            self.assertEqual(read_mineru_result(archive), (layout, None))
            content = [[{"type": "paragraph"}]]
            with ZipFile(archive, "a") as stream:
                stream.writestr("new/content_list_v2.json", json.dumps(content))
            self.assertEqual(read_mineru_result(archive), (layout, content))

    def test_accepts_current_middle_archive_name(self):
        with tempfile.TemporaryDirectory() as folder:
            archive = Path(folder) / "result.zip"
            layout = {"pdf_info": [{"page_idx": 0}]}
            with ZipFile(archive, "w") as stream:
                stream.writestr("new/paper_middle.json", json.dumps(layout))
            self.assertEqual(read_mineru_result(archive), (layout, None))

    def test_dns_upload_failure_retries_but_http_failure_is_final(self):
        client = MinerU.__new__(MinerU)
        with patch("paperlib.adapters.mineru.subprocess.run") as run, patch("paperlib.adapters.mineru.time.sleep"):
            run.side_effect = [SimpleNamespace(returncode=6), SimpleNamespace(returncode=0, stdout=b"200")]
            self.assertTrue(client.upload("https://example.com/upload", "input.pdf"))
            self.assertEqual(run.call_count, 2)
            run.reset_mock(side_effect=True)
            run.return_value = SimpleNamespace(returncode=0, stdout=b"403")
            with self.assertRaisesRegex(MinerUError, "HTTP 403"):
                client.upload("https://example.com/upload", "input.pdf")
            self.assertEqual(run.call_count, 1)


class TranslationFramesTest(unittest.TestCase):
    def test_mineru_merged_paragraph_recovers_each_physical_frame(self):
        first_text = {"type": "text", "content": "The experiment produced "}
        formula = {"type": "inline_equation", "content": r"K^{2}"}
        second_text = {"type": "text", "content": "under the conditions shown."}
        first_line = {"bbox": [21, 72, 108, 82], "spans": [first_text, formula]}
        second_line = {"bbox": [122, 22, 204, 32], "spans": [second_text]}
        left = {"type": "text", "bbox": [20, 70, 110, 85], "lines": [first_line]}
        right = {"type": "text", "bbox": [120, 20, 205, 35], "lines": [second_line]}
        layout = {"pdf_info": [{
            "page_idx": 0,
            "preproc_blocks": [left, right],
            "para_blocks": [dict(left, lines=[first_line, second_line]), dict(right, lines=[], lines_deleted=True)],
        }]}
        pages = [[
            {"type": "paragraph", "bbox": [80, 280, 440, 340], "content": {
                "paragraph_content": [first_text, formula, second_text],
            }},
            {"type": "paragraph", "bbox": [480, 80, 820, 140], "content": {"paragraph_content": []}},
        ]]

        for blocks in (blocks_from_content_list_v2(pages, [(250, 250)], layout), blocks_from_layout(layout)):
            self.assertEqual([b["source"] for b in blocks], [
                "The experiment produced ⟦K^{2}⟧", "under the conditions shown.",
            ])
            self.assertLess(fitz.Rect(blocks[0]["bbox"]).x1, fitz.Rect(blocks[1]["bbox"]).x0)
            self.assertEqual(blocks[0]["next"], blocks[1]["source"])

    def test_transition_moves_with_verified_continuation_without_losing_content(self):
        left_source = r"Values replace ⟦\gamma ;⟧ however, these"
        right_source = "constants range from 200 to 500."
        left_line = {"bbox": [21, 72, 108, 82], "spans": [
            {"type": "text", "content": left_source},
        ]}
        right_line = {"bbox": [122, 22, 204, 32], "spans": [
            {"type": "text", "content": right_source},
        ]}
        left = {"type": "text", "bbox": [20, 70, 110, 85], "lines": [left_line]}
        right = {"type": "text", "bbox": [120, 20, 205, 35], "lines": [right_line]}
        layout = {"pdf_info": [{
            "page_idx": 0,
            "preproc_blocks": [left, right],
            "para_blocks": [dict(left, lines=[left_line, right_line]), dict(right, lines=[], lines_deleted=True)],
        }]}
        pages = [[
            {"type": "paragraph", "bbox": [80, 280, 440, 340], "content": {
                "paragraph_content": [{"type": "text", "content": left_source + " " + right_source}],
            }},
            {"type": "paragraph", "bbox": [480, 80, 820, 140], "content": {"paragraph_content": []}},
        ]]
        for frames in (blocks_from_content_list_v2(pages, [(250, 250)], layout), blocks_from_layout(layout)):
            a, b = frames
            self.assertEqual(a["source"], r"Values replace ⟦\gamma ;⟧")
            self.assertEqual(b["source"], "however, these " + right_source)
            self.assertEqual(a["source"] + " " + b["source"], left_source + " " + right_source)
            self.assertEqual(a["next"], b["source"])

    def test_cross_page_spans_keep_physical_page(self):
        def text_block(index, bbox, text):
            return {"index": index, "type": "text", "bbox": bbox, "lines": [
                {"bbox": bbox, "spans": [{"type": "text", "bbox": bbox, "content": text}]}
            ]}

        head = text_block(3, [40, 180, 190, 194], "A long paragraph begins")
        tail = text_block(1, [40, 20, 190, 34], "and continues on another page.")
        moved = {"bbox": tail["bbox"], "spans": [dict(tail["lines"][0]["spans"][0], cross_page=True)]}
        layout = {"pdf_info": [
            {"page_idx": 0, "preproc_blocks": [head],
             "para_blocks": [dict(head, lines=[*head["lines"], moved])]},
            {"page_idx": 1, "preproc_blocks": [tail],
             "para_blocks": [dict(tail, lines=[], lines_deleted=True)]},
        ]}
        normalized, report = normalize_mineru_layout(layout)
        blocks = blocks_from_layout(normalized, physical_pages=True)
        self.assertEqual([(b["page"], b["source"]) for b in blocks], [
            (1, "A long paragraph begins"), (2, "and continues on another page."),
        ])
        self.assertEqual(report["cross_page_recovered_span_count"], 1)
        self.assertTrue(layout["pdf_info"][1]["para_blocks"][0]["lines_deleted"])

    def test_supplement_adds_unclaimed_frame_without_duplication(self):
        left = {"id": "p1b0", "page": 1, "bbox": [20, 60, 110, 92], "source": "A complete left frame."}
        right = {"id": "p1v1", "page": 1, "bbox": [130, 60, 221, 92], "source": "A valid continuation."}
        footer = {"id": "p1b2", "page": 1, "bbox": [21, 120, 110, 150], "source": "Then the next section."}
        blocks, added = supplement_mineru_frames(
            [left, footer], [dict(left, id="duplicate"), right, dict(footer, id="duplicate-2")],
        )
        self.assertEqual([b["id"] for b in blocks], [left["id"], right["id"], footer["id"]])
        self.assertEqual(added, [right["id"]])

    def test_formal_caption_is_translatable_but_panel_label_is_not(self):
        def caption(text, bbox):
            return {"type": "image_caption", "bbox": bbox, "lines": [
                {"bbox": bbox, "spans": [{"type": "text", "content": text}]}
            ]}

        layout = {"pdf_info": [{"page_idx": 0, "para_blocks": [
            {"type": "image", "blocks": [
                caption("a)", [20, 90, 44, 105]),
                caption("Figure 1. Structure of the complex.", [20, 200, 190, 216]),
            ]},
        ]}]}
        self.assertEqual([(b["type"], b["source"]) for b in blocks_from_layout(layout)], [
            ("caption", "Figure 1. Structure of the complex."),
        ])

    def test_reasoning_switch_reaches_each_block_request_only_when_asked(self):
        """「开启推理」只是请求层的开关：默认不带，勾选后每个块的 chat 调用都带上。"""
        llm = Mock()
        llm.chat.return_value = {"text": "译文。"}
        plain = {"id": "1", "source": "A short source paragraph."}
        reasoned = dict(plain, id="2")
        translate_blocks(llm, [plain])
        self.assertFalse(llm.chat.call_args.args[1]["reasoning"])
        translate_blocks(llm, [reasoned], reasoning=True)
        self.assertTrue(llm.chat.call_args.args[1]["reasoning"])

    def test_translation_retries_length_and_restores_protected_tokens(self):
        llm = Mock()
        llm.chat.side_effect = [
            {"text": "这是本来可以写得更加简练的一段科学译文⟦T1⟧，参见⟦T2⟧。"},
            {"text": "测得⟦T1⟧，见⟦T2⟧。"},
        ]
        block = {"id": "1", "source": r"We measured ⟦K^{2}⟧, see ref.<sup>31</sup>", "text_budget": 12}
        translate_blocks(llm, [block])

        self.assertEqual(block["translation"], r"测得⟦K^{2}⟧，见<sup>31</sup>。")
        calls = llm.chat.call_args_list
        self.assertEqual(len(calls), 2)
        self.assertIn("上次译文", calls[1].args[0][1]["content"])
        prompt = calls[0].args[0][1]["content"]
        self.assertIn("We measured ⟦T1⟧, see ref.⟦T2⟧", prompt)
        self.assertNotIn(r"K^{2}", prompt)

    def test_corrupt_tokens_are_rejected(self):
        llm = Mock()
        llm.chat.return_value = {"text": "结果为⟦T2⟧。"}
        block = {"id": "1", "source": "The result is ⟦A⟧."}
        translate_blocks(llm, [block])
        self.assertEqual(block["translation"], "")

    def test_molarity_guard_retries_wrong_number_or_unit(self):
        expected = "浓度分别为 30 µM 和 2 mM。"
        block = {"id": "mixed", "source": "The concentrations were 30 μM and 2 mM."}
        llm = Mock()
        llm.chat.side_effect = [
            {"text": "浓度分别为 30 mM 和 2 mM。"},
            {"text": "浓度分别为 300 μM 和 2 mM。"},
            {"text": expected},
        ]

        translate_blocks(llm, [block])

        self.assertEqual(block["translation"], expected)
        self.assertNotIn("translation_issue", block)
        self.assertEqual(llm.chat.call_count, 3)
        self.assertIn("不要换算", llm.chat.call_args_list[1].args[0][-1]["content"])

    def test_molarity_guard_preserves_original_after_repeated_changes(self):
        for bad in ("浓度分别为 30 mM 和 2 μM。", "只有 2 mM。", "分别为 30 μM、2 mM、9 μM。"):
            with self.subTest(bad=bad):
                block = {"id": "mixed", "source": "The concentrations were 30 µM and 2 mM."}
                llm = Mock()
                llm.chat.return_value = {"text": bad}

                translate_blocks(llm, [block])

                self.assertEqual(block["translation"], "")
                self.assertEqual(block["translation_issue"], "concentration_mismatch")
                self.assertEqual(llm.chat.call_count, 3)

    def test_molarity_guard_accepts_equivalent_notation_and_true_millimolar(self):
        for source, translated in (
            ("The range was 30–40 μM; the control was 1,000 mM.", "范围为30至40 µM，对照为1000 mM。"),
            ("The concentration was 30 ± 2 μM.", "浓度为 30.0 ± 2 μmol/L。"),
            ("The value was 3 × 10<sup>−2</sup> mM.", "该值为3 × 10⟦T1⟧ mM。"),
            (r"The concentration was ⟦30\,\mu\mathrm{M}⟧.", "浓度为⟦T1⟧。"),
        ):
            with self.subTest(source=source):
                llm = Mock()
                llm.chat.return_value = {"text": translated}
                block = {"id": "q", "source": source}

                translate_blocks(llm, [block])

                self.assertTrue(block["translation"])
                self.assertEqual(llm.chat.call_count, 1)

    def test_unicode_superscript_exponent_compares_as_scientific_notation(self):
        quantities = pdf_translate._molarity_quantities
        # 5 × 10⁻³ M 只是 0.005 M，不是「5」或「10–3 M」
        self.assertEqual(quantities("5 × 10⁻³ M"), quantities("5e-3 M"))
        self.assertEqual(quantities("5 × 10⁻³ M"), quantities("0.005 M"))
        self.assertNotEqual(quantities("5 × 10⁻³ M"), quantities("5 × 10⁻⁴ M"))
        # 裸写的 10^-6 M 也要能识别
        self.assertEqual(quantities("10^-6 M"), quantities("1e-6 M"))
        # 单位里的平方不会被当成指数
        self.assertEqual(quantities("面积 500 m² 时 1 mM"), quantities("1 mM"))

    def test_molarity_comparison_distinguishes_scientific_exponents(self):
        quantities = pdf_translate._molarity_quantities
        self.assertEqual(quantities("3 × 10<sup>−2</sup> mM"), quantities("3e-2 mM"))
        self.assertNotEqual(quantities("3 × 10<sup>−2</sup> mM"), quantities("3e-3 mM"))
        self.assertNotEqual(quantities("30 μM"), quantities("30 mM"))

    def test_retryable_llm_error_retries_same_block(self):
        llm = Mock()
        llm.chat.side_effect = [
            LLMError("读取响应超时（模型 90 秒内没有返回数据）", retryable=True),
            {"text": "这一段的完整译文。"},
        ]
        block = {"id": "1", "source": "This paragraph must be translated completely."}
        with patch.object(pdf_translate.time, "sleep"):
            translate_blocks(llm, [block])
        self.assertEqual(llm.chat.call_count, 2)
        self.assertEqual(block["translation"], "这一段的完整译文。")

    def test_hallucinated_placeholder_without_tokens_is_reported(self):
        llm = Mock()
        llm.chat.side_effect = [
            {"text": "这一段⟦T1⟧的译文。"},
            {"text": "这一段的完整译文。"},
        ]
        block = {"id": "1", "source": "This paragraph must be translated completely."}
        translate_blocks(llm, [block])
        self.assertEqual(llm.chat.call_count, 2)
        self.assertEqual(block["translation"], "这一段的完整译文。")
        # 纠正提示要明确告诉模型「原文没有占位编号」
        second_prompt = llm.chat.call_args_list[1][0][0][1]["content"]
        self.assertIn("没有任何占位符", second_prompt)

    def test_severe_truncation_is_retried_then_reported(self):
        llm = Mock()
        llm.chat.return_value = {"text": "实验结果。"}
        block = {"id": "1", "source": "The experiment produced several distinct assemblies. " * 7}
        translate_blocks(llm, [block])
        self.assertEqual(llm.chat.call_count, 3)
        self.assertEqual(block["translation"], "")
        self.assertEqual(block["translation_issue"], "suspected_truncation")

    def test_length_finish_reason_never_replaces_source_with_partial_result(self):
        llm = Mock()
        llm.chat.side_effect = [
            {"text": "模型返回的未完句", "finish_reason": "length"},
            {"text": "模型返回的完整译文。", "finish_reason": "stop"},
        ]
        block = {"id": "1", "source": "This paragraph is kept until a complete replacement."}
        translate_blocks(llm, [block])
        self.assertEqual(block["translation"], "模型返回的完整译文。")
        self.assertGreater(llm.chat.call_args_list[1].args[1]["maxTokens"],
                           llm.chat.call_args_list[0].args[1]["maxTokens"])

    def test_out_of_order_responses_keep_block_order_and_monotonic_progress(self):
        later_done = Event()
        progress = []
        blocks = [{"id": "first", "source": "First source."}, {"id": "second", "source": "Second source."},
                  {"id": "diagram", "source": "Diagram label.", "protected_layout": True}]

        def chat(messages, _):
            if "First source." in messages[1]["content"]:
                if not later_done.wait(3):
                    raise RuntimeError("second block did not finish")
                return {"text": "第一段。"}
            return {"text": "第二段。"}

        def on_block(done, total):
            progress.append((done, total))
            if blocks[1].get("translation"):
                later_done.set()

        llm = Mock()
        llm.chat.side_effect = chat
        self.assertIs(translate_blocks(llm, blocks, workers=2, on_block=on_block), blocks)
        self.assertEqual([block.get("translation") for block in blocks], ["第一段。", "第二段。", None])
        self.assertEqual(progress, [(1, 3), (2, 3), (3, 3)])
        self.assertEqual(llm.chat.call_count, 2)

    def test_rate_limit_releases_slot_and_honors_retry_after(self):
        slots = TranslationSlots(lambda: 20)
        notes, waits = [], []
        blocks = [{"id": "a", "source": "First paragraph."}]
        llm = Mock()
        llm.chat.side_effect = [
            LLMError("too many requests", status=429, concurrency_limit=5, retry_after=3),
            LLMError("too many requests", status=429, concurrency_limit=5),
            LLMError("too many requests", status=429, concurrency_limit=5),
            {"text": "第一段。"},
        ]

        def backoff(delay):
            self.assertEqual(slots.active, 0)
            waits.append(delay)

        with patch("paperlib.adapters.pdf_translate.uniform", return_value=0.0):
            translate_blocks(llm, blocks, slots=slots, on_throttle=notes.append, sleep=backoff)
        self.assertEqual(blocks[0]["translation"], "第一段。")
        self.assertEqual(notes, [5])
        self.assertEqual(waits, [3, 2, 4])
        self.assertEqual(slots.active, 0)

    def test_rate_limit_cap_expires_without_affecting_other_providers(self):
        slots = TranslationSlots(lambda: 20)
        with patch("paperlib.domain.translate.time.monotonic", return_value=10) as clock:
            self.assertEqual(slots.lower_cap("provider-a", 1, 30), 1)
            self.assertTrue(slots.acquire("provider-a", timeout=0))
            self.assertFalse(slots.acquire("provider-a", timeout=0))
            self.assertTrue(slots.acquire("provider-b", timeout=0))
            slots.release("provider-b")
            clock.return_value = 40
            self.assertTrue(slots.acquire("provider-a", timeout=0))
            slots.release("provider-a")
            slots.release("provider-a")
        self.assertEqual(slots.active, 0)

    def test_persistent_rate_limit_stops_and_releases_slots(self):
        llm = Mock()
        llm.chat.side_effect = LLMError("too many requests", status=429)
        slots = TranslationSlots(lambda: 64)
        blocks = [{"id": "a", "source": "First paragraph."}]
        waits = []
        with self.assertRaisesRegex(LLMError, "持续限流"):
            translate_blocks(llm, blocks, slots=slots, sleep=waits.append)
        self.assertEqual(llm.chat.call_count, 4)
        self.assertEqual(len(waits), 3)
        self.assertEqual(slots.active, 0)
        self.assertNotIn("translation", blocks[0])

        llm.chat.reset_mock()
        llm.chat.side_effect = LLMError("try later", status=429, retry_after=120)
        with self.assertRaisesRegex(LLMError, "120 秒"):
            translate_blocks(llm, blocks, slots=slots, sleep=lambda delay: self.fail("unexpected retry wait"))
        llm.chat.assert_called_once()

    def test_quota_error_ends_job_without_retrying_other_blocks(self):
        blocks = [{"id": key, "source": "Only paragraph."} for key in ("a", "b")]
        llm = Mock()
        llm.chat.side_effect = LLMError("额度不足", status=429, quota=True)
        with self.assertRaisesRegex(LLMError, "额度不足"):
            translate_blocks(llm, blocks)
        llm.chat.assert_called_once()

    def test_failed_blocks_do_not_count_as_progress(self):
        """失败的块不进进度：否则界面显示「全部完成」，实际留原文。"""
        progress = []
        blocks = [{"id": "ok", "source": "Fine."}, {"id": "bad", "source": "Broken."}]

        def chat(messages, _):
            if "Broken." in messages[1]["content"]:
                raise LLMError("the block exceeds the context", status=400)
            return {"text": "好的。"}

        llm = Mock()
        llm.chat.side_effect = chat
        translate_blocks(llm, blocks, workers=1, on_block=lambda d, t: progress.append((d, t)))
        self.assertEqual(blocks[0]["translation"], "好的。")
        self.assertEqual(blocks[1]["translation"], "")
        self.assertEqual(progress, [(1, 2)])   # 只有成功那块推进了进度

    def test_block_max_tokens_follows_model_setting(self):
        """单块 max_tokens 跟随模型配置，不再写死 4096。"""
        class Llm:
            settings = {"maxTokens": 393216}

        self.assertEqual(_block_max_tokens(Llm(), {}), 393216)

        class Empty:
            settings = {}

        self.assertEqual(_block_max_tokens(Empty(), {}), 8192)

    def test_explicit_tex_spacing_in_ocr_formula_is_displayed_as_space(self):
        html = build_html(r"范围为⟦(n = 1, \ 2, \ 3)⟧")
        self.assertNotIn("\\", html)
        self.assertIn("1, 2, 3", html)

    def test_corrupt_ocr_scripts_use_native_prose_and_keep_real_subscripts(self):
        with tempfile.TemporaryDirectory() as folder:
            pdf = Path(folder) / "source.pdf"
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_htmlbox(
                    fitz.Rect(30, 30, 290, 82),
                    "<div>The observed structure retained formula Fe<sup>II</sup><sub>4</sub>.</div>",
                )
                doc.save(pdf)
            block = {
                "page": 1, "bbox": [30, 30, 290, 82],
                "source": "Th<sub>e</sub> o<sub>b</sub>se<sub>rv</sub>ed str<sub>uc</sub>ture "
                          "r<sup>e</sup>tained formula ⟦Fe^{II}_{4}⟧.",
            }
            repair_sources([block], pdf)
        self.assertEqual(block["source"], "The observed structure retained formula ⟦Fe<sup>II</sup><sub>4</sub>⟧.")
        llm = Mock()
        llm.chat.return_value = {"text": "测得结构保留了化学式⟦T1⟧。"}
        block["id"] = "1"
        translate_blocks(llm, [block])
        self.assertEqual(block["translation"], "测得结构保留了化学式⟦Fe<sup>II</sup><sub>4</sub>⟧。")

    def test_known_null_symbols_are_recovered_before_protecting_values(self):
        block = {"id": "1", "source": "The energy was (\x00" "15.80 kcal mol<sup>\x00</sup> <sup>1</sup>)."}
        llm = Mock()
        llm.chat.return_value = {"text": "能量为⟦T1⟧ kcal mol⟦T2⟧。"}
        translate_blocks(llm, [block])
        self.assertEqual(block["translation"], "能量为−15.80 kcal mol<sup>−1</sup>。")
        self.assertNotIn("\0", llm.chat.call_args.args[0][1]["content"])


class TranslationRenderTest(unittest.TestCase):
    def test_native_molarity_conflict_is_not_overwritten_but_true_mm_translates(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            captions = (
                ("bad", "Figure 1. The binding concentration was 30 mM.", "30 μM"),
                ("control", "Figure 2. The control concentration was 2 mM.", "2 mM"),
            )
            blocks = []
            with fitz.open() as doc:
                page = doc.new_page(width=440, height=240)
                for n, (key, native, ocr) in enumerate(captions):
                    page.insert_text((40, 50 + n * 70), native, fontsize=10)
                    blocks.append({"id": key, "page": 1, "type": "caption",
                                   "source": native.replace("30 mM", ocr), "bbox": list(page.search_for(native)[0])})
                doc.save(source)
            repair_sources(blocks, source)
            self.assertTrue(blocks[0]["source_concentration_conflict"])
            self.assertIn("30 μM", blocks[0]["source"])
            self.assertNotIn("source_concentration_conflict", blocks[1])
            self.assertIn("2 mM", blocks[1]["source"])

            llm = Mock()
            llm.chat.return_value = {"text": "对照浓度为2 mM。"}
            translate_blocks(llm, blocks)
            self.assertEqual(llm.chat.call_count, 1)
            self.assertEqual(blocks[0]["translation_issue"], "source_concentration_conflict")

            # Even a stale, already-filled translation cannot overwrite an unresolved caption.
            blocks[0]["translation"] = "浓度为30 μM。"
            services = SimpleNamespace(runtime=SimpleNamespace(data_dir=Path(folder)), llm=llm)
            translator = Translator(services)
            paper = {"id": "paper", "pdfFile": source.name}
            with patch("paperlib.domain.translate._font_dir", return_value=(None, None)):
                translator._render(paper, source, sha256_file(source), None, blocks,
                                   {"normalization": {}, "warning": "", "stageSeconds": {"parse": 0}}, time.time(), 0)
            output, _, snapshot = translator._review_snapshot(paper)
            pages = snapshot["report"]["pages"]
            self.assertEqual(translator.state(paper)["concentrationReview"], {
                "source_concentration_conflict": [1], "concentration_mismatch": [],
            })
            self.assertFalse(next(frame for frame in snapshot["frames"]["1"] if frame["id"] == "bad")["retryable"])
            self.assertEqual(pages[0]["replaced"], 1)
            self.assertEqual(pages[0]["preserved_original"], 1)
            self.assertEqual(pages[0]["issues"][0]["reason"], "source_concentration_conflict")
            with fitz.open(output) as doc:
                contents = doc[0].get_text()
            self.assertIn(captions[0][1], contents)
            self.assertIn("2 mM", contents)

    def test_region_replaces_only_verified_native_lines_inside_a_shared_ocr_box(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "source.pdf"
            target = "The selected line belongs to a larger OCR block."
            neighbor = "The next line in that OCR block must stay in English."
            with fitz.open() as doc:
                page = doc.new_page(width=360, height=230)
                page.insert_text((32, 48), "Previously published paragraph.", fontsize=9)
                page.insert_text((32, 110), target, fontsize=9)
                page.insert_text((32, 139), neighbor, fontsize=9)
                first, rest = (page.search_for(text)[0] for text in (target, neighbor))
                baseline_box = page.search_for("Previously published paragraph.")[0]
                doc.save(source)

            services = SimpleNamespace(runtime=SimpleNamespace(data_dir=directory),
                                       db=SimpleNamespace(path_for_paper_file=lambda _: source), llm=Mock())
            translator = Translator(services)
            paper = {"id": "paper", "pdfFile": source.name}
            layout = {"pdf_info": [{"para_blocks": [{"type": "ref_text", "bbox": list(first | rest)}]}]}
            baseline = [{"id": "published", "page": 1, "type": "text", "bbox": list(baseline_box),
                         "source": "Previously published paragraph.", "translation": "已发布的段落。"}]
            source_hash = sha256_file(source)
            translator._render(paper, source, source_hash, layout, baseline, {
                "normalization": {}, "warning": "", "stageSeconds": {"parse": 0},
            }, time.time(), 0)
            output, revision, snapshot = translator._review_snapshot(paper)
            block = {"id": "region", "page": 1, "type": "text", "bbox": list(first), "source": target}
            draft = {"sourceHash": source_hash, "token": "draft", "blocks": [{**block, "source": "A partial line."}],
                     "translations": ["所选行的译文。"]}
            translator._run_region_apply(paper, source, snapshot, draft, (output, revision))
            self.assertEqual(translator._read_state(paper["id"])["state"], "failed")
            self.assertEqual(sha256_file(output), revision)

            draft["blocks"] = [block]
            translator._run_region_apply(paper, source, snapshot, draft, (output, revision))
            self.assertEqual(translator._read_state(paper["id"])["state"], "done")
            with fitz.open(output) as doc:
                contents = doc[0].get_text()
                self.assertIn(neighbor, contents)
                self.assertIn("所选行的译文", contents)
                self.assertNotIn(target, contents)

    def test_legacy_region_caption_writeback_keeps_graphic_and_other_page(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "source.pdf"
            left = "Fig. 1 | a, The catalytic reaction is"
            right = "underdeveloped. b, Copper catalysis."
            with fitz.open() as doc:
                page = doc.new_page(width=520, height=250)
                graphic = fitz.Rect(32, 30, 485, 99)
                page.draw_rect(graphic, color=(0, 0, 1), fill=(.75, .85, .95))
                page.insert_text((40, 117), left, fontsize=10)
                page.insert_text((54 + fitz.get_text_length(left, fontsize=10), 117), right, fontsize=10)
                left_box, right_box = (list(page.search_for(text)[0]) for text in (left, right))
                next_page = doc.new_page()
                next_page.insert_text((40, 70), "Unrelated page.")
                doc.save(source)

            services = SimpleNamespace(runtime=SimpleNamespace(data_dir=directory),
                                       db=SimpleNamespace(path_for_paper_file=lambda _: source), llm=Mock())
            translator = Translator(services)
            paper = {"id": "paper", "pdfFile": source.name}
            layout = {"pdf_info": [{"para_blocks": [
                {"type": "image", "bbox": list(graphic), "blocks": [
                    {"type": "image_body", "bbox": list(graphic)},
                    {"type": "image_caption", "bbox": list(fitz.Rect(left_box) + (-1, -1, 1, 1))},
                ]},
                {"type": "chart", "bbox": [195, 61, 480, 99], "blocks": [
                    {"type": "chart_body", "bbox": [195, 61, 480, 99]},
                    {"type": "chart_footnote", "bbox": list(fitz.Rect(right_box) + (-1, -1, 1, 1))},
                ]},
            ]}]}
            baseline = [{"id": "left", "page": 1, "type": "caption", "bbox": left_box,
                         "source": left, "translation": "图一，反应"}]
            source_hash = sha256_file(source)
            translator._render(paper, source, source_hash, layout, baseline, {
                "normalization": {}, "warning": "", "stageSeconds": {"parse": 0},
            }, time.time(), 0)
            target, revision, snapshot = translator._review_snapshot(paper)
            block = {"id": "right", "page": 1, "type": "text", "bbox": right_box, "source": right}
            partial = {**block, "source": "Copper catalysis."}
            self.assertIs(recover_region_captions(source, snapshot["layout"], [partial]), snapshot["layout"])
            self.assertEqual(partial["type"], "text")
            draft = {"sourceHash": source_hash, "token": "draft", "blocks": [block],
                     "translations": ["尚未成熟。铜催化反应。"]}
            with fitz.open(stream=target.read_bytes(), filetype="pdf") as previous:
                translator._run_region_apply(paper, source, snapshot, draft, (target, revision))
                self.assertEqual(translator._read_state(paper["id"])["state"], "done")
                self.assertEqual(translator._read_state(paper["id"])["renderedCaptions"], 2)
                with fitz.open(target) as translated:
                    self.assertIn("铜催化反应", translated[0].get_text())
                    self.assertNotIn("underdeveloped", translated[0].get_text())
                    self.assertEqual(translated[0].get_pixmap(clip=graphic).samples,
                                     previous[0].get_pixmap(clip=graphic).samples)
                    self.assertEqual(translated[1].get_pixmap().samples, previous[1].get_pixmap().samples)

    def test_region_previews_and_applies_native_prose_missing_from_the_block_snapshot(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "source.pdf"
            first = "Methods"
            missed = "This native paragraph was skipped by the recognizer."
            neighbor = "The separate paragraph must remain visible."
            with fitz.open() as doc:
                page = doc.new_page(width=350, height=280)
                page.insert_text((48, 60), first, fontsize=10)
                page.insert_text((48, 82), missed, fontsize=10)
                page.insert_text((48, 200), neighbor, fontsize=10)
                heading_box = page.search_for(first)[0]
                missed_box = page.search_for(missed)[0]
                original_neighbor = page.search_for(neighbor)
                doc.save(source)

            services = SimpleNamespace(runtime=SimpleNamespace(data_dir=directory),
                                       db=SimpleNamespace(path_for_paper_file=lambda _: source), llm=Mock())
            translator = Translator(services)
            paper = {"id": "paper", "pdfFile": source.name}
            layout = {"pdf_info": [{"para_blocks": [{"type": "ref_text", "bbox": list(missed_box)}]}]}
            baseline = [{"id": "heading", "page": 1, "type": "title", "bbox": list(heading_box),
                         "source": first, "translation": "方法标题"}]
            translator._render(paper, source, sha256_file(source), layout, baseline, {
                "normalization": {}, "warning": "", "stageSeconds": {"parse": 0},
            }, time.time(), 0)
            output = translator.pdf_path(paper)
            previous = output.read_bytes()
            revision = translator.review(paper)["revision"]
            draft = translator.inspect_region(paper, revision, 1, [.11, .15, .96, .37])
            self.assertEqual(draft["source"], [first, missed])
            worker = Thread()

            def launch(*args, **kwargs):
                nonlocal worker
                worker = Thread(*args, **kwargs)
                return worker

            translator = Translator(services)
            self.assertEqual(translator.region_status(paper), draft)
            with self.assertRaisesRegex(TranslateError, "请先应用或关闭"):
                translator.inspect_region(paper, revision, 1, [.11, .15, .96, .37])
            with patch("paperlib.domain.translate.Thread"):
                self.assertEqual(translator.preview_region(paper, draft["token"])["phase"], "previewing")
            restored = Translator(services)
            self.assertEqual(restored.region_status(paper)["phase"], "selected")
            self.assertIn("上次重译已中断", restored.region_status(paper)["message"])

            def preview_with(reply, token):
                services.llm.chat.side_effect = reply
                with patch("paperlib.domain.translate.Thread", side_effect=launch):
                    self.assertEqual(restored.preview_region(paper, token)["phase"], "previewing")
                worker.join(12)
                self.assertFalse(worker.is_alive())
                return restored.region_status(paper)

            preview = preview_with(lambda messages, _: {
                "text": "方法" if "【本块（请翻译）】\nMethods\n\n" in messages[1]["content"] else "这是一段恢复的漏译正文。"
            }, draft["token"])
            self.assertEqual(preview["translations"], ["方法", "这是一段恢复的漏译正文。"])
            self.assertTrue(preview["canApply"])
            self.assertEqual(output.read_bytes(), previous)

            with patch("paperlib.domain.translate.Thread"):
                self.assertTrue(restored.apply_region(paper, draft["token"])["started"])
            translator = Translator(services)
            self.assertTrue(translator.region_status(paper)["canApply"])
            self.assertIn("上次写回已中断", translator.region_status(paper)["message"])
            with patch("paperlib.domain.translate.Thread", side_effect=launch):
                self.assertTrue(translator.apply_region(paper, draft["token"])["started"])
            worker.join(12)
            self.assertFalse(worker.is_alive())
            self.assertEqual(translator.state(paper)["state"], "done")
            self.assertEqual(services.llm.chat.call_count, 2)
            self.assertIsNone(Translator(services).region_status(paper))
            self.assertFalse(translator._region_path(paper["id"]).exists())
            with fitz.open(output) as doc:
                self.assertIn("这是一段恢复的漏译正文。", doc[0].get_text())
                self.assertEqual(doc[0].search_for(neighbor), original_neighbor)

            previous = output.read_bytes()
            oversized = translator.inspect_region(paper, translator.review(paper)["revision"], 1, [.11, .15, .96, .37])
            restored = translator
            preview = preview_with(lambda *_: {"text": "用于验证排版容量的完整译文。" * 180}, oversized["token"])
            self.assertFalse(preview["canApply"])
            self.assertTrue(preview["canSaveNote"])
            self.assertIn("无法安全放入", preview["message"])
            self.assertGreater(len(preview["translations"][0]), 1000)
            with self.assertRaisesRegex(TranslateError, "无法安全放入"):
                translator.apply_region(paper, oversized["token"])
            self.assertEqual(output.read_bytes(), previous)
            self.assertEqual(Translator(services).region_status(paper)["translations"], preview["translations"])

            services.library = SimpleNamespace(get=lambda _: paper)
            saved = {"items": [{"id": "existing-annotation"}]}
            def persist_note(_paper, _kind, payload):
                saved.update(payload)
            services.db.repo = SimpleNamespace(get_analysis=lambda *_: saved, save_analysis=persist_note)
            services.db.paper_writes = Lock
            token = oversized["token"]
            def save_note(*args):
                return append_translation_notes(services, paper, token, *args)
            called = services.llm.chat.call_count
            result = translator.save_region_note(paper, token, save_note)
            self.assertEqual(services.llm.chat.call_count, called)
            self.assertEqual(saved["items"][0]["id"], "existing-annotation")
            self.assertEqual([item["id"] for item in saved["items"][1:]], result["noteIds"])
            self.assertEqual("".join(item["note"] for item in saved["items"][1:]), "\n\n".join(preview["translations"]))
            self.assertEqual(saved["items"][1]["point"], {"x": .11, "y": .15})
            self.assertEqual(output.read_bytes(), previous)
            self.assertIsNone(Translator(services).region_status(paper))

            revision = translator.review(paper)["revision"]
            abandoned = translator.inspect_region(paper, revision, 1, [.11, .15, .96, .37])
            entered, release = Event(), Event()
            def wait_for_close(*_):
                entered.set()
                release.wait(5)
                return {"text": "关闭期间完成的旧译文。"}
            services.llm.chat.side_effect = wait_for_close
            with patch("paperlib.domain.translate.Thread", side_effect=launch):
                translator.preview_region(paper, abandoned["token"])
            try:
                self.assertTrue(entered.wait(5))
                translator.close_region(paper, abandoned["token"])
                next_draft = translator.inspect_region(paper, revision, 1, [.11, .15, .96, .37])
            finally:
                release.set()
                worker.join(12)
            self.assertFalse(worker.is_alive())
            self.assertEqual(Translator(services).region_status(paper), next_draft)

    def test_short_heading_can_use_clearance_above_without_touching_following_text(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=300, height=200)
                page.insert_text((50, 80), "Methods", fontsize=9)
                page.insert_text((50, 90), "The original paragraph must remain.", fontsize=8)
                doc.save(source)
            layout = {"pdf_info": [{"para_blocks": [{"type": "ref_text", "bbox": [48, 80, 260, 105]}]}]}
            heading = {"id": "methods", "page": 1, "bbox": [49, 71, 90, 82], "type": "title",
                       "source": "Methods", "translation": "方法"}
            font_dir, font_name = _font_dir()

            report = render_translated(pdf_path=source, layout=layout, translations=[heading], out_pdf=output,
                                       font_dir=font_dir, font_name=font_name)
            self.assertLess(report[0]["placed"]["methods"]["bbox"][3], 80)
            with fitz.open(source) as original, fitz.open(output) as translated:
                self.assertIn("方法", translated[0].get_text())
                self.assertEqual(translated[0].search_for("The original paragraph must remain."),
                                 original[0].search_for("The original paragraph must remain."))

    def test_reader_retries_only_the_selected_block_and_keeps_other_layout(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "source.pdf"
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((45, 90), "Alpha paragraph must remain visible after the first attempt.", fontsize=10)
                page.insert_text((45, 225), "Beta paragraph is already translated and must not move.", fontsize=10)
                page = doc.new_page()
                page.insert_text((45, 100), "Gamma paragraph is on a separate page.", fontsize=10)
                page.set_rotation(90)
                page.add_text_annot((200, 175), "Unselected page note")
                page.insert_link({"kind": fitz.LINK_GOTO, "from": fitz.Rect(100, 300, 150, 320),
                                  "page": 0, "to": fitz.Point(45, 90)})
                doc[0].insert_link({"kind": fitz.LINK_URI, "from": fitz.Rect(100, 300, 150, 320),
                                    "uri": "https://example.invalid"})
                doc.set_toc([[1, "Selected", 1], [1, "Unselected", 2]])
                doc.save(source)

            services = SimpleNamespace(runtime=SimpleNamespace(data_dir=directory),
                                       db=SimpleNamespace(path_for_paper_file=lambda _: source), llm=Mock())
            paper = {"id": "paper", "pdfFile": source.name}
            translator = Translator(services)

            def requested_block(messages):
                return messages[1]["content"].split("【本块（请翻译）】\n")[1].split("\n\n")[0]

            def first_pass(messages, _):
                text = requested_block(messages)
                if text.startswith("Alpha"):
                    return {"text": ""}
                return {"text": "已译旁边的段落。" if text.startswith("Beta") else "已译第二页。"}

            services.llm.chat.side_effect = first_pass
            translator._run(paper)
            output = translator.pdf_path(paper)
            first = translator.review(paper)
            issue, = [frame for frame in first["pages"]["1"] if frame["reason"]]
            self.assertEqual(issue["reason"], "missing_translation")
            self.assertTrue(issue["retryable"])
            self.assertTrue(all(0 <= edge <= 1 for edge in issue["rect"]))
            with fitz.open(output) as doc:
                self.assertIn("Alpha paragraph", doc[0].get_text())
                other_block = doc[0].search_for("已译旁边的段落。")
                other_page = doc[1].get_pixmap().samples
                other_text = doc[1].get_text()
                toc = doc.get_toc()
                target_link = doc[0].get_links()[0]
                other_link = doc[1].get_links()[0]
                note = doc[1].first_annot.info["content"]

            # A new app instance must be able to replay the saved blocks without any OCR.
            translator = Translator(services)
            services.llm.chat.reset_mock(side_effect=True)
            runners = []

            def launch(*args, **kwargs):
                runner = Thread(*args, **kwargs)
                runners.append(runner)
                return runner

            def retry(review, block_id, answer):
                services.llm.chat.return_value = {"text": answer}
                services.llm.chat.reset_mock()
                with patch("paperlib.domain.translate.Thread", side_effect=launch):
                    self.assertTrue(translator.retry(paper, block_id, review["revision"])["started"])
                runners[-1].join(12)
                self.assertFalse(runners[-1].is_alive())
                self.assertTrue(all(requested_block(call.args[0]).startswith("Alpha")
                                    for call in services.llm.chat.call_args_list))
                return translator.state(paper)

            with patch.object(pdf_translate, "_erase_original", wraps=pdf_translate._erase_original) as erase:
                self.assertEqual(retry(first, issue["id"], "现在已重译首段。")["state"], "done")
                erase.assert_called_once()
            services.llm.chat.assert_called_once()
            repaired = translator.review(paper)
            self.assertNotEqual(repaired["revision"], first["revision"])
            self.assertFalse(any(frame["reason"] for frame in repaired["pages"]["1"]))
            with fitz.open(output) as doc:
                self.assertIn("现在已重译首段。", doc[0].get_text())
                self.assertEqual(doc[0].search_for("已译旁边的段落。"), other_block)
                self.assertEqual(doc[1].get_pixmap().samples, other_page)
                self.assertEqual(doc[1].get_text(), other_text)
                self.assertEqual(doc[1].rotation, 90)
                self.assertEqual(doc.get_toc(), toc)
                self.assertEqual(doc[0].get_links()[0]["uri"], target_link["uri"])
                self.assertEqual(doc[0].get_links()[0]["from"], target_link["from"])
                for key in ("page", "from", "to"):
                    self.assertEqual(doc[1].get_links()[0][key], other_link[key])
                self.assertEqual(doc[1].first_annot.info["content"], note)
            with self.assertRaisesRegex(TranslateError, "译文已更新"):
                translator.retry(paper, issue["id"], first["revision"])

            before = output.read_bytes()
            self.assertEqual(retry(repaired, issue["id"], "")["state"], "failed")
            self.assertEqual(output.read_bytes(), before)
            self.assertEqual(translator.review(paper), repaired)

            with patch.object(Path, "replace", side_effect=PermissionError("PDF is open elsewhere")):
                failed = retry(repaired, issue["id"], "文件暂时被占用。")
            self.assertEqual(failed["state"], "failed")
            self.assertEqual(failed["outputRevision"], repaired["revision"])
            self.assertEqual(output.read_bytes(), before)

            self.assertEqual(retry(repaired, issue["id"], "手动修正首段译文。")["state"], "done")
            with fitz.open(output) as doc:
                self.assertIn("手动修正首段译文。", doc[0].get_text())
                self.assertEqual(doc[0].search_for("已译旁边的段落。"), other_block)
                self.assertEqual(doc[1].get_pixmap().samples, other_page)
            current = translator.review(paper)
            external_pdf = output.read_bytes() + b"\n% externally updated\n"

            def change_existing_output(**kwargs):
                output.write_bytes(external_pdf)
                return render_translated(**kwargs)

            with patch("paperlib.domain.translate.render_translated", side_effect=change_existing_output):
                failed = retry(current, issue["id"], "并发期间的译文。")
            self.assertEqual(failed["state"], "failed")
            self.assertIn("译文已更新", failed["error"])
            self.assertEqual(output.read_bytes(), external_pdf)
            output.write_bytes(external_pdf.removesuffix(b"\n% externally updated\n"))

            with source.open("ab") as changed:
                changed.write(b"\n% source changed\n")
            with self.assertRaisesRegex(TranslateError, "原文已更换"):
                translator.retry(paper, issue["id"], translator.review(paper)["revision"])

    def test_transplanted_page_retains_rotated_crop_and_existing_pdf_annotations(self):
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder) / "output.pdf"
            baseline = Path(folder) / "baseline.pdf"
            crop = fitz.Rect(10, 20, 420, 550)
            with fitz.open() as doc:
                page = doc.new_page(width=440, height=600)
                page.set_cropbox(crop)
                page.insert_text((40, 60), "Old page content")
                page.set_rotation(90)
                page.add_text_annot((180, 160), "Keep this note")
                doc.save(baseline)
            with fitz.open() as doc:
                page = doc.new_page(width=440, height=600)
                page.set_cropbox(crop)
                page.insert_text((40, 60), "New page content")
                page.set_rotation(90)
                expected = page.get_pixmap(annots=False).samples
                pdf_translate._save_retry_page(doc, 0, baseline, output)
            with fitz.open(output) as doc:
                page = doc[0]
                self.assertEqual(page.cropbox, crop)
                self.assertEqual(page.rotation, 90)
                self.assertEqual(page.get_text().strip(), "New page content")
                self.assertEqual(page.get_pixmap(annots=False).samples, expected)
                self.assertEqual(page.first_annot.info["content"], "Keep this note")

    def test_legacy_review_can_locate_issues_without_enabling_retry(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            paper = {"id": "paper", "pdfFile": "source.pdf"}
            translator = Translator(SimpleNamespace(runtime=SimpleNamespace(data_dir=directory)))
            output = translator.pdf_path(paper)
            output.parent.mkdir(parents=True)
            with fitz.open() as doc:
                page = doc.new_page(width=200, height=300)
                page.set_rotation(90)
                doc.save(output)
            translator._write_state("paper", state="done", outputSource=paper["pdfFile"])
            translator.dir_for("paper").joinpath("report.json").write_text(json.dumps({"pages": [{
                "page": 1, "issues": [{"id": "a", "reason": "missing_translation", "bbox": [20, 30, 60, 90]}],
            }]}), encoding="utf-8")

            review = translator.review(paper)
            self.assertTrue(review["legacy"])
            self.assertEqual(review["pages"][1][0]["rect"], [0.7, 0.1, 0.9, 0.3])
            self.assertFalse(review["pages"][1][0]["retryable"])
            with self.assertRaisesRegex(TranslateError, "旧译文"):
                translator.retry(paper, "a", review["revision"])

    def test_production_jobs_share_sixty_four_slots_and_cancel_without_more_calls(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            for filename, marker, pages in (("first.pdf", "Alpha", 68), ("second.pdf", "Beta", 2)):
                with fitz.open() as doc:
                    for _ in range(pages):
                        page = doc.new_page()
                        page.insert_text((48, 80), f"{marker} paragraph with enough text for translation.", fontsize=10)
                    doc.save(directory / filename)

            release = Event()
            saturated = Event()
            second_called = Event()
            lock = Lock()
            active = peak = first_calls = second_calls = second_peak = 0

            def chat(messages, _):
                nonlocal active, peak, first_calls, second_calls, second_peak
                is_first = "Alpha paragraph" in messages[1]["content"]
                with lock:
                    active += 1
                    peak = max(peak, active)
                    if is_first:
                        first_calls += 1
                    else:
                        second_calls += 1
                        second_peak = max(second_peak, active)
                        second_called.set()
                    if active == 64:
                        saturated.set()
                try:
                    if is_first:
                        release.wait(8)
                        return {"text": ""}
                    time.sleep(0.02)
                    return {"text": "这是第二份的译文。"}
                finally:
                    with lock:
                        active -= 1

            def wait_for(predicate):
                deadline = time.monotonic() + 6
                while not predicate():
                    if time.monotonic() >= deadline:
                        return False
                    time.sleep(0.02)
                return True

            services = SimpleNamespace(
                runtime=SimpleNamespace(data_dir=directory),
                db=SimpleNamespace(path_for_paper_file=lambda name: directory / name),
                llm=SimpleNamespace(chat=chat, settings={}),
            )
            translator = Translator(services)
            first = {"id": "first", "pdfFile": "first.pdf"}
            second = {"id": "second", "pdfFile": "second.pdf"}
            runners = []

            def start_job(*args, **kwargs):
                thread = Thread(*args, **kwargs)
                runners.append(thread)
                return thread

            with patch("paperlib.domain.translate.Thread", side_effect=start_job):
                try:
                    self.assertTrue(translator.start(first)["started"])
                    self.assertTrue(saturated.wait(5))
                    self.assertTrue(translator.start(second)["started"])
                    self.assertTrue(wait_for(lambda: translator.state(second)["stage"] == "translate"))
                    self.assertFalse(second_called.wait(0.2))
                    services.llm.settings["translationConcurrency"] = 1
                    self.assertEqual(translator.cancel(first)["state"]["stage"], "cancelling")
                finally:
                    release.set()
                    for runner in runners:
                        runner.join(10)
            self.assertFalse(any(runner.is_alive() for runner in runners))
            self.assertEqual((peak, first_calls, second_calls), (64, 64, 2))
            self.assertEqual(second_peak, 1)
            self.assertEqual(translator.state(first)["state"], "cancelled")
            self.assertFalse(translator.state(first)["exists"])
            state = translator.state(second)
            self.assertEqual((state["state"], state["progress"], state["total"]), ("done", 2, 2))
            self.assertTrue(state["exists"])

    def test_matching_pdf_names_are_isolated_and_unique_legacy_still_loads(self):
        with tempfile.TemporaryDirectory() as folder:
            first = {"id": "first", "pdfFile": "left/same.pdf"}
            second = {"id": "second", "pdfFile": "right/same.pdf"}
            papers = [first]
            translator = Translator(SimpleNamespace(
                runtime=SimpleNamespace(data_dir=folder), db=SimpleNamespace(list_papers=lambda: papers),
            ))
            translator.article_dir.mkdir(parents=True)
            legacy = translator.article_dir / "[Translated]same.pdf"
            legacy.write_bytes(b"legacy")
            translator._write_state("first", state="done", translated=1)
            self.assertEqual(translator.existing_pdf(first), legacy)

            papers.append(second)
            self.assertIsNone(translator.existing_pdf(first))
            self.assertIsNone(translator.existing_pdf(second))
            for paper in papers:
                output = translator.pdf_path(paper)
                output.parent.mkdir()
                output.write_bytes(paper["id"].encode())
                translator._write_state(paper["id"], state="done", outputSource=paper["pdfFile"])
            self.assertEqual(translator.existing_pdf(first).read_bytes(), b"first")
            self.assertEqual(translator.existing_pdf(second).read_bytes(), b"second")
            self.assertFalse(translator.remove(first)["exists"])
            self.assertEqual(translator.existing_pdf(second).read_bytes(), b"second")
            self.assertEqual(legacy.read_bytes(), b"legacy")

    def test_failed_full_retranslation_preserves_current_translation(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "source.pdf"
            with fitz.open() as doc:
                for word in ("First", "Second", "Third"):
                    doc.new_page().insert_text((48, 80), word + " source paragraph with enough text to translate.")
                doc.save(source)
            llm = Mock()
            llm.settings = {"translationConcurrency": 1}
            services = SimpleNamespace(runtime=SimpleNamespace(data_dir=directory),
                                       db=SimpleNamespace(path_for_paper_file=lambda _: source), llm=llm)
            translator = Translator(services)
            paper = {"id": "paper", "pdfFile": source.name}
            llm.chat.return_value = {"text": "这是一段译文。"}
            with patch("paperlib.domain.translate._font_dir", return_value=(None, None)):
                translator._run(paper)
                output = translator.pdf_path(paper)
                revision = sha256_file(output)
                self.assertTrue(revision)

                for error, message, expected_calls in (
                    (LLMError("API 密钥无效", status=401), "API 密钥无效", 1),
                    (None, "没有获得可用的译文", 9),
                ):
                    llm.chat.reset_mock()
                    llm.chat.return_value = {"text": ""}
                    llm.chat.side_effect = error
                    translator._write_state(paper["id"], state="running")
                    translator._run(paper)
                    state = translator.state(paper)
                    self.assertEqual(state["state"], "failed")
                    self.assertIn(message, state["error"])
                    self.assertEqual(llm.chat.call_count, expected_calls)
                    self.assertEqual(sha256_file(output), revision)
                    self.assertEqual(state["outputRevision"], revision)

    def test_application_publishes_a_complete_pdf(self):
        with tempfile.TemporaryDirectory() as folder:
            directory = Path(folder)
            source = directory / "source.pdf"
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((48, 80), "This original scientific paragraph has enough words for a local translation.",
                                 fontsize=10)
                doc.save(source)
            services = SimpleNamespace(
                runtime=SimpleNamespace(data_dir=directory),
                db=SimpleNamespace(path_for_paper_file=lambda _: source),
                llm=Mock(),
            )
            services.llm.chat.return_value = {"text": "这是用于验收的科学段落。"}
            paper = {"id": "paper", "pdfFile": source.name}
            translator = Translator(services)
            translator.dir_for(paper["id"])
            translator._run(paper)

            state = translator.state(paper)
            self.assertEqual(state["state"], "done")
            self.assertEqual(state["preservedOriginal"], 0)
            with fitz.open(translator.pdf_path(paper)) as doc:
                self.assertIn("这是用于验收的科学段落。", doc[0].get_text())
            self.assertFalse(list(translator.article_dir.glob(".translate-*")))

    def test_protected_heading_does_not_inherit_oversized_marker_metrics(self):
        heading = fitz.Rect(25, 80, 125, 93)
        extracted_line = fitz.Rect(26, 65, 124, 103)
        blocked = _protected_boxes({}, [], [(extracted_line, [])], [], [heading])
        self.assertEqual(blocked, [heading])

    def test_wider_reflowed_paragraph_stays_below_adjacent_figure_caption(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            caption = fitz.Rect(185, 116, 347, 146)
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=450)
                page.draw_rect(fitz.Rect(185, 79, 345, 112))
                page.insert_text((190, 127), "Figure caption, kept in place.", fontsize=9)
                page.insert_text((42, 92), "Narrow original paragraph.", fontsize=9)
                page.insert_text((42, 170), "Wider original paragraph begins below the figure.", fontsize=9)
                doc.save(source)
                before = page.get_pixmap(clip=caption, dpi=144).samples
            layout = {"pdf_info": [{"page_idx": 0, "para_blocks": [{
                "type": "image",
                "bbox": [185, 79, 345, 112],
                "blocks": [
                    {"type": "image_body", "bbox": [185, 79, 345, 112]},
                    {"type": "image_caption", "bbox": list(caption)},
                ],
            }]}]}
            blocks = [
                {"id": "narrow", "page": 1, "bbox": [40, 80, 180, 154], "source": "Narrow original paragraph.",
                 "translation": "这是窄段。"},
                {"id": "wide", "page": 1, "bbox": [40, 154, 230, 207], "source": "Wider original paragraph.",
                 "translation": "这是原图注下方的正文，宽段仍须完整回填。"},
            ]
            font_dir, font_name = _font_dir()
            report = render_translated(pdf_path=source, layout=layout, translations=blocks,
                                       out_pdf=output, font_dir=font_dir, font_name=font_name)
            self.assertEqual(report[0]["replaced"], 2)
            with fitz.open(output) as doc:
                page = doc[0]
                self.assertEqual(page.get_pixmap(clip=caption, dpi=144).samples, before)
                self.assertGreaterEqual(page.search_for("这是原图注下方的正文")[0].y0, caption.y1)

    def test_spare_room_increases_spacing_at_original_size(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=450)
                for y in (99, 111, 123, 135, 147, 168, 180, 192, 204):
                    page.insert_text((42, y), "Original paragraph on a 12-point line grid.", fontsize=10)
                doc.save(source)
            blocks = [
                {"id": "1", "page": 1, "bbox": [40, 89, 242, 155], "source": "First.",
                 "translation": "第一段" + "这里验证有余量时行距可以适当放宽" * 4},
                {"id": "2", "page": 1, "bbox": [40, 155, 242, 216], "source": "Second.",
                 "translation": "第二段" + "段前距离应该均匀" * 5},
            ]
            font_dir, font_name = _font_dir()
            layout = {"pdf_info": [{"page_idx": 0, "para_blocks": [
                {"type": "abstract", "bbox": [40, 90, 242, 155]},
            ]}]}
            report = render_translated(pdf_path=source, layout=layout, translations=blocks,
                                       out_pdf=output, font_dir=font_dir, font_name=font_name)
            self.assertEqual(report[0]["replaced"], 2)
            with fitz.open(output) as doc:
                lines = [span for block in doc[0].get_text("dict")["blocks"] for line in block.get("lines", [])
                         for span in line["spans"]]
                self.assertTrue(all(abs(span["size"] - 10) < 0.05 for span in lines))
                positions = sorted({round(span["origin"][1], 2) for span in lines})
                self.assertGreater(positions[1] - positions[0], 12.6)
                second = next(span["origin"][1] for span in lines if span["text"].startswith("第二段"))
                prev = max(pos for pos in positions if pos < second - 0.05)
                self.assertGreater(second - prev, 16.5)
                self.assertLess(positions[-1], blocks[-1]["bbox"][3])

    def test_roomy_column_spreads_short_paragraphs_with_uniform_gaps(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=450)
                for y in range(64, 197, 12):
                    page.insert_text((42, y), "Original paragraph on a 12-point grid.", fontsize=10)
                doc.save(source)
            blocks = [
                {"id": name, "page": 1, "bbox": [40, y, 220, y + 48], "source": "Original.",
                 "translation": name + "这段译文比原文短，段落需要均匀铺开。" * 2}
                for name, y in zip(("第一段", "第二段", "第三段"), (53, 101, 149))
            ]
            font_dir, font_name = _font_dir()
            report = render_translated(pdf_path=source, layout=None, translations=blocks,
                                       out_pdf=output, font_dir=font_dir, font_name=font_name)
            self.assertEqual(report[0]["replaced"], 3)
            with fitz.open(output) as doc:
                spans = [s for item in doc[0].get_text("dict")["blocks"] for line in item.get("lines", [])
                         for s in line["spans"]]
                self.assertTrue(all(abs(s["size"] - 10) < 0.05 for s in spans))
                starts = [s["origin"][1] for s in spans if s["text"].startswith(("第一", "第二", "第三"))]
                self.assertEqual(len(starts), 3)
                self.assertGreater(starts[1] - starts[0], 39)
                self.assertAlmostEqual(starts[1] - starts[0], starts[2] - starts[1], places=1)
                self.assertLess(spans[-1]["bbox"][3], blocks[-1]["bbox"][3])

    def test_bundled_serif_keeps_weight_and_searchable_han_characters(self):
        from paperlib.adapters.pdf_translate import SERIF_FONT

        font_dir, font_name = _font_dir()
        if font_name != SERIF_FONT:
            self.skipTest("bundled translation font or fontTools unavailable")
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((48, 80), "A section heading.", fontsize=11)
                page.insert_text((48, 115), "The original paragraph.", fontsize=10)
                doc.save(source)

            blocks = [
                {"id": "title", "page": 1, "type": "title", "bbox": [46, 64, 280, 91],
                 "source": "A section heading.", "translation": "研究标题"},
                {"id": "body", "page": 1, "type": "text", "bbox": [46, 101, 280, 130],
                 "source": "The original paragraph.", "translation": "译文段落"},
            ]
            report = render_translated(pdf_path=source, layout=None, translations=blocks,
                                       out_pdf=output, font_dir=font_dir, font_name=font_name)
            self.assertEqual(report[0]["replaced"], 2)
            with fitz.open(output) as doc:
                fonts = {span["text"]: span["font"] for block in doc[0].get_text("dict")["blocks"]
                         for line in block.get("lines", []) for span in line["spans"]}
            self.assertIn("SourceHanSerifCNVF-Bold", fonts["研究标题"])
            self.assertIn("SourceHanSerifCNVF-Regular", fonts["译文段落"])

    def test_light_text_remains_visible_on_a_dark_label(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            box = fitz.Rect(44, 60, 153, 85)
            with fitz.open() as doc:
                page = doc.new_page()
                page.draw_rect(box, color=None, fill=(0.13, 0.13, 0.13))
                page.insert_text((48, 77), "Subject heading", fontsize=11, color=(1, 1, 1))
                doc.save(source)

            block = {"id": "label", "page": 1, "type": "text", "bbox": [47, 65, 141, 82],
                     "source": "Subject heading", "translation": "主题栏目"}
            font_dir, font_name = _font_dir()
            report = render_translated(pdf_path=source, layout=None, translations=[block],
                                       out_pdf=output, font_dir=font_dir, font_name=font_name)
            self.assertEqual(report[0]["replaced"], 1)
            with fitz.open(output) as doc:
                page = doc[0]
                span = page.get_text("dict")["blocks"][0]["lines"][0]["spans"][0]
                self.assertEqual((span["text"], span["color"]), ("主题栏目", 0xFFFFFF))
                self.assertTrue(any(draw["rect"] == box for draw in page.get_drawings()))

    def test_render_preserves_text_after_null_even_with_pretranslated_blocks(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            with fitz.open() as doc:
                page = doc.new_page()
                page.insert_text((42, 78), "Original paragraph with interaction energy.", fontsize=10)
                doc.save(source)
            block = {"id": "1", "page": 1, "bbox": [40, 62, 310, 100], "source": "Original.",
                     "translation": "相互作用能(\x00" "15.80 kcal mol<sup>\x00</sup><sup>1</sup>)，余文必须完整。"}
            font_dir, font_name = _font_dir()
            report = render_translated(pdf_path=source, layout=None, translations=[block],
                                       out_pdf=output, font_dir=font_dir, font_name=font_name)
            self.assertEqual(report[0]["replaced"], 1)
            with fitz.open(output) as doc:
                text = doc[0].get_text()
                self.assertIn("−15.80", text)
                self.assertIn("余文必须完整", text)
                self.assertNotIn("Original paragraph", text)

    def test_same_column_compacts_and_overflow_keeps_original(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "source.pdf"
            output = Path(folder) / "translation.pdf"
            with fitz.open() as doc:
                page = doc.new_page(width=400, height=450)
                page.draw_line((39, 50), (210, 50), color=(1, 0, 0))
                for x, y, text in [
                    (40, 60, "First paragraph line one."), (40, 72, "First paragraph line two."),
                    (40, 84, "First paragraph line three."), (40, 99, "Second paragraph line one."),
                    (40, 111, "Second paragraph line two."), (220, 60, "Other column."),
                    (40, 140, "Figure caption."), (40, 385, "Keep this original text."),
                    (40, 421, "Original page footer."),
                ]:
                    page.insert_text((x, y), text, fontsize=9)
                doc.save(source)

            blocks = [
                {"id": "1", "page": 1, "bbox": [39, 49, 205, 87], "source": "First paragraph.",
                 "translation": "这是第一段译文，测试中文回填的字号。"},
                {"id": "2", "page": 1, "bbox": [39, 89, 205, 114], "source": "Second paragraph.",
                 "translation": "这是第二段译文，测试段落之间的距离。"},
                {"id": "3", "page": 1, "bbox": [39, 374, 205, 389], "source": "Keep this original text.",
                 "translation": "非常长的译文" * 500},
            ]
            apply_text_budgets(source, blocks)
            self.assertGreater(blocks[0]["text_budget"], blocks[1]["text_budget"])
            font_dir, font_name = _font_dir()
            report = render_translated(pdf_path=source, layout=None, translations=blocks,
                                       out_pdf=output, font_dir=font_dir, font_name=font_name)

            self.assertEqual((report[0]["replaced"], report[0]["preserved_original"]), (2, 1))
            with fitz.open(output) as doc:
                page = doc[0]
                self.assertEqual(page.rect, fitz.Rect(0, 0, 400, 450))
                self.assertEqual(len(page.get_drawings()), 1)
                text = page.get_text()
                for phrase in ("Other column.", "Figure caption.", "Keep this original text.", "Original page footer."):
                    self.assertIn(phrase, text)
                self.assertNotIn("paragraph line", text)
                translated = [
                    span for block in page.get_text("dict")["blocks"] for line in block.get("lines", [])
                    for span in line["spans"] if span["text"].startswith("这是")
                ]
                self.assertEqual(len(translated), 2)
                self.assertTrue(all(abs(span["size"] - 9) < 0.05 for span in translated))
                gap = translated[1]["origin"][1] - translated[0]["origin"][1]
                self.assertGreater(gap, 11)
                self.assertLess(gap, 20)


if __name__ == "__main__":
    unittest.main()

    def test_subset_prefix_does_not_hide_the_glyph_table(self):
        self.assertIsNotNone(pdf_translate._native_glyphs("AdvPi1"))
        self.assertEqual(pdf_translate._native_glyphs("ABCDEF+AdvPi1"),
                         pdf_translate._native_glyphs("AdvPi1"))
        self.assertIsNone(pdf_translate._native_glyphs("Times-Roman"))
        self.assertIsNone(pdf_translate._native_glyphs(None))



class NativeGlyphFastPathTest(unittest.TestCase):
    """字体表里没有可修复字体的页不该跑逐字符校正。"""

    def test_native_blocks_skip_character_verification_without_candidate_font(self):
        from paperlib.adapters import pdf_glyphs

        doc = fitz.open()
        try:
            page = doc.new_page()
            page.insert_text((72, 72), "Plain body text without a repair candidate font.")
            with patch.object(pdf_glyphs, "_verified_characters") as verify:
                blocks = pdf_glyphs.native_span_blocks(page)
                tuples = pdf_glyphs.native_text_blocks(page)
            verify.assert_not_called()
            spans = [span["text"] for block in blocks
                     for line in block.get("lines", ()) for span in line.get("spans", ())]
            self.assertIn("Plain body text without a repair candidate font.", " ".join(spans))
            self.assertTrue(any("Plain body text" in (row[4] or "") for row in tuples))
        finally:
            doc.close()
