"""Getting in, staying in, and never seeing anyone else's files.

Three properties carry this file. The link is single-use, because it lives in
a chat log forever. Entitlement is re-checked on every request, which is the
only reason sessions are rows rather than tokens. And an id in a URL is never
trusted -- every lookup is scoped to the signed-in student, so a guessed
number returns the same answer as a deleted one.

The pages themselves are rendered rather than asserted line by line: a
template that raises is a 500 nobody sees until a student does, and Jinja
fails loudly only when something actually renders it.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from html import escape
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from shelf import categories, sessions
from shelf.config import settings
from shelf.google import FakeGoogle
from shelf.library import IST, LibraryRepository
from shelf.models import Deadline, Reminder, Resource, Subject, Term, User, WebSession
from shelf.storage import MemoryStore
from tests.conftest import issue_link, make_student, sign_in, sign_in_with_google

NOW = datetime.now(tz=UTC)


@dataclass
class Stock:
    """One term, two subjects, and a file on each shelf plus an unfiled one.

    A dataclass rather than a dict so a test names the row it means and the
    checker agrees -- ``stock.qb.subject_id`` says what ``made.qb`` only
    implied.
    """

    term: Term
    dbms: Subject
    material: Resource
    qb: Resource
    info: Resource
    legacy: Resource
    unfiled: Resource


def day(moment: datetime) -> str:
    """The way a date is written in a sentence: on the day it was in India, and in one piece."""
    written = moment.astimezone(IST).strftime("%d %b %Y").lstrip("0")
    return written.replace(" ", "\N{NO-BREAK SPACE}")


def stock(db: Session, user: User) -> Stock:
    term = Term(user_id=user.id, sequence_no=5, is_active=True, created_at=NOW)
    db.add(term)
    db.flush()
    subjects: dict[str, Subject] = {}
    for name in ("DBMS", "Operating Systems"):
        subject = Subject(user_id=user.id, term_id=term.id, name=name, created_at=NOW)
        db.add(subject)
        db.flush()
        subjects[name] = subject

    def add(**kwargs: Any) -> Resource:
        resource = Resource(
            user_id=user.id,
            status="ready" if kwargs.get("subject_id") else "pending_clarification",
            created_at=NOW,
            **kwargs,
        )
        db.add(resource)
        db.flush()
        return resource

    made = Stock(
        term=term,
        dbms=subjects["DBMS"],
        material=add(
            subject_id=subjects["DBMS"].id, title="unit 2", body="notes",
            category=categories.MATERIAL,
        ),
        qb=add(
            subject_id=subjects["DBMS"].id, title="2025 paper", body="questions",
            category=categories.QB,
        ),
        info=add(
            subject_id=subjects["Operating Systems"].id, title="exam timetable",
            body="x", category=categories.INFO,
        ),
        legacy=add(
            subject_id=subjects["DBMS"].id, title="filed before shelves existed", body="x",
        ),
        unfiled=add(title="a bare scan", storage_ref="u/1/x.pdf"),
    )
    db.commit()
    return made


class TestGettingIn:
    def test_the_link_works_once(self, web: TestClient, db_session: Session) -> None:
        """A WhatsApp message is forever; the link in it must not be.

        Rotation is the mechanism -- opening it deletes the row the token
        named -- which is also why there is no table of spent tokens.
        """
        student = make_student(db_session)
        token = sign_in(web, db_session, student)

        web.cookies.delete(sessions.COOKIE)  # somebody else's browser
        again = web.get(f"/f/{token}")
        assert again.status_code == 200
        assert "expired" in again.text.lower()

    def test_the_token_does_not_stay_in_the_address_bar(
        self, web: TestClient, db_session: Session
    ) -> None:
        """Redirect, not render: otherwise the credential sits in history."""
        student = make_student(db_session)
        token = issue_link(db_session, student.id, datetime.now(tz=UTC))

        response = web.get(f"/f/{token}")
        assert response.headers["location"] == "/files"
        assert sessions.COOKIE in response.cookies

    def test_an_expired_link_is_refused_and_removed(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        token = issue_link(db_session, student.id, datetime.now(tz=UTC))
        stale = db_session.get(WebSession, token)
        assert stale is not None
        stale.created_at = datetime.now(tz=UTC) - timedelta(
            minutes=settings.web_link_minutes + 1
        )
        db_session.commit()

        assert web.get(f"/f/{token}").status_code == 200
        assert db_session.get(WebSession, token) is None  # not left to accumulate

    def test_a_guessed_token_is_refused(self, web: TestClient) -> None:
        assert web.get("/f/not-a-real-token").status_code == 200
        assert sessions.COOKIE not in web.cookies

    def test_a_preview_of_the_link_does_not_spend_it(
        self, web: TestClient, db_session: Session
    ) -> None:
        """Chat apps and scanners look at an address before a person taps it."""
        student = make_student(db_session)
        token = issue_link(db_session, student.id, datetime.now(tz=UTC))

        looked = web.head(f"/f/{token}")
        assert (looked.status_code, looked.headers.get("set-cookie")) == (200, None)
        assert web.head("/f/not-a-real-token").status_code == 200  # says nothing either way

        assert web.get(f"/f/{token}").headers["location"] == "/files"

    def test_without_a_cookie_the_answer_is_the_sign_in_page(
        self, web: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Google first: it is the account they signed up with. The assistant's link second.
        And it is not a form. Typing a number would prove nothing."""
        monkeypatch.setattr(settings, "whatsapp_chat_url", "https://wa.me/919999999999")
        response = web.get("/files")
        assert response.status_code == 200
        google = response.text.index('href="/auth/google"')
        whatsapp = response.text.index("https://wa.me/919999999999?text=my%20files")
        assert google < whatsapp
        assert "<input" not in response.text

    def test_shelf_cannot_mint_a_link(self) -> None:
        """The service on the open internet must not be able to create a
        credential. Only the assistant can, because only it can verify that
        the person asking holds the phone the row names.
        """
        assert not hasattr(sessions, "issue_link")


