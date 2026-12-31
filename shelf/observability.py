"""Error tracking, configured so it cannot undo the logging convention.

The same rules as the assistant's ``app/observability.py``, for the same reason: a bug that
hits a few students is a line in a log nobody is reading, and this is what makes somebody
read it. An error-level log line reaches it, and so does anything a page raises.

**What needed care is what it sends.** Sentry's useful defaults are the wrong ones here:

* ``include_local_variables`` attaches every local in every frame of a traceback. Here
  those are the student's row, their number, the names of their files and the session id.
* ``send_default_pii`` adds headers and cookies, and the cookie *is* the credential.
* The address of the request comes with every event, and under ``/f/`` the address is a
  login link. A search is in the query string.

All of that is off, and then ``_scrub`` builds what leaves out of a short list of what may:
the kind of error, where in our code it happened, and the ids our own log lines already
hold. A list of what is allowed rather than of what is not, so that a new version of the
SDK cannot add to it.

An empty DSN is a no-op, so dev and tests run with no account and no network.
"""

import logging
from typing import TYPE_CHECKING, Any

from shelf.config import settings

if TYPE_CHECKING:  # the SDK's own Event type, only needed for the signature
    from sentry_sdk.types import Event

logger = logging.getLogger(__name__)

#: Everything that goes as it is. Each is about our code or our server, never a visitor.
_AS_IT_IS = (
    "event_id", "timestamp", "level", "logger", "platform", "environment", "release",
    "server_name", "modules", "sdk", "extra",
)
_FRAME = (
    "filename", "abs_path", "module", "function", "lineno", "pre_context", "context_line",
    "post_context", "in_app",
)


def _only(source: dict[str, Any], names: tuple[str, ...]) -> dict[str, Any]:
    return {name: source[name] for name in names if name in source}


def _scrub(event: "Event", _hint: dict[str, Any]) -> "Event":
    """Last gate before an event leaves the process."""
    came: dict[str, Any] = event  # type: ignore[assignment]
    leaves = _only(came, _AS_IT_IS)

    exceptions = [
        {
            # Not "value", the message: a failed query or a refused form quotes what it was given.
            **_only(raised, ("type", "module", "mechanism")),
            "stacktrace": {
                "frames": [
                    _only(frame, _FRAME)
                    for frame in (raised.get("stacktrace") or {}).get("frames", [])
                ]
            },
        }
        for raised in (came.get("exception") or {}).get("values", [])
    ]
    if exceptions:
        leaves["exception"] = {"values": exceptions}

    if said := (came.get("logentry") or {}).get("message"):
        leaves["logentry"] = {"message": said}  # before anything was filled into it

    # "/f/{token}" says where; "/f/<the token itself>" is what it is before a route matches.
    if (came.get("transaction_info") or {}).get("source") == "route":
        leaves["transaction"] = came.get("transaction")
    return leaves  # type: ignore[return-value]


def configure_error_tracking() -> None:
    """Start Sentry if a DSN is set. Safe to call when it is not."""
    if not settings.sentry_dsn:
        if settings.is_prod:
            # Not fatal: a site that cannot report errors still opens files, and refusing
            # to start would be the worse outage. Loud, because nothing else will say it.
            logger.warning(
                "SENTRY_DSN is empty; an error on a page will be logged and never reported, "
                "so a bug that hits a few students stays invisible"
            )
        return

    import sentry_sdk

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.app_env,
        release=settings.release or None,
        # None of these three may be turned on without deciding, in writing, that another
        # company may hold what students save. The privacy page says it does not.
        send_default_pii=False,
        include_local_variables=False,
        max_request_body_size="never",
        # Errors and nothing else: no timings, no visit counts, and no header of theirs on
        # the calls we make to Google and Razorpay.
        traces_sample_rate=0.0,
        auto_session_tracking=False,
        trace_propagation_targets=[],
        before_send=_scrub,
    )
    logger.info("error tracking on")
