"""Run the staged unittest discovery unchanged and report slow test cases."""
import json
import sys
import time
import unittest
from pathlib import Path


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


if __name__ == "__main__":
    output = Path(sys.argv[1]) / "slow-tests.json"
    suite = unittest.defaultTestLoader.discover("test")
    result = unittest.TextTestRunner(buffer=True, resultclass=TimedResult).run(suite)
    slowest = sorted(result.timings, reverse=True)[:20]
    output.write_text(json.dumps(slowest), encoding="utf-8")
    for seconds, name in slowest:
        print(f"{seconds:7.2f}s  {name}")
    sys.exit(not result.wasSuccessful())