class TestTappingAnOldLink:
    """The link that worked yesterday is still in the chat, and it is the one they tap."""

    def test_where_they_are_already_signed_in_it_opens_their_files(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        token = sign_in(web, db_session, student)

        again = web.get(f"/f/{token}")
        assert (again.status_code, again.headers["location"]) == (303, "/files")
        assert web.get("/files").status_code == 200

        cancelling = web.get(f"/f/{token}?to=cancel")
        assert cancelling.headers["location"] == "/files/account/cancel"

    def test_so_does_one_that_ran_out_before_they_got_to_it(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        sign_in(web, db_session, student)
        stale = issue_link(
            db_session, student.id, datetime.now(tz=UTC) - timedelta(days=2)
        )

        assert web.get(f"/f/{stale}").headers["location"] == "/files"
        assert db_session.get(WebSession, stale) is None  # and it is still cleared away

    def test_somebody_elses_never_opens_the_files_of_whoever_is_signed_in(
        self, web: TestClient, db_session: Session
    ) -> None:
        """A friend taps their own old link on this student's laptop."""
        student = make_student(db_session)
        friend = make_student(db_session, "919000000002")
        sign_in(web, db_session, student)
        stale = issue_link(db_session, friend.id, datetime.now(tz=UTC) - timedelta(days=2))

        assert "That link has expired" in web.get(f"/f/{stale}").text

    def test_once_it_is_over_it_leads_to_the_page_that_says_so(
        self, web: TestClient, db_session: Session
    ) -> None:
        """"Ask for a new link" is no use to them: the assistant would not send one."""
        student = make_student(db_session)
        token = sign_in(web, db_session, student)
        student.paid_until = datetime.now(tz=UTC) - timedelta(days=30)
        db_session.commit()

        tapped = web.get(f"/f/{token}", follow_redirects=True)
        assert "Your subscription ended" in tapped.text

    def test_opening_two_links_on_one_phone_is_still_one_phone(
        self, web: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Each used to leave a session behind, so the phone was both of a student's two
        browsers and their laptop was signed out."""
        monkeypatch.setattr(settings, "web_devices", 2)
        student = make_student(db_session)
        sign_in(web, db_session, student)
        laptop = web.cookies[sessions.COOKIE]

        web.cookies.delete(sessions.COOKIE)
        sign_in(web, db_session, student)
        sign_in(web, db_session, student)

        assert db_session.get(WebSession, laptop) is not None


class TestStayingIn:
    def test_a_lapsed_student_loses_the_site_on_the_next_request(
        self, web: TestClient, db_session: Session
    ) -> None:
        """The whole reason sessions are rows. A token would still be valid."""
        student = make_student(db_session)
        sign_in(web, db_session, student)
        assert web.get("/files").status_code == 200

        student.paid_until = datetime.now(tz=UTC) - timedelta(days=settings.grace_days + 1)
        db_session.commit()

        assert "Your subscription ended" in web.get("/files").text

    def test_they_are_told_what_happened_what_is_kept_and_how_to_come_back(
        self, web: TestClient, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """They used to be told to ask the assistant for a link, which it will not give
        somebody whose subscription is over."""
        monkeypatch.setattr(settings, "support_email", "help@example.test")
        student = make_student(db_session)
        sign_in(web, db_session, student)
        ended = datetime.now(tz=UTC) - timedelta(days=settings.grace_days + 20)
        student.paid_until = ended
        db_session.commit()

        for path in ("/files", "/files/account/cancel", "/files/search?q=notes"):
            page = web.get(path).text
            assert f"Your subscription ended on {day(ended)}" in page
            assert f"kept until {day(ended + timedelta(days=90))}" in page
            assert 'href="/renew"' in page
            assert "Still being charged? Email help@example.test" in page
            assert "/auth/google" not in page  # they are signed in already
            assert "Get a link" not in page

    def test_past_the_ninety_days_it_does_not_promise_a_date_that_has_gone(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        sign_in(web, db_session, student)
        student.paid_until = datetime.now(tz=UTC) - timedelta(days=100)
        db_session.commit()

        assert "can be deleted any day now" in web.get("/files").text

    def test_paying_again_opens_the_same_browser_again(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        sign_in(web, db_session, student)
        student.paid_until = datetime.now(tz=UTC) - timedelta(days=30)
        db_session.commit()
        assert "Your subscription ended" in web.get("/files").text

        student.paid_until = datetime.now(tz=UTC) + timedelta(days=30)
        db_session.commit()
        assert "My Shelf" in web.get("/files").text

    def test_a_browser_left_alone_for_a_month_is_signed_out_and_forgotten(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        sign_in(web, db_session, student)
        row = db_session.scalar(select(WebSession))
        assert row is not None
        row.last_seen_at = datetime.now(tz=UTC) - timedelta(days=settings.web_session_days)
        db_session.commit()

        assert "Sign in to open your shelf" in web.get("/files").text
        db_session.rollback()  # only what the request really committed is left
        assert db_session.scalar(select(WebSession)) is None

    def test_an_overdue_payment_has_a_way_to_pay_it(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session, subscription_id="sub_1")
        sign_in(web, db_session, student)
        assert 'href="/renew"' not in web.get("/files/account").text

        student.paid_until = datetime.now(tz=UTC) - timedelta(hours=1)
        db_session.commit()
        page = web.get("/files/account").text
        assert "Payment overdue" in page
        assert 'href="/renew"' in page

    def test_grace_still_opens_the_site(self, web: TestClient, db_session: Session) -> None:
        """Consistency with chat. The assistant is still answering them."""
        student = make_student(db_session)
        student.paid_until = datetime.now(tz=UTC) - timedelta(hours=1)
        db_session.commit()
        sign_in(web, db_session, student)

        assert "Your shelf" in web.get("/files").text

    def test_a_third_browser_evicts_the_least_recently_used(
        self, db_session: Session, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Evict, never refuse: the person who hits this just replaced a phone."""
        monkeypatch.setattr(settings, "web_devices", 2)  # pinned: not whatever .env says
        student = make_student(db_session)
        now = datetime.now(tz=UTC)
        ids = []
        for minute in range(3):
            at = now + timedelta(minutes=minute)
            token = issue_link(db_session, student.id, at)
            ids.append(sessions.activate(db_session, token, at))
        db_session.commit()

        left = set(
            db_session.scalars(select(WebSession.id).where(WebSession.user_id == student.id))
        )
        assert left == set(ids[1:])  # the oldest is gone, the newest is not

    def test_signing_out_drops_the_row(self, web: TestClient, db_session: Session) -> None:
        student = make_student(db_session)
        sign_in(web, db_session, student)
        web.post("/files/signout")

        assert db_session.scalar(
            select(WebSession).where(WebSession.user_id == student.id)
        ) is None


class TestTheTree:
    def test_every_page_renders(self, web: TestClient, db_session: Session) -> None:
        """A template that raises is a 500 the student finds first."""
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)
        subject_id = made.material.subject_id
        term_id = made.term.id

        for page in (
            "/files", "/files/misc", "/files/deadlines", "/files/search?q=unit",
            f"/files/t/{term_id}", f"/files/t/{term_id}/admin", f"/files/t/{term_id}/papers",
            "/files/terms", "/files/account", "/files/reminders",
            f"/files/s/{subject_id}", f"/files/s/{subject_id}/material",
            f"/files/s/{subject_id}/qb", f"/files/s/{subject_id}/info",
            f"/files/r/{made.material.id}",
        ):
            assert web.get(page).status_code == 200, page

    def test_the_root_is_the_public_site_not_the_drive(self, web: TestClient) -> None:
        """One origin, two audiences: marketing at /, the signed-in drive at
        /files. The links the assistant has already sent point at /files and at
        /f/<token>, so neither may move."""
        assert web.get("/").status_code == 200
        assert "Forward it once" in web.get("/").text

    def test_the_shelves_are_always_all_three(
        self, web: TestClient, db_session: Session
    ) -> None:
        """A tree whose shape depends on what is in it cannot be learned."""
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)

        page = web.get(f"/files/s/{made.material.subject_id}").text
        # escape(): Jinja autoescapes, and one shelf label contains an ampersand.
        for label in categories.LABELS.values():
            assert escape(label) in page

    def test_an_unshelved_file_shows_on_the_default_shelf(
        self, web: TestClient, db_session: Session
    ) -> None:
        """NULL is not a fourth folder. Everything filed before shelves
        existed would otherwise be invisible while still being counted."""
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)

        page = web.get(f"/files/s/{made.material.subject_id}/material").text
        assert "filed before shelves existed" in page

    def test_an_old_pyq_link_opens_the_question_bank(
        self, web: TestClient, db_session: Session
    ) -> None:
        """The shelf was renamed pyq -> qb; links already sent must still land."""
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)
        subject_id = made.qb.subject_id

        old = web.get(f"/files/s/{subject_id}/pyq", follow_redirects=False)
        assert old.status_code == 301
        assert old.headers["location"] == f"/files/s/{subject_id}/qb"
        page = web.get(f"/files/s/{subject_id}/pyq", follow_redirects=True).text
        assert "Question Bank" in page
        assert "2025 paper" in page

    def test_a_row_still_saying_pyq_is_on_the_question_bank(
        self, web: TestClient, db_session: Session
    ) -> None:
        """Before the assistant's migration reaches a database, its rows still say
        pyq. They belong on the Question Bank, not on Material."""
        student = make_student(db_session)
        made = stock(db_session, student)
        subject_id = made.dbms.id
        db_session.add(
            Resource(
                user_id=student.id, subject_id=subject_id, status="ready",
                title="old question bank", body="x", category="pyq", created_at=NOW,
            )
        )
        db_session.commit()
        sign_in(web, db_session, student)

        assert "old question bank" in web.get(f"/files/s/{subject_id}/qb").text
        assert "old question bank" not in web.get(f"/files/s/{subject_id}/material").text
        shelves = LibraryRepository(db_session).shelves(student.id, subject_id)
        assert {shelf.key: shelf.count for shelf in shelves}[categories.QB] == 2

    def test_the_term_drawer_gathers_info_from_every_subject(
        self, web: TestClient, db_session: Session
    ) -> None:
        """A cross-section, not a move: the timetable is filed under OS and
        still on OS's own shelf."""
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)
        term_id = made.term.id

        page = web.get(f"/files/t/{term_id}/admin").text
        assert "exam timetable" in page
        assert "unit 2" not in page

    def test_question_papers_gather_from_every_subject(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)

        page = web.get(f"/files/t/{made.term.id}/papers").text
        assert "2025 paper" in page
        assert "unit 2" not in page
        assert "exam timetable" not in page

    def test_the_home_page_is_the_cupboard(self, web: TestClient, db_session: Session) -> None:
        """Every compartment is a door, and the waiting strip shows only when something waits."""
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)

        page = web.get("/files").text
        for door in (
            f"/files/t/{made.term.id}", "/files/deadlines", "/files/reminders",
            "/files/terms", "/files/account",
        ):
            assert f'href="{door}"' in page, door
        assert "waiting for a subject" in page

    def test_the_account_page_shows_only_the_last_four_digits(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        sign_in(web, db_session, student)

        page = web.get("/files/account").text
        assert student.ph_no[-4:] in page
        assert student.ph_no not in page

    def test_reminders_list_the_students_own_and_never_account_notices(
        self, web: TestClient, db_session: Session
    ) -> None:
        """Chat's rule: a payment-failure notice carries a template and is not theirs."""
        student = make_student(db_session)
        sign_in(web, db_session, student)
        soon = datetime.now(tz=UTC) + timedelta(days=2)
        for body, template, status in (
            ("DBMS quiz", None, "pending"),
            ("your payment failed", "payment_failed", "pending"),
            ("already sent", None, "fired"),
        ):
            db_session.add(
                Reminder(user_id=student.id, fire_at=soon, body=body, status=status,
                         template=template, created_at=NOW)
            )
        db_session.commit()

        page = web.get("/files/reminders").text
        assert "DBMS quiz" in page
        assert "your payment failed" not in page
        assert "already sent" not in page

    def test_unfiled_files_have_a_drawer(self, web: TestClient, db_session: Session) -> None:
        student = make_student(db_session)
        stock(db_session, student)
        sign_in(web, db_session, student)

        assert "a bare scan" in web.get("/files/misc").text

    def test_a_note_is_shown_not_downloaded(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)

        response = web.get(f"/files/r/{made.material.id}")
        assert "text/html" in response.headers["content-type"]
        assert "notes" in response.text

    def test_a_file_comes_back_as_its_bytes(
        self, web: TestClient, db_session: Session, store: MemoryStore
    ) -> None:
        student = make_student(db_session)
        term = Term(user_id=student.id, sequence_no=5, is_active=True, created_at=NOW)
        db_session.add(term)
        db_session.flush()
        subject = Subject(user_id=student.id, term_id=term.id, name="DBMS", created_at=NOW)
        db_session.add(subject)
        db_session.flush()
        store.put("u/1/scan.pdf", b"%PDF-1.7 real bytes")
        resource = Resource(
            user_id=student.id, subject_id=subject.id, status="ready", title="unit 2",
            filename="unit2.pdf", storage_ref="u/1/scan.pdf", mime_type="application/pdf",
            created_at=NOW,
        )
        db_session.add(resource)
        db_session.commit()
        sign_in(web, db_session, student)

        response = web.get(f"/files/r/{resource.id}")
        assert response.content == b"%PDF-1.7 real bytes"
        assert "unit2.pdf" in response.headers["content-disposition"]

    def test_a_missing_object_does_not_500(
        self, web: TestClient, db_session: Session
    ) -> None:
        """The row outlives the object, and the page has to survive that."""
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)

        response = web.get(f"/files/r/{made.unfiled.id}")
        assert response.status_code == 200
        assert "wouldn" in response.text


