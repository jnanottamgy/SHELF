"""Who may pay, for which number, and from when. The part of buying that is decisions.

**SHELF still grants nothing.** It creates the subscription and hands the student to
Razorpay. Access is ``users.paid_until``, which only the assistant's payment webhook
writes, from Razorpay's own dates -- so nothing here, and nothing a browser sends here,
can give anybody a day they did not pay for.

**Decided from the database every time.** The page was drawn minutes ago, in another tab
perhaps, and every answer here can have changed since: the number may have been claimed by
someone else, or already paid for.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from shelf import cancellation, legal
from shelf.config import settings
from shelf.models import User
from shelf.razorpay import Plan, RazorpayClient, RazorpayError, Refused
from shelf.visitor import Visitor

logger = logging.getLogger(__name__)

#: Less than this left of a paid month is not worth making somebody wait for.
_WORTH_WAITING = timedelta(days=1)
#: An abandoned payment page cannot be paid from weeks later.
_PAY_WITHIN = timedelta(days=1)


@dataclass(frozen=True)
class Standing:
    """Whether this Google account may buy for this number, and why not when it may not.

    ``theirs``  the number is another Google account's.
    ``moved``   this Google account already has SHELF, on a different number.
    ``paid``    it is theirs and paid up: nothing to buy.
    ``go``      go ahead; ``starts`` is when the first ₹89 is due, None for today.
    """

    kind: Literal["theirs", "moved", "paid", "go"]
    owner: User | None = None
    starts: datetime | None = None


def owner_of(db: Session, phone: str) -> User | None:
    return db.scalar(select(User).where(User.ph_no == phone))


def account_of(db: Session, caller: Visitor) -> User | None:
    """The student this Google account is, paid up or not."""
    return db.scalar(select(User).where(User.google_sub == caller.sub))


def standing(db: Session, caller: Visitor, phone: str, now: datetime) -> Standing:
    owner = owner_of(db, phone)
    # Matched on google_sub: the email is display text and a student can change it. A row
    # with none is a customer from before Google sign-in, not somebody else's: they have
    # just proved the number, and paying joins this account to it.
    if owner is not None and owner.google_sub not in (None, caller.sub):
        return Standing("theirs", owner)

    account = account_of(db, caller)
    if account is not None and account.ph_no != phone:
        # Paying would make a second row this account can never sign in to.
        return Standing("moved", account)

    if owner is None or not owner.is_entitled(now):
        return Standing("go", owner)
    if owner.subscription_id is not None and cancellation.find(db, owner) is None:
        return Standing("paid", owner)
    # Cancelled, or let in by hand, with time left: the new one starts when that ends.
    left = owner.paid_until - now
    return Standing("go", owner, owner.paid_until if left > _WORTH_WAITING else None)


#: The plan as Razorpay has it, looked up once. A plan's price can never be changed there.
_plans: dict[str, Plan] = {}


def _check_the_price(razorpay: RazorpayClient) -> None:
    """Refuse to sell at a price the page did not show."""
    plan_id = settings.razorpay_plan_id
    plan = _plans.get(plan_id) or razorpay.plan(plan_id)
    if plan != Plan(amount=settings.price_paise, currency="INR", period="monthly", interval=1):
        raise RazorpayError(f"plan {plan_id} is not {settings.price_paise} paise a month")
    _plans[plan_id] = plan


def _is_over(razorpay: RazorpayClient, subscription_id: str) -> bool:
    try:
        return razorpay.status(subscription_id) in cancellation.ENDED
    except Refused:
        return True  # Razorpay has no such subscription, so it cannot charge anybody


def start(
    db: Session,
    razorpay: RazorpayClient,
    caller: Visitor,
    phone: str,
    where: Standing,
    now: datetime,
) -> str:
    """Create the subscription they will approve, and return its id. Commits.

    Any older one of theirs that could still take money is ended first. Razorpay goes on
    retrying a failed payment for days, and a student who pays again meanwhile must not be
    charged twice for one month.
    """
    old = where.owner
    db.commit()  # the next lines wait on another company; hold no connection
    _check_the_price(razorpay)
    if old is not None and old.subscription_id is not None and where.starts is None:
        if not _is_over(razorpay, old.subscription_id):
            razorpay.cancel(old.subscription_id, at_cycle_end=False)
            logger.info("ended an old subscription before a new one", extra={"user_id": old.id})
        cancellation.record(db, old, now)
        db.commit()

    return razorpay.create(
        plan_id=settings.razorpay_plan_id,
        months=settings.subscription_months,
        starts=where.starts,
        pay_by=now + _PAY_WITHIN,
        notes={
            # What the assistant's webhook reads. ph_no is who gets the access.
            "ph_no": phone,
            "email": caller.email,
            "google_sub": caller.sub,
            # The tick on the page, kept with the payment because nothing about a visitor
            # is stored here before they pay. The webhook copies both onto their row.
            "consented_at": now.astimezone(UTC).isoformat(timespec="seconds"),
            "policy": legal.details().effective_date,
        },
    )


def has_access(db: Session, caller: Visitor, now: datetime) -> bool:
    """Has the payment reached the assistant's side yet? The only question /done asks."""
    student = account_of(db, caller)
    return student is not None and student.is_entitled(now)
