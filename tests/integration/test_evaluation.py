"""Independent oracle must reject a wrong implementation despite passing visible tests."""

import asyncio
import json
import os
from pathlib import Path

import pytest

from zagugi.config import Settings
from zagugi.evaluation import grade


@pytest.mark.docker
@pytest.mark.skipif(os.environ.get("ZAGUGI_DOCKER_TESTS") != "1", reason="Opt-in real Docker")
def test_oracle_rejects_visible_test_overfit(tmp_path):
    cases = json.loads((Path(__file__).parents[2] / "benchmark/cases.json").read_text())
    case = cases[0]
    candidate = tmp_path / "candidate"
    candidate.mkdir()
    (candidate / "solution.py").write_text("def sum_even(values):\n    return 6\n")
    settings = Settings(
        execution_image=os.environ.get("ZAGUGI_EXECUTION_IMAGE", "zagugi-python:0.1"),
        docker_executable=os.environ.get("ZAGUGI_DOCKER_EXECUTABLE", "docker"),
    )
    result = asyncio.run(grade(case, candidate, tmp_path / "grade", settings))
    assert result["syntax_passed"]
    assert not result["oracle_passed"]
    assert result["tests"]["failed"] == 2
