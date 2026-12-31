"""Spending a login link, and keeping the session it becomes revocable.

**SHELF does not issue links.** The assistant does, in reply to a student
asking for one in the chat that already proves they hold the phone. This
service only ever *spends* a link and manages what it becomes. That split is
the security property, not an accident of layering: the only process that can
create a credential here is the one that can already verify identity, and this
one -- the one exposed to the open internet -- cannot mint anything.

Both services write ``web_sessions``, with disjoint operations: the assistant
inserts unopened links, SHELF activates, touches and deletes. Same shape of
coupling as the payment site writing ``users``, and for the same reason -- the
table is the contract.

Opening a link **rotates** it: the row the token named is deleted and a fresh
one with a new secret is written in its place. That is what makes the link
single-use, and it is why there is no table recording spent tokens -- the id
that travelled through WhatsApp simply stops existing. A chat message is
forever, so the link inside it must not be.

Sessions are rows rather than signed tokens because access has to be
withdrawable: a lapse, a device eviction or a DPDP erasure must take effect on
the next request, not when a token happens to expire.
"""

import logging
import re
import secrets
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from shelf.config import settings
from shelf.models import User, WebSession

logger = logging.getLogger(__name__)

#: Cookie holding an activated session id. HttpOnly, so script cannot read it.
COOKIE = "aa_session"

#: Where a sign-in may land besides the front of the library, by word. A closed list of
#: literals and never an address out of the URL: an open redirect on a sign-in route is
#: how a phishing page borrows a domain. The assistant sends ``?to=cancel``.
LANDINGS = {"cancel": "/files/account/cancel", "renew": "/renew"}


#: "s12": the subject a reply was about. Digits only, so it can name one of our pages and
#: nothing else, and that page still checks the subject is theirs.
_SUBJECT = re.compile(r"s([0-9]{1,18})")


def landing(word: str) -> str:
    """The page for that word. Anything else is the front of the library."""
    subject = _SUBJECT.fullmatch(word)
    if subject is not None:
        return f"/files/s/{int(subject.group(1))}"
    return LANDINGS.get(word, "/files")


#: Must match the assistant's token width, since it mints the links this spends.
_TOKEN_BYTES = 32


def _new_id() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


def activate(
    db: Session, token: str, now: datetime, *, replacing: str | None = None
) -> str | None:
    """Spend a link and return the session id to put in the cookie.

    None when the token is unknown, already spent, or too old -- deliberately
    one answer for all three, because distinguishing them tells a guesser which
    half of their guess was right.

    ``replacing`` is the session this browser held until now. It goes, because the
    new cookie overwrites it: left behind, one phone that opens two links is both of
    a student's two browsers, and the laptop is the one signed out.
    """
    row = db.get(WebSession, token)
    if row is None or row.activated_at is not None:
        return None

    if row.created_at + timedelta(minutes=settings.web_link_minutes) <= now:
        # Expired links are removed rather than left to accumulate; nothing
        # else ever sweeps them, and they are the one row here with no owner
        # watching over it.
        db.delete(row)
        logger.info("web login link had expired", extra={"user_id": row.user_id})
        return None

    user_id = row.user_id
    db.delete(row)
    sign_out(db, replacing)
    db.flush()  # the rotation is a delete and an insert, in that order
    return sign_in(db, user_id, now)


def reopens(db: Session, session_id: str | None, token: str, now: datetime) -> bool:
    """Whether a dead link was tapped in a browser that is already signed in.

    They scrolled up the chat and tapped the link that let them in last time. "Expired"
    is true of the link and no answer to them: their files are one redirect away.

    A spent link no longer says whose it was, because its row is gone, so being signed in
    is all there is to ask. One that merely ran out does say, and somebody else's does not
    open this student's files in front of them.
    """
    here = _live(db, session_id, now)
    link = db.get(WebSession, token)
    return here is not None and (link is None or link.user_id == here.user_id)


