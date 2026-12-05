"""Only full-document UI jobs coalesce block progress; never let state I/O hold the work queue."""
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import fitz

from paperlib.adapters.llm import LLMError
from paperlib.adapters.pdf_translate import translate_blocks
from paperlib.domain.translate import Translator
from paperlib.util import write_json_atomic


class TranslationProgressTests(unittest.TestCase):
    def test_slow_progress_callback_does_not_block_next_work(self):
        checkpoint_started, next_started = Event(), Event()
        progress = []

        def chat(messages, _):
            prompt = messages[1]["content"]
            if "Second source" in prompt:
                self.assertTrue(checkpoint_started.wait(5), "coordinator did not publish intermediate progress")
            elif "Third source" in prompt:
                next_started.set()
            return {"text": "译文。"}

        def persist(done, total):
            progress.append(done)
            self.assertEqual(total, 3)
            if done == 1:
                checkpoint_started.set()
                # Third can only start after second has finished and the worker
                # has acquired the queue lock again, while this write is pending.
                self.assertTrue(next_started.wait(5), "slow status writer held up translation")

        blocks = [{"id": str(i), "source": word + " source."} for i, word in enumerate(("First", "Second", "Third"))]
        translate_blocks(SimpleNamespace(chat=chat), blocks, workers=1, on_block=persist, progress_interval=0.01)
        self.assertEqual((progress[0], progress[-1]), (1, 3))
        self.assertEqual(progress, sorted(set(progress)))

    def test_partial_progress_flushed_on_error_without_counting_failures(self):
        for successes in (0, 2):
            with self.subTest(successes=successes):
                progress = []
                blocks = [{"id": str(i), "source": "A caption."} for i in range(successes + 1)]
                llm = Mock()
                llm.chat.side_effect = [{"text": "图注。"}] * successes + [LLMError("invalid key", status=401)]
                with self.assertRaisesRegex(LLMError, "invalid key"):
                    translate_blocks(llm, blocks, workers=1, progress_interval=60,
                                     on_block=lambda done, total: progress.append((done, total)))
                self.assertEqual(progress, [(2, 3)] if successes else [])

    @contextmanager
    def full_job(self, chat, workers):
        with TemporaryDirectory() as tmp:
            directory = Path(tmp)
            pdf = directory / "input.pdf"
            with fitz.open() as doc:
                for word in "Alpha Beta Gamma Delta Epsilon Zeta Eta Theta".split():
                    doc.new_page().insert_text((48, 240), word + " paragraph with enough text for translation.")
                doc.save(pdf)
            app = Translator(SimpleNamespace(
                runtime=SimpleNamespace(data_dir=directory),
                db=SimpleNamespace(path_for_paper_file=lambda _: pdf),
                llm=SimpleNamespace(settings={"translationConcurrency": workers}, chat=chat),
            ))
            paper = {"id": "demo", "pdfFile": pdf.name}
            events, jobs = [], []

            def record_write(path, payload):
                write_json_atomic(path, payload)
                if path.name == "state.json":
                    events.append((payload["stage"], payload.get("progress", 0), payload.get("total", 0)))

            def make_thread(*args, **kwargs):
                jobs.append(Thread(*args, **kwargs))
                return jobs[-1]

            with (patch("paperlib.domain.translate.PROGRESS_CHECKPOINT_SECONDS", 60),
                  patch("paperlib.domain.translate.Thread", side_effect=make_thread),
                  patch("paperlib.domain.translate.write_json_atomic", side_effect=record_write),
                  patch("paperlib.domain.translate._font_dir", return_value=(None, None))):
                self.assertTrue(app.start(paper)["started"])
                try:
                    yield app, paper, events, jobs[0]
                finally:
                    jobs[0].join(15)
                    self.assertFalse(jobs[0].is_alive())

    def test_start_persists_one_burst_and_publishes_terminal_state(self):
        with self.full_job(lambda *_: {"text": "译文。"}, 4) as (app, paper, events, job):
            job.join(15)
            self.assertTrue(app.state(paper)["exists"])
        self.assertEqual([e for e in events if e[0] == "translate"], [("translate", 0, 8), ("translate", 8, 8)])
        self.assertIn(("render", 8, 8), events)
        self.assertIn(("publish", 8, 8), events)
        self.assertEqual(events[-1], ("done", 8, 8))

    def test_cancel_state_remains_immediate_while_last_progress_is_flushed(self):
        second_started, release = Event(), Event()

        def chat(messages, _):
            if "Beta paragraph" in messages[1]["content"]:
                second_started.set()
                self.assertTrue(release.wait(5))
            return {"text": "译文。"}

        with self.full_job(chat, 1) as (app, paper, events, job):
            try:
                self.assertTrue(second_started.wait(5))
                self.assertEqual(app.cancel(paper)["state"]["stage"], "cancelling")
            finally:
                release.set()
            job.join(15)
            self.assertFalse(app.state(paper)["exists"])
        first_cancel = next(i for i, e in enumerate(events) if e[0] == "cancelling")
        self.assertTrue(all(e[0] in ("cancelling", "cancelled") for e in events[first_cancel:]))
        self.assertEqual(events[-1], ("cancelled", 1, 8))
