"""The details every policy page has to name, and a refusal to ship without them.

A privacy policy that reads "[GRIEVANCE OFFICER NAME]" is worse than no policy
at all: it is a published admission that nobody read the thing before putting
it in front of customers, and it is the first document a regulator or a payment
aggregator looks at. The failure mode is the one this codebase keeps guarding
against -- it is **silent**. The page renders, the site deploys, the brackets
sit there for months.

So this does what ``app/preflight.py`` does in the assistant: refuses to start
a production process while anything here is blank, and names everything that is
missing at once rather than one restart at a time. In development it warns and
carries on, because working on the site should not require a registered
company.

The values themselves come from the environment rather than from the templates,
so the same sentence cannot say one thing on the terms page and another on the
contact page.
"""

import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta

from shelf.config import Settings, settings

logger = logging.getLogger(__name__)


class IncompletePolicies(RuntimeError):
    """A production site was asked to start with an unfilled policy page."""


#: Setting name -> what it is, in the words a person filling it in would use.
#: Every one of these is printed verbatim on at least one published page.
REQUIRED: dict[str, str] = {
    "legal_entity": "the registered name of the entity that takes the money",
    "legal_entity_type": "sole proprietorship, LLP, private limited",
    "legal_address": "registered address, as on the GST or MCA record",
    "support_email": "a mailbox a person actually reads",
    "support_phone": "a number Razorpay's contact page check can see",
    "grievance_officer": "a named human (DPDP s.13, and the e-commerce rules)",
    "grievance_email": "where grievances go, if not the support mailbox",
    "jurisdiction_city": "the city whose courts the terms name",
    "policy_effective_date": "YYYY-MM-DD, changed when a policy changes",
    "hosting_company": "the company that runs the website and the assistant",
    "hosting_country": "the country the website and the assistant run in",
    "database_company": "the company that runs the database",
    "database_country": "the country the database is in",
    "ai_company": "the AI company that reads students' messages",
    "ai_country": "the country the AI company works from",
    "fair_play_checked_on": "YYYY-MM-DD, the day somebody last checked /fair-play is true",
}

#: Printed as a day, so each has to be one.
DATES = ("policy_effective_date", "fair_play_checked_on")

#: How long one check of /fair-play stands for. The rules ask for one every year.
CHECK_STANDS_FOR = timedelta(days=365)


@dataclass(frozen=True)
class Details:
    """What the templates render. One source, so two pages cannot disagree."""

    entity: str
    entity_type: str
    address: str
    support_email: str
    support_phone: str
    grievance_officer: str
    grievance_email: str
    jurisdiction: str
    gst_number: str
    price_includes_gst: bool
    effective_date: str  # as set: what a page is dated by, and nobody reads
    effective_on: str  # the same day, in words
    rights_response_days: int
    refund_window_days: int
    retention_days: int
    session_days: int
    cookie_days: int
    hosting_company: str
    hosting_country: str
    database_company: str
    database_country: str
    ai_company: str
    ai_country: str
    checked_on: str

    @property
    def is_gst_registered(self) -> bool:
        return bool(self.gst_number)


def _day(value: str) -> date | None:
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _says_something(name: str, value: str) -> bool:
    """Not blank, and where it should be a day, a day. Nobody has checked anything on one
    that has not come yet."""
    if name not in DATES:
        return bool(value)
    day = _day(value)
    # Tomorrow here can be today where the server is.
    tomorrow = datetime.now(tz=UTC).date() + timedelta(days=1)
    return day is not None and (name != "fair_play_checked_on" or day <= tomorrow)


def missing(config: Settings | None = None) -> list[str]:
    """Which required details are still blank or cannot be true. Empty means the pages
    are whole."""
    config = config or settings
    return [name for name in REQUIRED if not _says_something(name, getattr(config, name))]


def details(config: Settings | None = None) -> Details:
    """The values as the templates want them, with visible stand-ins in dev.

    A blank renders as an obvious bracket rather than as nothing at all: a
    sentence that silently loses its subject ("These terms are governed by the
    laws of India, with courts at having jurisdiction") reads as a typo, while
    a bracket reads as a task.
    """
    config = config or settings

    def value(name: str) -> str:
        return str(getattr(config, name)) or f"[{REQUIRED[name].split(',')[0].upper()}]"

    def day(name: str) -> str:
        found = _day(getattr(config, name))
        return f"{found.day} {found:%B %Y}" if found else value(name)

    return Details(
        entity=value("legal_entity"),
        entity_type=value("legal_entity_type"),
        address=value("legal_address"),
        support_email=value("support_email"),
        support_phone=value("support_phone"),
        grievance_officer=value("grievance_officer"),
        grievance_email=value("grievance_email"),
        jurisdiction=value("jurisdiction_city"),
        gst_number=config.gst_number,
        price_includes_gst=config.price_includes_gst,
        effective_date=value("policy_effective_date"),
        effective_on=day("policy_effective_date"),
        rights_response_days=config.rights_response_days,
        refund_window_days=config.refund_window_days,
        retention_days=config.retention_days_after_lapse,
        session_days=config.web_session_days,
        cookie_days=config.verified_phone_days,
        hosting_company=value("hosting_company"),
        hosting_country=value("hosting_country"),
        database_company=value("database_company"),
        database_country=value("database_country"),
        ai_company=value("ai_company"),
        ai_country=value("ai_country"),
        checked_on=day("fair_play_checked_on"),
    )


def check(config: Settings | None = None) -> None:
    """Called at import by ``main``. Raises in production, warns in dev.

    Everything wrong is reported at once. A deploy cycle costs minutes, and
    discovering four blank fields one restart at a time is where those minutes
    go -- the same reasoning as the assistant's preflight.
    """
    config = config or settings
    checked = _day(config.fair_play_checked_on)
    if checked and checked + CHECK_STANDS_FOR < datetime.now(tz=UTC).date():
        # Never a refusal: a restart next winter must not take the site down over a date.
        logger.warning(
            "FAIR_PLAY_CHECKED_ON is over a year old: read /fair-play against the live site, "
            "put right whatever is not true any more, and set it to the day you did"
        )

    blanks = missing(config)
    if not blanks:
        return

    lines = [f"  {name.upper()} — {REQUIRED[name]}" for name in blanks]
    report = "\n".join(lines)

    if config.app_env != "prod":
        logger.warning(
            "policy pages are incomplete and will render brackets:\n%s", report
        )
        return

    raise IncompletePolicies(
        "Refusing to start: the published policy pages would name nobody, or no real day.\n"
        f"{report}\n"
        "A policy page with brackets in it is a published admission that nobody "
        "read it, and it is the first thing a payment aggregator checks."
    )
