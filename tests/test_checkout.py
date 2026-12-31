"""Paying: what is asked, what Razorpay is told, and what the page may claim.

SHELF grants nothing. Access is written by the assistant's payment webhook from Razorpay's
own dates, so what matters here is everything around it: nobody is charged without having
agreed, nobody is charged twice for one month, nobody sees a price they are not charged,
and no page says "you're in" before the assistant will actually answer them.
"""

import hashlib
import hmac
import html
import json
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from shelf.config import settings
from shelf.google import FakeGoogle
from shelf.models import Cancellation, SignupCode, User
from shelf.razorpay import FakeRazorpay, HttpRazorpay, Plan, RazorpayError, really_paid
from tests.conftest import make_student, sign_in_with_google

MINE = "google-sub-1"
NUMBER = "919876543210"
AGREE = {"agree": "yes"}
RENEW = {"agree": "yes", "renew": "1"}


@pytest.fixture(autouse=True)
def shop(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "razorpay_plan_id", "plan_shelf")
    monkeypatch.setattr(settings, "policy_effective_date", "2027-01-15")
    monkeypatch.setattr(settings, "support_email", "help@shelf.example")


@pytest.fixture
def proved(web: TestClient, google: FakeGoogle, db_session: Session) -> TestClient:
    """A visitor who has signed in and proved their number, with nothing paid."""
    sign_in_with_google(web, google, sub=MINE, email="asha@gmail.com")
    web.post("/verify", data={"phone": "98765 43210"})
    row = db_session.scalar(select(SignupCode))
    assert row is not None
    now = datetime.now(tz=UTC)
    row.verified_at, row.expires_at = now, now + timedelta(minutes=30)
    db_session.commit()
    return web


def _only(razorpay: FakeRazorpay) -> dict[str, Any]:
    [made] = razorpay.created.values()
    return made


def _pay(web: TestClient, subscription_id: str) -> httpx.Response:
    """What Checkout.js hands back. With no merchant account in dev, unsigned is accepted."""
    response: httpx.Response = web.post("/checkout/paid", data={
        "razorpay_payment_id": "pay_1", "razorpay_subscription_id": subscription_id,
        "razorpay_signature": "x",
    })
    return response


class TestAgreeing:
    def test_the_page_says_who_how_much_and_when(self, proved: TestClient) -> None:
        page = proved.get("/checkout").text

        assert "+91 98765 43210" in page and "asha@gmail.com" in page
        assert "₹89" in page and "First payment today" in page
        assert "18 or older" in page and "every month" in page and "WhatsApp" in page

    def test_the_box_starts_empty(self, proved: TestClient) -> None:
        """A box ticked for them is not consent."""
        box = proved.get("/checkout").text.split('name="agree"')[1].split(">")[0]

        assert "checked" not in box

    def test_without_the_tick_nothing_is_made(
        self, proved: TestClient, razorpay: FakeRazorpay
    ) -> None:
        page = proved.post("/checkout", data={}).text

        assert "Tick the box" in page
        assert razorpay.created == {}


