"""Is this page open inside another app's own browser?

Google refuses to sign anybody in from one (its "disallowed user agent" page), and a link
pasted into an Instagram chat opens in exactly that. Without a word from us it looks like
SHELF is broken. So the sign-in route stops first and says how to open a real browser.

A hint and never a wall: these names are a guess about somebody else's app, so the page
always offers to go on anyway.
"""

_APPS = (
    ("Instagram", "Instagram"),
    ("FBAN", "Facebook"),
    ("FBAV", "Facebook"),
    ("FB_IAB", "Facebook"),
    ("Snapchat", "Snapchat"),
    ("LinkedInApp", "LinkedIn"),
    ("Twitter", "X"),
    ("Line/", "Line"),
    ("; wv)", "this app"),  # any other Android app showing a page inside itself
)


def app_name(user_agent: str) -> str | None:
    """The app this page is inside, or None in an ordinary browser."""
    return next((name for mark, name in _APPS if mark in user_agent), None)
