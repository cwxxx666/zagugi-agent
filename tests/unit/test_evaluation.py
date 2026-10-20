import asyncio
import json
from pathlib import Path

import pytest

from zagugi.config import ConfigurationError, Settings
from zagugi.evaluation import run_suite


def test_explanation_report_is_not_model_quality_and_output_not_overwritten(tmp_path):
    cases = json.loads((Path(__file__).parents[2] / "benchmark/cases.json").read_text())
    case = next(c for c in cases if c["category"] == "code_explanation")
    output = tmp_path / "report"
    report = asyncio.run(run_suite([case], output, Settings()))
    assert report["integration_passed"] == 1
    assert not report["model_quality_evaluated"]
    assert report["cases"][0]["acceptance"] is None
    assert report["cases"][0]["explanation_correctness"] is None
    assert report["cases"][0]["usage"]["reported_tokens"] is None
    before = (output / "report.json").read_bytes()
    with pytest.raises(FileExistsError):
        asyncio.run(run_suite([case], output, Settings()))
    assert (output / "report.json").read_bytes() == before


def test_live_requires_explicit_provider_configuration_before_creating_output(tmp_path):
    settings = Settings(llm_base_url=None, llm_model=None, llm_api_key=None)
    output = tmp_path / "live"
    with pytest.raises(ConfigurationError):
        asyncio.run(run_suite([{}], output, settings, live=True))
    assert not output.exists()
