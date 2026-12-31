"""SHELF's routes: a student's own drive, read-only.

Its whole purpose is to answer the retrieval questions that would otherwise be
WhatsApp messages. Every file a student finds here is a turn the assistant did
not have to take, an LLM call not made, and -- from October 2026, when Meta
prices service messages per message -- a charge not incurred. That is why
browsing is worth serving even though the assistant can already find things:
asking costs money and a round trip, looking costs neither.

**Read-only on purpose.** Nothing here files, renames, deletes or uploads. The
product's promise is that talking to it is enough, and a second way to change
the same rows would be a second set of rules about what is allowed -- with the
gates, the tickets and the one-reply invariant all living in the assistant.
SHELF shows; the chat decides. It is also why this service holds no Meta token
and no LLM key: a process that cannot reach them cannot leak them.

**One exception, and it is about money rather than files.** Cancelling happens here
and never in chat, because a misread message must not be able to end a subscription.
"""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Request
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from shelf import cancellation, categories, download, sessions
from shelf.assets import asset
from shelf.config import settings
from shelf.db import DbSession
from shelf.filters import in_india, label, linked
from shelf.headers import dress
from shelf.library import IST, LibraryRepository, Matches
from shelf.models import User
from shelf.razorpay import RazorpayDep, RazorpayError
from shelf.storage import OutOfRange, StorageError, StoreDep

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/files", tags=["files"])
# A second router, off the /files prefix, so the link the assistant sends is as
# short as it can be -- it is read off a phone screen and sometimes retyped.
entry = APIRouter(tags=["files"])

templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals["asset"] = asset
templates.env.filters["label"] = label
templates.env.filters["linked"] = linked
templates.env.filters["in_india"] = in_india
# Search results mix shelves, so each row is coloured by its own.
templates.env.filters["shelf_of"] = categories.normalise

#: Files in "Just landed" before it stops being a summary.
LANDED = 5
#: "Due this week" means due within this many calendar days, today included.
WEEK = 7
#: Results one search returns. Higher than the bot's ten: a page can show a list
#: without the length itself being the problem.
SEARCH_LIMIT = 60


class NotSignedIn(Exception):
    """Raised by the dependency; the app turns it into the sign-in page."""


class SubscriptionEnded(Exception):
    """Signed in, and past grace. The app turns it into a page about renewing."""

    def __init__(self, paid_until: datetime) -> None:
        super().__init__("subscription ended")
        self.paid_until = paid_until


def current_student(request: Request, db: DbSession) -> User:
    """Resolve the cookie on **every** request, and re-check entitlement there.

    Doing this per request rather than once at sign-in is the entire reason
    sessions are rows. A student whose subscription ends at noon loses the
    website at noon; with a signed token they would keep it until the token
    felt like expiring, and the row saying they had lapsed would sit there
    being ignored.
    """
    now = datetime.now(tz=UTC)
    cookie = request.cookies.get(sessions.COOKIE)
    student = sessions.resolve(db, cookie, now)
    ended = sessions.lapsed(db, cookie, now) if student is None else None
    # last_seen_at moved, and the device cap is ordered by it. An idle session went.
    db.commit()
    if ended is not None:
        raise SubscriptionEnded(ended.paid_until)
    if student is None:
        raise NotSignedIn
    return student


Student = Annotated[User, Depends(current_student)]


def _page(request: Request, name: str, **context: object) -> HTMLResponse:
    return templates.TemplateResponse(request=request, name=name, context=context)


def _gate(
    request: Request,
    headline: str,
    message: str,
    *actions: tuple[str, str] | None,
    hint: str = "",
    small: tuple[str, ...] = (),
    scene: str = "filed",
) -> HTMLResponse:
    """A page for when there is nothing to show: what happened, and what to do about it.

    ``actions`` are (words, address), the likeliest first. ``None`` is one that cannot be
    offered here, so a caller can list what it would like and not check.
    """
    return _page(
        request,
        "gate.html",
        headline=headline,
        message=message,
        hint=hint,
        actions=[action for action in actions if action],
        small=small,
        scene=scene,
    )


def _on_whatsapp(words: str, says: str = "") -> tuple[str, str] | None:
    """A way to the assistant, with what to say already typed."""
    if not settings.whatsapp_chat_url:
        return None
    return words, settings.whatsapp_chat_url + (f"?text={quote(says)}" if says else "")


