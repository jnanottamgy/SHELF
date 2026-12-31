"""Stopping a subscription.

Two ways to get this wrong matter more than the rest. **Saying it is cancelled when it
is not**: the student stops watching their bank statement and the payments carry on. And
**cancelling somebody else's**. Everything else here is a page being clear.
"""

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from shelf import cancellation, preflight, sessions
from shelf import razorpay as edge
from shelf.config import Settings, settings
from shelf.google import FakeGoogle, GoogleIdentity
from shelf.library import IST
from shelf.models import Cancellation, User
from shelf.razorpay import FakeRazorpay, HttpRazorpay, RazorpayError, Refused, get_razorpay
from tests.conftest import issue_link, make_student, sign_in
from tests.test_preflight import FILLED

ACCOUNT = "/files/account"
CANCEL = "/files/account/cancel"
SUB = "sub_MINE"


def _day(moment: datetime) -> str:
    return moment.astimezone(IST).strftime("%d %b %Y")


def _rows(db: Session) -> int:
    return db.scalar(select(func.count()).select_from(Cancellation)) or 0


@pytest.fixture
def student(db_session: Session, web: TestClient) -> User:
    """Signed in, paid up, with a live subscription."""
    student = make_student(db_session, subscription_id=SUB)
    sign_in(web, db_session, student)
    return student


@pytest.fixture(autouse=True)
def support(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "support_email", "help@example.test")


