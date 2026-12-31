"""Finding a file again, and what the pages say about it once it is found."""

from datetime import UTC, datetime, timedelta
from html import escape

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from shelf import categories, router
from shelf.filters import linked
from shelf.library import LibraryRepository
from shelf.models import Resource, Subject, Term, User
from tests.conftest import make_student, sign_in

NOW = datetime.now(tz=UTC)


@pytest.fixture
def student(web: TestClient, db_session: Session) -> User:
    student = make_student(db_session)
    sign_in(web, db_session, student)
    return student


@pytest.fixture
def shelf(db_session: Session, student: User) -> dict[str, Resource]:
    """Files whose own names say nothing about where they are, which is most scans."""
    term = Term(user_id=student.id, sequence_no=5, is_active=True, created_at=NOW)
    db_session.add(term)
    db_session.flush()
    made = {}
    for subject_name, title, category in (
        ("DBMS", "scan one", categories.QB),
        ("DBMS", "scan two", None),
        ("Operating Systems", "scan three", "pyq"),  # the shelf's old name, not yet migrated
        ("Design and Analysis of Algorithms", "scan four", categories.INFO),
    ):
        subject = db_session.query(Subject).filter_by(name=subject_name).one_or_none()
        if subject is None:
            subject = Subject(
                user_id=student.id, term_id=term.id, name=subject_name, created_at=NOW
            )
            db_session.add(subject)
            db_session.flush()
        made[title] = Resource(
            user_id=student.id, subject_id=subject.id, status="ready", title=title,
            body="x", category=category, created_at=NOW,
        )
        db_session.add(made[title])
    db_session.commit()
    return made