def _with_google(to: str = "") -> tuple[str, str]:
    return "Continue with Google", "/auth/google" + (f"?to={to}" if to else "")


# --- getting in ----------------------------------------------------------------


@entry.head("/f/{token}")
def peek() -> Response:
    """Something looking at the address without opening it: a link preview, a virus scanner.

    Answered without reading the token, so it costs the student nothing and tells whoever
    asked nothing.
    """
    return HTMLResponse()


@entry.get("/f/{token}", response_class=HTMLResponse)
def enter(request: Request, token: str, db: DbSession, to: str = "") -> Response:
    """Spend the one-time link and hand the browser a cookie.

    The redirect matters as much as the cookie: it gets the token out of the
    address bar, so it is not sitting in history, in a screenshot, or in the
    referrer of the next request.

    ``to`` is a word the assistant adds when it knows what the student is here for. See
    ``sessions.LANDINGS``.
    """
    now = datetime.now(tz=UTC)
    cookie = request.cookies.get(sessions.COOKIE)
    already_in = sessions.reopens(db, cookie, token, now)
    session_id = sessions.activate(db, token, now, replacing=cookie)
    if session_id is None:
        db.commit()  # an expired link deletes itself; keep that
        if already_in:
            return RedirectResponse(url=sessions.landing(to), status_code=303)
        says = "cancel my subscription" if to == "cancel" else "my files"
        return _gate(
            request,
            "That link has expired",
            "Login links last a few minutes and work once, so an old message in your chat "
            "can never be a spare key.",
            _with_google(to if to in sessions.LANDINGS else ""),
            _on_whatsapp("Get a new link on WhatsApp", says),
            hint=f"To get a new one, tell the assistant “{says}”.",
        )

    db.commit()
    response = RedirectResponse(url=sessions.landing(to), status_code=303)
    response.set_cookie(
        sessions.COOKIE,
        session_id,
        max_age=settings.web_session_days * 86400,
        httponly=True,  # script must never be able to read it
        samesite="lax",
        secure=settings.app_env == "prod",  # plain http in dev, or it never sets
        path="/",
    )
    return response


@router.post("/signout")
def signout(request: Request, db: DbSession) -> Response:
    sessions.sign_out(db, request.cookies.get(sessions.COOKIE))
    db.commit()
    response = RedirectResponse(url="/files", status_code=303)
    response.delete_cookie(sessions.COOKIE, path="/")
    return response


# --- the tree ------------------------------------------------------------------


def _shell(request: Request, db: DbSession, student: User, **context: object) -> dict[str, object]:
    """What every page needs: the sidebar, its counts and the search box state."""
    now = datetime.now(tz=UTC)
    library = LibraryRepository(db)
    files, due = library.counts(student.id, now)
    terms = library.terms(student.id)
    current = next((folder for folder in terms if folder.term.is_active), None)
    return {
        "file_count": files,
        "due_count": due,
        "query": "",
        "path": request.url.path,
        "nav_term": current,
        "nav_subjects": library.subjects(student.id, current.term.id) if current else [],
        "nav_earlier": [folder for folder in terms if folder is not current],
        "whatsapp_url": settings.whatsapp_chat_url,
        **context,
    }


def _due_rows(
    library: LibraryRepository, user_id: int, now: datetime, limit: int
) -> list[dict[str, object]]:
    """Upcoming deadlines as the templates show them: subject name, IST time, days away."""
    subjects = library.subject_names(user_id)
    return [
        {
            "title": deadline.title,
            "subject": subjects.get(deadline.subject_id or -1),
            # Back into the student's own timezone before they read it.
            "due": deadline.due_at.astimezone(IST),
            # Calendar days in IST, not a truncated timedelta. Something due at
            # 9am tomorrow is 23 hours away, which .days rounds to 0 -- and a page
            # that says "today" next to tomorrow's date is worse than saying nothing.
            "days": (deadline.due_at.astimezone(IST).date() - now.astimezone(IST).date()).days,
        }
        for deadline in library.upcoming_deadlines(user_id, now, limit=limit)
    ]


def _day(moment: datetime) -> str:
    """3 Jan 2027: a date in a sentence, on the day it was in India, and never split over
    two lines."""
    return in_india(moment, "%d\N{NO-BREAK SPACE}%b\N{NO-BREAK SPACE}%Y").lstrip("0")


