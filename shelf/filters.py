"""What happens to a value between a row and the page it is printed on."""

import re
from datetime import datetime

from markupsafe import Markup, escape

from shelf.library import IST
from shelf.models import Resource

#: An address in the middle of a sentence. Only these ways of starting one: anything looser
#: turns "unit3.ppt" into a website.
_ADDRESS = re.compile(r"(?:https?://|www\.)[^\s<>\"]+", re.IGNORECASE)
_CLOSES = {")": "(", "]": "[", "}": "{"}
#: The sentence's, not the address's. No "_" or "-": a YouTube or Drive address can end in one.
_AFTER = ".,;:!?'*”’…"


def label(resource: Resource) -> str:
    """What the student called it, falling back to what it was called.

    Chat shows both on one line because a WhatsApp reply has one line to spend.
    A page has two, so the caption leads and the filename drops to the detail
    line -- on a phone the combined form was truncated mid-filename, which hid
    the half that identifies an uncaptioned forward.
    """
    return resource.title or resource.filename or "Untitled"


def in_india(moment: datetime, how: str) -> str:
    """A saved moment as the student's own clock had it. At 2am here it is still yesterday
    in the database."""
    return moment.astimezone(IST).strftime(how)


def _address_only(found: str) -> str:
    """What was typed, less the punctuation of the sentence around it."""
    while found:
        last = found[-1]
        opener = _CLOSES.get(last)
        unopened = opener is not None and found.count(last) > found.count(opener)
        if not unopened and last not in _AFTER:
            break
        found = found[:-1]
    return found


def linked(text: str | None) -> Markup:
    """A note with its links made tappable, and everything else in it still only text.

    The words are the student's, or a stranger's they forwarded, so all of it is escaped
    and an address counts only when it is a web one. ``nofollow`` and ``noopener`` because
    nobody here has looked at where it goes.
    """
    text, parts, at = text or "", [], 0
    for match in _ADDRESS.finditer(text):
        shown = _address_only(match.group())
        if re.fullmatch(r"https?:/*|www", shown, re.IGNORECASE):
            continue  # the start of an address and no more
        address = f"https://{shown}" if shown.lower().startswith("www") else shown
        parts.append(escape(text[at : match.start()]))
        parts.append(
            Markup('<a href="{}" target="_blank" rel="noopener nofollow">{}</a>').format(
                address, shown
            )
        )
        at = match.start() + len(shown)
    return Markup("").join([*parts, escape(text[at:])])
