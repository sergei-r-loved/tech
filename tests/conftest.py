import json
import os
from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from testcontainers.community.postgres import PostgresContainer

from quarantine_server.app import app
from quarantine_server.models.create_run import RunRequest
from quarantine_server.repository import Repository

INIT_DB = (
    Path(__file__).resolve().parent.parent
    / "quarantine_server"
    / "init_db"
    / "schema.sql"
)


class DbProducer:

    def __init__(self, config: dict, topic: str): ...

    def publish(self, message: dict, key: str | None = None, timeout: float = 0):
        run = RunRequest.model_validate_json(json.dumps(message))
        with psycopg.connect(os.environ["DATABASE_URL"]) as conn:
            Repository(conn).save_run(run)

    def flush(self, timeout: float = 0): ...


@pytest.fixture(scope="session")
def postgres():
    with (
        PostgresContainer(
            "postgres:18.7",
            username="test",
            password="test",
            dbname="test_db",
            driver=None,
        ) as postgres,
        MonkeyPatch.context() as m,
    ):
        m.setenv("DATABASE_URL", postgres.get_connection_url())
        m.setenv("BROKER_URL", "not-used:9092")
        m.setattr("quarantine_server.app.KafkaProducer", DbProducer)
        sql = INIT_DB.read_text(encoding="utf-8")
        with (
            psycopg.connect(postgres.get_connection_url()) as conn,
            conn.cursor() as cursor,
        ):
            cursor.execute(sql)

        yield postgres


@pytest.fixture
def client(postgres):
    with TestClient(app) as client:
        yield client
