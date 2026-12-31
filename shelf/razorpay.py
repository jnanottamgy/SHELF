"""The Razorpay edge: start a subscription, stop one, and ask how one is doing.

SHELF cannot grant access: only the assistant's payment webhook writes ``users``, from
Razorpay's own dates. Holding these keys does not change that. A subscription created
here is an offer until the student approves it on Razorpay's own page.

Same shape as the other edges here: a ``Protocol``, the real client, a stand-in that
needs no account, and a ``Depends`` wrapper.
"""

import hashlib
import hmac
import logging
import secrets
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Protocol
from urllib.parse import quote

import httpx
from fastapi import Depends

from shelf.config import settings

logger = logging.getLogger(__name__)

API_BASE = "https://api.razorpay.com/v1"
#: A student is watching a blank tab for this long, so well under what a browser allows.
TIMEOUT_SECONDS = 10.0


class RazorpayError(RuntimeError):
    """We do not know that the payments have stopped. Never show this as success."""


class Refused(RazorpayError):
    """Razorpay read the request and said no: its 400.

    The reasons differ (no cycle running, last cycle, already cancelled, no such
    subscription) and arrive as English sentences, so the caller works out which it was
    by asking again rather than by matching words that can change.
    """


@dataclass(frozen=True)
class Plan:
    """What a plan charges, and how often."""

    amount: int  # paise
    currency: str
    period: str
    interval: int


class RazorpayClient(Protocol):
    def create(
        self,
        *,
        plan_id: str,
        months: int,
        starts: datetime | None,
        pay_by: datetime,
        notes: dict[str, str],
    ) -> str:
        """A subscription waiting for its owner to approve it. Returns its id."""
        ...

    def plan(self, plan_id: str) -> Plan:
        """The plan as Razorpay has it, so a page never shows another price."""
        ...

    def cancel(self, subscription_id: str, *, at_cycle_end: bool) -> None:
        """Stop the subscription now, or when the period already paid for ends."""
        ...

    def status(self, subscription_id: str) -> str:
        """``active``, ``cancelled``, ``halted`` and so on, as Razorpay has it now."""
        ...


class HttpRazorpay:
    """Real calls. Basic auth with the key id and secret."""

    def __init__(self, transport: httpx.BaseTransport | None = None) -> None:
        self._transport = transport

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
        try:
            with httpx.Client(
                transport=self._transport,
                timeout=TIMEOUT_SECONDS,
                auth=(settings.razorpay_key_id, settings.razorpay_key_secret),
            ) as client:
                response = client.request(method, f"{API_BASE}{path}", json=body)
        except httpx.HTTPError as error:
            raise RazorpayError(f"{method} {path} did not complete") from error
        if response.status_code == httpx.codes.BAD_REQUEST:
            raise Refused(f"{method} {path} was refused")
        if not response.is_success:
            raise RazorpayError(f"{method} {path} answered {response.status_code}")
        try:
            parsed = response.json()
        except ValueError as error:
            raise RazorpayError(f"{method} {path} answered something unreadable") from error
        if not isinstance(parsed, dict):
            raise RazorpayError(f"{method} {path} answered something unreadable")
        return parsed

    def cancel(self, subscription_id: str, *, at_cycle_end: bool) -> None:
        self._call(
            "POST",
            f"/subscriptions/{quote(subscription_id, safe='')}/cancel",
            {"cancel_at_cycle_end": 1 if at_cycle_end else 0},
        )

    def status(self, subscription_id: str) -> str:
        found = self._call("GET", f"/subscriptions/{quote(subscription_id, safe='')}")
        return str(found.get("status", ""))

    def create(
        self,
        *,
        plan_id: str,
        months: int,
        starts: datetime | None,
        pay_by: datetime,
        notes: dict[str, str],
    ) -> str:
        # Only documented fields: Razorpay answers 400 to any other.
        body: dict[str, Any] = {
            "plan_id": plan_id,
            "total_count": months,
            "quantity": 1,
            "customer_notify": 1,  # their receipts and the notice before each payment
            "expire_by": int(pay_by.timestamp()),
            "notes": notes,
        }
        if starts is not None:
            body["start_at"] = int(starts.timestamp())
        created = self._call("POST", "/subscriptions", body)
        subscription_id = created.get("id")
        if not isinstance(subscription_id, str) or not subscription_id:
            raise RazorpayError("POST /subscriptions answered no id")
        return subscription_id

    def plan(self, plan_id: str) -> Plan:
        found = self._call("GET", f"/plans/{quote(plan_id, safe='')}")
        item = found.get("item")
        if not isinstance(item, dict):
            raise RazorpayError("GET /plans answered no price")
        return Plan(
            amount=int(item.get("amount") or 0),
            currency=str(item.get("currency", "")),
            period=str(found.get("period", "")),
            interval=int(found.get("interval") or 0),
        )


