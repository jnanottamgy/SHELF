"""Signing up: the number, the code, and who a number turns out to belong to.

The product rule underneath all of it is one sentence: **nobody is charged against a number
they have not proved.** The assistant answers an unknown number with silence, so a payment
taken against a mistyped number is invisible from every direction -- no bounce, no error,
nothing until the student gives up. These pin the checks that make that state unreachable
rather than merely alertable. Paying itself is ``test_checkout.py``.
"""

from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from shelf import throttle, visitor
from shelf.config import settings
from shelf.google import FakeGoogle
from shelf.models import SignupCode
from tests.conftest import make_student, sign_in, sign_in_with_google

MINE = "google-sub-1"
THEIRS = "google-sub-2"
NUMBER = "9876543210"
NORMALISED = "919876543210"


def _claim(web: TestClient, db: Session, number: str = NUMBER) -> SignupCode:
    response = web.post("/verify", data={"phone": number})
    assert response.headers.get("location") == "/verify", response.text[:300]
    row: SignupCode | None = db.scalar(
        select(SignupCode).order_by(SignupCode.created_at.desc()).limit(1)
    )
    assert row is not None
    return row


def _prove(db: Session, row: SignupCode) -> None:
    """Stand in for the assistant, the only thing that can mark a code proved."""
    now = datetime.now(tz=UTC)
    row.verified_at, row.expires_at = now, now + timedelta(minutes=30)
    db.commit()


class TestGettingToTheNumberStep:
    def test_buying_requires_signing_in_first(self, web: TestClient) -> None:
        response = web.get("/buy")

        assert response.status_code == 303
        assert response.headers["location"] == "/auth/google"

    def test_claiming_a_number_requires_signing_in_first(self, web: TestClient) -> None:
        response = web.post("/verify", data={"phone": NUMBER})

        assert response.status_code == 303
        assert response.headers["location"] == "/auth/google"

    def test_a_signed_in_visitor_gets_the_number_form(
        self, web: TestClient, google: FakeGoogle
    ) -> None:
        sign_in_with_google(web, google)

        assert 'id="phone"' in web.get("/buy").text

    @pytest.mark.parametrize("typed", ["+91 98765 43210", "+91-98765-43210", "098765 43210"])
    def test_the_box_is_long_enough_for_the_ways_a_number_is_typed(
        self, web: TestClient, google: FakeGoogle, db_session: Session, typed: str
    ) -> None:
        """At 13 characters "+91 98765 43210" lost its end and left a different, valid
        number, and the page then waited for a stranger to send the code."""
        sign_in_with_google(web, google)
        page = web.get("/buy").text
        limit = int(page.split('maxlength="')[1].split('"')[0])

        assert _claim(web, db_session, typed[:limit]).ph_no == NORMALISED

    def test_somebody_who_has_it_already_is_not_asked_for_a_number(
        self, web: TestClient, google: FakeGoogle, db_session: Session
    ) -> None:
        make_student(db_session, NORMALISED, google_sub=MINE, subscription_id="sub_1")
        sign_in_with_google(web, google, sub=MINE)

        assert web.get("/buy").headers["location"] == "/auth/google"  # and so to /files


