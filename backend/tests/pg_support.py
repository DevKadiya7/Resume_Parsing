"""Helpers for tests that need the isolated PostgreSQL + pgvector server.

Server: `docker-compose.pgvector-test.yml` (127.0.0.1:5433), or PGVECTOR_TEST_URL.
Each test module creates its own throwaway database on it, migrates it with
Alembic and drops it afterwards - nothing else on the server is touched. If the
server is unreachable the tests are SKIPPED, never passed.
"""

import asyncio
import os
import subprocess
import sys
import uuid
from pathlib import Path

import asyncpg
from sqlalchemy.engine import make_url

BACKEND_DIR = Path(__file__).resolve().parent.parent
ADMIN_URL = os.environ.get(
    "PGVECTOR_TEST_URL",
    "postgresql+asyncpg://resume_test:resume_test_password@127.0.0.1:5433/resume_test",
)


def run(coro, timeout: float = 60):
    # Hard timeout: an unresponsive server fails the test instead of hanging the suite.
    return asyncio.run(asyncio.wait_for(coro, timeout))


async def _admin_execute(sql: str) -> None:
    url = make_url(ADMIN_URL)
    conn = await asyncpg.connect(
        user=url.username,
        password=url.password,
        host=url.host,
        port=url.port,
        database=url.database,
        timeout=3,
    )
    try:
        await conn.execute(sql)
    finally:
        await conn.close()


def unavailable_reason() -> str | None:
    """None if a pgvector-capable server is reachable, else why not."""
    try:
        run(_admin_execute("SELECT 1"))
        run(_admin_execute("CREATE EXTENSION IF NOT EXISTS vector"))
    except Exception as exc:  # noqa: BLE001 - any failure means "cannot run"
        return f"PostgreSQL with pgvector not reachable at {ADMIN_URL.split('@')[-1]}: {exc!r}"
    return None


def alembic(database_url: str, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env={**os.environ, "DATABASE_URL": database_url},
        capture_output=True,
        text=True,
        timeout=120,
    )


class TempDatabase:
    def __init__(self) -> None:
        self.name = f"resume_it_{uuid.uuid4().hex[:12]}"
        self.url = (
            make_url(ADMIN_URL).set(database=self.name).render_as_string(hide_password=False)
        )

    def __enter__(self) -> "TempDatabase":
        run(_admin_execute(f'CREATE DATABASE "{self.name}"'))
        return self

    def __exit__(self, *exc) -> None:
        run(_admin_execute(f'DROP DATABASE IF EXISTS "{self.name}" WITH (FORCE)'))