def _ago(then: datetime, now: datetime) -> str:
    """'just now', '3h ago', 'yesterday', '4 Dec': how a person says when a file came in."""
    seconds = (now - then).total_seconds()
    if seconds < 3600:
        return "just now" if seconds < 120 else f"{int(seconds // 60)}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    days = (now.astimezone(IST).date() - then.astimezone(IST).date()).days
    return "yesterday" if days == 1 else then.astimezone(IST).strftime("%d %b").lstrip("0")


@router.get("", response_class=HTMLResponse)
def home(request: Request, db: DbSession, student: Student) -> HTMLResponse:
    """The cupboard: what needs you now on top, a door to every part below."""
    now = datetime.now(tz=UTC)
    library = LibraryRepository(db)
    shell = _shell(request, db, student)
    names = library.subject_names(student.id)
    upcoming = _due_rows(library, student.id, now, limit=20)
    landed = [
        {
            "resource": resource,
            "subject": names.get(resource.subject_id or -1),
            "shelf": categories.LABELS[categories.normalise(resource.category)],
            "shelf_key": categories.normalise(resource.category),
            "ago": _ago(resource.created_at, now),
        }
        for resource in library.recent(student.id, LANDED)
    ]
    return _page(
        request,
        "home.html",
        **{
            **shell,
            "this_week": [
                row for row in upcoming if isinstance(row["days"], int) and row["days"] < WEEK
            ],
            "next_due": upcoming[0] if upcoming else None,
            "landed": landed,
            "unfiled": library.unfiled(student.id),
        },
    )


def _reminder_rows(
    library: LibraryRepository, user_id: int, now: datetime
) -> list[dict[str, object]]:
    """Pending reminders as the templates show them: IST time, days away, how often."""
    return [
        {
            "body": reminder.body,
            "due": reminder.fire_at.astimezone(IST),
            "days": (reminder.fire_at.astimezone(IST).date() - now.astimezone(IST).date()).days,
            "repeats": reminder.recurrence,
        }
        for reminder in library.reminders(user_id)
    ]


@router.get("/reminders", response_class=HTMLResponse)
def reminders(request: Request, db: DbSession, student: Student) -> HTMLResponse:
    rows = _reminder_rows(LibraryRepository(db), student.id, datetime.now(tz=UTC))
    return _page(request, "reminders.html", **_shell(request, db, student, reminders=rows))


@router.get("/t/{term_id}/papers", response_class=HTMLResponse)
def term_papers(request: Request, term_id: int, db: DbSession, student: Student) -> Response:
    """Every question paper this semester, whichever subject it came in under."""
    library = LibraryRepository(db)
    found = library.term(student.id, term_id)
    if found is None:
        return _missing(request, db, student)
    return _page(
        request,
        "files.html",
        **_shell(
            request,
            db,
            student,
            heading="Question papers",
            blurb=(
                "Every Question Bank shelf this semester in one place. Each paper "
                "still lives under its own subject."
            ),
            term=found,
            shelf_key=categories.QB,
            names=library.subject_names(student.id),
            files=library.across(student.id, term_id, categories.QB),
            empty=(
                "No question papers yet. Forward a past paper or question bank "
                "and say what it is."
            ),
        ),
    )


@router.get("/terms", response_class=HTMLResponse)
def all_terms(request: Request, db: DbSession, student: Student) -> HTMLResponse:
    """Every semester, newest first: the archive shelf."""
    return _page(request, "terms.html", **_shell(request, db, student))


def _kept_until(paid_until: datetime) -> datetime:
    """When the assistant's sweep deletes a student who does not come back. It counts from
    the last paid day, not from the end of grace."""
    return paid_until + timedelta(days=settings.retention_days_after_lapse)


def _paid_period(student: User) -> dict[str, object]:
    """The dates every page about the subscription shows, so no two can disagree."""
    # In grace the paid date has passed; what matters is when the files close.
    overdue = student.paid_until <= datetime.now(tz=UTC)
    closes = student.paid_until + timedelta(days=settings.grace_days)
    return {
        "paid_until": student.paid_until.astimezone(IST),
        "overdue": overdue,
        "closes": closes.astimezone(IST),
        "open_until": (closes if overdue else student.paid_until).astimezone(IST),
        "kept_until": _kept_until(student.paid_until).astimezone(IST),
    }


