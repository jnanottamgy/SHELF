from datetime import datetime

from sqlalchemy import TIMESTAMP, BigInteger, ForeignKey, Identity, Text
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import Mapped, mapped_column

from shelf.models.base import Base

reminder_status = postgresql.ENUM(
    "pending", "fired", "cancelled", "failed", name="reminder_status", create_type=False
)
recurrence_rule = postgresql.ENUM(
    "daily", "weekly", "monthly", name="recurrence_rule", create_type=False
)


class Reminder(Base):
    """A nudge the assistant will send. Read here, only ever set or changed in chat."""

    __tablename__ = "reminders"

    id: Mapped[int] = mapped_column(BigInteger, Identity(always=True), primary_key=True)
    user_id: Mapped[int] = mapped_column(BigInteger, ForeignKey("users.id"), nullable=False)
    fire_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(reminder_status, nullable=False)
    # NULL fires once; otherwise the row rolls forward and stays pending.
    recurrence: Mapped[str | None] = mapped_column(recurrence_rule, nullable=True)
    # Set only on account notices (payment failed), which are not the student's own.
    template: Mapped[str | None] = mapped_column(Text, nullable=True)
    deadline_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("deadlines.id"), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
