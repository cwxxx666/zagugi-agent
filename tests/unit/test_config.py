import os

import pytest
from pydantic import ValidationError

from zagugi.config import ConfigurationError, Settings


@pytest.fixture(autouse=True)
def isolate_config(monkeypatch):
    for key in tuple(os.environ):
        if key.upper().startswith("ZAGUGI_"):
            monkeypatch.delenv(key)


def test_defaults_are_offline_and_do_not_create_data(tmp_path):
    target = tmp_path / "not-created"
    settings = Settings(data_dir=target)
    assert not target.exists()
    assert settings.max_tool_calls == 50
    with pytest.raises(ConfigurationError):
        settings.require_provider()


def test_environment_overrides(monkeypatch):
    monkeypatch.setenv("ZAGUGI_MAX_TOOL_CALLS", "17")
    assert Settings().max_tool_calls == 17


def test_secrets_excluded_from_serialization_and_repr():
    secret = "private-test-key-123"
    settings = Settings(llm_api_key=secret)
    assert secret not in repr(settings)
    assert secret not in settings.model_dump_json()
    assert secret not in str(settings.safe_summary())
    assert settings.llm_api_key.get_secret_value() == secret


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/v1",
        "https://user:secret@example.com/v1",
        "https://example.com/v1?key=secret",
        "https://example.com/#secret",
        "https://",
        "https://example.com:bad/v1",
        "file:///etc/passwd",
        "http://127.0.0.1.evil.com",
        "https://example.com\\evil",
        "https://example.com:0",
    ],
)
def test_unsafe_provider_addresses_rejected(url):
    with pytest.raises(ValidationError):
        Settings(llm_base_url=url)


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/v1",
        "http://localhost:1234/v1",
        "http://127.0.0.1:8000/v1",
        "http://[::1]:1234/v1",
    ],
)
def test_remote_tls_and_local_http_allowed(url):
    Settings(llm_base_url=url, llm_model="test-model").require_provider()


@pytest.mark.parametrize(
    "overrides",
    [
        {"max_tool_calls": 0},
        {"container_cpus": float("nan")},
        {"container_memory_mib": 1},
        {"command_timeout_seconds": 601},
        {"task_timeout_seconds": 10},
        {"data_dir": "relative"},
        {"docker_executable": ""},
        {"output_token_budget": 24000},
        {"task_token_budget": 1024},
        {"max_workspace_bytes": 1024},
        {"max_artifact_bytes": 1024},
        {"unknown_option": True},
    ],
)
def test_invalid_limits_fail_early(overrides):
    with pytest.raises(ValidationError):
        Settings(**overrides)


def test_project_dotenv_not_loaded_implicitly(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("ZAGUGI_MAX_TOOL_CALLS=12\n", encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert Settings().max_tool_calls == 50
    assert Settings(_env_file=tmp_path / ".env").max_tool_calls == 12


def test_template_loads_without_provider():
    from pathlib import Path

    template = Path(__file__).resolve().parents[2] / ".env.example"
    settings = Settings(_env_file=template)
    assert settings.llm_api_key is None
    assert settings.llm_base_url is None


def test_invalid_url_error_does_not_echo_credentials():
    with pytest.raises(ValidationError) as caught:
        Settings(llm_base_url="https://user:private-password@example.com")
    assert "private-password" not in str(caught.value)


def test_settings_cannot_be_changed_by_tools():
    settings = Settings()
    with pytest.raises(ValidationError):
        settings.max_tool_calls = 999
