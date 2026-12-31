"""The headers every response leaves with, whichever page it is and whoever wrote it."""

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from shelf.assets import asset
from shelf.config import settings
from shelf.db import get_db
from shelf.storage import MemoryStore
from tests.conftest import issue_link, make_student, sign_in
from tests.test_files import filed

EVERYWHERE = (
    "/", "/privacy", "/buy", "/done", "/files", "/f/not-a-token", "/auth/google",
    "/robots.txt", "/health", "/nothing-here",
)


def allowed(policy: str) -> dict[str, list[str]]:
    """The policy as {what: [from where]}, the way a browser reads it."""
    rules = (rule.split() for rule in policy.split(";"))
    return {rule[0]: rule[1:] for rule in rules if rule}


class TestEveryResponse:
    @pytest.mark.parametrize("path", [*EVERYWHERE, asset("brand/favicon.svg")])
    def test_it_is_dressed(self, web: TestClient, path: str) -> None:
        headers = web.get(path).headers
        assert headers["x-content-type-options"] == "nosniff"
        assert headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in headers["content-security-policy"]
        assert headers["referrer-policy"]

    @pytest.mark.parametrize("path", EVERYWHERE)
    def test_only_production_tells_a_browser_to_insist_on_https(
        self, web: TestClient, path: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A browser told this about localhost stays told, on a machine with no certificate."""
        assert "strict-transport-security" not in web.get(path).headers
        monkeypatch.setattr(settings, "app_env", "prod")
        assert "max-age=" in web.get(path).headers["strict-transport-security"]

    def test_a_crash_is_a_page_in_words_and_is_dressed_too(self, web: TestClient) -> None:
        """Starlette answers a crash outside every middleware, so this one is easy to miss."""
        from shelf.main import app

        def broken_database() -> None:
            raise RuntimeError("password=hunter2")

        app.dependency_overrides[get_db] = broken_database
        quiet = TestClient(app, raise_server_exceptions=False, follow_redirects=False)
        response = quiet.get("/files")

        assert response.status_code == 500
        assert "Something broke at our end" in response.text
        assert "hunter2" not in response.text
        assert response.headers["x-content-type-options"] == "nosniff"
        assert response.headers["cache-control"] == "private, no-store"


class TestWhatIsKept:
    def test_nothing_of_a_students_is(
        self, web: TestClient, db_session: Session, store: MemoryStore
    ) -> None:
        """On a shared laptop, Back after signing out must not show somebody's shelf."""
        student = make_student(db_session)
        link = issue_link(db_session, student.id, datetime.now(tz=UTC))
        store.put("k", b"notes")
        kept = filed(db_session, student, title="x", storage_ref="k", mime_type="text/plain")

        for path in (
            f"/f/{link}", f"/f/{link}", "/files", "/files/account", "/files/search?q=notes",
            f"/files/r/{kept.id}", "/files/r/999999",
        ):
            assert web.get(path).headers["cache-control"] == "private, no-store", path

    def test_the_brand_still_is(self, web: TestClient) -> None:
        assert "immutable" in web.get(asset("brand/favicon.svg")).headers["cache-control"]


class TestWhatTheNextSiteIsTold:
    @pytest.mark.parametrize(
        ("path", "said"),
        [
            # The address is the key, so not even a page of ours hears it.
            ("/f/not-a-token", "no-referrer"),
            ("/files", "same-origin"),
            ("/", "strict-origin-when-cross-origin"),
        ],
    )
    def test_by_page(self, web: TestClient, path: str, said: str) -> None:
        response = web.get(path)
        assert response.headers["referrer-policy"] == said
        assert 'name="referrer"' not in response.text  # a tag in the page would win


class TestWhatAPageMayLoad:
    @pytest.fixture
    def policy(self, web: TestClient) -> dict[str, list[str]]:
        return allowed(web.get("/").headers["content-security-policy"])

    def test_razorpays_checkout_works(self, policy: dict[str, list[str]]) -> None:
        assert "https://checkout.razorpay.com" in policy["script-src"]
        assert {"https://api.razorpay.com", "https://checkout.razorpay.com"} <= set(
            policy["frame-src"]
        )
        assert {"https://api.razorpay.com", "https://lumberjack.razorpay.com"} <= set(
            policy["connect-src"]
        )
        assert "https://*.razorpay.com" in policy["img-src"]

    def test_a_form_can_still_end_at_google(self, policy: dict[str, list[str]]) -> None:
        """Posting a number while signed out redirects there, and Chrome counts that as the
        form going there."""
        assert {"'self'", "https://accounts.google.com"} <= set(policy["form-action"])

    def test_no_other_site_may_run_script_here(self, policy: dict[str, list[str]]) -> None:
        assert policy["default-src"] == ["'self'"]
        assert set(policy["script-src"]) == {
            "'self'", "'unsafe-inline'", "https://checkout.razorpay.com"
        }
        assert policy["object-src"] == ["'none'"]
        assert policy["base-uri"] == ["'none'"]

    def test_a_file_keeps_its_own_stricter_one(
        self, web: TestClient, db_session: Session, store: MemoryStore
    ) -> None:
        student = make_student(db_session)
        sign_in(web, db_session, student)
        store.put("k", b"png")
        kept = filed(db_session, student, title="x", storage_ref="k", mime_type="image/png")
        rules = allowed(web.get(f"/files/r/{kept.id}").headers["content-security-policy"])
        assert rules["default-src"] == ["'none'"]
        assert "script-src" not in rules
