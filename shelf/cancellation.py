"""Stopping a subscription: from the account page, and nowhere else.

**What cancelling is.** Telling Razorpay to take no more money, and nothing more. Access
is ``users.paid_until``, which this service cannot write, so a student who cancels today
keeps exactly the period they paid for whatever Razorpay's own status says meanwhile.

**Never say "cancelled" unless Razorpay did.** A student who believes it stops watching
their bank statement. So the row is written after the yes, and every way of not knowing
-- a timeout, a refusal nobody can explain -- is something the student is told.

**We keep the record because Razorpay does not give it back.** A subscription cancelled
at the end of its cycle still reads ``active`` until then, and no documented field says it
is going to end. Without a row, a student who came back to check would be offered the
button again and conclude that it had not worked.
"""

import logging
from datetime import datetime

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from shelf.models import Cancellation, User
from shelf.razorpay import RazorpayClient, RazorpayError, Refused

logger = logging.getLogger(__name__)

#: Nothing is ever charged again in these. ``halted`` is not one of them: Razorpay has
#: stopped retrying, but a new card brings the subscription back to life.
ENDED = frozenset({"cancelled", "completed", "expired"})


def find(db: Session, student: User) -> Cancellation | None:
    """The record for the subscription they have *now*. An older one does not count."""
    if student.subscription_id is None:
        return None
    return db.get(Cancellation, student.subscription_id)


def stop(razorpay: RazorpayClient, subscription_id: str) -> None:
    """Return only when Razorpay will take no more money. Raises otherwise.

    At the end of the cycle first, because they have paid for it. Razorpay refuses that
    in a series' last month and when no cycle is running, and its own advice is then to
    cancel outright. That costs the student nothing here: see the note on access above.

    Refused both ways usually means somebody got there first -- the student in another
    tab, us by hand, the end of the series -- so the last word is what it says it is.
    """
    for at_cycle_end in (True, False):
        try:
            razorpay.cancel(subscription_id, at_cycle_end=at_cycle_end)
        except Refused:
            continue
        return
    status = razorpay.status(subscription_id)
    if status not in ENDED:
        raise RazorpayError(f"refused to cancel {subscription_id}, which is {status or 'unknown'}")


def record(db: Session, student: User, now: datetime) -> None:
    """Write it down. Caller commits. A second press finds the row and changes nothing."""
    db.execute(
        insert(Cancellation)
        .values(subscription_id=student.subscription_id, user_id=student.id, cancelled_at=now)
        .on_conflict_do_nothing(index_elements=["subscription_id"])
    )
    logger.info("subscription cancelled", extra={"user_id": student.id})
