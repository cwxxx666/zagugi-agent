"""Image-owned pytest runner: structured result, no plugin autoload or project config."""

import json
import sys

import pytest


class Report:
    def __init__(self):
        self.counts = {"passed": 0, "failed": 0, "skipped": 0, "errors": 0}

    def pytest_runtest_logreport(self, report):
        if report.failed:
            self.counts["failed" if report.when == "call" else "errors"] += 1
        elif report.skipped:
            self.counts["skipped"] += 1
        elif report.when == "call" and report.passed:
            self.counts["passed"] += 1

    def pytest_collectreport(self, report):
        if report.failed:
            self.counts["errors"] += 1


report = Report()
code = pytest.main(
    [
        "-c",
        "/dev/null",
        "--rootdir=/workspace",
        "-p",
        "no:cacheprovider",
        "-q",
        "--",
        *sys.argv[1:],
    ],
    plugins=[report],
)
print("\nZAGUGI_TEST_REPORT=" + json.dumps({"exit_code": int(code), **report.counts}), flush=True)
sys.exit(int(code))
