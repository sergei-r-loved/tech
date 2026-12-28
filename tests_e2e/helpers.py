import csv
import io
import os
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
from confluent_kafka import Consumer, TopicPartition
from dotenv import dotenv_values

from quarantine_plugin.plugin import Result
from quarantine_plugin.plugin import (
    Test as ReportTest,  # имя Test pytest пытается собрать
)

COMPOSE_FILE = Path(__file__).parents[1] / "quarantine_server" / "compose.yaml"

env: dict = dotenv_values(COMPOSE_FILE.parent / ".env")

LB_URL = os.getenv("LB_URL", "http://localhost:8000")
DATABASE_URL = os.getenv("DATABASE_URL")
KAFKA_URL = os.getenv("KAFKA_URL", "localhost:9092")
STATS_URL = os.getenv("LB_STATS_URL", "http://localhost:8404/stats;csv")

BACKEND = "servers"  # имя backend в haproxy.cfg
TOPIC = "runs"
DLQ_TOPIC = f"{TOPIC}.dlq"
GROUP = "runs-writer"  # group.id консьюмера
CONSUMER = "worker-kafka-consumer"  # имя сервиса и контейнера в compose
DB = "db"

if not DATABASE_URL:
    DATABASE_URL = f"postgresql://{env['DB_USER']}:{env['DB_PASSWORD']}@localhost:{env['DB_PORT']}/{env['DB_NAME']}"

# --- ожидание -----------------------------------------------------------------


def wait_for(check: Callable[[], bool], what: str, timeout: float = 30) -> float:
    start: float = time.monotonic()
    while not check():
        if time.monotonic() - start > timeout:
            raise TimeoutError(f"не дождались за {timeout} с: {what}")
        time.sleep(0.2)
    return time.monotonic() - start


# --- docker и HAProxy -----------------------------------------------------------


def compose(*args: str) -> None:
    subprocess.run(
        ["docker", "compose", "-f", str(COMPOSE_FILE), *args],
        check=True,
        capture_output=True,
    )


def container_state(name: str) -> str:
    return subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Status}}", name],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def restart_count(name: str) -> int:
    return int(
        subprocess.run(
            ["docker", "inspect", "-f", "{{.RestartCount}}", name],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
    )


def container_health(name: str) -> str:
    return subprocess.run(
        ["docker", "inspect", "-f", "{{.State.Health.Status}}", name],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def server_status(name: str) -> str:
    text = httpx.get(STATS_URL, timeout=2).text.removeprefix("# ")
    for row in csv.DictReader(io.StringIO(text)):
        if row["pxname"] == BACKEND and row["svname"] == name:
            return row["status"]
    raise LookupError(f"{name} нет в stats")


def wait_status(name: str, status: str, timeout: float = 30) -> float:
    return wait_for(lambda: server_status(name) == status, f"{name} {status}", timeout)


# --- данные ---------------------------------------------------------------------


def make_run(run_id: str, repo: str, n_tests: int) -> Result:
    return Result(
        run_id=run_id,
        repo=repo,
        commit="f00dcafe",
        started_at=datetime.now(UTC).isoformat(),
        tests=[
            ReportTest(
                nodeid=f"test_x.py::test_{i}",
                status="passed",
                duration=0.01,
                quarantined=False,
            )
            for i in range(n_tests)
        ],
    )


def count(db, table: str, run_ids: list[str]) -> int:
    query = f"SELECT count(*) FROM {table} WHERE run_id = ANY(%s)"
    return db.execute(query, (run_ids,)).fetchone()[0]


# --- лаг консьюмера -------------------------------------------------------------


class Lag:
    def __init__(self):
        # тот же group.id, но без subscribe(): в группу не вступаем,
        # только читаем её закоммиченные offset-ы
        self._c = Consumer(
            {
                "bootstrap.servers": KAFKA_URL,
                "group.id": GROUP,
                "enable.auto.commit": False,
            }
        )
        partitions = self._c.list_topics(TOPIC, timeout=5).topics[TOPIC].partitions
        self._partitions = [TopicPartition(TOPIC, p) for p in partitions]

    def __call__(self) -> int:
        total = 0
        for tp in self._c.committed(self._partitions, timeout=5):
            low, high = self._c.get_watermark_offsets(tp, timeout=5, cached=False)
            done = tp.offset if tp.offset >= 0 else low  # группа ещё не коммитила
            total += high - done
        return total

    def wait_zero(self, timeout: float = 30) -> float:
        return wait_for(lambda: self() == 0, "лаг консьюмера 0", timeout)

    def close(self):
        self._c.close()


def rewind_offsets() -> None:
    subprocess.run(
        [
            "docker",
            "exec",
            "kafka",
            "/opt/kafka/bin/kafka-consumer-groups.sh",
            "--bootstrap-server",
            "kafka:9092",
            "--group",
            GROUP,
            "--topic",
            TOPIC,
            "--reset-offsets",
            "--shift-by",
            "-1",
            "--execute",
        ],
        check=True,
        capture_output=True,
    )


def dlq_messages(run_id):
    messages = []
    c = Consumer(
        {
            "bootstrap.servers": KAFKA_URL,
            "group.id": f"e2e-dlq-{uuid4()}",
            "enable.auto.commit": False,
        }
    )
    partitions = c.list_topics(DLQ_TOPIC, timeout=5).topics[DLQ_TOPIC].partitions
    for partinion_id in partitions:
        partition = TopicPartition(DLQ_TOPIC, partinion_id)
        low, high = c.get_watermark_offsets(partition)
        if low == high:
            continue

        partition.offset = low
        c.assign([partition])

        while True:
            msg = c.poll(1)

            if msg is None:
                continue
            if msg.error():
                continue
            if msg.key() == run_id.encode():
                messages.append(msg)
            if msg.offset() >= high - 1:
                break
    c.close()
    return messages


def run_redrive():
    subprocess.run(
        [
            "docker",
            "exec",
            "worker-kafka-consumer",
            "python",
            "-m",
            "quarantine_server.workers.redrive",
        ],
        check=True,
        capture_output=True,
    )


# --- containers -----------------------------------------------------------------


class ConsumerCtl:
    def kill(self) -> float:
        start = time.monotonic()
        compose("kill", CONSUMER)
        wait_for(lambda: container_state(CONSUMER) == "exited", "консьюмер exited")
        return time.monotonic() - start

    def stop(self) -> float:
        start = time.monotonic()
        compose("stop", CONSUMER)
        wait_for(lambda: container_state(CONSUMER) == "exited", "консьюмер exited")
        return time.monotonic() - start

    def start(self) -> None:
        compose("start", CONSUMER)
        wait_for(lambda: container_state(CONSUMER) == "running", "консьюмер running")


class DbCtl:
    def kill(self) -> float:
        start = time.monotonic()
        compose("kill", DB)
        wait_for(lambda: container_state(DB) == "exited", "db exited")
        return time.monotonic() - start

    def stop(self) -> float:
        start = time.monotonic()
        compose("stop", DB)
        wait_for(lambda: container_state(DB) == "exited", "db exited")
        return time.monotonic() - start

    def start(self) -> None:
        compose("start", DB)
        wait_for(lambda: container_health(DB) == "healthy", "db is running and healhy")
