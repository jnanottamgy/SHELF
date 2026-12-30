"""Brand files under ``/static``, addressed by what is in them.

The fonts and pictures used to come from Google's CDN and from data URIs. They
are ours now, so caching them is our job: a student on mobile data should pay
for a font once, not once a week.

``asset("brand/fonts/sora-800.woff2")`` returns the URL with a hash of the
file's bytes on the end. Change the file and the URL changes, which is what
makes it safe to tell a browser to keep the old one for a year.
"""

import hashlib
import mimetypes
import os
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs

from starlette.responses import Response
from starlette.staticfiles import StaticFiles
from starlette.types import Scope

STATIC = Path(__file__).parent / "static"

# python:3.12-slim has no /etc/mime.types and Python alone knows neither of
# these, so in production, and only there, both went out as text/plain.
mimetypes.add_type("image/webp", ".webp")
mimetypes.add_type("font/woff2", ".woff2")

#: A versioned URL never changes meaning, so it can be kept for a year.
_FOREVER = "public, max-age=31536000, immutable"
#: A bare one can, so it is only trusted for an hour.
_BRIEFLY = "public, max-age=3600"


@lru_cache(maxsize=256)
def _digest(path: Path, _modified: int) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()[:10]


def asset(name: str) -> str:
    """The URL for a file in ``static/``. A missing file fails the page, loudly."""
    path = STATIC / name
    return f"/static/{name}?v={_digest(path, path.stat().st_mtime_ns)}"


class BrandStatic(StaticFiles):
    """``StaticFiles``, plus the caching a CDN would have done for us."""

    def file_response(
        self,
        full_path: "os.PathLike[str] | str",
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        response = super().file_response(full_path, stat_result, scope, status_code)
        versioned = "v" in parse_qs(scope.get("query_string", b"").decode("latin-1"))
        response.headers["Cache-Control"] = _FOREVER if versioned else _BRIEFLY
        return response
