from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
import os
from pathlib import Path
import subprocess
import threading
from time import monotonic, sleep
from typing import Literal
from uuid import uuid4

import psycopg
import pytest
from quarantine_plugin.plugin import Result, _post_result
from quarantine_plugin.plugin import (
    Test as ReportTest,
)  # имя Test pytest пытается собрать

LB_URL = os.getenv("LB_URL", "http://localhost:8000")
COMPOSE_FILE = Path(__file__).parents[1] / "quarantine_server" / "compose.yaml"
DATABASE_URL = os.getenv(
    "DATABASE_URL", "postgresql://user:password@localhost:5432/flakydb"
)
CONSUMER = "worker-kafka-consumer"


def make_run(run_id: str, test_name: str = "const") -> Result:
    return Result(
        run_id=run_id,
        repo="kafka_test",
        commit="f00dcafe",
        started_at=datetime.now(UTC).isoformat(),
        tests=[
            ReportTest(
                nodeid=f"test_x.py::test_{test_name}",
                status="passed",
                duration=0.01,
                quarantined=False,
            )
        ],
    )


@pytest.fixture
def db():
    with psycopg.connect(DATABASE_URL, autocommit=True) as conn:
        yield conn


@pytest.fixture
def lb_url() -> str:
    return LB_URL


@pytest.fixture(autouse=True)
def clean_db(db):
    db.execute("DELETE FROM result")
    db.execute("DELETE FROM run")


@pytest.fixture(scope="session")
def compose():
    # DOWN before run
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "down", "-v"],
        check=True,
        capture_output=True,
        text=True,
    )
    ps_result = subprocess.run(
        ["docker", "ps", "-q"], check=True, capture_output=True, text=True
    )
    assert not ps_result.stdout

    # UP before run
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), "up", "-d"],
        check=True,
        capture_output=True,
        text=True,
    )
    ps_result = subprocess.run(
        ["docker", "ps", "--format", "table {{.ID}}\t{{.Status}}"],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = ps_result.stdout.splitlines()
    for line in lines[1:]:
        assert "Up" in line.split() and "(unhealthy)" not in line.split()
    yield
    # DOWN after run
    # subprocess.run(
    #     ["docker", "compose", "-f", str(COMPOSE_FILE), "down", "-v"],
    #     check=True,
    #     capture_output=True,
    #     text=True,
    # )


def manipulate_container(name: str, command: Literal["start", "kill", "restart"]):
    result = subprocess.run(
        ["docker", command, name],
        check=True,
        capture_output=True,
        text=True,
    )
    assert not result.stderr


def server_status(name: str):
    ps_result = subprocess.run(
        [
            "docker",
            "ps",
            "-a",
            "--filter",
            f"name={name}",
            "--format",
            "table {{.Names}}\t{{.Status}}",
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    lines = ps_result.stdout.splitlines()
    cont_name, status, *_ = lines[1].split()
    assert cont_name == name
    return status


def wait_status(name: str, status: str, timeout: float = 30) -> float:
    start = monotonic()
    while server_status(name) != status:
        if monotonic() - start > timeout:
            raise TimeoutError(f"{name} не стал {status} за {timeout} с")
        sleep(0.2)
    return monotonic() - start


def get_from_db(db, table: str, run_id: str, timeout=30) -> int:
    start = monotonic()
    result = []
    query = f"SELECT * FROM {table} WHERE run_id = %(run_id)s"

    while len(result) == 0 and monotonic() - start < timeout:
        result = db.execute(
            query,
            {"run_id": run_id},
        ).fetchall()
        if len(result) == 0:
            sleep(0.5)
    return result


def count_all_from_run_table(db):
    query = "SELECT COUNT(*) FROM run"
    return db.execute(query).fetchone()


def wait_strings_count(db, expected_count, timeout=60):
    start = monotonic()
    result = 0
    while monotonic() - start < timeout and result < expected_count:
        (result,) = count_all_from_run_table(db)
    return result >= expected_count, result


def test_send_same_run_id_twice_one_run_in_db(compose, db, lb_url):
    run_id = str(uuid4())
    ok, status = _post_result(make_run(run_id), lb_url)
    assert ok, f"Run didn't post by plugin. Got {ok} - {status}"
    assert status == 202
    run_db_1 = get_from_db(db, "run", run_id)
    result_db_1 = get_from_db(db, "result", run_id)
    assert len(run_db_1) == 1 and len(result_db_1) == 1
    ok, status = _post_result(make_run(run_id), lb_url)
    assert ok, f"Run didn't post by plugin. Got {ok} - {status}"
    assert status == 202
    assert len(run_db_1) == 1 and len(result_db_1) == 1


def test_consumer_up_and_write_from_broker(compose, db, lb_url):
    runs = []
    manipulate_container(CONSUMER, "kill")
    wait_status(CONSUMER, "Exited")
    for i in range(51):
        run_id = str(uuid4())
        runs.append(run_id)
        ok, status = _post_result(make_run(run_id, str(i)), lb_url)
        assert ok, f"Run didn't post by plugin. Got {ok} - {status}"
        assert status == 202
    manipulate_container(CONSUMER, "start")
    wait_status(CONSUMER, "Up")
    status, count = wait_strings_count(db, 50)
    assert status, f"Consumer didn't write enough runs. Only {count}"
    for run_id in runs:
        run_db_1 = get_from_db(db, "run", run_id)
        result_db_1 = get_from_db(db, "result", run_id)
        assert len(run_db_1) > 0 and len(result_db_1) > 0


def test_consumer_down_during_work(compose, db, lb_url):
    stop = threading.Event()
    runs = []
    lock = threading.Lock()

    def load():
        while not stop.is_set():
            run_id = str(uuid4())
            ok, status = _post_result(make_run(run_id), lb_url)
            with lock:
                runs.append((run_id, ok, status))
            sleep(0.05)

    with ThreadPoolExecutor(10) as pool:
        workers = [pool.submit(load) for _ in range(10)]
        sleep(2)
        manipulate_container(CONSUMER, "kill")
        wait_status(CONSUMER, "Exited")
        sleep(3)
        stop.set()
        for w in workers:
            w.result()  # исключение из потока всплывёт здесь, а не потеряется

    (rows,) = count_all_from_run_table(db)
    assert rows < len(runs)
    manipulate_container(CONSUMER, "start")
    wait_status(CONSUMER, "Up")
    status, count = wait_strings_count(db, len(runs))
    assert status, f"Consumer didn't write enough runs. Only {count}"
    for run_id, _, _ in runs:
        run_db_1 = get_from_db(db, "run", run_id)
        result_db_1 = get_from_db(db, "result", run_id)
        assert len(run_db_1) > 0 and len(result_db_1) > 0


# Kill консьюмера под нагрузкой: ни потерь, ни дублей.
