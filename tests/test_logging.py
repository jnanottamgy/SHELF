"""What a request leaves behind in the log, which the privacy page describes."""

import logging

import pytest

from shelf.logging_config import configure_logging


@pytest.mark.parametrize(
    ("address", "written"),
    [
        ("/files/search?q=my+private+words", "/files/search"),
        ("/f/a-login-link?to=cancel", "/f/..."),
        ("/f/a-login-link", "/f/..."),
        ("/verify/ABC123/state", "/verify/.../state"),
        ("/auth/google/callback?code=from-google&state=s", "/auth/google/callback"),
        ("/files/s/12/qb", "/files/s/12/qb"),
    ],
)
def test_the_web_server_writes_the_page_and_not_what_was_typed(
    caplog: pytest.LogCaptureFixture, address: str, written: str
) -> None:
    configure_logging()
    access = logging.getLogger("uvicorn.access")
    access.addHandler(caplog.handler)
    try:
        # Word for word what uvicorn does for every request.
        access.info('%s - "%s %s HTTP/%s" %d', "10.0.0.1:52044", "GET", address, "1.1", 200)
    finally:
        access.removeHandler(caplog.handler)
    assert caplog.messages == [f'10.0.0.1:52044 - "GET {written} HTTP/1.1" 200']