def really_paid(payment_id: str, subscription_id: str, signature: str) -> bool:
    """Did Razorpay sign this browser's claim to have paid?

    Only for what the page says next. It never grants anything: the webhook does that.
    """
    secret = settings.razorpay_key_secret
    if not secret:
        return not settings.is_prod  # the stand-in signs nothing
    expected = hmac.new(
        secret.encode(), f"{payment_id}|{subscription_id}".encode(), hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature)


class FakeRazorpay:
    """Dev and tests. Refuses what the real one is documented to refuse.

    ``state`` is what Razorpay would say about any subscription it is asked about, apart
    from the ones made here, which start out ``created`` like the real thing.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.created: dict[str, dict[str, Any]] = {}
        self.states: dict[str, str] = {}
        self.sells = Plan(settings.price_paise, "INR", "monthly", 1)
        self.state = "active"
        self.cycle_is_running = True
        self.down = False

    def cancel(self, subscription_id: str, *, at_cycle_end: bool) -> None:
        self.calls.append((subscription_id, at_cycle_end))
        if self.down:
            raise RazorpayError("down")
        if self.status(subscription_id) in {"cancelled", "completed", "expired"}:
            raise Refused("not cancellable in this status")
        if at_cycle_end:
            if not self.cycle_is_running:
                raise Refused("no billing cycle is going on")
            return  # and it goes on saying "active" until the cycle ends
        if subscription_id in self.states:
            self.states[subscription_id] = "cancelled"
        else:
            self.state = "cancelled"

    def status(self, subscription_id: str) -> str:
        if self.down:
            raise RazorpayError("down")
        return self.states.get(subscription_id, self.state)

    def create(
        self,
        *,
        plan_id: str,
        months: int,
        starts: datetime | None,
        pay_by: datetime,
        notes: dict[str, str],
    ) -> str:
        if self.down:
            raise RazorpayError("down")
        subscription_id = f"sub_fake_{secrets.token_hex(6)}"
        self.created[subscription_id] = {
            "plan_id": plan_id, "months": months, "starts": starts, "pay_by": pay_by,
            "notes": notes,
        }
        self.states[subscription_id] = "created"
        return subscription_id

    def plan(self, plan_id: str) -> Plan:
        if self.down:
            raise RazorpayError("down")
        return self.sells


def get_razorpay() -> RazorpayClient | None:
    """The client, or None when this site has no merchant account.

    None and never the stand-in in production: a pretend cancellation is a student who
    stops watching their bank statement while the payments carry on, and a pretend
    checkout is a shelf nobody paid for. The page gives the support address instead.
    """
    if settings.razorpay_key_id and settings.razorpay_key_secret:
        return HttpRazorpay()
    if settings.is_prod:
        return None
    logger.warning("razorpay is not configured; using the stand-in")
    return FakeRazorpay()


RazorpayDep = Annotated[RazorpayClient | None, Depends(get_razorpay)]
