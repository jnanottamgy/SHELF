from datetime import datetime

from sqlalchemy import TIMESTAMP, BigInteger, ForeignKey, Text
from sqlalchemy.orm import Mapped, mapped_column

from shelf.models.base import Base


class Cancellation(Base):
    """A subscription a student has stopped, written only after Razorpay agreed.

    One of the two tables this service writes that are not its own sessions. It takes
    nothing away and grants nothing: access is ``users.paid_until``, which SHELF only
    reads. See ``shelf/cancellation.py``.
    """

    __tablename__ = "cancellations"

    # The key, so a second press cannot write a second row, and a student who subscribes
    # again has a new id and reads as not cancelled with nothing to reset.
    subscription_id: Mapped[str] = mapped_column(Text, primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    cancelled_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
