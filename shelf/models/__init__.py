"""A **read-only mirror** of the assistant's tables. Not the source of truth.

The schema is owned by the Academic Assistant repository: it holds the Alembic
chain, and its migrations are the only ones that ever run. Nothing here creates
a table, alters one, or is pointed at by a migration.

That leaves one real risk, and it is the reason this package exists in this
shape rather than as a convenient copy-paste: these classes can fall out of
step with the database, silently, on a deploy nobody thought concerned SHELF.
``tests/test_schema_drift.py`` is the guard -- it reflects the live database
and fails if a column read here has moved. A red build is the whole point; the
alternative is a 500 that only some students see.

Mostly read-only. Besides its own sessions this service writes two tables, and
neither can hand out access: ``signup_codes``, a *claim* rather than a credential
(``shelf/signup.py``), and ``cancellations``, a subscription Razorpay has agreed to
stop (``shelf/cancellation.py``).

Only the tables SHELF touches are mirrored. Adding one means adding the drift
test's coverage with it.
"""

from shelf.models.base import Base
from shelf.models.cancellations import Cancellation
from shelf.models.deadlines import Deadline
from shelf.models.reminders import Reminder
from shelf.models.resources import Resource
from shelf.models.signup_codes import SignupCode
from shelf.models.subjects import Subject
from shelf.models.terms import Term
from shelf.models.user import User
from shelf.models.web_sessions import WebSession

__all__ = [
    "Base",
    "Cancellation",
    "Deadline",
    "Reminder",
    "Resource",
    "SignupCode",
    "Subject",
    "Term",
    "User",
    "WebSession",
]
