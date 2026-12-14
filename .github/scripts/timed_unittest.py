"""Run all staged Python tests once, keeping module and class fixtures together."""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

GROUPS = ("updater", "documents", "other")


def group_for(module):
    # Balance the slow native fixtures across processes without splitting a module.
    if module.startswith("test_update_helper") and module != "test_update_helper_install_sequence":
        return "updater"
    if module.startswith(("test_pdf", "test_endnote", "test_figure", "test_workstation", "test_files")):
        return "documents"
    return "other"


def cases(suite):
    for test in suite:
        if isinstance(test, unittest.TestSuite):
            yield from cases(test)
        else:
            yield test


class TimedResult(unittest.TextTestResult):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.timings = []

    def startTest(self, test):
        super().startTest(test)
        self.started = time.perf_counter()

    def stopTest(self, test):
        elapsed = time.perf_counter() - self.started
        super().stopTest(test)
        # Some fixtures assign a database ID to self.id during setUp.
        self.timings.append((elapsed, unittest.TestCase.id(test)))


def worker(group, path):
    discovered = list(cases(unittest.defaultTestLoader.discover("test")))
    inventory = [unittest.TestCase.id(test) for test in discovered]
    selected = [t for t in discovered if group_for(type(t).__module__) == group]
    result = unittest.TextTestRunner(buffer=True, resultclass=TimedResult).run(unittest.TestSuite(selected))
    # unittest records a SkipTest in setUpClass/setUpModule once for the fixture.
    # Its methods never receive startTest/stopTest. Account for those exact IDs
    # separately, without changing testsRun or inflating the number of skips.
    fixtures = {str(test) for test, _ in result.skipped if not isinstance(test, unittest.TestCase)}
    skipped_ids = []
    for test in selected:
        cls = type(test)
        if (f"setUpClass ({cls.__module__}.{cls.__qualname__})" in fixtures
                or f"setUpModule ({cls.__module__})" in fixtures):
            skipped_ids.append(unittest.TestCase.id(test))
    if skipped_ids:
        print(f"{group}: {len(skipped_ids)} cases covered by fixture skips: {sorted(fixtures)}")
    path.write_text(json.dumps(dict(
        inventory=inventory, timings=result.timings, fixture_skips=skipped_ids, skipped=len(result.skipped),
        failed=len(result.errors) + len(result.failures) + len(result.unexpectedSuccesses),
    )), encoding="utf-8")
    return not result.wasSuccessful()


def check_coverage(reports):
    expected = Counter(reports[0]["inventory"])
    actual = Counter(name for report in reports for _, name in report["timings"])
    for report in reports:
        actual.update(report.get("fixture_skips", []))
    if not expected or any(Counter(r["inventory"]) != expected for r in reports):
        raise ValueError("Empty or inconsistent unittest discovery across processes")
    if expected != actual or any(n != 1 for n in actual.values()):
        duplicates = [name for name, n in actual.items() if n > 1]
        raise ValueError(f"Missing: {expected - actual}, extra: {actual - expected}, duplicates: {duplicates}")


def run_group(group):
    with tempfile.TemporaryDirectory(prefix="pl-" + group + "-") as scratch:
        path = Path(scratch) / "result.json"
        proc = subprocess.run(
            [sys.executable, "-X", "utf8", "-B", __file__, group, str(path)],
            env=dict(os.environ, TEMP=scratch, TMP=scratch, TMPDIR=scratch),
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
        )
        return proc.returncode, proc.stdout, json.loads(path.read_text("utf-8")) if path.exists() else None


def main(output):
    started = time.perf_counter()
    reports = []
    failed = False
    with ThreadPoolExecutor(max_workers=len(GROUPS)) as pool:
        for group, (code, log, report) in zip(GROUPS, pool.map(run_group, GROUPS)):
            print(f"--- {group} (exit {code}) ---\n{log}", flush=True)
            failed |= code != 0
            if report is not None:
                reports.append(report)
    if len(reports) != len(GROUPS):
        raise RuntimeError("A test process did not produce a report")
    timings = [item for report in reports for item in report["timings"]]
    totals = dict(tests=len(timings), skipped=sum(r["skipped"] for r in reports),
                  failed=sum(r["failed"] for r in reports))
    (output / "python-results.json").write_text(json.dumps(totals), encoding="utf-8")
    slowest = sorted(timings, reverse=True)[:20]
    (output / "slow-tests.json").write_text(json.dumps(slowest), encoding="utf-8")
    for seconds, name in slowest:
        print(f"{seconds:7.2f}s  {name}")
    check_coverage(reports)
    print(f"Verified exact unittest coverage in {time.perf_counter() - started:.2f}s: {totals}")
    return failed or totals["failed"] > 0


if __name__ == "__main__":
    if len(sys.argv) == 3:
        sys.exit(worker(sys.argv[1], Path(sys.argv[2])))
    sys.exit(main(Path(sys.argv[1])))