class TestWhatRazorpayIsTold:
    def test_everything_the_webhook_needs_travels_with_the_payment(
        self, proved: TestClient, razorpay: FakeRazorpay
    ) -> None:
        response = proved.post("/checkout", data=AGREE)

        assert response.headers["location"] == "/checkout/pay"
        made = _only(razorpay)
        assert made["plan_id"] == "plan_shelf" and made["months"] == 12
        assert made["starts"] is None
        notes = made["notes"]
        assert (notes["ph_no"], notes["email"], notes["google_sub"]) == (
            NUMBER, "asha@gmail.com", MINE,
        )
        agreed = datetime.fromisoformat(notes["consented_at"])
        assert abs(datetime.now(tz=UTC) - agreed) < timedelta(minutes=1)
        assert notes["policy"] == "2027-01-15"

    def test_nothing_is_written_about_somebody_who_has_not_paid(
        self, proved: TestClient, db_session: Session
    ) -> None:
        proved.post("/checkout", data=AGREE)

        assert db_session.scalar(select(User)) is None

    def test_a_price_the_page_did_not_show_is_never_sold(
        self, proved: TestClient, razorpay: FakeRazorpay
    ) -> None:
        razorpay.sells = Plan(amount=9900, currency="INR", period="monthly", interval=1)

        page = proved.post("/checkout", data=AGREE).text

        assert "Nothing was charged" in page
        assert razorpay.created == {}

    def test_razorpay_being_down_is_said_and_keeps_their_place(
        self, proved: TestClient, razorpay: FakeRazorpay
    ) -> None:
        razorpay.down = True
        page = proved.post("/checkout", data=AGREE).text
        assert "Nothing was charged" in page and 'name="agree"' in page

        razorpay.down = False
        assert proved.post("/checkout", data=AGREE).headers["location"] == "/checkout/pay"

    def test_production_without_a_merchant_account_never_pretends(
        self, proved: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from shelf.main import app
        from shelf.razorpay import get_razorpay

        app.dependency_overrides[get_razorpay] = lambda: None

        page = html.unescape(proved.post("/checkout", data=AGREE).text)

        assert "can't take payments right now" in page and "help@shelf.example" in page


class TestNeverTwice:
    def test_pressing_again_pays_for_the_same_subscription(
        self, proved: TestClient, razorpay: FakeRazorpay
    ) -> None:
        for _ in range(3):
            proved.post("/checkout", data=AGREE)

        assert len(razorpay.created) == 1

    def test_one_already_paid_in_another_tab_goes_to_the_thank_you_page(
        self, proved: TestClient, razorpay: FakeRazorpay
    ) -> None:
        proved.post("/checkout", data=AGREE)
        [subscription_id] = razorpay.created
        razorpay.states[subscription_id] = "active"

        assert proved.post("/checkout", data=AGREE).headers["location"] == "/done"
        assert len(razorpay.created) == 1

    def test_one_that_expired_is_replaced(
        self, proved: TestClient, razorpay: FakeRazorpay
    ) -> None:
        proved.post("/checkout", data=AGREE)
        [first] = razorpay.created
        razorpay.states[first] = "expired"

        assert proved.post("/checkout", data=AGREE).headers["location"] == "/checkout/pay"
        assert len(razorpay.created) == 2

    def test_somebody_paid_up_is_never_sold_another(
        self, proved: TestClient, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        make_student(db_session, NUMBER, google_sub=MINE, subscription_id="sub_1")

        page = proved.post("/checkout", data=AGREE).text

        assert "already has SHELF" in page
        assert razorpay.created == {}


class TestComingBack:
    def _student(self, db: Session, *, days: float, cancelled: bool = False) -> User:
        student = make_student(
            db, NUMBER, google_sub=MINE, email="asha@gmail.com", subscription_id="sub_old",
            paid_until=datetime.now(tz=UTC) + timedelta(days=days),
        )
        if cancelled:
            db.add(Cancellation(
                subscription_id="sub_old", user_id=student.id,
                cancelled_at=datetime.now(tz=UTC),
            ))
            db.commit()
        return student

    def test_a_lapsed_student_is_told_when_and_can_pay_again(
        self, web: TestClient, google: FakeGoogle, db_session: Session, razorpay: FakeRazorpay
    ) -> None:
        """There was no way back in: the number was "already a subscription", and the bot
        pointed at a page that did not exist."""
        self._student(db_session, days=-30)
        razorpay.state = "halted"
        sign_in_with_google(web, google, sub=MINE)

        page = web.get("/renew").text
        response = web.post("/checkout", data=RENEW)

        assert "Your plan ended on" in page and "still on your shelf" in page
        assert response.headers["location"] == "/checkout/pay"
        assert _only(razorpay)["starts"] is None

    def test_the_failing_one_is_ended_first_so_nobody_pays_twice_for_a_month(
        self, web: TestClient, google: FakeGoogle, db_session: Session, razorpay: FakeRazorpay
    ) -> None:
        """Razorpay goes on retrying for days. Paying again meanwhile must not mean both."""
        self._student(db_session, days=-1)
        razorpay.state = "pending"
        sign_in_with_google(web, google, sub=MINE)

        web.post("/checkout", data=RENEW)

        assert razorpay.calls == [("sub_old", False)]
        assert db_session.get(Cancellation, "sub_old") is not None

    def test_if_the_old_one_cannot_be_ended_nothing_new_is_sold(
        self, web: TestClient, google: FakeGoogle, db_session: Session, razorpay: FakeRazorpay,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        self._student(db_session, days=-1)
        razorpay.state = "pending"
        sign_in_with_google(web, google, sub=MINE)

        def refuses(*_: object, **__: object) -> None:
            raise RazorpayError("timed out")

        monkeypatch.setattr(razorpay, "cancel", refuses)
        page = web.post("/checkout", data=RENEW).text

        assert "Nothing was charged" in page
        assert razorpay.created == {}

    def test_changing_their_mind_after_cancelling_costs_no_days(
        self, web: TestClient, google: FakeGoogle, db_session: Session, razorpay: FakeRazorpay
    ) -> None:
        """They have paid until the end of the month, so the new one starts then."""
        student = self._student(db_session, days=12, cancelled=True)
        sign_in_with_google(web, google, sub=MINE)

        page = web.get("/renew").text
        web.post("/checkout", data=RENEW)

        assert "Keep it going" in page and "First payment on" in page
        assert _only(razorpay)["starts"] == student.paid_until
        assert razorpay.calls == []  # already stopped; nothing to end

    def test_a_student_with_nothing_to_renew_goes_to_their_shelf(
        self, web: TestClient, google: FakeGoogle, db_session: Session
    ) -> None:
        self._student(db_session, days=20)
        sign_in_with_google(web, google, sub=MINE)

        assert web.get("/renew").headers["location"] == "/auth/google"

    def test_a_stranger_asking_to_renew_starts_at_the_beginning(
        self, web: TestClient, google: FakeGoogle, razorpay: FakeRazorpay
    ) -> None:
        sign_in_with_google(web, google, sub="nobody")

        assert web.get("/renew").headers["location"] == "/buy"
        assert web.post("/checkout", data=RENEW).headers["location"] == "/buy?again=number"
        assert razorpay.created == {}

    def test_signed_out_it_comes_back_here_after_google(self, web: TestClient) -> None:
        assert web.get("/renew").headers["location"] == "/auth/google?to=renew"


class TestThePaymentPage:
    def test_it_opens_the_subscription_that_was_made(
        self, proved: TestClient, razorpay: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proved.post("/checkout", data=AGREE)
        [subscription_id] = razorpay.created
        monkeypatch.setattr(settings, "razorpay_key_id", "rzp_live_x")

        page = proved.get("/checkout/pay").text

        assert subscription_id in page and "rzp_live_x" in page
        assert "https://checkout.razorpay.com/v1/checkout.js" in page
        assert "+919876543210" in page  # filled in, so it is not typed again

    def test_the_secret_never_reaches_a_page(
        self, proved: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proved.post("/checkout", data=AGREE)
        monkeypatch.setattr(settings, "razorpay_key_id", "rzp_live_x")
        monkeypatch.setattr(settings, "razorpay_key_secret", "the-secret")

        assert "the-secret" not in proved.get("/checkout/pay").text

    def test_with_nothing_to_pay_for_it_goes_back(self, proved: TestClient) -> None:
        assert proved.get("/checkout/pay").headers["location"] == "/checkout"


class TestAfterPaying:
    def _bought(self, proved: TestClient, razorpay: FakeRazorpay) -> str:
        proved.post("/checkout", data=AGREE)
        [subscription_id] = razorpay.created
        assert _pay(proved, subscription_id).headers["location"] == "/done"
        return subscription_id

    def test_nobody_is_sent_to_whatsapp_before_it_will_answer(
        self, proved: TestClient, razorpay: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """The assistant meets an unknown number with silence, so "say hi" too early read
        as a product that had taken the money and gone quiet."""
        monkeypatch.setattr(settings, "whatsapp_display_number", "919380651594")
        subscription_id = self._bought(proved, razorpay)

        page = proved.get("/done").text

        assert "Payment received. Opening your shelf." in page
        assert '<section id="in" hidden>' in page
        assert "You don't need to pay again" in page and subscription_id in page
        assert proved.get("/done/state").json() == {"ready": False}

    def test_it_says_so_once_the_webhook_has_landed(
        self, proved: TestClient, razorpay: FakeRazorpay, db_session: Session
    ) -> None:
        self._bought(proved, razorpay)
        make_student(db_session, NUMBER, google_sub=MINE)

        assert proved.get("/done/state").json() == {"ready": True}
        assert "You're in." in html.unescape(proved.get("/done").text)

    def test_a_payment_razorpay_did_not_sign_is_not_called_received(
        self, proved: TestClient, razorpay: FakeRazorpay, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        proved.post("/checkout", data=AGREE)
        [subscription_id] = razorpay.created
        monkeypatch.setattr(settings, "razorpay_key_secret", "shh")

        _pay(proved, subscription_id)

        page = proved.get("/done").text
        assert "Payment received" not in page and "We can't see a payment yet" in page

    def test_a_later_start_says_when_the_next_payment_is(
        self, web: TestClient, google: FakeGoogle, db_session: Session, razorpay: FakeRazorpay
    ) -> None:
        TestComingBack()._student(db_session, days=12, cancelled=True)
        sign_in_with_google(web, google, sub=MINE)
        web.post("/checkout", data=RENEW)
        assert "We can't see a payment yet" in web.get("/done").text  # not paid yet

        [subscription_id] = razorpay.created
        _pay(web, subscription_id)

        assert "You're set." in html.unescape(web.get("/done").text)

    def test_the_state_is_about_the_caller_and_nobody_else(
        self, web: TestClient, db_session: Session
    ) -> None:
        make_student(db_session, NUMBER, google_sub=MINE)

        assert web.get("/done/state").json() == {"ready": False}


class TestTheSignature:
    def test_only_razorpays_own_signature_counts(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """payment id, a bar, the subscription id: the order Razorpay's own SDK uses."""
        monkeypatch.setattr(settings, "razorpay_key_secret", "shh")
        good = hmac.new(b"shh", b"pay_1|sub_1", hashlib.sha256).hexdigest()

        assert really_paid("pay_1", "sub_1", good)
        assert not really_paid("pay_1", "sub_2", good)
        assert not really_paid("pay_1", "sub_1", "")

    def test_production_with_no_secret_believes_nobody(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(settings, "app_env", "prod")
        monkeypatch.setattr(settings, "razorpay_key_secret", "")

        assert not really_paid("pay_1", "sub_1", "anything")


class TestOverTheWire:
    """What the real client sends, against a server that is not there."""

    @pytest.fixture(autouse=True)
    def keys(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "razorpay_key_id", "rzp_test_id")
        monkeypatch.setattr(settings, "razorpay_key_secret", "shh")

    def _client(self, seen: list[httpx.Request], answer: dict[str, Any]) -> HttpRazorpay:
        def handle(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return httpx.Response(200, json=answer)

        return HttpRazorpay(transport=httpx.MockTransport(handle))

    def test_a_subscription_is_made_from_documented_fields_only(self) -> None:
        """Razorpay answers 400 to a field it does not know."""
        seen: list[httpx.Request] = []
        now = datetime(2027, 2, 1, tzinfo=UTC)

        made = self._client(seen, {"id": "sub_new", "status": "created"}).create(
            plan_id="plan_1", months=12, starts=now + timedelta(days=9),
            pay_by=now + timedelta(days=1), notes={"ph_no": NUMBER},
        )

        assert made == "sub_new"
        assert (seen[0].method, seen[0].url.path) == ("POST", "/v1/subscriptions")
        assert json.loads(seen[0].content) == {
            "plan_id": "plan_1", "total_count": 12, "quantity": 1, "customer_notify": 1,
            "expire_by": int((now + timedelta(days=1)).timestamp()),
            "start_at": int((now + timedelta(days=9)).timestamp()),
            "notes": {"ph_no": NUMBER},
        }

    def test_an_answer_with_no_id_is_a_failure_not_a_blank_payment_page(self) -> None:
        now = datetime.now(tz=UTC)
        with pytest.raises(RazorpayError):
            self._client([], {"status": "created"}).create(
                plan_id="p", months=12, starts=None, pay_by=now, notes={}
            )

    def test_the_plan_is_read_the_way_razorpay_nests_it(self) -> None:
        answer = {"id": "plan_1", "period": "monthly", "interval": 1,
                  "item": {"amount": 8900, "currency": "INR"}}

        assert self._client([], answer).plan("plan_1") == Plan(8900, "INR", "monthly", 1)
