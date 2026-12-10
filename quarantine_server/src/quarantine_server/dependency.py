from typing import Annotated

from fastapi import Depends, Request

from quarantine_server.repository import Repository
from quarantine_server.runs_publisher import RunsPublisher


def get_repositry(request: Request):
    pool = request.app.state.db.pool
    with pool.connection() as conn:
        yield Repository(connection=conn)


def get_runs_publisher(request: Request):
    producer = request.app.state.producer
    return RunsPublisher(producer)


RepositoryDep = Annotated[
    Repository,
    Depends(get_repositry),
]

RunsPublisherDep = Annotated[RunsPublisher, Depends(get_runs_publisher)]