class TestDeadlines:
    def test_tomorrow_is_not_today(self, web: TestClient, db_session: Session) -> None:
        """Calendar days, not a truncated timedelta. Something due at 9am
        tomorrow is 23 hours away, and timedelta.days calls that 0."""
        from shelf.library import IST

        student = make_student(db_session)
        now = datetime.now(tz=UTC)
        tomorrow = (now.astimezone(IST) + timedelta(days=1)).replace(
            hour=9, minute=0, second=0, microsecond=0
        )
        db_session.add(
            Deadline(
                user_id=student.id, due_at=tomorrow.astimezone(UTC),
                title="assignment 3", created_at=now,
            )
        )
        db_session.commit()
        sign_in(web, db_session, student)

        assert "tomorrow" in web.get("/files/deadlines").text


class TestSomeoneElsesFiles:
    @pytest.mark.parametrize("path", ["/files/r/{resource}", "/files/s/{subject}"])
    def test_another_students_rows_are_not_found(
        self, web: TestClient, db_session: Session, path: str
    ) -> None:
        """Ids come out of a URL, which is to say out of a stranger's hands."""
        mine = make_student(db_session)
        theirs = make_student(db_session, "919000000002")
        made = stock(db_session, theirs)
        sign_in(web, db_session, mine)

        response = web.get(
            path.format(resource=made.material.id, subject=made.material.subject_id)
        )
        assert "Not found" in response.text
        assert "unit 2" not in response.text

    def test_search_never_crosses_students(
        self, web: TestClient, db_session: Session
    ) -> None:
        mine = make_student(db_session)
        theirs = make_student(db_session, "919000000004")
        stock(db_session, theirs)
        sign_in(web, db_session, mine)

        assert "2025 paper" not in web.get("/files/search?q=paper").text

    def test_a_two_letter_code_matches_whole_words_only(
        self, web: TestClient, db_session: Session
    ) -> None:
        """Students type subject codes: "os" is OS, never the "os" inside another word."""
        student = make_student(db_session)
        made = stock(db_session, student)
        for title, filename in (
            ("OS Unit 2 Notes", None),
            (None, "OS_Unit3.pdf"),
            ("College prospectus", None),
        ):
            db_session.add(
                Resource(
                    user_id=student.id, subject_id=made.dbms.id, status="ready",
                    title=title, filename=filename, created_at=NOW,
                )
            )
        db_session.commit()
        sign_in(web, db_session, student)

        page = web.get("/files/search?q=os").text
        assert "OS Unit 2 Notes" in page
        assert "OS_Unit3.pdf" in page
        assert "prospectus" not in page
        assert "OS Unit 2 Notes" not in web.get("/files/search?q=o").text


