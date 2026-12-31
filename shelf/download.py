"""One stored file on its way to a browser.

Three questions, none of which is about the student: whether the browser may open
this or must save it, how much of it was asked for, and what the bytes are allowed to
do once they arrive. Whether they may have the file at all was settled before this.

**In parts, because phones ask in parts.** A PDF viewer fetches the end of the file
first, to find the pages; a download that dropped half way on college wifi carries on
from where it stopped. Without ``Range`` both of those are the whole file again.
"""

import hashlib
import re

from fastapi import Request
from fastapi.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from shelf.models import Resource
from shelf.naming import disposition, filename_for
from shelf.storage import ByteRange, Opened

#: Opened in the browser. Everything else is saved instead, and so is anything new: an SVG
#: or a web page opened here would run whatever script it holds as this site.
INLINE = frozenset(
    {"image/jpeg", "image/png", "image/webp", "image/gif", "application/pdf", "text/plain"}
)
PDF = "application/pdf"
UNKNOWN = "application/octet-stream"

#: What a file may do in the tab it opened in: be looked at. The style is the browser's own,
#: which it writes around a picture it was given on its own.
_LOOK_ONLY = "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'"
#: Chrome refused to show a PDF inside ``sandbox`` for years, and a student's phone can be
#: that old, so a PDF goes without that one word. It opens in the browser's own viewer and
#: never as a page of ours.
FILE_POLICY = f"{_LOOK_ONLY}; sandbox"
PDF_POLICY = f"{_LOOK_ONLY}; object-src 'self'"

_MIME = re.compile(r"[a-z0-9][a-z0-9.+-]*/[a-z0-9][a-z0-9.+-]*")
_RANGE = re.compile(r"bytes=([0-9]{0,18})-([0-9]{0,18})")


def _version(resource: Resource) -> str:
    """Names these exact bytes. Replacing a file gives its row a new key, so a download that
    began before the swap starts again rather than ending as half of each. Hashed, because
    where we keep a file is nobody's business."""
    return f'"{hashlib.sha256((resource.storage_ref or "").encode()).hexdigest()[:24]}"'


def part_asked_for(request: Request, resource: Resource) -> ByteRange | None:
    """The part the browser wants, or None for the whole file.

    The whole file is always a correct answer to a ``Range`` we do not follow: several parts
    at once, one that makes no sense, or one of a file that has been replaced since.
    """
    asked = _RANGE.fullmatch(request.headers.get("range", "").strip())
    if asked is None or not any(asked.groups()):
        return None
    if request.headers.get("if-range", _version(resource)) != _version(resource):
        return None
    first, last = (int(end) if end else None for end in asked.groups())
    if first is not None and last is not None and last < first:
        return None
    return ByteRange(first, last)


class _Sending(StreamingResponse):
    """Closes the file however the reading ends: finished, cancelled, or the phone went away."""

    def __init__(self, opened: Opened, headers: dict[str, str], mime: str) -> None:
        super().__init__(
            opened.chunks,
            status_code=206 if opened.partial else 200,
            headers=headers,
            media_type=mime,
        )
        self._close = opened.close

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await super().__call__(scope, receive, send)
        finally:
            self._close()


def send(resource: Resource, opened: Opened) -> Response:
    mime = (resource.mime_type or "").partition(";")[0].strip().lower()
    if not _MIME.fullmatch(mime):
        mime = UNKNOWN
    headers = {
        "Content-Disposition": disposition(filename_for(resource), inline=mime in INLINE),
        "Content-Length": str(opened.length),
        "Content-Security-Policy": PDF_POLICY if mime == PDF else FILE_POLICY,
        "Accept-Ranges": "bytes",
        "ETag": _version(resource),
    }
    if opened.partial:
        last = opened.first + opened.length - 1
        headers["Content-Range"] = f"bytes {opened.first}-{last}/{opened.size}"
    return _Sending(opened, headers, mime)


def out_of_range(size: int) -> Response:
    return Response(status_code=416, headers={"Content-Range": f"bytes */{size}"})
