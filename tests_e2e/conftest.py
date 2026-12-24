import threading
from collections import Counter

import httpx
import psycopg
import pytest
from helpers import (
    CONSUMER,
    DATABASE_URL,
    DB,
    LB_URL,
    ConsumerCtl,
    DbCtl,
    Lag,
    compose,
    container_state,
    wait_status,
)

from quarantine_plugin.utils.base_http_client import BaseHttpClient
from quarantine_server.broker.producer import KafkaProducer

# --- фикстуры -------------------------------------------------------------------


@pytest.fixture(scope="session")
def lag():
    lag = Lag()
    yield lag
    lag.close()


@pytest.fixture(scope="session", autouse=True)
def stand(request):
    if not (LB_URL and DATABASE_URL):
        pytest.fail("нет LB_URL или DATABASE_URL - стенд не поднят")
    for name in ("app1", "app2"):
        wait_status(name, "UP", timeout=10)
    assert container_state(CONSUMER) == "running", "консьюмер не запущен"
    request.getfixturevalue("lag").wait_zero()


@pytest.fixture
def lb_url() -> str:
    return LB_URL


@pytest.fixture
def db():
    def connect():
        return psycopg.connect(DATABASE_URL, autocommit=True)

    yield connect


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
def consumer():
    ctl = ConsumerCtl()
    yield ctl
    if container_state(CONSUMER) != "running":
        ctl.start()


@pytest.fixture
def db_container():
    ctl = DbCtl()
    yield ctl
    if container_state(DB) != "running":
        ctl.start()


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


@pytest.fixture
def test_producer():
    def wrapper(topic):
        return KafkaProducer(
            {
                "bootstrap.servers": "localhost:9092",
                "acks": "all",
                "enable.idempotence": True,
                "delivery.timeout.ms": 1500,
            },
            topic,
        )

    return wrapper