class TestThePublicSite:
    """The pages a student sees before they are a student.

    UI only so far: nothing here charges anybody or writes a users row, so
    what these pin down is that the flow renders and that its order holds.
    Verification comes before payment because the one state that must never
    happen is a payment taken against a number we cannot reach -- the
    assistant's whole response to an unknown number is silence, so that
    failure is invisible from every other direction.
    """

    def test_a_signed_out_visitor_is_offered_google_and_not_a_payment(
        self, web: TestClient
    ) -> None:
        """Rewritten 2026-10-31 with the Google sign-in flow.

        It used to assert the landing page asked for a phone number before
        showing a price. The number is still proved before anybody is charged
        -- that property now lives on /buy and is pinned there -- but the first
        step is Google, so this page no longer has the field.
        """
        page = web.get("/").text

        assert "/auth/google" in page
        assert 'id="phone"' not in page

    def test_the_verify_page_carries_the_code_into_the_deep_link(
        self, web: TestClient, monkeypatch: pytest.MonkeyPatch, google: FakeGoogle) -> None:
        """The student presses send, nothing more. A code they have to retype
        into WhatsApp is a code most of them will mistype."""
        sign_in_with_google(web, google)
        monkeypatch.setattr(settings, "whatsapp_display_number", "919380651594")
        page = web.post("/verify", data={"phone": "9876543210"}).text

        assert "wa.me/919380651594?text=" in page
        assert "98765 43210" in page  # their number, read back the way they say it

    def test_no_configured_number_still_renders_a_usable_page(
        self, web: TestClient, monkeypatch: pytest.MonkeyPatch, google: FakeGoogle) -> None:
        """A dead deep link is worse than none: the fallback tells them what to
        send and to whom."""
        sign_in_with_google(web, google)
        monkeypatch.setattr(settings, "whatsapp_display_number", "")
        page = web.post("/verify", data={"phone": "9876543210"}).text

        assert "wa.me" not in page
        assert "send exactly" in page

    def test_done_promises_nothing_it_cannot_keep(self, web: TestClient) -> None:
        """Access is granted by the payment webhook, not by this page loading.
        The two are seconds apart and occasionally are not."""
        page = web.get("/done").text
        assert "Setting up your number" in page
        assert "Payment received" in page