class TestCancelling:
    def test_the_account_page_offers_it(self, web: TestClient, student: User) -> None:
        """On the page they land on when they look for it, not behind an email address."""
        assert f'href="{CANCEL}"' in web.get(ACCOUNT).text

    def test_opening_the_page_cancels_nothing(
        self, web: TestClient, student: User, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        """A GET. Browsers and link previews open pages nobody pressed anything on."""
        page = web.get(CANCEL).text

        assert _day(student.paid_until) in page  # what they keep, before they press
        assert _day(student.paid_until + timedelta(days=90)) in page  # and for how long
        assert razorpay.calls == []
        assert _rows(db_session) == 0

    def test_pressing_it_stops_the_payments_and_keeps_what_was_paid_for(
        self, web: TestClient, student: User, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        paid_until = student.paid_until

        pressed = web.post(CANCEL)

        assert (pressed.status_code, pressed.headers["location"]) == (303, ACCOUNT)
        assert razorpay.calls == [(SUB, True)]  # at the end of the cycle, not now
        page = web.get(ACCOUNT).text
        assert "Your subscription is cancelled" in page
        assert _day(paid_until) in page
        assert f'href="{CANCEL}"' not in page
        db_session.expire_all()
        assert db_session.get(User, student.id).paid_until == paid_until  # type: ignore[union-attr]
        assert web.get("/files").status_code == 200  # still theirs

    def test_a_second_press_is_harmless(
        self, web: TestClient, student: User, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        web.post(CANCEL)
        again = web.post(CANCEL)

        assert again.headers["location"] == ACCOUNT
        assert len(razorpay.calls) == 1
        assert _rows(db_session) == 1

    def test_two_presses_at_once_write_one_row(
        self, student: User, db_session: Session
    ) -> None:
        """Both can get past "is it cancelled already" before either has written."""
        now = datetime.now(tz=UTC)
        cancellation.record(db_session, student, now)
        cancellation.record(db_session, student, now + timedelta(seconds=1))
        db_session.commit()

        assert _rows(db_session) == 1
        row = db_session.get(Cancellation, SUB)
        assert row is not None
        assert row.cancelled_at == now

    def test_opening_the_page_again_goes_back_to_the_account(
        self, web: TestClient, student: User
    ) -> None:
        web.post(CANCEL)
        assert web.get(CANCEL).headers["location"] == ACCOUNT

    def test_subscribing_again_reads_as_subscribed(
        self, web: TestClient, student: User, db_session: Session
    ) -> None:
        """The record is about one subscription. The webhook writes a new id for the next."""
        web.post(CANCEL)
        student.subscription_id = "sub_NEXT"
        db_session.commit()

        page = web.get(ACCOUNT).text
        assert "Your subscription is cancelled" not in page
        assert f'href="{CANCEL}"' in page

    def test_a_student_in_grace_can_still_stop_the_retries(
        self, web: TestClient, db_session: Session, razorpay: FakeRazorpay
    ) -> None:
        """Their card failed and Razorpay is still trying. That is when people want out."""
        ended = datetime.now(tz=UTC) - timedelta(days=1)
        late = make_student(db_session, paid_until=ended, subscription_id=SUB)
        sign_in(web, db_session, late)

        assert _day(ended + timedelta(days=settings.grace_days)) in web.get(CANCEL).text
        web.post(CANCEL)

        page = web.get(ACCOUNT).text
        assert "Your subscription is cancelled" in page
        assert "Payment overdue" not in page  # they have stopped; it is not a debt


class TestWhoseSubscription:
    def test_a_signed_out_press_cancels_nothing(
        self, web: TestClient, db_session: Session, razorpay: FakeRazorpay
    ) -> None:
        make_student(db_session, subscription_id=SUB)

        page = web.post(CANCEL).text

        assert "Sign in to cancel" in page
        assert razorpay.calls == []

    def test_only_your_own_can_be_cancelled(
        self, web: TestClient, student: User, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        """Nothing in the request names a subscription, so there is nothing to change."""
        other = make_student(db_session, "919000000009", subscription_id="sub_THEIRS")

        web.post(
            f"{CANCEL}?subscription_id=sub_THEIRS&user_id={other.id}",
            data={"subscription_id": "sub_THEIRS", "user_id": str(other.id)},
        )

        assert razorpay.calls == [(SUB, True)]
        assert db_session.get(Cancellation, "sub_THEIRS") is None
        row = db_session.get(Cancellation, SUB)
        assert row is not None
        assert row.user_id == student.id

    def test_a_row_with_no_subscription_offers_nothing_to_press(
        self, web: TestClient, db_session: Session, razorpay: FakeRazorpay
    ) -> None:
        """Hand-made rows have none. Only what we can see: never "nothing is charged"."""
        sign_in(web, db_session, make_student(db_session))

        page = web.get(ACCOUNT).text
        assert f'href="{CANCEL}"' not in page
        assert "We can't see one on this account" in page
        assert "help@example.test" in page
        assert web.get(CANCEL).headers["location"] == ACCOUNT
        assert web.post(CANCEL).headers["location"] == ACCOUNT
        assert razorpay.calls == []


class TestWhenRazorpaySaysNo:
    def test_when_it_cannot_be_reached_nothing_is_claimed(
        self, web: TestClient, student: User, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        razorpay.down = True

        page = web.post(CANCEL).text

        assert "That didn't go through" in page or "That didn&#39;t go through" in page
        assert "help@example.test" in page  # a person, for when trying again is not enough
        assert _rows(db_session) == 0
        account = web.get(ACCOUNT).text
        assert "Your subscription is cancelled" not in account
        assert f'href="{CANCEL}"' in account  # and it can be tried again

    def test_trying_again_afterwards_works(
        self, web: TestClient, student: User, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        razorpay.down = True
        web.post(CANCEL)
        razorpay.down = False
        web.post(CANCEL)

        assert _rows(db_session) == 1

    def test_the_last_month_is_cancelled_outright(
        self, web: TestClient, student: User, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        """Razorpay will not set a cancellation for the end of a cycle when there is no
        next one. Outright costs the student nothing: access is our date, not its status."""
        paid_until = student.paid_until
        razorpay.cycle_is_running = False

        web.post(CANCEL)

        assert razorpay.calls == [(SUB, True), (SUB, False)]
        assert _rows(db_session) == 1
        assert _day(paid_until) in web.get(ACCOUNT).text

    @pytest.mark.parametrize("state", ["cancelled", "completed", "expired"])
    def test_one_that_has_already_ended_counts_as_done(
        self, state: str, web: TestClient, student: User, razorpay: FakeRazorpay,
        db_session: Session,
    ) -> None:
        """We did it by hand, or a first try got through and its answer did not."""
        razorpay.state = state

        web.post(CANCEL)

        assert _rows(db_session) == 1

    def test_a_refusal_nobody_can_explain_is_not_a_yes(self, student: User) -> None:
        """``halted`` is the trap: no more retries, but a new card starts it again."""

        class Stubborn(FakeRazorpay):
            def cancel(self, subscription_id: str, *, at_cycle_end: bool) -> None:
                raise Refused("another operation is in progress")

        for state in ("active", "halted", "pending", ""):
            stubborn = Stubborn()
            stubborn.state = state
            with pytest.raises(RazorpayError):
                cancellation.stop(stubborn, SUB)


class TestWithoutTheKeys:
    """A production site nobody has given Razorpay's keys to."""

    @pytest.fixture(autouse=True)
    def no_client(self, web: TestClient) -> None:
        from shelf.main import app

        app.dependency_overrides[get_razorpay] = lambda: None

    def test_the_page_says_how_instead_of_showing_a_dead_button(
        self, web: TestClient, student: User
    ) -> None:
        page = web.get(CANCEL).text
        assert "We cancel this one by hand" in page
        assert "help@example.test" in page
        assert "<button" not in page

    def test_pressing_it_anyway_claims_nothing(
        self, web: TestClient, student: User, db_session: Session
    ) -> None:
        assert "We cancel this one by hand" in web.post(CANCEL).text
        assert _rows(db_session) == 0

    def test_the_stand_in_never_runs_in_production(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """It says yes to everything, which on a real site is a lie about money."""
        monkeypatch.setattr(settings, "razorpay_key_id", "")
        monkeypatch.setattr(settings, "app_env", "prod")
        assert get_razorpay() is None

        monkeypatch.setattr(settings, "app_env", "dev")
        assert isinstance(get_razorpay(), FakeRazorpay)

        monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_x")
        monkeypatch.setattr(settings, "razorpay_key_secret", "secret")
        assert isinstance(get_razorpay(), HttpRazorpay)

    def test_production_starts_and_says_so_in_the_log(
        self, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It has to be up before Razorpay approves the account the keys come from."""
        monkeypatch.setattr(preflight.logger.parent, "propagate", True)
        unkeyed = {**FILLED, "app_env": "prod", "razorpay_key_id": "", "razorpay_key_secret": ""}
        config = Settings(**unkeyed)  # type: ignore[arg-type]

        preflight.check(config)

        assert "RAZORPAY_KEY_ID" in caplog.text


class TestGettingThere:
    def test_the_assistants_link_opens_on_the_cancel_page(
        self, web: TestClient, db_session: Session
    ) -> None:
        """"cancel my subscription" in chat sends ``/f/<token>?to=cancel``."""
        student = make_student(db_session, subscription_id=SUB)
        token = issue_link(db_session, student.id, datetime.now(tz=UTC))

        assert web.get(f"/f/{token}?to=cancel").headers["location"] == CANCEL
        assert web.get(CANCEL).status_code == 200

    def test_a_spent_link_says_how_to_get_another_of_the_same_kind(
        self, web: TestClient, db_session: Session
    ) -> None:
        """Told to say "my files", somebody trying to stop paying ends up in their library."""
        cancelling, browsing = (web.get(f"/f/spent{to}").text for to in ("?to=cancel", ""))
        assert "tell the assistant “cancel my subscription”" in cancelling
        assert 'href="/auth/google?to=cancel"' in cancelling
        assert "tell the assistant “my files”" in browsing
        assert 'href="/auth/google"' in browsing

    @pytest.mark.parametrize(
        "word", ["", "other", "https://evil.example", "//evil.example", "/files/terms", "CANCEL"]
    )
    def test_any_other_word_means_the_library(
        self, word: str, web: TestClient, db_session: Session
    ) -> None:
        """A word looked up in a list, never an address. That is what stops this being
        an open redirect."""
        student = make_student(db_session)
        token = issue_link(db_session, student.id, datetime.now(tz=UTC))

        assert web.get(f"/f/{token}", params={"to": word}).headers["location"] == "/files"

    def test_signing_in_with_google_comes_back_to_it(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        make_student(db_session, google_sub="g-1", subscription_id=SUB)
        gate = web.get(CANCEL).text
        assert 'href="/auth/google?to=cancel"' in gate

        assert self._google(web, google, "/auth/google?to=cancel") == CANCEL

    def test_a_later_sign_in_does_not_remember_it(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        """They looked, left, and came back next week for a file."""
        make_student(db_session, google_sub="g-1", subscription_id=SUB)
        web.get("/auth/google?to=cancel")

        assert self._google(web, google, "/auth/google") == "/files"

    def test_google_will_not_carry_an_address(
        self, web: TestClient, db_session: Session, google: FakeGoogle
    ) -> None:
        make_student(db_session, google_sub="g-1")
        assert self._google(web, google, "/auth/google?to=https://evil.example") == "/files"

    @staticmethod
    def _google(web: TestClient, google: FakeGoogle, start: str) -> str:
        google.identity_to_return = GoogleIdentity(
            sub="g-1", email="asha@gmail.com", name="Asha Rao", picture=""
        )
        state = web.get(start).headers["location"].split("state=")[1].split("&")[0]
        done = web.get(f"/auth/google/callback?code=ok&state={state}")
        return str(done.headers["location"])

    @pytest.mark.parametrize(
        ("word", "page"),
        [
            ("s12", "/files/s/12"),  # "12 files in DBMS, see them all here"
            ("s", "/files"),
            ("s12/../../account", "/files"),
            ("s-1", "/files"),
            ("//evil.example", "/files"),
            ("s\u0661", "/files"),  # a digit, but not one of ours
        ],
    )
    def test_a_subject_is_a_direction_and_never_an_address(self, word: str, page: str) -> None:
        assert sessions.landing(word) == page

    def test_every_landing_is_a_page_of_ours(self) -> None:
        """A second slash would be somebody else's site: ``//evil.example``."""
        assert all(re.fullmatch(r"(/[a-z]+)+", page) for page in sessions.LANDINGS.values())


class TestTheRealClient:
    """What goes over the wire, against a server that is not there."""

    @pytest.fixture
    def seen(self) -> list[httpx.Request]:
        return []

    @pytest.fixture
    def answering(
        self, seen: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
    ) -> Callable[[httpx.Response | Exception], HttpRazorpay]:
        monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_id")
        monkeypatch.setattr(settings, "razorpay_key_secret", "shh")

        def build(answer: httpx.Response | Exception) -> HttpRazorpay:
            def handle(request: httpx.Request) -> httpx.Response:
                seen.append(request)
                if isinstance(answer, Exception):
                    raise answer
                return answer

            return HttpRazorpay(httpx.MockTransport(handle))

        return build

    @pytest.mark.parametrize(("at_cycle_end", "sent"), [(True, 1), (False, 0)])
    def test_the_request_is_the_documented_one(
        self, at_cycle_end: bool, sent: int, seen: list[httpx.Request],
        answering: Callable[[httpx.Response | Exception], HttpRazorpay],
    ) -> None:
        client = answering(httpx.Response(200, json={"id": SUB, "status": "active"}))
        client.cancel(SUB, at_cycle_end=at_cycle_end)

        (request,) = seen
        assert request.method == "POST"
        assert str(request.url) == f"{edge.API_BASE}/subscriptions/{SUB}/cancel"
        assert json.loads(request.content) == {"cancel_at_cycle_end": sent}
        assert request.headers["authorization"].startswith("Basic ")

    def test_a_400_is_a_refusal_and_nothing_else_is(
        self, answering: Callable[[httpx.Response | Exception], HttpRazorpay]
    ) -> None:
        """A refusal is what lets ``stop`` try the other way. A server error or a bad key
        must not: we would be cancelling outright because of somebody else's bad day."""
        with pytest.raises(Refused):
            answering(httpx.Response(400, json={"error": {}})).cancel(SUB, at_cycle_end=True)

        for answer in (
            httpx.Response(401, json={}), httpx.Response(429), httpx.Response(500),
            httpx.Response(302, headers={"location": "https://x.example"}),
            httpx.Response(200, text="<html>"), httpx.Response(200, json=[]),
            httpx.ConnectError("no"), httpx.ReadTimeout("slow"),
        ):
            with pytest.raises(RazorpayError) as failed:
                answering(answer).cancel(SUB, at_cycle_end=True)
            assert not isinstance(failed.value, Refused), answer

    def test_a_timeout_does_not_go_on_to_cancel_outright(
        self, seen: list[httpx.Request],
        answering: Callable[[httpx.Response | Exception], HttpRazorpay],
    ) -> None:
        with pytest.raises(RazorpayError):
            cancellation.stop(answering(httpx.ReadTimeout("slow")), SUB)
        assert len(seen) == 1

    def test_the_status_is_read_from_the_subscription(
        self, seen: list[httpx.Request],
        answering: Callable[[httpx.Response | Exception], HttpRazorpay],
    ) -> None:
        client = answering(httpx.Response(200, json={"status": "completed"}))
        assert client.status("sub/../x") == "completed"
        assert "/subscriptions/sub%2F..%2Fx" in str(seen[0].url)  # an id is not a path

    def test_the_error_never_carries_the_key(
        self, answering: Callable[[httpx.Response | Exception], HttpRazorpay]
    ) -> None:
        """Its text goes in the log."""
        with pytest.raises(RazorpayError) as failed:
            answering(httpx.Response(500)).cancel(SUB, at_cycle_end=True)
        assert "shh" not in str(failed.value)
        assert SUB in str(failed.value)
