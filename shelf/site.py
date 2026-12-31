"""The public site: what a student sees before they are a student, and how they become one.

The flow is sign in, prove the number, pay, then hand off to WhatsApp, and the order is
the point. The one state that must never happen is a payment taken with no reachable
number: the assistant's entire response to an unknown number is silence, so that failure
is invisible from every direction -- no bounce, no error, no complaint until the student
gives up. Proving first makes it unreachable by construction instead of recoverable by
alerting.

**Verification is the student messaging us, not us messaging them.** They send a
six-character code from their own WhatsApp. The message arriving from that number is the
proof, which costs nothing (they speak first, so it is inside the service window and needs
no approved template), needs no OTP vendor, and has nothing to phish: there is no code
travelling *to* them for anyone to talk them into forwarding.

**Paying creates nothing here.** These pages collect and hand off to Razorpay. Razorpay's
webhook goes to the assistant's repository, the only thing that writes ``users``; keeping
it there is what lets SHELF stay a service that cannot mint access.

**Every step ends in a redirect.** Refreshing a page must show the same page, not ask for
the number again or claim a second code.
"""

import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import quote
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from shelf import checkout as buying
from shelf import legal, sessions, signup, throttle, visitor
from shelf.assets import asset
from shelf.config import settings
from shelf.db import DbSession
from shelf.razorpay import RazorpayDep, RazorpayError, really_paid

logger = logging.getLogger(__name__)

router = APIRouter(tags=["site"])
templates = Jinja2Templates(directory=str(Path(__file__).parent / "templates"))
templates.env.globals["asset"] = asset

IST = ZoneInfo("Asia/Kolkata")


def _who(request: Request, db: Session | None) -> str:
    """Which button the header offers. Never an entitlement: ``/files`` asks for itself.

    ``open`` a live library session, ``student`` paid up but not signed in to it here,
    ``ended`` a student whose plan is over, ``visitor`` signed in with Google only, and ""
    for nobody. A page about our terms must not go down with the database, so not knowing
    reads as nobody in particular.
    """
    caller = visitor.google(request)
    if db is None:
        return "visitor" if caller else ""
    now = datetime.now(tz=UTC)
    try:
        if sessions.is_open(db, request.cookies.get(sessions.COOKIE), now):
            return "open"
        account = buying.account_of(db, caller) if caller else None
    except SQLAlchemyError:
        db.rollback()
        logger.exception("could not tell who is looking at a public page")
        account = None
    if account is not None:
        served = account.paid_until + timedelta(days=settings.grace_days) > now
        return "student" if served else "ended"
    return "visitor" if caller else ""


def _page(
    request: Request, name: str, db: Session | None = None, **context: object
) -> HTMLResponse:
    """Every page gets the legal details and the price, because the footer and
    the policy pages both need them and neither should reach for them itself."""
    return templates.TemplateResponse(
        request=request,
        name=f"site/{name}",
        context={
            "rupees": settings.price_paise // 100,
            # Who Google says this is, from the signed cookie. Every template
            # gets it, because the header renders on all of them -- and it is
            # never an entitlement: the file browser still asks the database.
            "visitor": visitor.google(request),
            "who": _who(request, db),
            "d": legal.details(),
            "blanks": legal.missing(),
            # A link preview needs a whole URL, and a forwarded Host header must
            # not get to choose it.
            "site_url": (settings.site_url or str(request.base_url)).rstrip("/"),
            "whatsapp_url": f"https://wa.me/{settings.whatsapp_display_number}"
            if settings.whatsapp_display_number
            else "",
            **context,
        },
    )


def _to_google(to: str = "") -> RedirectResponse:
    return RedirectResponse(url="/auth/google" + (f"?to={to}" if to else ""), status_code=303)


def _go(url: str) -> RedirectResponse:
    return RedirectResponse(url=url, status_code=303)


def _date(moment: datetime) -> str:
    """"14 Feb 2027", in the student's own time zone and with no leading zero."""
    local = moment.astimezone(IST)
    return f"{local.day} {local.strftime('%b %Y')}"