class TestTheSignupHandshake:
    """Claiming a number, and the gate that keeps an unproved one out.

    The property the whole path exists for: a payment is never taken against a
    number we cannot reach. The assistant answers an unknown number with
    silence, so that failure is invisible from every direction.

    Redemption itself is the assistant's half and is tested there -- what these
    pin down is that this service writes a claim and nothing more, and that
    nothing unverified gets past the gate.
    """

    def test_submitting_a_number_claims_a_code(
        self, web: TestClient, db_session: Session, google: FakeGoogle) -> None:
        sign_in_with_google(web, google)
        from shelf.models import SignupCode

        page = web.post("/verify", data={"phone": "98765 43210"}).text
        row = db_session.scalar(select(SignupCode).where(SignupCode.ph_no == "919876543210"))

        assert row is not None
        assert row.verified_at is None  # a claim, never a credential
        assert row.code in page

    def test_a_number_we_could_never_reach_is_refused_before_payment(
        self, web: TestClient, db_session: Session, google: FakeGoogle) -> None:
        sign_in_with_google(web, google)
        from shelf.models import SignupCode
        from shelf.phone import InvalidPhoneNumber, normalise

        try:
            normalise("12345")
        except InvalidPhoneNumber as refused:
            expected = str(refused)

        page = web.post("/verify", data={"phone": "12345"}).text

        # The exact refusal, shown to the student rather than swallowed. A
        # number we cannot reach is one we must not take money for.
        assert expected in page
        assert db_session.scalar(select(SignupCode)) is None

    def test_an_existing_customer_is_not_charged_twice(
        self, web: TestClient, db_session: Session, google: FakeGoogle) -> None:
        """"Nothing happened" is how a paying student decides it is broken."""
        sign_in_with_google(web, google)
        make_student(db_session, "919876543210")
        page = web.post("/verify", data={"phone": "9876543210"}).text

        assert "already has a subscription" in page

    def test_the_state_endpoint_answers_by_code_not_by_number(
        self, web: TestClient, db_session: Session, google: FakeGoogle) -> None:
        """Polling must reveal nothing the caller did not already hold. By
        number, this would be a way to ask whether a stranger is signing up."""
        sign_in_with_google(web, google)
        from shelf.models import SignupCode

        web.post("/verify", data={"phone": "9876543210"})
        row = db_session.scalar(select(SignupCode))
        assert row is not None

        assert web.get(f"/verify/{row.code}/state").json() == {"state": "waiting"}
        assert web.get("/verify/NOTACODE/state").json() == {"state": "expired"}

    def test_a_verified_code_reads_as_verified(
        self, web: TestClient, db_session: Session, google: FakeGoogle) -> None:
        sign_in_with_google(web, google)
        from shelf.models import SignupCode

        web.post("/verify", data={"phone": "9876543210"})
        row = db_session.scalar(select(SignupCode))
        assert row is not None
        row.verified_at = datetime.now(tz=UTC)  # what the assistant does
        db_session.commit()

        assert web.get(f"/verify/{row.code}/state").json() == {"state": "verified"}

    def test_checkout_refuses_an_unverified_code(
        self, web: TestClient, db_session: Session, google: FakeGoogle) -> None:
        """The gate. Nothing unverified reaches a payment provider, so
        everything the webhook later sees is verified by construction."""
        sign_in_with_google(web, google)
        from shelf.models import SignupCode

        web.post("/verify", data={"phone": "9876543210"})
        row = db_session.scalar(select(SignupCode))
        assert row is not None

        assert "could not confirm" in web.get(f"/checkout?code={row.code}").text
        assert "could not confirm" in web.get("/checkout").text

    def test_checkout_admits_a_verified_one(
        self, web: TestClient, db_session: Session, google: FakeGoogle) -> None:
        sign_in_with_google(web, google)
        from shelf.models import SignupCode

        web.post("/verify", data={"phone": "9876543210"})
        row = db_session.scalar(select(SignupCode))
        assert row is not None
        row.verified_at = datetime.now(tz=UTC)
        db_session.commit()

        page = web.get(f"/checkout?code={row.code}").text
        assert "Number verified" in page
        assert "Nothing has been charged" in page