@router.get("/account", response_class=HTMLResponse)
def account(request: Request, db: DbSession, student: Student) -> HTMLResponse:
    return _page(
        request,
        "account.html",
        **_shell(
            request,
            db,
            student,
            # Only the last four digits: this page is the one most likely to be screenshotted.
            phone_tail=student.ph_no[-4:],
            subscribed=student.subscription_id is not None,
            cancelled=cancellation.find(db, student) is not None,
            support_email=settings.support_email,
            **_paid_period(student),
        ),
    )


def _cancel_page(
    request: Request, db: DbSession, student: User, *, by_hand: bool, failed: bool = False
) -> HTMLResponse:
    return _page(
        request,
        "cancel.html",
        **_shell(
            request,
            db,
            student,
            # True when this site cannot reach Razorpay at all: say so instead of a dead button.
            by_hand=by_hand,
            failed=failed,
            support_email=settings.support_email,
            **_paid_period(student),
        ),
    )


def _nothing_to_cancel(db: DbSession, student: User) -> bool:
    """No subscription (a hand-made row has none), or one they have already stopped."""
    return student.subscription_id is None or cancellation.find(db, student) is not None


@router.get("/account/cancel", response_class=HTMLResponse)
def confirm_cancel(
    request: Request, db: DbSession, student: Student, razorpay: RazorpayDep
) -> Response:
    """What will happen, and until when. A GET, so opening it cancels nothing."""
    if _nothing_to_cancel(db, student):
        return RedirectResponse(url="/files/account", status_code=303)
    return _cancel_page(request, db, student, by_hand=razorpay is None)


@router.post("/account/cancel", response_class=HTMLResponse)
def cancel(request: Request, db: DbSession, student: Student, razorpay: RazorpayDep) -> Response:
    """Stop the payments for the student this cookie belongs to.

    The subscription is read off their own row. Nothing in the request names one, so there
    is nothing to change into somebody else's. A POST, and the cookie is ``samesite=lax``,
    so a page elsewhere cannot press this for them.
    """
    subscription_id = student.subscription_id
    if subscription_id is None or _nothing_to_cancel(db, student):
        return RedirectResponse(url="/files/account", status_code=303)
    if razorpay is None:
        return _cancel_page(request, db, student, by_hand=True)

    # Give the connection back: the next line waits on another company.
    db.commit()
    try:
        cancellation.stop(razorpay, subscription_id)
    except RazorpayError as error:
        # The page answers 200, as every form here does, so this line is the alarm.
        logger.error(
            "could not cancel a subscription",
            extra={"user_id": student.id, "reason": str(error)},
        )
        return _cancel_page(request, db, student, by_hand=False, failed=True)

    cancellation.record(db, student, datetime.now(tz=UTC))
    db.commit()
    return RedirectResponse(url="/files/account", status_code=303)


@router.get("/t/{term_id}", response_class=HTMLResponse)
def term(request: Request, term_id: int, db: DbSession, student: Student) -> Response:
    library = LibraryRepository(db)
    found = library.term(student.id, term_id)
    if found is None:
        return _missing(request, db, student)
    return _page(
        request,
        "term.html",
        **_shell(request, db, student, term=found, subjects=library.subjects(student.id, term_id)),
    )


@router.get("/s/{subject_id}", response_class=HTMLResponse)
def subject(request: Request, subject_id: int, db: DbSession, student: Student) -> Response:
    library = LibraryRepository(db)
    found = library.subject(student.id, subject_id)
    if found is None:
        return _missing(request, db, student)
    return _page(
        request,
        "subject.html",
        **_shell(
            request,
            db,
            student,
            subject=found,
            term=library.term(student.id, found.term_id),
            shelves=library.shelves(student.id, subject_id),
        ),
    )


@router.get("/s/{subject_id}/{shelf}", response_class=HTMLResponse)
def shelf(
    request: Request, subject_id: int, shelf: str, db: DbSession, student: Student
) -> Response:
    library = LibraryRepository(db)
    found = library.subject(student.id, subject_id)
    if found is None:
        return _missing(request, db, student)
    key = categories.normalise(shelf)
    if shelf.lower() in categories.RENAMED:
        # An old link (.../pyq) still opens the shelf, under the name it has now.
        return RedirectResponse(url=f"/files/s/{subject_id}/{key}", status_code=301)
    return _page(
        request,
        "files.html",
        **_shell(
            request,
            db,
            student,
            heading=categories.LABELS[key],
            blurb=categories.BLURBS[key],
            subject=found,
            term=library.term(student.id, found.term_id),
            shelf_key=key,
            files=library.on_shelf(student.id, subject_id, key),
            empty=(
                "Nothing on this shelf yet. Forward a file to the assistant "
                "and say what it is. It lands here."
            ),
        ),
    )


