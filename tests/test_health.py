"""What an update believes. It is kept or undone on ``/health/db``, so "ok" has to mean the
pages work, and not only that something answered."""

from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.orm import Session


def test_it_is_healthy_when_every_table_can_be_read(web: TestClient) -> None:
    assert web.get("/health/db").json() == {"status": "ok", "db": "connected"}


def test_a_login_with_no_rights_is_not_healthy(web: TestClient, db_session: Session) -> None:
    """The limited login has to be given each new table. It was "connected" without them,
    while every page failed."""
    db_session.execute(text("SET LOCAL ROLE pg_monitor"))  # can sign in, can read none of ours

    answer = web.get("/health/db")

    assert answer.status_code == 503
    assert answer.json() == {"status": "unavailable"}


def test_a_database_without_a_column_this_version_reads_is_not_healthy(
    web: TestClient, db_session: Session
) -> None:
    db_session.execute(text("ALTER TABLE users DROP COLUMN consent_version"))

    assert web.get("/health/db").status_code == 503
