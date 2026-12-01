from pathlib import Path

import psycopg
import pytest
from fastapi.testclient import TestClient
from pytest import MonkeyPatch
from testcontainers.community.postgres import PostgresContainer

from quarantine_server.app import app

INIT_DB = (
    Path(__file__).resolve().parent.parent
    / "quarantine_server"
    / "init_db"
    / "schema.sql"
)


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
