"""Two full students, every page, and nothing of one on any page of the other.

Most of the suite has one student in the database, where a query that forgot its
``user_id`` returns exactly the right rows. Here the other one has a marker word in
everything they own.
"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from shelf.models import Deadline, Reminder, Resource, Subject, User
from tests.conftest import make_student, sign_in
from tests.test_pages import Stock, stock

MARK = "ZQXLEAK"


@pytest.fixture
def two(db_session: Session) -> tuple[User, Stock, User, Stock]:
    now = datetime.now(tz=UTC)
    mine, theirs = make_student(db_session), make_student(db_session, "919000000009")
    a, b = stock(db_session, mine), stock(db_session, theirs)
    for file in db_session.query(Resource).filter_by(user_id=theirs.id):
        file.title = f"{MARK} {file.title or ''}"
        file.filename = f"{MARK}.pdf"
    for subject in db_session.query(Subject).filter_by(user_id=theirs.id):
        subject.name = f"{MARK} {subject.name}"
    b.term.sequence_no = 8
    db_session.add_all([
        Deadline(user_id=theirs.id, title=f"{MARK} due", due_at=now + timedelta(days=2),
                 created_at=now),
        Reminder(user_id=theirs.id, body=f"{MARK} nudge", fire_at=now + timedelta(days=2),
                 status="pending", created_at=now),
    ])
    db_session.commit()
    return mine, a, theirs, b


def test_no_page_shows_another_students_shelf(
    web: TestClient, db_session: Session, two: tuple[User, Stock, User, Stock]
) -> None:
    mine, a, _, b = two
    sign_in(web, db_session, mine)
    own = [
        "", "/reminders", "/deadlines", "/terms", "/account", "/account/cancel", "/misc",
        "/search?q=unit", f"/t/{a.term.id}", f"/t/{a.term.id}/papers", f"/t/{a.term.id}/admin",
        f"/s/{a.dbms.id}", f"/s/{a.dbms.id}/material", f"/r/{a.material.id}",
    ]
    for path in own:
        page = web.get("/files" + path)
        assert page.status_code in (200, 303), path
        assert MARK not in page.text and "Semester 8" not in page.text, path


def test_guessing_another_students_addresses_finds_nothing(
    web: TestClient, db_session: Session, two: tuple[User, Stock, User, Stock]
) -> None:
    """Ids count up from one, so the next student's file is always one guess away."""
    mine, _, _, b = two
    sign_in(web, db_session, mine)
    for path in (
        f"/t/{b.term.id}", f"/t/{b.term.id}/papers", f"/t/{b.term.id}/admin", f"/s/{b.dbms.id}",
        f"/s/{b.dbms.id}/material", f"/r/{b.material.id}", f"/r/{b.material.id}?download=1",
    ):
        page = web.get("/files" + path)
        assert MARK not in page.text, path
        assert "Not found" in page.text, path


def test_searching_for_their_words_finds_nothing(
    web: TestClient, db_session: Session, two: tuple[User, Stock, User, Stock]
) -> None:
    mine, *_ = two
    sign_in(web, db_session, mine)

    page = web.get(f"/files/search?q={MARK}").text

    assert f"{MARK} " not in page and f"{MARK}.pdf" not in page  # only what they typed
