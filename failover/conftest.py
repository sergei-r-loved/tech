import csv
import io
import os
import subprocess
import threading
import time
from collections import Counter
from pathlib import Path

import httpx
import psycopg
import pytest

from quarantine_plugin.utils.base_http_client import BaseHttpClient

LB_URL = os.getenv("LB_URL")
DATABASE_URL = os.getenv("DATABASE_URL")
STATS_URL = os.getenv("LB_STATS_URL", "http://localhost:8404/stats;csv")
COMPOSE_FILE = Path(__file__).parents[1] / "quarantine_server" / "compose.yaml"
BACKEND = "servers"  # имя backend в haproxy.cfg


def server_status(name: str) -> str:
    """Статус копии глазами HAProxy: UP, DOWN, а в переходе — 'UP 1/2', 'DOWN 1/2'."""
    text = httpx.get(STATS_URL, timeout=2).text.removeprefix("# ")
    for row in csv.DictReader(io.StringIO(text)):
        if row["pxname"] == BACKEND and row["svname"] == name:
            return row["status"]
    raise LookupError(f"{name} нет в stats")


def wait_status(name: str, status: str, timeout: float = 30) -> float:
    """Ждёт точного статуса, возвращает, сколько секунд ждал."""
    start = time.monotonic()
    while server_status(name) != status:
        if time.monotonic() - start > timeout:
            raise TimeoutError(f"{name} не стал {status} за {timeout} с")
        time.sleep(0.2)
    return time.monotonic() - start


def compose(*args: str) -> None:
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        check=True,
        capture_output=True,
    )


@pytest.fixture(scope="session", autouse=True)
def stand():
    if not (LB_URL and DATABASE_URL):
        pytest.skip("нет LB_URL или DATABASE_URL - стенд не поднят")
    for name in ("app1", "app2"):
        wait_status(name, "UP", timeout=10)


@pytest.fixture
def lb_url() -> str:
    return LB_URL


@pytest.fixture
def db():
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        yield conn


@pytest.fixture
def kill_app1():
    """Отдаёт функцию: SIGKILL app1 и секунды до DOWN в HAProxy. Teardown возвращает копию."""

    def _kill() -> float:
        compose("kill", "app1")
        return wait_status("app1", "DOWN")

    yield _kill
    compose("start", "app1")
    wait_status("app1", "UP", timeout=60)


@pytest.fixture
def failed_attempts(monkeypatch):
    """Шпион на клиенте плагина: считает попытки, упавшие до ретрая."""
    failures = Counter()
    lock = threading.Lock()
    original = BaseHttpClient._send_request

    def spy(self, *args, **kwargs):
        try:
            response = original(self, *args, **kwargs)
        except httpx.TransportError as e:
            with lock:
                failures[type(e).__name__] += 1
            raise
        if response.status_code >= 500:
            with lock:
                failures[response.status_code] += 1
        return response

    monkeypatch.setattr(BaseHttpClient, "_send_request", spy)
    return failures
