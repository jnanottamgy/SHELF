"""Refuse to start a production site that is missing something it needs.

Same reasoning as ``shelf/legal.py`` and the assistant's own preflight, applied
to what this site runs on. Every one of these **degrades silently**
rather than crashing, which is right on a laptop and dangerous on a server:

- no ``SESSION_SECRET`` and the visitor cookie is signed with a placeholder
  that is in this repository. Anyone who reads it can mint a cookie claiming
  to be any Google account. That is the whole pre-payment identity, and
  nothing about it would look broken. A short one can be guessed offline from
  a single cookie, which comes to the same.
- no ``GOOGLE_CLIENT_ID``/``SECRET`` and every sign-in fails at Google with an
  error the student cannot act on. The site is up; nobody can get in.
- no ``SITE_URL`` and the Google redirect URI is derived from the request's own
  host header, which a misconfigured proxy can rewrite.
- no ``WHATSAPP_DISPLAY_NUMBER`` and somebody proving their number is told to
  message an assistant the page cannot name.
- no ``R2_*`` and files are read from this process's empty memory: every page
  lists a student's notes and not one of them opens.
- a value that is really a comment. ``KEY=   # what it is`` in a ``.env`` sets KEY
  to the words after the hash, so nothing is blank and the site publishes them.

So the check runs at import, before the app object exists, and raises. A
warning in a log nobody reads is the same as no check. Everything wrong is
reported at once, because a deploy cycle costs minutes.
"""

import logging

from shelf.config import Settings, settings
from shelf.phone import is_valid

logger = logging.getLogger(__name__)

#: Used only when APP_ENV is not prod. Deliberately obvious, and deliberately
#: not random: a per-boot random key would sign out every dev on every reload.
DEV_SESSION_SECRET = "dev-only-session-secret-never-use-in-production"  # noqa: S105

#: How long a signing key has to be before guessing it is hopeless.
SECRET_LENGTH = 32

_FILES = "without all four, students see their files listed and none of them open"
REQUIRED: dict[str, str] = {
    "session_secret": "signs the visitor cookie; treat it like a password",
    "google_client_id": "from the Google Cloud console's OAuth client",
    "google_client_secret": "from the same OAuth client",
    "site_url": "this site's public origin, which the Google redirect URI is built from",
    "whatsapp_display_number": "the number students message, which sign-up sends them to",
    "whatsapp_chat_url": "worked out from WHATSAPP_DISPLAY_NUMBER once that is a real number",
    "r2_account_id": _FILES,
    "r2_access_key_id": _FILES,
    "r2_secret_access_key": _FILES,
    "r2_bucket_name": _FILES,
}


class Misconfigured(RuntimeError):
    """A production site is missing something that fails silently."""


def missing(config: Settings | None = None) -> list[str]:
    config = config or settings
    return [name for name in REQUIRED if not getattr(config, name)]


def problems(config: Settings | None = None) -> list[str]:
    """Everything a production site must not start with, a line each. Names, never values:
    this goes to a log, and half of them are secrets."""
    config = config or settings
    commented = [
        name for name, value in config if isinstance(value, str) and value.startswith("#")
    ]
    found = [f"{name.upper()} is empty: {REQUIRED[name]}" for name in missing(config)]
    found += [
        f"{name.upper()} starts with #, so it is a comment and not a value" for name in commented
    ]

    def set_to_something(name: str) -> bool:
        return bool(getattr(config, name)) and name not in commented

    if set_to_something("session_secret") and len(config.session_secret) < SECRET_LENGTH:
        found.append(
            f"SESSION_SECRET is {len(config.session_secret)} characters: it needs at least "
            f"{SECRET_LENGTH}, or it can be guessed"
        )
    if config.session_secret == DEV_SESSION_SECRET:
        found.append("SESSION_SECRET is the development one, which anybody can read here")
    if set_to_something("site_url") and not config.site_url.startswith("https://"):
        found.append("SITE_URL does not start with https://, so nobody could stay signed in")
    if set_to_something("whatsapp_display_number") and not is_valid(
        config.whatsapp_display_number
    ):
        found.append("WHATSAPP_DISPLAY_NUMBER is not an Indian mobile number")
    return found


def session_secret(config: Settings | None = None) -> str:
    """The signing key, or the dev placeholder -- never a silent empty string.

    Separate from ``check`` so there is exactly one expression of "what key do
    we sign with", rather than a fallback written inline where the middleware
    is constructed and a refusal written somewhere else that has to agree.
    """
    config = config or settings
    if config.session_secret:
        return config.session_secret
    if config.app_env == "prod":
        raise Misconfigured("refusing to sign production cookies with the dev placeholder")
    return DEV_SESSION_SECRET


def check(config: Settings | None = None) -> None:
    """Called at import by ``main``. Raises in production, warns in dev."""
    config = config or settings
    if config.app_env == "prod" and not (config.razorpay_key_id and config.razorpay_key_secret):
        # A warning and not a refusal: the site stays honest without them (a student is
        # told to email, see shelf/razorpay.py), and it has to be up with its policy pages
        # published before Razorpay will approve the account the keys come from.
        logger.warning(
            "RAZORPAY_KEY_ID and RAZORPAY_KEY_SECRET are not set: "
            "nobody can cancel from their account, and they are told to email instead"
        )

    found = problems(config)
    if not found:
        return

    if config.app_env != "prod":
        # One line: on a laptop most of these are meant to be blank.
        names = sorted({line.partition(" ")[0] for line in found})
        logger.warning("fine here, and production would refuse: %s", ", ".join(names))
        return

    report = "\n".join(f"  - {line}" for line in found)
    raise Misconfigured(f"Refusing to start this production site:\n{report}")