class TestTheCode:
    def test_refreshing_the_page_shows_the_same_code(
        self, web: TestClient, google: FakeGoogle, db_session: Session
    ) -> None:
        """It used to be the answer to a form, so a refresh claimed another code and the
        one already sent from WhatsApp proved nothing."""
        sign_in_with_google(web, google)
        row = _claim(web, db_session)

        assert row.code in web.get("/verify").text
        assert row.code in web.get("/verify").text
        assert len(list(db_session.scalars(select(SignupCode.code)))) == 1

    def test_the_claim_carries_whose_account_it_is_and_only_masked(
        self, web: TestClient, google: FakeGoogle, db_session: Session
    ) -> None:
        """The assistant says it back, so somebody talked into sending the code notices."""
        sign_in_with_google(web, google, email="asha@gmail.com")

        assert _claim(web, db_session).google_hint == "a•••@gmail.com"

    def test_a_proved_number_goes_straight_on(
        self, web: TestClient, google: FakeGoogle, db_session: Session
    ) -> None:
        """Closing the tab, or the phone dropping the page, must not cost the proof."""
        sign_in_with_google(web, google)
        _prove(db_session, _claim(web, db_session))

        assert web.get("/verify").headers["location"] == "/checkout"
        assert web.get("/buy").headers["location"] == "/checkout"
        assert 'id="phone"' in web.get("/buy?change=1").text  # unless they ask to change it

    def test_a_code_that_ran_out_starts_again_and_says_why(
        self, web: TestClient, google: FakeGoogle, db_session: Session
    ) -> None:
        sign_in_with_google(web, google)
        row = _claim(web, db_session)
        row.expires_at = datetime.now(tz=UTC) - timedelta(seconds=1)
        db_session.commit()

        response = web.get("/verify")

        assert response.headers["location"] == "/buy?again=code"
        assert "That code has run out" in web.get("/buy?again=code").text

    def test_words_from_the_address_never_reach_the_page(
        self, web: TestClient, google: FakeGoogle
    ) -> None:
        sign_in_with_google(web, google)

        assert "pay here" not in web.get("/buy?again=pay+here").text


