"""The SHELF service.

Its own process and its own repository, separate from the assistant for one
reason: the assistant must run **exactly one instance**, because its debounce
timers live in memory and a second instance would answer every student twice.
Nothing a browser talks to should inherit that constraint. SHELF holds no
in-process state at all -- sessions are rows -- so it scales out and restarts
freely.

The policy pages live here too -- terms, privacy, refunds, cancellation and
contact. They belong wherever a customer and a payment aggregator will look
for them, which is the public site, and ``shelf/legal.py`` refuses to start a
production process while any of them would render a bracket instead of a name.

What it does not own is the schema. Migrations run in the Academic Assistant
repository and nowhere else; two services racing ``alembic upgrade head``
against one database is how a half-applied schema happens.
"""

import logging

from fastapi import FastAPI, Response
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.middleware.sessions import SessionMiddleware

from shelf import legal, preflight
from shelf.assets import STATIC, BrandStatic
from shelf.auth import router as auth_router
from shelf.config import settings
from shelf.db import DbSession
from shelf.fair_play import router as fair_play_router
from shelf.headers import SecurityHeaders
from shelf.logging_config import configure_logging
from shelf.models import Base
from shelf.observability import configure_error_tracking
from shelf.router import (
    NotSignedIn,
    SubscriptionEnded,
    broken,
    entry,
    not_signed_in,
    subscription_ended,
)
from shelf.router import router as files_router
from shelf.site import not_found
from shelf.site import router as site_router

configure_logging()
# Before the app exists: it hooks into the framework as the app is built.
configure_error_tracking()


def _refuse_unless_ready() -> None:
    """Stop here if this is production and a policy page would name nobody, or a cookie would
    be signed with the placeholder below. Both lists together: a deploy costs minutes, and
    finding the second after fixing the first costs another.
    """
    reasons = []
    for check in (legal.check, preflight.check):
        try:
            check()
        except (legal.IncompletePolicies, preflight.Misconfigured) as refused:
            reasons.append(str(refused))
    if reasons:
        raise SystemExit("\n\n".join(reasons))


_refuse_unless_ready()

logger = logging.getLogger(__name__)

app = FastAPI(title="SHELF", docs_url=None, redoc_url=None)

# The pre-payment identity: who Google says a visitor is and which number they
# proved, signed rather than stored. Nothing in it is a permission -- every
# entitlement is still read from `users` on the request that needs it -- so the
# worst a forged cookie buys is a pitch page. See shelf/visitor.py.
#
# samesite=lax rather than strict is load-bearing, not a default left alone:
# Google's callback is a top-level cross-site GET, and a strict cookie is not
# sent on it, so the state we are about to compare against would be missing
# from every single sign-in.
app.add_middleware(
    SessionMiddleware,
    secret_key=preflight.session_secret(),
    session_cookie="shelf_visitor",
    max_age=settings.verified_phone_days * 86400,
    same_site="lax",
    https_only=settings.app_env == "prod",
)
# Added last, so it is outermost and sees every response the others made.
app.add_middleware(SecurityHeaders)

# The brand's fonts, icons and pictures. Mounted rather than inlined: a data URI
# is paid for on every page load, and these are cached for a year instead.
app.mount("/static", BrandStatic(directory=str(STATIC)), name="static")


@app.get("/favicon.ico", include_in_schema=False)
def favicon() -> FileResponse:
    """Browsers ask for this one by name, whatever the page says."""
    return FileResponse(STATIC / "brand" / "favicon.ico", media_type="image/x-icon")


app.include_router(auth_router)
app.include_router(site_router)
app.include_router(fair_play_router)
app.include_router(files_router)
app.include_router(entry)
app.add_exception_handler(NotSignedIn, not_signed_in)
app.add_exception_handler(SubscriptionEnded, subscription_ended)
app.add_exception_handler(404, not_found)
app.add_exception_handler(Exception, broken)
logger.info("shelf starting")


@app.get("/health")
def health() -> dict[str, str]:
    """Cheap by design: no database, so a monitor can hit it constantly."""
    return {"status": "ok"}


@app.get("/health/db")
def health_db(db: DbSession, response: Response) -> dict[str, str]:
    """The one that proves the database: every table a page reads, with the columns this
    version expects, through the login it really has. An update is kept or undone on this
    answer. "Connected" alone was true while every page failed for want of rights."""
    try:
        for mapper in Base.registry.mappers:
            db.execute(select(mapper.class_).limit(0))
    except SQLAlchemyError as error:
        # Not raised: this is asked twice a minute, and error tracking would fill with it.
        logger.warning("the database cannot be read", extra={"kind": type(error).__name__})
        response.status_code = 503
        return {"status": "unavailable"}
    return {"status": "ok", "db": "connected"}
