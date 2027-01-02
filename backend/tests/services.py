"""The real services of the tests, in containers of the images of `docker-compose.yml`.

Nothing here falls back or skips: without Docker, or if a service doesn't
start, every test that needs it fails.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass

import httpx
from pymongo import MongoClient
from pymongo.errors import PyMongoError
from testcontainers.mongodb import MongoDbContainer
from testcontainers.postgres import PostgresContainer
from testcontainers.qdrant import QdrantContainer
from testcontainers.redis import RedisContainer

IMAGES = {
    "postgres": "postgres:16-alpine",
    "mongo": "mongo:7",
    "redis": "redis:7-alpine",
    "qdrant": "qdrant/qdrant:v1.11.0",
}


@dataclass(frozen=True, slots=True)
class StartedService:
    """A service that ran, with the version that the server itself reported."""

    name: str
    version: str


started_services: list[StartedService] = []
"""Every service started in this process, for `tests.require_services`."""


@contextmanager
def postgres_server() -> Iterator[PostgresContainer]:
    with PostgresContainer(IMAGES["postgres"], driver="asyncpg") as container:
        query = ["psql", "-U", container.username, "-d", container.dbname]
        status, output = container.exec([*query, "-tAc", "SHOW server_version"])
        if status != 0:
            raise RuntimeError(f"Postgres doesn't answer: {output.decode()}")
        _record("postgres", output.decode().strip())
        yield container


@contextmanager
def mongo_server() -> Iterator[str]:
    """Yields the URL.

    The image first runs a temporary server to create the user, which already
    logs the line that testcontainers waits for. Only the final one can be
    reached from outside.
    """
    with MongoDbContainer(IMAGES["mongo"]) as container:
        url = container.get_connection_url()

        def version() -> str:
            client: MongoClient[dict[str, object]] = MongoClient(
                url, serverSelectionTimeoutMS=1000
            )
            with client:
                client.admin.command("listDatabases")  # needs the user
                return str(client.server_info()["version"])

        _record("mongo", _when_ready(version, PyMongoError))
        yield url


@contextmanager
def redis_server() -> Iterator[RedisContainer]:
    with RedisContainer(IMAGES["redis"]) as container:
        with container.get_client() as client:
            _record("redis", client.info("server")["redis_version"])
        yield container


def redis_url_of(container: RedisContainer) -> str:
    host, port = container.get_container_host_ip(), container.get_exposed_port(container.port)
    return f"redis://{host}:{port}/0"


@contextmanager
def qdrant_server() -> Iterator[str]:
    """Yields the URL."""
    with QdrantContainer(IMAGES["qdrant"]) as container:
        url = f"http://{container.rest_host_address}"

        def version() -> str:
            return str(httpx.get(url, timeout=1).raise_for_status().json()["version"])

        _record("qdrant", _when_ready(version, httpx.HTTPError))
        yield url


def _record(name: str, version: str) -> None:
    started_services.append(StartedService(name, version))


def _when_ready(
    ask: Callable[[], str], not_ready: type[Exception], timeout_seconds: float = 60
) -> str:
    """The answer of `ask`, as soon as it no longer raises `not_ready`."""
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            return ask()
        except not_ready:
            if time.monotonic() > deadline:
                raise
            time.sleep(0.2)
