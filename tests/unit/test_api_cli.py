import time
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from zagugi.api.app import create_app
from zagugi.cli import app
from zagugi.config import ConfigurationError, Settings
from zagugi.llm.base import AssistantTurn, ToolCall
from zagugi.llm.scripted import ScriptedProvider
from zagugi.service import TaskService

TOKEN = "local-test-token-" + "x" * 32


def provider():
    def call(key, name, args):
        return AssistantTurn(
            finish_reason="tool_calls", tool_calls=(ToolCall(id=key, name=name, arguments=args),)
        )

    return ScriptedProvider(
        [
            call(
                "plan",
                "submit_plan",
                {"task_type": "explanation", "steps": ["Read"], "acceptance_criteria": ["Explain"]},
            ),
            call("read", "read_file", {"path": "a.py"}),
            AssistantTurn(content="a is one", finish_reason="stop"),
        ]
    )


@pytest.fixture
def client(tmp_path):
    settings = Settings(data_dir=tmp_path / "data", api_token=TOKEN)
    service = TaskService(settings, provider_factory=provider)
    with TestClient(
        create_app(settings, service=service),
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer " + TOKEN},
    ) as client:
        yield client


def test_api_auth_host_origin_and_size(client):
    assert client.get("/health").status_code == 200
    assert client.get("/health", headers={"Authorization": "bad"}).status_code == 401
    assert client.get("/health", headers={"Host": "evil.test"}).status_code == 403
    assert client.get("/health", headers={"Origin": "http://evil.test"}).status_code == 403
    assert client.post("/workspaces", content=b"x" * (1024 * 1024 + 1)).status_code == 413


def test_api_submit_status_events_stream(client, tmp_path):
    source = tmp_path / "source"
    source.mkdir()
    (source / "a.py").write_text("a=1\n")
    reg = client.post("/workspaces", json={"path": str(source)}).json()
    created = client.post("/tasks", json={"workspace_id": reg["id"], "request": "Explain"})
    assert created.status_code == 202
    key = created.json()["id"]
    for _ in range(100):
        state = client.get(f"/tasks/{key}").json()
        if state["status"] == "succeeded":
            break
        time.sleep(0.01)
    assert state["status"] == "succeeded", state
    assert client.get(f"/tasks/{key}/events?after=1").json()[0]["sequence"] == 2
    stream = client.get(f"/tasks/{key}/stream", headers={"Last-Event-ID": "1"})
    assert stream.status_code == 200 and "event: task.finished" in stream.text
    assert client.get(f"/tasks/{key}/diff").json()["diff"] == ""


def test_api_validation_does_not_echo_input(client):
    result = client.post("/tasks", json={"workspace_id": "private-password", "request": "x"})
    assert result.status_code == 422
    assert "private-password" not in result.text
    assert client.get(f"/tasks/{uuid4()}").status_code == 404


def test_api_requires_token(tmp_path):
    with pytest.raises(ConfigurationError):
        create_app(Settings(data_dir=tmp_path, api_token=None))


def test_cli_help_and_workspace_registration(tmp_path, monkeypatch):
    monkeypatch.setenv("ZAGUGI_DATA_DIR", str(tmp_path / "data"))
    source = tmp_path / "source"
    source.mkdir()
    runner = CliRunner()
    assert runner.invoke(app, ["--help"]).exit_code == 0
    result = runner.invoke(app, ["workspace-add", str(source)])
    assert result.exit_code == 0, result.output
    assert '"id"' in result.output


def test_api_rejects_implicit_capability_coercion(client):
    result = client.post(
        "/tasks", json={"workspace_id": str(uuid4()), "request": "x", "allow_execution": "true"}
    )
    assert result.status_code == 422


def test_cli_runs_real_file_tools_with_scripted_model(tmp_path, monkeypatch):
    import zagugi.cli as cli

    source = tmp_path / "source"
    source.mkdir()
    (source / "a.py").write_text("a=1\n")
    settings = Settings(data_dir=tmp_path / "data")
    monkeypatch.setattr(
        cli, "TaskService", lambda _: TaskService(settings, provider_factory=provider)
    )
    runner = CliRunner()
    import json

    registration = runner.invoke(app, ["workspace-add", str(source)])
    key = json.loads(registration.output)["id"]
    result = runner.invoke(app, ["run", key, "Explain a.py"])
    assert result.exit_code == 0, result.output
    assert '"status": "succeeded"' in result.output
    assert "Simulated provider" in result.output


def test_api_approval_apply_and_rollback_roundtrip(tmp_path):
    import hashlib

    source = tmp_path / "source"
    source.mkdir()
    original = b"a=1\n"
    (source / "a.py").write_bytes(original)

    def deletion_provider():
        return ScriptedProvider(
            [
                AssistantTurn(
                    finish_reason="tool_calls",
                    tool_calls=(
                        ToolCall(
                            id="plan",
                            name="submit_plan",
                            arguments={
                                "task_type": "debug",
                                "steps": ["Remove obsolete file"],
                                "acceptance_criteria": ["File removed"],
                            },
                        ),
                    ),
                ),
                AssistantTurn(
                    finish_reason="tool_calls",
                    tool_calls=(
                        ToolCall(
                            id="delete",
                            name="delete_file",
                            arguments={
                                "path": "a.py",
                                "expected_hash": hashlib.sha256(original).hexdigest(),
                            },
                        ),
                    ),
                ),
            ]
        )

    settings = Settings(data_dir=tmp_path / "data", api_token=TOKEN)
    service = TaskService(settings, provider_factory=deletion_provider)
    with TestClient(
        create_app(settings, service=service),
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer " + TOKEN},
    ) as client:
        workspace = client.post("/workspaces", json={"path": str(source)}).json()["id"]
        key = client.post(
            "/tasks",
            json={"workspace_id": workspace, "request": "Remove a.py", "allow_writes": True},
        ).json()["id"]
        for _ in range(200):
            state = client.get(f"/tasks/{key}").json()
            if state["status"] == "waiting_approval":
                break
            time.sleep(0.01)
        assert state["status"] == "waiting_approval"
        approval = client.get(f"/tasks/{key}/approval").json()["approval"]
        endpoint = f"/tasks/{key}/approvals/{approval['id']}"
        assert client.post(endpoint, json={"digest": "0" * 64, "approved": True}).status_code == 409
        assert (source / "a.py").read_bytes() == original
        response = client.post(endpoint, json={"digest": approval["digest"], "approved": True})
        assert response.status_code == 202
        # Stop after exercising the approved write, without claiming unverified task success.
        assert client.post(f"/tasks/{key}/cancel").status_code == 200
        preview = client.post(f"/tasks/{key}/apply/preview").json()["approval"]
        body = {"approval_id": preview["id"], "digest": preview["digest"]}
        applied = client.post(f"/tasks/{key}/apply", json=body)
        assert applied.status_code == 200, applied.text
        assert not (source / "a.py").exists()
        assert client.post(f"/tasks/{key}/apply", json=body).status_code == 409
        rollback = client.post(
            f"/tasks/{key}/rollback/preview", json={"application_id": applied.json()["id"]}
        ).json()["approval"]
        restored = client.post(
            f"/tasks/{key}/apply",
            json={
                "approval_id": rollback["id"],
                "digest": rollback["digest"],
            },
        )
        assert restored.status_code == 200, restored.text
        assert (source / "a.py").read_bytes() == original