def _pretty(phone: str) -> str:
    """98765 43210 -- how an Indian mobile is actually read aloud."""
    digits = "".join(c for c in phone if c.isdigit())[-10:]
    return f"{digits[:5]} {digits[5:]}".strip()


@router.get("/", response_class=HTMLResponse)
def landing(request: Request, db: DbSession, signin: str = "") -> HTMLResponse:
    """The welcome page. It pitches; the button follows who is looking (see ``_who``)."""
    return _page(
        request,
        "landing.html",
        db,
        # One message for every way a sign-in can fail. Which one it was is
        # information the caller did not already have.
        error="That sign-in didn't complete. Please try again."
        if signin == "failed"
        else None,
    )


#: Why somebody is back at the number step, by word, so no address can put words here.
_AGAIN = {
    "code": "That code has run out. Check your number and we'll give you a fresh one.",
    "number": "We could not confirm that number. Start again and we'll give you a fresh code.",
}


@router.get("/buy", response_class=HTMLResponse)
def buy(request: Request, db: DbSession, change: str = "", again: str = "") -> Response:
    """Step one: which WhatsApp number should the assistant file for.

    Behind Google, which is not ceremony: the subscription has to belong to an account, and
    a claim has to be attributable to somebody we can slow down.
    """
    caller = visitor.google(request)
    if caller is None:
        return _to_google()

    now = datetime.now(tz=UTC)
    account = buying.account_of(db, caller)
    if account is not None and not change:
        # Already a student. The library if there is nothing to pay, else the renewal page.
        paid_up = buying.standing(db, caller, account.ph_no, now).kind == "paid"
        return _to_google() if paid_up else _go("/renew")
    if not (change or again) and signup.state_of(db, visitor.code(request), now) == "verified":
        return _go("/checkout")

    remembered = visitor.verified_phone(request, now)
    return _page(
        request,
        "buy.html",
        db,
        remembered=remembered,
        pretty_remembered=_pretty(remembered) if remembered else "",
        error=_AGAIN.get(again),
    )


@router.post("/verify", response_class=HTMLResponse)
def claim(request: Request, db: DbSession, phone: str = Form(default="")) -> Response:
    """Claim the number, then show the code to send.

    **The same answer for every valid number**, a customer's included. Saying here that one
    already has an account would let anybody with a Google account ask that question about
    any phone in India. Whose it is comes out at checkout, once the number is proved.
    """
    caller = visitor.google(request)
    if caller is None:
        return _to_google()

    # Before anything is looked up. The account key is the one with teeth now that sign-in
    # is required: an address is a proxy away from being someone else's, and a whole hostel
    # shares one, while a fresh Google account costs real effort. The number key is what
    # stops one number being claimed over and over from many accounts.
    address = request.client.host if request.client else "unknown"
    digits = "".join(c for c in phone if c.isdigit())[-10:]
    if (
        not throttle.addresses.allow(f"ip:{address}")
        or not throttle.claims.allow(f"sub:{caller.sub}")
        or not throttle.claims.allow(f"no:{digits}")
    ):
        logger.info("throttled a signup claim")  # never the number, never the address
        return _page(
            request,
            "buy.html",
            db,
            phone=phone,
            error="That's a lot of attempts. Give it a few minutes and try again.",
        )

    try:
        code, _ = signup.claim(db, phone, datetime.now(tz=UTC), caller.email)
    except signup.UnverifiableNumber as refused:
        # Refused now rather than after a payment: a number we cannot reach is
        # a number we must not take money for.
        return _page(request, "buy.html", db, phone=phone, error=str(refused))

    # Bind the code to this browser before it is shown. The polling endpoint is
    # keyed by the code, so anyone who sees it can watch it; spending it is the
    # part that must stay with the browser that started the claim.
    visitor.remember_code(request, code)
    db.commit()
    return _go("/verify")


