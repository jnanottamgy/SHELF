"""Error tracking must not undo the logging convention.

These start the real SDK, break a real page, and read the bytes that would have left the
process. What one version of the SDK attaches, and where, is the thing that changes; a
test that only calls our own function on an event we made up would never notice.
"""

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
import sentry_sdk
from fastapi.testclient import TestClient
from sentry_sdk.envelope import Envelope
from sentry_sdk.transport import Transport

from shelf import observability, sessions
from shelf.config import Settings, settings
from shelf.db import get_db

PRIVATE = {
    "their number": "919876543210",
    "the session, which is the credential": "a-real-session-id",
    "a login link": "a-real-login-token",
    "what they searched for": "my-mothers-maiden-name",
    "a header": "Mozilla/5.0 (Asha's phone)",
    "what the error said": "duplicate key value (asha@example.test)",
}


class Outbox(Transport):
    """Where Sentry's server would be. Keeps the bytes rather than the objects."""

    def __init__(self) -> None:
        super().__init__()
        self.envelopes: list[Envelope] = []

    def capture_envelope(self, envelope: Envelope) -> None:
        self.envelopes.append(envelope)

    @property
    def raw(self) -> str:
        return "\n".join(envelope.serialize().decode() for envelope in self.envelopes)

    @property
    def events(self) -> list[dict[str, Any]]:
        items = [item for envelope in self.envelopes for item in envelope.items]
        assert {item.type for item in items} <= {"event"}  # no visits, no timings
        return [json.loads(item.payload.get_bytes()) for item in items]


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> Iterator[Outbox]:
    """Started by our own code with our own options, and pointed at a box."""
    box, start = Outbox(), sentry_sdk.init
    monkeypatch.setattr(sentry_sdk, "init", lambda **options: start(**options, transport=box))
    monkeypatch.setattr(settings, "sentry_dsn", "http://public@127.0.0.1:1/1")
    monkeypatch.setattr(settings, "release", "abc123")
    observability.configure_error_tracking()
    yield box
    sentry_sdk.get_client().close(timeout=0)
    sentry_sdk.get_global_scope().set_client(None)


@pytest.fixture
def breaking() -> Iterator[TestClient]:
    """A site whose database fails in the middle of a request, with everything in scope."""
    from shelf.main import app

    def database() -> None:
        phone, email = PRIVATE["their number"], PRIVATE["what the error said"]
        raise RuntimeError(f"{email} for {phone}")

    app.dependency_overrides[get_db] = database
    client = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
    client.cookies.set(sessions.COOKIE, PRIVATE["the session, which is the credential"])
    client.headers["user-agent"] = PRIVATE["a header"]
    yield client
    app.dependency_overrides.clear()


class TestAnErrorIsReported:
    def test_a_page_that_breaks(self, outbox: Outbox, breaking: TestClient) -> None:
        assert breaking.get("/files").status_code == 500

        (event,) = outbox.events  # once, though uvicorn and the framework both see it
        (raised,) = event["exception"]["values"]
        assert raised["type"] == "RuntimeError"
        frames = raised["stacktrace"]["frames"]
        assert frames[-1]["function"] == "database"  # where to look
        assert "raise RuntimeError" in frames[-1]["context_line"]
        assert event["transaction"] == "/files"
        assert event["release"] == "abc123"

    def test_a_line_we_logged_as_an_error(self, outbox: Outbox) -> None:
        """The cancel page answers 200 when Razorpay fails, so this line is the alarm."""
        logging.getLogger("shelf.router").error("could not cancel", extra={"user_id": 41})

        (event,) = outbox.events
        assert event["logentry"]["message"] == "could not cancel"
        assert event["extra"]["user_id"] == 41  # the ids our logs already hold

    def test_an_ordinary_line_is_not(self, outbox: Outbox, web: TestClient) -> None:
        logging.getLogger("shelf.router").warning("nothing much")
        web.get("/files")
        web.get("/no-such-page")
        assert outbox.events == []


class TestNothingOfTheirsLeaves:
    @pytest.mark.parametrize(
        "path",
        [
            f"/files/search?q={PRIVATE['what they searched for']}",
            f"/f/{PRIVATE['a login link']}?to=cancel",
        ],
    )
    def test_whatever_page_it_was(
        self, outbox: Outbox, breaking: TestClient, path: str
    ) -> None:
        breaking.get(path)
        assert outbox.events
        for what, secret in PRIVATE.items():
            assert secret not in outbox.raw, what

    def test_nor_a_form_they_sent(self, outbox: Outbox, breaking: TestClient) -> None:
        breaking.post("/files/account/cancel", data={"phone": PRIVATE["their number"]})
        assert outbox.events
        assert PRIVATE["their number"] not in outbox.raw

    def test_nor_what_was_filled_into_a_log_line(self, outbox: Outbox) -> None:
        """Ours never do this. A library's might."""
        logging.getLogger("some.library").error("bad row %s", PRIVATE["their number"])
        (event,) = outbox.events
        assert event["logentry"] == {"message": "bad row %s"}
        assert PRIVATE["their number"] not in outbox.raw

    def test_an_address_that_never_became_a_page_is_not_named(self) -> None:
        """Until a route matches, the name of the request is its whole address."""
        raw = {"transaction": "/f/a-real-login-token", "transaction_info": {"source": "url"}}
        assert "transaction" not in observability._scrub(raw, {})  # type: ignore[arg-type]

    def test_what_a_new_sdk_adds_stays_here(self) -> None:
        """Which is why it is a list of what may go."""
        surprise = {"level": "error", "user": {"ip": "1.2.3.4"}, "screenshot": "everything"}
        assert observability._scrub(surprise, {}) == {"level": "error"}  # type: ignore[arg-type]


class TestItIsOptional:
    @pytest.fixture(autouse=True)
    def without(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(settings, "sentry_dsn", "")
        monkeypatch.setattr(sentry_sdk, "init", lambda **_: pytest.fail("it started"))

    def test_no_address_means_nothing_starts(self) -> None:
        observability.configure_error_tracking()

    def test_production_without_it_starts_and_says_so(
        self, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
    ) -> None:
        monkeypatch.setattr(observability.logger.parent, "propagate", True)
        monkeypatch.setattr(settings, "app_env", "prod")
        observability.configure_error_tracking()
        assert "SENTRY_DSN" in caplog.text


def test_render_says_which_build_it_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("RENDER_GIT_COMMIT", "f2b8a49")
    monkeypatch.delenv("RELEASE", raising=False)
    config = Settings(database_url="postgresql+psycopg://u:p@localhost/db", _env_file=None)  # type: ignore[call-arg]
    assert config.release == "f2b8a49"
