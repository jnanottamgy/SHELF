"""``/fair-play``: SHELF checked against India's list of tricks websites play.

The Guidelines for Prevention and Regulation of Dark Patterns, 2023 name thirteen. From
1 January 2027 the Consumer Protection (E-Commerce) Rules, as amended in 2026, ask everyone
who sells online to check themselves against that list every year and to show a certificate
of it on their site. They set no form for it and nobody issues one: it is the seller's own
word, which is why this page says so in as many words.

**It is a declaration by a person, and this file only prints it.** Each line below was true
of the site when it was written. ``FAIR_PLAY_CHECKED_ON`` is the day somebody last read them
against the live site, and setting it is what signs the page: production refuses to start
without one, and says so in the log when it is a year old. Change how the site sells, renews
or cancels, and the matching line here changes with it.
"""

from dataclasses import dataclass

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse

from shelf.site import _page

router = APIRouter(tags=["site"])


@dataclass(frozen=True)
class Trick:
    """One entry of the guidelines' annexure, in plain words, and what we do instead."""

    name: str
    what: str
    ours: str


#: In the guidelines' own order.
TRICKS = (
    Trick(
        "False urgency",
        "Saying something is about to run out when it is not.",
        "There is one plan at one price. No countdown, no \"only 3 left\", no offer that ends "
        "tonight.",
    ),
    Trick(
        "Basket sneaking",
        "Adding things to your order that you did not choose.",
        "You buy one thing. Nothing is added on the way to paying: no donation, no extra, no "
        "insurance.",
    ),
    Trick(
        "Confirm shaming",
        "Wording the \"no\" so that you feel bad for choosing it.",
        "The cancel page has two buttons: Cancel my subscription, and Keep it. Neither has an "
        "opinion about you.",
    ),
    Trick(
        "Forced action",
        "Making you do something unrelated to get what you came for.",
        "You need a Google account to sign in and WhatsApp to talk to the assistant, because "
        "SHELF runs on both. You are never asked to invite a friend, join a list or install "
        "anything else.",
    ),
    Trick(
        "Subscription trap",
        "Easy to start, and hard to stop.",
        "Cancel from your account page: press Cancel subscription, then confirm. No call, no "
        "form, no \"are you sure\" after that. You keep what you have paid for.",
    ),
    Trick(
        "Interface interference",
        "Making one choice loud and hiding the other.",
        "What it costs and that you can cancel anytime are said next to each other, before you "
        "pay. The way to cancel has its own line on your account page and in the footer of this "
        "site.",
    ),
    Trick(
        "Bait and switch",
        "Promising one thing and handing over another.",
        "What the front page says it does is what it does, and it says what it cannot do too, "
        "such as store a .zip file.",
    ),
    Trick(
        "Drip pricing",
        "Showing the price in pieces, so that it grows as you go.",
        "One price a month, with every tax that applies already in it. It is the same on the "
        "front page and when you pay.",
    ),
    Trick(
        "Disguised advertisement",
        "An advert dressed up as something else.",
        "There are no adverts, on this site or in the chat, and nobody pays us to mention them.",
    ),
    Trick(
        "Nagging",
        "Asking again and again until you give in.",
        "The assistant asks once about a file and then leaves it. It reminds you of what you "
        "asked to be reminded of. It writes to you about money only when a payment fails or "
        "your subscription ends.",
    ),
    Trick(
        "Trick question",
        "Confusing words, so that you agree to something you did not mean.",
        "Questions have a plain yes and a plain no. Nothing is ticked for you.",
    ),
    Trick(
        "SaaS billing",
        "Charging you every month as quietly as possible.",
        "It is a monthly charge and the page says so before you pay. Your account page shows "
        "the day you have paid until. If the price ever changes, you hear at least 30 days "
        "before.",
    ),
    Trick(
        "Rogue malware",
        "Scaring you into installing something harmful.",
        "There is nothing to install. SHELF is this website and one WhatsApp contact.",
    ),
)


@router.get("/fair-play", response_class=HTMLResponse)
def fair_play(request: Request) -> HTMLResponse:
    return _page(request, "fair-play.html", tricks=TRICKS)
