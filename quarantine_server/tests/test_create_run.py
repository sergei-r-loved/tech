import psycopg
import pytest
from psycopg.errors import UniqueViolation
from test_data.create_run_data_generator import make_valid_run

from quarantine_server.models.create_run import RunRequest
from quarantine_server.repository import Repository

RUNS_URL = "/v1/runs"
RUN_URL = "/v1/runs/{run_id}"

REQUIRED_RUN_FIELDS = [
    "run_id",
    "tests",
    "commit",
    "repo",
]
NULLABLE_RUN_FIELDS = ["branch", "ci_url"]
REQUIRED_TEST_FIELDS = ["nodeid", "status", "duration", "quarantined"]


def _valid_body(test_count: int | None = None) -> dict:
    return make_valid_run(test_count if test_count is not None else 1).model_dump(
        mode="json"
    )


def _error_locs(response) -> list[list]:
    return [error["loc"] for error in response.json()["detail"]]


# --- приём и идемпотентность -------------------------------------------------


def test_create_run_202(client):
    response = client.post(RUNS_URL, json=_valid_body())

    assert response.status_code == 202


def test_two_different_runs_202(client):
    assert client.post(RUNS_URL, json=_valid_body()).status_code == 202
    assert client.post(RUNS_URL, json=_valid_body()).status_code == 202


def test_repeat_same_run_202_same_body(client):
    body = _valid_body()

    first = client.post(RUNS_URL, json=body)
    second = client.post(RUNS_URL, json=body)

    assert second.status_code == first.status_code == 202
    assert second.json() == first.json()


def test_repeat_does_not_overwrite_run(client):
    """Повтор с тем же run_id, но другими данными — храним первый, не перезаписываем."""
    body = _valid_body()
    client.post(RUNS_URL, json=body)

    client.post(RUNS_URL, json=body | {"commit": "other-commit"})

    stored = client.get(RUN_URL.format(run_id=body["run_id"])).json()
    assert stored["commit"] == body["commit"]


# --- чтение ------------------------------------------------------------------


def test_get_returns_what_was_posted(client):
    body = _valid_body()
    client.post(RUNS_URL, json=body)

    response = client.get(RUN_URL.format(run_id=body["run_id"]))

    assert response.status_code == 200
    assert RunRequest.model_validate(response.json()) == RunRequest.model_validate(body)


def test_get_unknown_run_404(client):
    response = client.get(RUN_URL.format(run_id="no-such-run"))

    assert response.status_code == 404


@pytest.mark.parametrize("field", REQUIRED_RUN_FIELDS)
def test_missing_required_run_field_422(client, field):
    body = _valid_body()
    del body[field]

    response = client.post(RUNS_URL, json=body)

    assert response.status_code == 422
    assert ["body", field] in _error_locs(response)


@pytest.mark.parametrize("field", REQUIRED_TEST_FIELDS)
def test_missing_required_test_field_422(client, field):
    body = _valid_body()
    del body["tests"][0][field]

    response = client.post(RUNS_URL, json=body)

    assert response.status_code == 422
    assert ["body", "tests", 0, field] in _error_locs(response)


@pytest.mark.parametrize("field", NULLABLE_RUN_FIELDS)
def test_nullable_run_field_accepts_null_202(client, field):
    response = client.post(RUNS_URL, json=_valid_body() | {field: None})

    assert response.status_code == 202


def test_passed_test_without_traceback_202(client):
    """У прошедшего теста плагин шлёт traceback: null."""
    body = _valid_body()
    body["tests"][0]["traceback"] = None

    response = client.post(RUNS_URL, json=body)

    assert response.status_code == 202


def test_unknown_status_422(client):
    body = _valid_body()
    body["tests"][0]["status"] = "banana"

    response = client.post(RUNS_URL, json=body)

    assert response.status_code == 422
    assert ["body", "tests", 0, "status"] in _error_locs(response)


def test_save_run_rolls_back_on_duplicate_nodeid(client, postgres):
    run = make_valid_run(2)
    run.tests[1].nodeid = run.tests[0].nodeid

    with (
        psycopg.connect(postgres.get_connection_url(), autocommit=True) as conn,
        pytest.raises(UniqueViolation),
    ):
        Repository(conn).save_run(run)
    response = client.get(RUN_URL.format(run_id=run.run_id))

    assert response.status_code == 404


def test_run_no_tests_202(client):
    body = _valid_body(0)
    post_response = client.post(RUNS_URL, json=body)
    get_response = client.get(RUN_URL.format(run_id=body["run_id"]))

    assert post_response.status_code == 202
    assert get_response.status_code == 200
    assert get_response.json()["tests"] == []
