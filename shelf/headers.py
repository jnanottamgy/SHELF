"""The headers every response leaves with.

Set in one place, around the whole app, because a header is only a defence while no page has
forgotten it, and the page that forgets is always the newest one. A response that knows better
says so itself and is left alone: a stored file carries a much stricter policy than a page
(``shelf/download.py``).

Plain ASGI rather than ``BaseHTTPMiddleware``, which would put a queue between a 100 MB file
and the phone it is going to.
"""

from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from shelf.config import settings

#: What a page of ours may load, and from whom. Written out rather than joined up from parts,
#: so that reading it is checking it.
#:
#: - Razorpay's Checkout is the one script here that is not ours. It opens its own frame, and
#:   where a frame cannot be opened it posts the form from our page instead.
#: - ``accounts.google.com``: Chrome holds a form to this list through the redirects that
#:   follow it, and somebody signed out who posts a number is sent to Google.
#: - The pictures from Google are the visitor's own, from their account.
#: - ``'unsafe-inline'`` is our own pages' script and style, which are written in the page.
PAGE_POLICY = "; ".join(
    (
        "default-src 'self'",
        "script-src 'self' 'unsafe-inline' https://checkout.razorpay.com",
        "style-src 'self' 'unsafe-inline'",
        "img-src 'self' data: https://*.razorpay.com https://*.googleusercontent.com",
        "connect-src 'self' https://api.razorpay.com https://lumberjack.razorpay.com",
        "frame-src https://api.razorpay.com https://checkout.razorpay.com",
        "form-action 'self' https://accounts.google.com https://api.razorpay.com",
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "object-src 'none'",
    )
)

#: Two years of browsers already on https:// staying there. Production only: a laptop has no
#: certificate, and a browser told this about localhost stays told.
_HTTPS_ONLY = "max-age=63072000"


def _private(path: str) -> bool:
    """A student's own pages, and the links that open them."""
    return path == "/files" or path.startswith(("/files/", "/f/"))


def _referrer(path: str) -> str:
    """How much of an address the next site is told. Under /f/ the address is the key."""
    if path.startswith("/f/"):
        return "no-referrer"
    return "same-origin" if _private(path) else "strict-origin-when-cross-origin"


def dress(path: str, headers: MutableHeaders) -> None:
    """Add whatever this response did not already say for itself."""
    headers.setdefault("X-Content-Type-Options", "nosniff")
    headers.setdefault("Referrer-Policy", _referrer(path))
    headers.setdefault("Content-Security-Policy", PAGE_POLICY)
    headers.setdefault("X-Frame-Options", "DENY")
    if _private(path):
        # Kept nowhere: on a shared laptop, Back after signing out must not show a shelf.
        headers["Cache-Control"] = "private, no-store"
    if settings.is_prod:
        headers.setdefault("Strict-Transport-Security", _HTTPS_ONLY)


class SecurityHeaders:
    def __init__(self, app: ASGIApp) -> None:
        self._app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self._app(scope, receive, send)
            return

        async def dressed(message: Message) -> None:
            if message["type"] == "http.response.start":
                dress(scope["path"], MutableHeaders(scope=message))
            await send(message)

        await self._app(scope, receive, dressed)
