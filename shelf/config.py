"""Settings for SHELF.

Deliberately a **subset** of the assistant's settings, not a copy of them. This
service never sends a WhatsApp message and never calls an LLM, so it has no
business holding the credentials for either. A process that cannot reach Meta
cannot leak a Meta token. It does hold Razorpay's keys, to start a subscription
and to stop one. Neither grants anything: only the assistant's webhook does that.

The database URL and the R2 credentials are the two it genuinely shares, and
they are shared because the data is shared -- which is the whole premise of
splitting this out rather than duplicating a store.
"""

from typing import Literal, Self

from pydantic import AliasChoices, Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from shelf.phone import InvalidPhoneNumber, is_valid, normalise

_BARE_POSTGRES_SCHEMES = ("postgresql://", "postgres://")
_DRIVER_SCHEME = "postgresql+psycopg://"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", str_strip_whitespace=True)

    # The same database the assistant writes. SHELF only ever reads it.
    database_url: str

    app_env: Literal["dev", "prod"] = "dev"
    log_level: str = "INFO"
    log_format: Literal["console", "json"] = "console"
    sql_echo: bool = False

    # Smaller than the bot's pool on purpose: a page render holds its
    # connection for milliseconds, not across a network call to an LLM.
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout_seconds: int = 10

    # How long an unopened login link stays good. Short, because it lives in a
    # chat log forever and the only thing keeping it harmless is that it stops
    # working. Opening it rotates the id, so it is single-use as well.
    web_link_minutes: int = 15
    # Idle timeout for a signed-in browser.
    web_session_days: int = 30
    # Browsers per student. A third login evicts the least recently seen.
    web_devices: int = 2
    # Days past paid_until still served. Must match the assistant's GRACE_DAYS,
    # or a student in grace is answered in chat and locked out of their files.
    grace_days: int = 3
    # Days everything is kept after paid_until, then deleted by the assistant's sweep.
    # Printed on every page that says what happens to a file, so it must match the
    # assistant's RETENTION_DAYS_AFTER_LAPSE. Change both or neither.
    retention_days_after_lapse: int = 90

    # This site's own public origin, e.g. https://shelf.example. Used to build
    # the Google redirect URI, which Google compares against a registered list
    # -- deriving it from the request instead would let a forwarded Host header
    # decide where a sign-in returns to.
    site_url: str = ""

    # --- Google sign-in -------------------------------------------------
    # The only way into SHELF. Empty in dev, where tests substitute the client
    # outright; preflight refuses to start a production site without them.
    google_client_id: str = ""
    google_client_secret: str = ""
    # Signs the visitor cookie. Treat it exactly like a password: anyone who
    # holds it can mint a cookie claiming to be any Google account, which is
    # the whole pre-payment identity. Empty in dev only.
    session_secret: str = ""
    # How long a verified number is remembered for, so a student who comes
    # back does not re-prove a number they already proved. Only a number that
    # *finished* verification is ever written here.
    verified_phone_days: int = 30

    # Where the assistant lives: the dialable number students message, used for
    # the sign-up deep link and the "ask for a new link" dead ends. Kept as
    # 91XXXXXXXXXX -- the same shape ck_users_ph_no_digits enforces on the row --
    # whatever way it was typed. The address to open that chat follows from it, and
    # is only ever set by hand to send students somewhere else.
    whatsapp_chat_url: str = ""
    whatsapp_display_number: str = ""

    # --- legal identity ------------------------------------------------
    # Every one of these appears verbatim on a published policy page, and an
    # unfilled one is a policy that names nobody. ``shelf/legal.py`` refuses to
    # start a production process while any is blank -- a privacy policy reading
    # "[GRIEVANCE OFFICER NAME]" is worse than none, because it is a visible
    # admission that nobody read it.
    legal_entity: str = ""            # the registered name that takes the money
    legal_entity_type: str = ""       # sole proprietorship / LLP / private limited
    legal_address: str = ""           # registered address, as on the GST or MCA record
    support_email: str = ""           # answered by a person
    support_phone: str = ""           # required on a Razorpay-facing contact page
    # DPDP s.13 and the Consumer Protection (E-Commerce) Rules both require a
    # named human, reachable, who answers grievances within a stated window.
    grievance_officer: str = ""
    grievance_email: str = ""
    jurisdiction_city: str = ""       # courts named in the terms
    # Empty means not GST-registered. If set, it is printed on the pricing and
    # contact pages, and the price must state whether it includes tax.
    gst_number: str = ""
    price_includes_gst: bool = True
    # Changed whenever a policy changes in substance. Students are told what
    # changed, and when, rather than being asked to diff two pages.
    policy_effective_date: str = ""   # YYYY-MM-DD
    # Who else holds students' data, and where. Settings and not words in the page, because
    # all three are chosen by whoever deploys, and a page naming last year's company is a
    # disclosure that is not true. The country as a reader would say it: "Singapore",
    # "the United States".
    hosting_company: str = ""         # runs this website and the assistant
    hosting_country: str = ""
    database_company: str = ""        # runs the Postgres both of them use
    database_country: str = ""
    ai_company: str = ""              # reads students' messages to work out what they want
    ai_country: str = ""
    # The day a person last read /fair-play against the live site and found it true. The
    # 2026 e-commerce rules ask for this every year. Setting it is the signature.
    fair_play_checked_on: str = ""    # YYYY-MM-DD
    # Days to answer a rights request. DPDP does not fix a number; saying one
    # and meeting it is the point.
    rights_response_days: int = 30
    # Days from first payment in which a first subscription is fully refundable.
    refund_window_days: int = 7

    # --- Razorpay -------------------------------------------------------
    # For starting a subscription and stopping one. Empty in dev runs a stand-in.
    # Empty in prod sends the student to support_email instead, never to a button
    # that pretends. See shelf/razorpay.py.
    razorpay_key_id: str = ""
    razorpay_key_secret: str = ""
    # The plan every student is put on, and what it charges. PRICE_PAISE is what the
    # pages show; checkout asks Razorpay for the plan and refuses to sell if the two
    # differ. Both must match the assistant's settings of the same names.
    razorpay_plan_id: str = ""
    price_paise: int = 8900
    # How many monthly payments one approval covers. After the last one the student
    # is asked to subscribe again; a bank may refuse a very long one.
    subscription_months: int = 12

    # --- error tracking -------------------------------------------------
    # Empty turns it off. What is and is not sent is decided in shelf/observability.py.
    sentry_dsn: str = ""
    # Which build is running, so an error can be tied to a deploy. Render sets the second.
    release: str = Field("", validation_alias=AliasChoices("release", "render_git_commit"))

    r2_account_id: str = ""
    r2_access_key_id: str = ""
    r2_secret_access_key: str = ""
    r2_bucket_name: str = ""
    # Dev only, and ignored in prod: with no R2, files are read from this folder.
    local_store_dir: str = ""

    @field_validator("whatsapp_display_number")
    @classmethod
    def _as_dialled(cls, value: str) -> str:
        """"+91 93806 51594", pasted the way a phone shows it, is the same number."""
        if not value or value.startswith("#"):
            return value
        try:
            return normalise(value)
        except InvalidPhoneNumber:
            return value  # as typed, for preflight to refuse by name

    @model_validator(mode="after")
    def _chat_from_number(self) -> Self:
        if not self.whatsapp_chat_url and is_valid(self.whatsapp_display_number):
            self.whatsapp_chat_url = f"https://wa.me/{self.whatsapp_display_number}"
        return self

    @property
    def is_prod(self) -> bool:
        return self.app_env == "prod"


def _use_psycopg(url: str) -> str:
    """Accept the URL a managed host gives you, unedited.

    Render and most managed hosts expose it as ``postgresql://``; SQLAlchemy
    reads that as psycopg2, which is not installed, and the process dies at
    import with an error that says nothing about the URL.
    """
    for scheme in _BARE_POSTGRES_SCHEMES:
        if url.startswith(scheme):
            return _DRIVER_SCHEME + url[len(scheme) :]
    return url


settings = Settings()  # type: ignore[call-arg]
settings.database_url = _use_psycopg(settings.database_url)