@router.get("/t/{term_id}/admin", response_class=HTMLResponse)
def term_admin(request: Request, term_id: int, db: DbSession, student: Student) -> Response:
    """The sketch's per-term admin drawer, as a cross-section rather than a move.

    A syllabus or a timetable is filed under whichever subject it arrived with,
    which is right -- but at the start of a term it is the *term's* admin a
    student is looking for, not one subject's. Same rows, gathered differently.
    """
    library = LibraryRepository(db)
    found = library.term(student.id, term_id)
    if found is None:
        return _missing(request, db, student)
    return _page(
        request,
        "files.html",
        **_shell(
            request,
            db,
            student,
            heading="Admin & Sem Info",
            blurb=(
                "Everything on an Info & Admin shelf this semester. Each file "
                "still lives under its own subject."
            ),
            term=found,
            shelf_key=categories.INFO,
            names=library.subject_names(student.id),
            files=library.term_admin(student.id, term_id),
            empty=(
                "Nothing yet. Syllabus, timetables and circulars land here once "
                "you send them. Say what they are and they file themselves."
            ),
        ),
    )


@router.get("/misc", response_class=HTMLResponse)
def waiting(request: Request, db: DbSession, student: Student) -> HTMLResponse:
    """Files the assistant asked about once and was never told about.

    One ask per ticket is the rule in chat, so these would otherwise be
    invisible. Not called Miscellaneous: every term has a real subject of that
    name, and a file on it has been filed.
    """
    return _page(
        request,
        "files.html",
        **_shell(
            request,
            db,
            student,
            heading="Waiting for a subject",
            blurb="Nobody has said what these are yet. Tell the assistant, and they move "
            "to their shelf.",
            files=LibraryRepository(db).unfiled(student.id),
            empty="Nothing is waiting. Everything you have sent found a subject.",
        ),
    )


@router.get("/search", response_class=HTMLResponse)
def search(request: Request, db: DbSession, student: Student, q: str = "") -> HTMLResponse:
    """The same matcher the assistant uses, with room to show the whole answer.

    In chat, more matches than fit is a problem -- a list the student has to
    read back. Here it is just a longer page, which is the point: the website
    is where "all my DBMS notes" stops being an awkward question.
    """
    # One-letter words match nearly everything; two letters ("os", "cn") match whole words.
    terms = [word for word in q.split() if len(word) >= 2]
    library = LibraryRepository(db)
    found = library.search(student.id, terms, limit=SEARCH_LIMIT) if terms else Matches([], 0)
    return _page(
        request,
        "files.html",
        **_shell(
            request,
            db,
            student,
            heading="Search",
            searching=True,
            blurb=_found(found, q) if q else "",
            files=found.files,
            names=library.subject_names(student.id),
            query=q,
            empty=(
                "Nothing matched. Try fewer words. Each one has to be in the file's name, "
                "in what you called it, or in the subject or shelf it is on."
                if q
                else "Type something to search everything you have saved."
            ),
        ),
    )


def _found(found: Matches, q: str) -> str:
    """How many, and that these are not all of them when they are not."""
    if found.total > len(found.files):
        return (
            f"Showing the newest {len(found.files)} of {found.total} matches for “{q}”. "
            "Another word narrows it down."
        )
    return f"{found.total} match{'' if found.total == 1 else 'es'} for “{q}”"


@router.get("/deadlines", response_class=HTMLResponse)
def deadlines(request: Request, db: DbSession, student: Student) -> HTMLResponse:
    rows = _due_rows(LibraryRepository(db), student.id, datetime.now(tz=UTC), limit=50)
    return _page(request, "deadlines.html", **_shell(request, db, student, deadlines=rows))


# --- the leaves ----------------------------------------------------------------