def sign_in(db: Session, user_id: int, now: datetime) -> str:
    """Open a signed-in session for a student whose identity is already settled.

    Two callers, two different proofs, one session: ``activate`` has just spent
    a link the assistant minted, and the Google callback has just verified an
    ID token naming a ``users`` row. Neither proof is stronger for being newer,
    so what they produce must be identical -- the device cap in particular,
    which is only a cap if every door counts against it.
    """
    session_id = _new_id()
    db.add(
        WebSession(
            id=session_id, user_id=user_id, created_at=now, last_seen_at=now, activated_at=now
        )
    )
    db.flush()
    _enforce_device_cap(db, user_id, keep=session_id)
    logger.info("browser signed in", extra={"user_id": user_id})
    return session_id


def _enforce_device_cap(db: Session, user_id: int, *, keep: str) -> None:
    """Keep the newest ``web_devices`` browsers; evict by least recently seen.

    Evicting rather than refusing is the deliberate half. A student who has
    just replaced their phone is exactly the person who hits the cap, and
    telling them to sign out on a device they no longer own is not an answer
    they can act on.
    """
    signed_in = list(
        db.scalars(
            select(WebSession)
            .where(WebSession.user_id == user_id, WebSession.activated_at.is_not(None))
            .order_by(WebSession.last_seen_at.desc(), WebSession.activated_at.desc())
        )
    )
    for row in signed_in[settings.web_devices :]:
        if row.id == keep:
            continue
        db.delete(row)
        logger.info("evicted the least recently used browser", extra={"user_id": user_id})


def _live(db: Session, session_id: str | None, now: datetime) -> WebSession | None:
    """The row behind a cookie: opened, and used within the idle limit."""
    if not session_id:
        return None

    row = db.get(WebSession, session_id)
    if row is None or row.activated_at is None:
        return None

    if row.last_seen_at + timedelta(days=settings.web_session_days) <= now:
        db.delete(row)
        return None
    return row


def _served(user: User, now: datetime) -> bool:
    return user.is_entitled(now) or user.is_in_grace(now, timedelta(days=settings.grace_days))


def resolve(db: Session, session_id: str | None, now: datetime) -> User | None:
    """Turn a cookie into the student, or into nothing.

    Every gate is re-checked on every request -- the session exists, it has not
    gone idle, and the subscription still entitles them. That is the point of
    keeping sessions in the database: a student who lapses at noon loses the
    website at noon, not whenever a token they already hold runs out.

    Grace counts, exactly as it does in chat. Somebody whose renewal is a day
    late is still being answered by the assistant, and locking them out of
    their own files meanwhile would be an inconsistency they would reasonably
    read as broken. ``grace_days`` must therefore match the assistant's.
    """
    row = _live(db, session_id, now)
    user = db.get(User, row.user_id) if row else None
    if row is None or user is None or not _served(user, now):
        return None

    row.last_seen_at = now
    return user


def is_open(db: Session, session_id: str | None, now: datetime) -> bool:
    """``resolve``'s answer without counting as a visit: for a button, never for a gate."""
    row = _live(db, session_id, now)
    user = db.get(User, row.user_id) if row else None
    return user is not None and _served(user, now)


def lapsed(db: Session, session_id: str | None, now: datetime) -> User | None:
    """The student ``resolve`` turned away only because their subscription is over.

    We know who they are, so they can be told what happened instead of being asked to
    sign in again, which would not help them. The visit does not count as one: nothing
    here keeps the session alive.
    """
    row = _live(db, session_id, now)
    user = db.get(User, row.user_id) if row else None
    return user if user is not None and not _served(user, now) else None


def sign_out(db: Session, session_id: str | None) -> None:
    """Drop this browser's row. Idempotent -- an unknown id is already signed out."""
    if not session_id:
        return
    row = db.get(WebSession, session_id)
    if row is not None:
        db.delete(row)
