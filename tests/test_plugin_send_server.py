import json
import socket
import threading
import time
from uuid import uuid4

import httpx
import pytest
import uvicorn

from quarantine_server.app import app
from quarantine_server.models.create_run import RunRequest

REPO = "tech"
COMMIT = "6ashsvba"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def live_server(postgres):
    port = _free_port()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
    )
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    deadline = time.monotonic() + 60
    while not server.started:
        assert time.monotonic() < deadline
        time.sleep(0.01)
    yield f"http://127.0.0.1:{port}"
    server.should_exit = True
    t.join(5)


def test_send_server_up(pytester, monkeypatch, live_server):
    run_id = str(uuid4())
    monkeypatch.setenv("RUN_ID", run_id)
    monkeypatch.setenv("REPO", REPO)
    monkeypatch.setenv("GIT_COMMIT", COMMIT)
    pytester.makepyfile("def test_ok(): pass")
    r = pytester.runpytest(f"--send-report={live_server}")

    r.assert_outcomes(passed=1)
    assert r.ret == 0
    assert httpx.get(f"{live_server}/v1/runs/{run_id}").status_code == 200


def test_server_has_same_as_file(live_server, pytester, monkeypatch):
    run_id = str(uuid4())
    monkeypatch.setenv("RUN_ID", run_id)
    monkeypatch.setenv("REPO", REPO)
    monkeypatch.setenv("GIT_COMMIT", COMMIT)
    pytester.makepyfile("def test_ok(): pass")

    r = pytester.runpytest("--flaky-report=r.json", f"--send-report={live_server}")
    path_to_report = pytester.path / "r.json"
    file = json.loads(path_to_report.read_text())
    response_server = httpx.get(f"{live_server}/v1/runs/{run_id}")

    assert r.ret == 0
    assert RunRequest.model_validate(
        response_server.json()
    ) == RunRequest.model_validate(file)