@router.get("/r/{resource_id}")
def open_file(
    request: Request, resource_id: int, db: DbSession, student: Student, store: StoreDep
) -> Response:
    """Hand over one file, or show a note.

    Served through the app rather than as a signed R2 URL, deliberately. A
    signed URL is issued once and cannot be withdrawn: it would still open
    after a subscription lapsed, after a device was evicted, and after a DPDP
    erasure had removed every row that mentioned it. Proxying keeps the same
    check on every byte handed over, and R2's egress to us is free, so what it
    costs is one request's worth of the site's own bandwidth.

    The checks finish before the first byte leaves, and so does this request's hold on
    the database. A 100 MB file on college wifi takes minutes, and fifteen students
    doing that would otherwise be every connection there is.
    """
    found = LibraryRepository(db).resource(student.id, resource_id)
    if found is None:
        return _missing(request, db, student)

    if not found.storage_ref:
        return _page(request, "note.html", **_shell(request, db, student, note=found))

    db.commit()
    try:
        opened = store.open(found.storage_ref, download.part_asked_for(request, found))
    except OutOfRange as past:
        return download.out_of_range(past.size)
    except StorageError:
        logger.exception("could not read a stored object for the website")
        return _gate(
            request,
            "That file wouldn't open",
            "It is still listed, but the copy behind it could not be read just now. Try it "
            "again in a minute, or ask the assistant to send it.",
            ("Back to your files", "/files"),
            _on_whatsapp("Ask on WhatsApp"),
        )
    return download.send(found, opened)


def _missing(request: Request, db: DbSession, student: User) -> HTMLResponse:
    """One answer for "not yours" and "not there".

    Telling the two apart would confirm that somebody else's file exists, which
    is the only thing an id in a URL could otherwise be used to learn.
    """
    return _gate(
        request,
        "Not found",
        "That isn't one of yours, or it isn't here any more.",
        ("Back to your files", "/files"),
        scene="found",
    )


def broken(request: Request, _: Exception) -> Response:
    """A bug of ours, said in words. What went wrong goes to the log and never to the page.

    Dressed by hand: this answer is made outside the middleware that dresses the rest.
    """
    page = _gate(
        request,
        "That's on us",
        "Something broke at our end. Nothing you saved is lost. Try again in a minute.",
        ("Back to the start", "/"),
    )
    page.status_code = 500
    dress(request.url.path, page.headers)
    return page


def not_signed_in(request: Request, _: Exception) -> Response:
    """The sign-in page, which is not a form.

    Google first, because that is the account they signed up with and it works on any
    browser. The assistant second, for somebody who would rather not, or whose row is
    older than Google sign-in: a message from the phone the row names is the other thing
    that proves who they are. There is no number to type. It would prove nothing, and
    would teach students to type their number into pages that ask.
    """
    if request.url.path == sessions.LANDINGS["cancel"]:
        # Somebody trying to stop paying. Both ways in bring them straight back here.
        email = settings.support_email
        return _gate(
            request,
            "Sign in to cancel",
            "Signing in is how we know the subscription is yours. A page that only asked "
            "for a number could cancel a stranger's.",
            _with_google("cancel"),
            _on_whatsapp("Get a link on WhatsApp", "cancel my subscription"),
            small=(
                f"Can't do either? Email {email} with your number, and we cancel it by hand "
                "the same working day.",
            )
            if email
            else (),
        )
    return _gate(
        request,
        "Sign in to open your shelf",
        "Use the Google account you signed up with. Or ask the assistant on WhatsApp for a "
        "link: it opens your files in one tap, and works once.",
        _with_google(),
        _on_whatsapp("Get a link on WhatsApp", "my files"),
    )


def subscription_ended(request: Request, over: Exception) -> Response:
    """Signed in, known, and not paid up. What happened, what is kept, and the way back.

    Not the sign-in page: they are signed in. And not "ask the assistant for a link",
    because the assistant will not give a lapsed student one.
    """
    if not isinstance(over, SubscriptionEnded):  # pragma: no cover - only registered for it
        raise over
    until = _kept_until(over.paid_until)
    if until > datetime.now(tz=UTC):
        still = f"until {_day(until)}, then deleted for good"
    else:
        days = settings.retention_days_after_lapse
        still = f"for {days} days. That time is up, so it can be deleted any day now"
    email = settings.support_email
    return _gate(
        request,
        f"Your subscription ended on {_day(over.paid_until)}",
        f"Everything you saved is still here. Your files, notes and deadlines are kept {still}.",
        ("Renew", "/renew"),
        hint="Renew and it all opens again, just as you left it.",
        small=(
            f"Still being charged? Email {email} with your number, and we stop it the same "
            "working day.",
            f"Want a copy of your files, or want them deleted now? Email {email} and ask.",
        )
        if email
        else (),
    )
