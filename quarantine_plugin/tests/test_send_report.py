import socket
import time

import httpx

from quarantine_plugin.utils.base_http_client import BaseHttpClient


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _post_spy():
    calls = []

    def _handler(
        self,
        endpoint,
        **kwargs,
    ):
        calls.append(endpoint)
        return httpx.Response(202)

    return _handler, calls


def test_send_server_down(pytester, monkeypatch):
    port = _free_port()
    url = "http://127.0.0.1"
    monkeypatch.setattr(time, "sleep", lambda s: None)
    pytester.makepyfile("def test_ok(): pass")
    r = pytester.runpytest(f"--send-report={url}:{port}")

    r.assert_outcomes(passed=1)
    r.stdout.fnmatch_lines(["*не доставил результат*"])
    r.stdout.fnmatch_lines([f"*{url}:{port}*"])
    assert r.ret == 0


def test_send_no_flag(pytester, monkeypatch):
    handler, calls = _post_spy()
    monkeypatch.setattr(BaseHttpClient, "post", handler)
    pytester.makepyfile("def test_ok(): pass")

    r = pytester.runpytest()

    assert r.ret == 0
    assert calls == []