@router.get("/verify", response_class=HTMLResponse)
def verify(request: Request, db: DbSession) -> Response:
    """Step two: the code to send. Refreshing shows the same one."""
    if visitor.google(request) is None:
        return _to_google()
    code = visitor.code(request)
    state = signup.state_of(db, code, datetime.now(tz=UTC))
    if state == "verified":
        return _go("/checkout")
    phone = signup.phone_for(db, code)
    if state == "expired" or phone is None:
        return _go("/buy?again=code" if code else "/buy")

    number = settings.whatsapp_display_number
    return _page(
        request,
        "verify.html",
        db,
        code=code,
        pretty_phone=_pretty(phone),
        display_number=_pretty(number),
        expires_minutes=int(signup.TTL.total_seconds() // 60),
        # The deep link carries the code, so the student only presses send.
        whatsapp_url=f"https://wa.me/{number}?text={quote(code)}" if number else "",
    )


@router.get("/verify/{code}/state")
def verify_state(code: str, db: DbSession) -> dict[str, str]:
    """What the page polls. ``waiting``, ``verified`` or ``expired``.

    Keyed by the code, so polling reveals nothing the caller did not already
    hold -- they have the code because the page gave it to them. Answering by
    phone number instead would turn this into a way to ask whether a stranger
    is midway through signing up.
    """
    return {"state": signup.state_of(db, code, datetime.now(tz=UTC))}


def _phone_to_pay_for(
    request: Request, db: Session, caller: visitor.Visitor, renew: bool, now: datetime
) -> str | None:
    """The number this browser may pay for, or None. The database is asked every time.

    Two ways to have proved one. A code this browser claimed and the phone sent. Or, when
    renewing, being the Google account that already owns the number: it was proved the
    first time, and asking a student to prove it again every year is a step to lose them on.
    """
    if renew:
        account = buying.account_of(db, caller)
        return account.ph_no if account is not None else None
    code = visitor.code(request)
    if signup.state_of(db, code, now) != "verified":
        return None
    return signup.phone_for(db, code)


def _refusal(request: Request, db: Session, where: buying.Standing, phone: str) -> HTMLResponse:
    """The three reasons nobody is charged. Only ever shown for a number they have proved."""
    owner = where.owner
    return _page(
        request,
        "buy.html",
        db,
        refused=where.kind,
        masked=signup.mask_email((owner.email if owner else None) or ""),
        pretty_phone=_pretty(phone),
        other_tail=owner.ph_no[-4:] if owner is not None else "",
        # A customer from before Google sign-in can only open their shelf from the chat.
        by_chat=owner is not None and owner.google_sub is None,
    )


def _checkout_page(
    request: Request,
    db: Session,
    where: buying.Standing,
    phone: str,
    caller: visitor.Visitor,
    *,
    renew: bool,
    error: str | None = None,
) -> HTMLResponse:
    owner = where.owner
    return _page(
        request,
        "checkout.html",
        db,
        pretty_phone=_pretty(phone),
        google_email=caller.email,
        renew=renew,
        starts=_date(where.starts) if where.starts else None,
        ended=_date(owner.paid_until) if owner is not None and where.starts is None else None,
        error=error,
    )


@router.get("/checkout", response_class=HTMLResponse)
def checkout(request: Request, db: DbSession) -> Response:
    """Step three: what they are about to agree to. Nothing unproved gets past here.

    Gating the *start* of checkout rather than provisioning is deliberate: if
    nothing unproved can reach the payment provider, everything the webhook
    later sees is proved by construction -- and the webhook stays permissive,
    because a payment taken and not recorded is the one state worse than an
    unverified signup.
    """
    return _confirm(request, db, renew=False)


@router.get("/renew", response_class=HTMLResponse)
def renew(request: Request, db: DbSession) -> Response:
    """The same page for somebody coming back: ended, or cancelled with days left."""
    return _confirm(request, db, renew=True)


def _confirm(request: Request, db: Session, *, renew: bool) -> Response:
    caller = visitor.google(request)
    if caller is None:
        return _to_google("renew" if renew else "")
    now = datetime.now(tz=UTC)
    phone = _phone_to_pay_for(request, db, caller, renew, now)
    if phone is None:
        return _go("/buy" if renew else "/buy?again=number")
    where = buying.standing(db, caller, phone, now)
    if where.kind != "go":
        if renew:  # paid up: there is nothing to renew
            return _to_google()
        return _refusal(request, db, where, phone)
    if not renew:
        # Only now, having finished, is the number worth remembering. A half-typed
        # one is not a fact about anybody.
        visitor.remember_verified_phone(request, phone, now)
    return _checkout_page(request, db, where, phone, caller, renew=renew)


@router.post("/checkout", response_class=HTMLResponse)
def begin(
    request: Request,
    db: DbSession,
    razorpay: RazorpayDep,
    agree: str = Form(default=""),
    renew: str = Form(default=""),
) -> Response:
    """Make the subscription they will approve. Everything ``GET`` checked is checked again."""
    caller = visitor.google(request)
    if caller is None:
        return _to_google("renew" if renew else "")
    now = datetime.now(tz=UTC)
    phone = _phone_to_pay_for(request, db, caller, bool(renew), now)
    if phone is None:
        return _go("/buy?again=number")
    where = buying.standing(db, caller, phone, now)
    if where.kind != "go":
        return _refusal(request, db, where, phone)

    def again(error: str) -> HTMLResponse:
        return _checkout_page(
            request, db, where, phone, caller, renew=bool(renew), error=error
        )

    if agree != "yes":
        return again("Tick the box to go on. We can't take a payment without it.")
    write_to = legal.details().support_email
    if razorpay is None or (settings.is_prod and not settings.razorpay_plan_id):
        logger.error("somebody tried to pay and payments are not set up")
        return again(f"We can't take payments right now. Nothing was charged. Email {write_to}.")

    db.commit()  # give the connection back: the next lines wait on another company
    try:
        waiting = visitor.subscription(request)
        if waiting is not None and (waiting.phone, waiting.starts) == (phone, where.starts):
            state = razorpay.status(waiting.id)
            if state in {"authenticated", "active"}:
                return _go("/done")  # paid in another tab, or before the page came back
            if state == "created":
                return _go("/checkout/pay")
        made = buying.start(db, razorpay, caller, phone, where, now)
    except RazorpayError as error:
        logger.error("could not start a subscription", extra={"reason": str(error)})
        return again("We couldn't reach Razorpay just now. Nothing was charged. Try again.")

    visitor.remember_subscription(request, visitor.Pending(made, phone, where.starts))
    logger.info("subscription created")
    return _go("/checkout/pay")


@router.get("/checkout/pay", response_class=HTMLResponse)
def pay(request: Request, db: DbSession) -> Response:
    """Razorpay's own window, over our page. Refreshing opens the same subscription."""
    caller = visitor.google(request)
    waiting = visitor.subscription(request)
    if caller is None or waiting is None:
        return _go("/checkout")
    if visitor.has_paid(request):
        return _go("/done")
    return _page(
        request,
        "pay.html",
        db,
        # Dev has no merchant account, so there is nothing for Razorpay to open.
        pretend=not settings.razorpay_key_id,
        subscription_id=waiting.id,
        starts=_date(waiting.starts) if waiting.starts else None,
        options={
            "key": settings.razorpay_key_id,
            "subscription_id": waiting.id,
            "name": "SHELF",
            "description": f"₹{settings.price_paise // 100} a month, cancel any time",
            "image": f"{settings.site_url.rstrip('/')}{asset('brand/icon-512.png')}",
            "prefill": {
                "name": caller.name,
                "email": caller.email,
                "contact": f"+{waiting.phone}",
            },
            "theme": {"color": "#0B1220"},
        },
    )


@router.post("/checkout/paid")
def paid(
    request: Request,
    razorpay_payment_id: str = Form(default=""),
    razorpay_subscription_id: str = Form(default=""),
    razorpay_signature: str = Form(default=""),
) -> Response:
    """The browser says it paid. Razorpay's signature says whether that is true.

    Either way the next page is ``/done``, which asks the database. This only decides
    whether it says "payment received" or "we can't see a payment yet".
    """
    waiting = visitor.subscription(request)
    if (
        waiting is not None
        and waiting.id == razorpay_subscription_id
        and really_paid(razorpay_payment_id, razorpay_subscription_id, razorpay_signature)
    ):
        visitor.remember_paid(request)
    else:
        logger.error(
            "a payment could not be confirmed on the page",
            extra={"subscription_id": razorpay_subscription_id[:40]},
        )
    return _go("/done")


@router.get("/done", response_class=HTMLResponse)
def done(request: Request, db: DbSession) -> HTMLResponse:
    """After paying. Says "you're in" only once access exists.

    Access is granted by the webhook, seconds after the payment and occasionally minutes.
    The assistant answers a number it does not know with silence, so the WhatsApp button
    appears when it will be answered and not before.
    """
    waiting = visitor.subscription(request)
    paid = visitor.has_paid(request)
    # Starting later means they already have access, so only the payment is in question.
    starts = waiting.starts if waiting is not None else None
    ready = paid if starts is not None else _has_access(request, db)
    number = settings.whatsapp_display_number
    return _page(
        request,
        "done.html",
        db,
        ready=ready,
        paid=paid,
        subscription_id=waiting.id if waiting else "",
        starts=_date(starts) if starts is not None else None,
        display_number=_pretty(number),
        whatsapp_url=f"https://wa.me/{number}?text=Hi" if number else "",
    )


@router.get("/done/state")
def done_state(request: Request, db: DbSession) -> dict[str, bool]:
    """What /done polls. About the caller's own account and nobody else's."""
    return {"ready": _has_access(request, db)}


def _has_access(request: Request, db: Session) -> bool:
    caller = visitor.google(request)
    return caller is not None and buying.has_access(db, caller, datetime.now(tz=UTC))


# --- the published policies -----------------------------------------------
#
# Served from this repository rather than the assistant's because this is the
# service a customer and a payment aggregator actually visit. The text is
# rendered from one set of settings (``shelf/legal.py``), so the entity name
# and the grievance officer cannot say one thing on the terms page and
# something else on the contact page.


@router.get("/terms", response_class=HTMLResponse)
def terms(request: Request, db: DbSession) -> HTMLResponse:
    return _page(request, "terms.html", db)


@router.get("/privacy", response_class=HTMLResponse)
def privacy(request: Request, db: DbSession) -> HTMLResponse:
    return _page(request, "privacy.html", db)


@router.get("/refunds", response_class=HTMLResponse)
def refunds(request: Request, db: DbSession) -> HTMLResponse:
    return _page(request, "refunds.html", db)


@router.get("/cancel", response_class=HTMLResponse)
def cancel(request: Request, db: DbSession) -> HTMLResponse:
    return _page(request, "cancel.html", db)


@router.get("/contact", response_class=HTMLResponse)
def contact(request: Request, db: DbSession) -> HTMLResponse:
    return _page(request, "contact.html", db)


def open_elsewhere(request: Request, app: str, to: str) -> HTMLResponse:
    """Shown instead of Google when we are inside another app's browser (``shelf.inapp``)."""
    origin = (settings.site_url or str(request.base_url)).rstrip("/")
    link = f"{origin}/auth/google" + (f"?to={to}" if to else "")
    android = "android" in request.headers.get("user-agent", "").lower()
    bare = link.split("://", 1)[-1]
    return _page(
        request,
        "elsewhere.html",
        app=app,
        link=link,
        # Chrome's own way of being opened from inside another Android app.
        chrome=f"intent://{bare}#Intent;scheme=https;package=com.android.chrome;end"
        if android
        else "",
        anyway="/auth/google?anyway=1" + (f"&to={to}" if to else ""),
    )


@router.get("/robots.txt", response_class=PlainTextResponse)
def robots() -> str:
    """Index the public pages; keep crawlers out of the signed-in ones.

    Not a security control -- ``/files`` is behind a session either way. It
    stops a crawler from spending requests on pages that answer it a sign-in
    prompt, and keeps sign-up URLs carrying a code out of any index.
    """
    disallow = ("/files", "/f/", "/buy", "/verify", "/checkout", "/renew", "/done")
    return "\n".join(["User-agent: *", *(f"Disallow: {path}" for path in disallow), ""])


def not_found(request: Request, _: Exception) -> Response:
    """A wrong URL on a branded site should not answer in raw JSON.

    Keeps the 404 status: a page that looks like an error but answers 200 is
    worse than the JSON, because every crawler and monitor believes it worked.
    """
    page = _page(request, "notfound.html")
    return HTMLResponse(page.body, status_code=404)
