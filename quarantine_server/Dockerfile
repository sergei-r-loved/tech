FROM python:3.14-slim
COPY --from=ghcr.io/astral-sh/uv:0.13 /uv /uvx /bin/

WORKDIR /app

COPY ./pyproject.toml /app/pyproject.toml
COPY ./quarantine_server/pyproject.toml /app/quarantine_server/pyproject.toml
COPY ./quarantine_plugin/pyproject.toml /app/quarantine_plugin/pyproject.toml
COPY ./uv.lock /app/uv.lock
COPY ./.python-version /app/.python-version
COPY quarantine_server/README.md /app/quarantine_server/README.md

RUN uv sync --locked --package quarantine-server --no-dev --no-install-workspace

COPY quarantine_server/src /app/quarantine_server/src

RUN uv sync --locked --package quarantine-server --no-dev --no-editable

ENV PATH="/app/.venv/bin:$PATH"
ENV PYTHONUNBUFFERED=1

EXPOSE 80

CMD ["uvicorn", "quarantine_server.app:app", "--host", "0.0.0.0", "--port", "80"]