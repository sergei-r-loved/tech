from contextlib import asynccontextmanager

from confluent_kafka import KafkaException
from fastapi import FastAPI, HTTPException, Response, status

from quarantine_server.broker.producer import KafkaProducer
from quarantine_server.db import Database
from quarantine_server.dependency import RepositoryDep, RunsPublisherDep
from quarantine_server.models.create_run import (
    CreateResponse,
    RunRequest,
)
from quarantine_server.settings import Settings

TOPIC_RUNS = "runs"


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = Settings()
    db = Database(
        database_url=settings.DATABASE_URL,
        min_size=settings.DATABASE_MIN_SIZE,
        max_size=settings.DATABASE_MAX_SIZE,
    )

    db.connect()
    app.state.db = db
    producer = KafkaProducer(
        {
            "bootstrap.servers": settings.BROKER_URL,
            "acks": "all",
            "enable.idempotence": True,
            "delivery.timeout.ms": 1500,  # maximum waiting for plugin
        },
        TOPIC_RUNS,
    )

    app.state.producer = producer

    yield
    producer.flush(5)
    db.disconnect()


app = FastAPI(lifespan=lifespan)


@app.post(
    "/v1/runs",
    response_model=CreateResponse,
    responses={
        202: {"model": CreateResponse, "description": "Run created"},
    },
)
def create_run(run: RunRequest, response: Response, producer: RunsPublisherDep):
    try:
        producer.publish_run(run)
    except (TimeoutError, KafkaException, BufferError) as e:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"Kafka unavailable: {e}",
        )
    response.status_code = 202
    return CreateResponse(message="Run created")


@app.get("/v1/runs/{run_id}")
def get_run_by_run_id(run_id: str, repository: RepositoryDep):
    run = repository.get_run_by_run_id(run_id)
    if not run:
        raise HTTPException(status_code=404, detail="Item not found")
    return run


@app.get("/v1/repos/flaky")
def get_flaky_tests_by_repo(repo: str, days: int = 7, *, repository: RepositoryDep):
    run = repository.get_flaky_by_repo(repo, days)
    return run


@app.get(
    "/v1/health/live",
)
def health():
    return
