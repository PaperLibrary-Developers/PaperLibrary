"""Offline checks for CI-only sharding and reporting."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import timed_unittest as timing
import windows_check_summary as summary


class WindowsCITest(unittest.TestCase):
    def test_native_helpers_stay_together(self):
        for module in ("test_update_helper", "test_update_helper_install_sequence", "test_update_helper_health"):
            self.assertEqual(timing.group_for(module), "updater")

    def test_exact_coverage(self):
        first = dict(inventory=["a", "b"], timings=[(0.1, "a")])
        second = dict(inventory=["a", "b"], timings=[(0.1, "b")])
        timing.check_coverage([first, second])
        for bad in (dict(second, timings=[]), first, dict(second, inventory=["b"]),
                    dict(second, timings=[(0.1, "b"), (0.1, "c")])):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                timing.check_coverage([first, bad])

    def test_run_groups_and_propagate_failures(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "test").mkdir()
            (root / "test/test_parity.py").write_text(
                "import unittest\nclass Parity(unittest.TestCase):\n"
                "    @classmethod\n    def setUpClass(cls): raise unittest.SkipTest('no fixture')\n"
                "    def test_one(self): self.fail()\n    def test_two(self): self.fail()\n", encoding="utf-8")
            for name, body in (("update_helper", "self.id = 42"), ("pdf_translate", "self.skipTest('example')"),
                               ("new_module", "pass")):
                (root / f"test/test_{name}.py").write_text(
                    "import unittest\nclass Demo(unittest.TestCase):\n    def test_case(self): " + body + "\n",
                    encoding="utf-8")
            for failure in (False, True):
                if failure:
                    (root / "test/test_new_module.py").write_text(
                        "import unittest\nclass Demo(unittest.TestCase):\n    def test_bad(self): self.fail('demo')\n",
                        encoding="utf-8")
                proc = subprocess.run([sys.executable, "-B", timing.__file__, str(root)], cwd=root,
                                      capture_output=True, text=True)
                self.assertEqual(proc.returncode, int(failure), (proc.stdout, proc.stderr))
                self.assertIn("Verified exact unittest coverage", proc.stdout)
                totals = json.loads((root / "python-results.json").read_text())
                self.assertIn("2 cases covered by fixture skips", proc.stdout)
                self.assertEqual(totals, dict(tests=3, skipped=2, failed=int(failure)))
                self.assertIn("3 项运行", summary.metrics(root)["Python regression tests"])

    def test_ci_and_release_summaries(self):
        checks = {name: {"outcome": "success"} for name, *_ in summary.CI_CHECKS}
        checks["source"]["outcome"] = "failure"
        with tempfile.TemporaryDirectory() as temp:
            data = {"源码": {"slowest": [[1, "case.test"]]}, "ZIP": {"stages": [
                dict(name="Build release ZIP", seconds=4, status="Passed")]}}
            report = summary.render(checks, "failure", "ci", "", "", Path(temp), summaries=data)
            self.assertIn("5/6", report)
            self.assertIn("case.test", report)
            self.assertIn("构建发行 ZIP", report)
            for mode in ("preview", "publish"):
                self.assertIn("5/5", summary.render(checks, "success", mode, "", "", Path(temp)))