class TestTheCodeIsBoundToTheBrowser:
    def test_checkout_refuses_a_browser_that_did_not_claim_it(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """The polling endpoint is public by design -- it is keyed by the code,
        so anyone holding one can watch it. *Spending* it has to stay with the
        browser that started the claim, or seeing a code over a shoulder is
        enough to buy a subscription against somebody else's number.
        """
        sign_in_with_google(web, google)
        row = _claim(web, db_session)
        _prove(db_session, row)
        web.cookies.clear()
        sign_in_with_google(web, google, sub=THEIRS, email="other@gmail.com")

        response = web.get(f"/checkout?code={row.code}")

        assert response.headers["location"] == "/buy?again=number"

    def test_a_second_person_at_the_same_browser_starts_from_nothing(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        sign_in_with_google(web, google, sub=MINE)
        _prove(db_session, _claim(web, db_session))
        sign_in_with_google(web, google, sub=THEIRS, email="other@gmail.com")

        assert web.get("/checkout").headers["location"] == "/buy?again=number"

    def test_checkout_admits_the_browser_that_claimed_it(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        sign_in_with_google(web, google)
        _prove(db_session, _claim(web, db_session))

        assert "Number checked" in web.get("/checkout").text
        assert "Number checked" in web.get("/checkout").text  # and again on a refresh

    def test_checkout_still_refuses_an_unproved_code(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """Binding is an extra lock, not a replacement for the proof itself."""
        sign_in_with_google(web, google)
        _claim(web, db_session)

        assert web.get("/checkout").headers["location"] == "/buy?again=number"

    def test_stop_in_the_chat_takes_the_proof_away(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """The assistant deletes the row. Nothing here may go on trusting its own cookie."""
        sign_in_with_google(web, google)
        _prove(db_session, _claim(web, db_session))
        assert "Number checked" in web.get("/checkout").text

        db_session.execute(delete(SignupCode).where(SignupCode.ph_no == NORMALISED))
        db_session.commit()

        assert web.get("/checkout").headers["location"] == "/buy?again=number"
        agreed = web.post("/checkout", data={"agree": "yes"})
        assert agreed.headers["location"] == "/buy?again=number"

    def test_checkout_requires_signing_in(self, web: TestClient) -> None:
        response = web.get("/checkout")

        assert response.status_code == 303
        assert response.headers["location"] == "/auth/google"


class TestWhoTheNumberBelongsTo:
    def test_the_number_step_never_says_whether_a_number_is_a_customer(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """Otherwise anybody with a Google account can ask that about any phone in India."""
        make_student(db_session, NORMALISED, google_sub=THEIRS, email="asha@gmail.com")
        sign_in_with_google(web, google, sub=MINE)

        known = web.post("/verify", data={"phone": NUMBER})
        page = web.get("/verify").text
        unknown = web.post("/verify", data={"phone": "9123456789"})

        assert known.status_code == unknown.status_code == 303
        assert known.headers["location"] == unknown.headers["location"] == "/verify"
        assert "gmail.com" not in page and "already has" not in page

    def test_a_proved_number_on_another_google_account_routes_to_a_human(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """Masked, not hidden: enough for the right person to recognise their
        own address, not enough for the wrong person to learn a new one."""
        make_student(db_session, NORMALISED, google_sub=THEIRS, email="asha@gmail.com")
        sign_in_with_google(web, google, sub=MINE)
        _prove(db_session, _claim(web, db_session))

        page = web.get("/checkout").text

        assert "a•••@gmail.com" in page and "asha@gmail.com" not in page
        assert "will sort it out" in page

    def test_an_older_customer_with_no_google_account_is_not_a_conflict(
        self, web: TestClient, db_session: Session, google: FakeGoogle,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """Every row predating Google sign-in has google_sub NULL.

        Treating NULL as "somebody else's" would tell those students their own
        number belongs to a stranger, and offer them no way out.
        """
        monkeypatch.setattr(settings, "whatsapp_display_number", "919380651594")
        make_student(db_session, NORMALISED, subscription_id="sub_1")
        sign_in_with_google(web, google, sub=MINE)
        _prove(db_session, _claim(web, db_session))

        page = web.get("/checkout").text

        assert "another account" not in page
        assert "already has SHELF" in page and "Send “my files”" in page

    def test_a_google_account_on_another_number_is_never_sold_a_second_shelf(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """The website matches on the Google account, so the new row could never be opened."""
        make_student(db_session, "919123456789", google_sub=MINE, subscription_id="sub_1")
        sign_in_with_google(web, google, sub=MINE)
        web.get("/buy?change=1")
        _prove(db_session, _claim(web, db_session))

        page = web.get("/checkout").text

        assert "You already have SHELF" in page and "6789" in page
        assert "Changed your number?" in page and "9123456789" not in page


class TestSlowingPeopleDown:
    def test_a_whole_hostel_can_sign_up_from_one_wifi(
        self, web: TestClient, google: FakeGoogle, db_session: Session
    ) -> None:
        """The ninth student on the same address used to be told to wait."""
        for n in range(20):
            sign_in_with_google(web, google, sub=f"student-{n}", email=f"s{n}@gmail.com")
            _claim(web, db_session, f"98765432{n:02d}")

    def test_one_account_cannot_walk_a_block_of_numbers(
        self, web: TestClient, google: FakeGoogle
    ) -> None:
        sign_in_with_google(web, google)
        answers = [
            web.post("/verify", data={"phone": f"98765432{n:02d}"}).status_code
            for n in range(throttle.claims._limit + 1)
        ]

        assert answers[:-1] == [303] * throttle.claims._limit
        assert answers[-1] == 200  # the page that says to wait

    def test_one_number_cannot_be_claimed_over_and_over(
        self, web: TestClient, google: FakeGoogle
    ) -> None:
        for n in range(throttle.claims._limit):
            sign_in_with_google(web, google, sub=f"s-{n}", email=f"s{n}@gmail.com")
            web.post("/verify", data={"phone": NUMBER})
        sign_in_with_google(web, google, sub="one-more", email="x@gmail.com")

        assert "a lot of attempts" in web.post("/verify", data={"phone": NUMBER}).text


class TestInsideAnotherApp:
    INSTAGRAM = (
        "Mozilla/5.0 (Linux; Android 15; Pixel 8 Build/AP4A; wv) AppleWebKit/537.36 "
        "Chrome/140.0 Mobile Safari/537.36 Instagram 370.0.0 Android"
    )
    CHROME = (
        "Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 Chrome/140.0 Mobile Safari/537.36"
    )

    def test_google_is_not_opened_where_it_will_refuse(self, web: TestClient) -> None:
        response = web.get("/auth/google", headers={"user-agent": self.INSTAGRAM})

        assert response.status_code == 200
        assert "from inside Instagram" in response.text
        assert "intent://" in response.text and "Copy the link" in response.text

    def test_it_is_a_hint_and_never_a_wall(self, web: TestClient) -> None:
        response = web.get("/auth/google?anyway=1", headers={"user-agent": self.INSTAGRAM})

        assert response.status_code == 303

    def test_an_ordinary_browser_goes_straight_to_google(self, web: TestClient) -> None:
        assert web.get("/auth/google", headers={"user-agent": self.CHROME}).status_code == 303


class TestTheButtonFollowsWhoIsLooking:
    """The front page said "Buy now" to people who had already paid."""

    def test_a_student_with_a_live_session(self, web: TestClient, db_session: Session) -> None:
        student = make_student(db_session, NORMALISED)
        sign_in(web, db_session, student)

        for path in ("/", "/terms", "/contact"):
            page = web.get(path).text
            assert 'href="/files">Open my shelf' in page
            assert "Buy now" not in page

    def test_a_student_signed_in_with_google_only(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        sign_in_with_google(web, google, sub=MINE)
        make_student(db_session, NORMALISED, google_sub=MINE)

        page = web.get("/").text

        assert "Open my shelf" in page and "Buy now" not in page

    def test_a_student_whose_plan_ended(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        over = datetime.now(tz=UTC) - timedelta(days=settings.grace_days + 5)
        make_student(db_session, NORMALISED, google_sub=MINE, paid_until=over)
        sign_in_with_google(web, google, sub=MINE)

        page = web.get("/").text

        assert 'href="/renew"' in page and "Buy now" not in page

    def test_somebody_who_has_only_signed_in(self, web: TestClient, google: FakeGoogle) -> None:
        sign_in_with_google(web, google)

        assert "Buy now, ₹89 a month" in web.get("/").text

    def test_a_policy_page_survives_the_database_being_down(
        self, web: TestClient, google: FakeGoogle, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sqlalchemy.exc import OperationalError

        from shelf import checkout

        sign_in_with_google(web, google)

        def down(*_: object) -> None:
            raise OperationalError("select", {}, Exception("gone"))

        monkeypatch.setattr(checkout, "account_of", down)

        assert web.get("/privacy").status_code == 200


class TestRememberingAVerifiedNumber:
    def test_a_finished_verification_is_offered_back(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        sign_in_with_google(web, google)
        row = _claim(web, db_session)
        _prove(db_session, row)
        web.get("/checkout")
        row.expires_at = datetime.now(tz=UTC) - timedelta(seconds=1)  # they come back later
        db_session.commit()

        page = web.get("/buy").text

        # The marker is the offer, not the digits: "98765 43210" is also the
        # form's placeholder, present either way, so asserting the digits
        # passed while proving nothing.
        assert "Yes, use this number" in page

    def test_an_abandoned_verification_is_not_remembered(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """A half-typed number is not a fact about anybody."""
        sign_in_with_google(web, google)
        _claim(web, db_session)
        web.get("/checkout")  # refused: not proved

        assert "Yes, use this number" not in web.get("/buy").text

    def test_the_memory_expires(self, web: TestClient) -> None:
        """Checked directly: driving the clock forward through the routes
        would mean faking time inside the app rather than at the boundary."""

        class _Req:
            session: dict[str, object] = {}

        stale = datetime.now(tz=UTC) - timedelta(days=settings.verified_phone_days + 1)
        request = _Req()
        visitor.remember_verified_phone(request, NORMALISED, stale)  # type: ignore[arg-type]

        assert visitor.verified_phone(request, datetime.now(tz=UTC)) is None  # type: ignore[arg-type]
