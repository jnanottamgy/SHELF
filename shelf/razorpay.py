"""The Razorpay edge, and the only thing SHELF says through it is "stop".

SHELF cannot grant access: only the assistant's payment webhook writes ``users``.
Holding these keys does not change that, and cancelling takes nothing away either --
so the worst this module can do to a student is stop charging them.

Same shape as the other edges here: a ``Protocol``, the real client, a stand-in that
needs no account, and a ``Depends`` wrapper.
"""

import logging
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


class RazorpayClient(Protocol):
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


class FakeRazorpay:
    """Dev and tests. Refuses what the real one is documented to refuse.

    ``state`` is what Razorpay would say about any subscription it is asked about.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[str, bool]] = []
        self.state = "active"
        self.cycle_is_running = True
        self.down = False

    def cancel(self, subscription_id: str, *, at_cycle_end: bool) -> None:
        self.calls.append((subscription_id, at_cycle_end))
        if self.down:
            raise RazorpayError("down")
        if self.state in {"cancelled", "completed", "expired"}:
            raise Refused("not cancellable in this status")
        if at_cycle_end:
            if not self.cycle_is_running:
                raise Refused("no billing cycle is going on")
            return  # and it goes on saying "active" until the cycle ends
        self.state = "cancelled"

    def status(self, subscription_id: str) -> str:
        if self.down:
            raise RazorpayError("down")
        return self.state


def get_razorpay() -> RazorpayClient | None:
    """The client, or None when this site cannot cancel anything.

    None and never the stand-in in production: a pretend cancellation is a student who
    stops watching their bank statement while the payments carry on. The page sends
    them to the support address instead.
    """
    if settings.razorpay_key_id and settings.razorpay_key_secret:
        return HttpRazorpay()
    if settings.is_prod:
        return None
    logger.warning("razorpay is not configured; using the stand-in")
    return FakeRazorpay()


RazorpayDep = Annotated[RazorpayClient | None, Depends(get_razorpay)]