class TestSearchKnowsWhereAFileIs:
    @pytest.mark.parametrize(
        ("typed", "found"),
        [
            ("dbms", {"scan one", "scan two"}),
            ("dbms question bank", {"scan one"}),
            ("question bank", {"scan one", "scan three"}),
            ("pyqs", {"scan one", "scan three"}),  # what students call it, whatever we do
            ("dbms material", {"scan two"}),  # nobody named a shelf, so it is on that one
            ("operating", {"scan three"}),
            ("os", {"scan three"}),
            ("daa syllabus", set()),
            ("daa", {"scan four"}),
            ("admin", {"scan four"}),
            ("scan dbms one", {"scan one"}),  # its own name still counts, with the rest
            ("em", set()),  # inside "Systems", and two letters must be a word
        ],
    )
    def test_by_subject_and_by_shelf(
        self,
        db_session: Session,
        student: User,
        shelf: dict[str, Resource],
        typed: str,
        found: set[str],
    ) -> None:
        matches = LibraryRepository(db_session).search(student.id, typed.split(), limit=60)
        assert {resource.title for resource in matches.files} == found
        assert matches.total == len(found)

    def test_a_result_says_which_subject_it_is_in(
        self, web: TestClient, shelf: dict[str, Resource]
    ) -> None:
        page = web.get("/files/search?q=scan").text
        for subject in ("DBMS", "Operating Systems", "Design and Analysis of Algorithms"):
            assert f"<b>{subject}</b>" in page

    def test_a_subject_of_somebody_elses_finds_nothing(
        self, web: TestClient, db_session: Session, shelf: dict[str, Resource]
    ) -> None:
        other = make_student(db_session, "919000000002")
        sign_in(web, db_session, other)
        assert "scan one" not in web.get("/files/search?q=dbms").text

    def test_it_says_so_when_there_are_more_than_it_shows(
        self, web: TestClient, shelf: dict[str, Resource], monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It said "60 matches" to somebody with 504."""
        monkeypatch.setattr(router, "SEARCH_LIMIT", 3)
        assert "Showing the newest 3 of 4 matches" in web.get("/files/search?q=scan").text
        monkeypatch.setattr(router, "SEARCH_LIMIT", 4)
        assert "4 matches for “scan”" in web.get("/files/search?q=scan").text

    @pytest.mark.parametrize(
        ("word", "shelves"),
        [
            ("qb", ["qb"]), ("PYQ", ["qb"]), ("quest", ["qb"]), ("papers", ["qb"]),
            ("material", ["material"]), ("info", ["info"]), ("an", []), ("bankrupt", []),
        ],
    )
    def test_the_words_for_a_shelf(self, word: str, shelves: list[str]) -> None:
        assert categories.called(word) == shelves


def test_a_term_counts_only_its_own_students_files(
    db_session: Session, student: User, shelf: dict[str, Resource]
) -> None:
    """The rows allow one student's file under another's subject. The count must not."""
    other = make_student(db_session, "919000000002")
    db_session.add(
        Resource(
            user_id=other.id, subject_id=shelf["scan one"].subject_id, status="ready",
            title="not theirs", created_at=NOW,
        )
    )
    db_session.commit()
    (folder,) = LibraryRepository(db_session).terms(student.id)
    assert folder.count == len(shelf)


def test_a_file_saved_at_2am_is_saved_that_day(
    web: TestClient, db_session: Session, shelf: dict[str, Resource]
) -> None:
    """In UTC it is still 8:30 the evening before, and that is the date it used to show."""
    note = shelf["scan one"]
    note.created_at = datetime(2026, 12, 14, 20, 30, tzinfo=UTC)
    db_session.commit()
    assert "15 Dec 2026" in web.get(f"/files/s/{note.subject_id}/qb").text
    assert "15 December 2026" in web.get(f"/files/r/{note.id}").text


def test_waiting_files_are_not_called_miscellaneous(web: TestClient, student: User) -> None:
    """Every term has a real subject called Miscellaneous, and a file in it is not waiting."""
    page = web.get("/files/misc").text
    assert "<h1>Waiting for a subject</h1>" in page
    assert "Miscellaneous" not in page


class TestLinksInANote:
    @pytest.mark.parametrize(
        ("typed", "address"),
        [
            ("fill https://forms.gle/abc123 by EOD", "https://forms.gle/abc123"),
            ("(see https://x.example/a_(b)).", "https://x.example/a_(b)"),
            ("*https://x.example/a*", "https://x.example/a"),  # bold, in WhatsApp
            ("http://x.example/?a=1&b=2, then", "http://x.example/?a=1&b=2"),
            ("https://youtu.be/dQw4w9WgXc_", "https://youtu.be/dQw4w9WgXc_"),
            ("www.vtu.example/results.", "https://www.vtu.example/results"),
        ],
    )
    def test_an_address_can_be_tapped(self, typed: str, address: str) -> None:
        page = str(linked(typed))
        assert f'href="{escape(address)}"' in page
        assert 'rel="noopener nofollow"' in page
        assert 'target="_blank"' in page

    @pytest.mark.parametrize(
        "typed", ["unit3.ppt", "javascript:alert(1)", "https://", "www.", "a.b", ""]
    )
    def test_nothing_else_becomes_one(self, typed: str) -> None:
        assert "<a" not in linked(typed)

    def test_the_words_around_it_are_only_words(self) -> None:
        """A forwarded message is somebody else's text on a page of ours."""
        page = str(linked('<img src=x onerror=a()> https://x.example/"onclick="a() <b>'))
        assert "<img" not in page
        assert "<b>" not in page
        assert 'onclick="' not in page
        assert page.count("<a ") == 1

    def test_every_word_is_still_there(self) -> None:
        typed = "one\ntwo https://x.example/a, three & <four>"
        page = str(linked(typed))
        shown = page.replace('<a href="https://x.example/a" target="_blank" ', "").replace(
            'rel="noopener nofollow">', ""
        ).replace("</a>", "")
        assert shown == escape(typed)

    def test_on_the_page(
        self, web: TestClient, db_session: Session, shelf: dict[str, Resource]
    ) -> None:
        shelf["scan one"].body = "Register at https://forms.gle/abc123\n<script>x()</script>"
        db_session.commit()
        page = web.get(f"/files/r/{shelf['scan one'].id}").text
        assert '<a href="https://forms.gle/abc123"' in page
        assert "<script>x()" not in page


def test_nothing_older_than_the_search_limit_is_lost_from_the_count(
    db_session: Session, student: User, shelf: dict[str, Resource]
) -> None:
    """The newest are the ones shown; the total is all of them."""
    oldest = shelf["scan one"]
    oldest.created_at = NOW - timedelta(days=90)
    db_session.commit()
    matches = LibraryRepository(db_session).search(student.id, ["scan"], limit=3)
    assert oldest not in matches.files
    assert (len(matches.files), matches.total) == (3, 4)
