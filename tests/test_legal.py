"""The published policies, and the refusal to ship one that names nobody.

A policy page reading "[GRIEVANCE OFFICER NAME]" is worse than no page at all:
it is a published admission that nobody read it before putting it in front of
customers, and it is the first document a payment aggregator or a regulator
opens. The failure is silent -- the page renders, the site deploys, the
brackets sit there for months.

So the test that matters here is not that the pages render. It is that a
production process **refuses to start** while any of them would.
"""

import re
from datetime import UTC, datetime, timedelta
from html import unescape

import pytest
from fastapi.testclient import TestClient

from shelf import legal
from shelf.config import Settings
from shelf.fair_play import TRICKS
from shelf.google import FakeGoogle
from tests.conftest import sign_in_with_google

# Everything a live site needs, so each test can spoil exactly one thing.
_FILLED = {
    "database_url": "postgresql+psycopg://u:real@db.example.com:5432/aa",
    "app_env": "prod",
    "legal_entity": "Example Labs",
    "legal_entity_type": "sole proprietorship",
    "legal_address": "12 Example Road, Bengaluru 560001",
    "support_email": "hello@example.in",
    "support_phone": "+91 80 4000 0000",
    "grievance_officer": "A. Example",
    "grievance_email": "privacy@example.in",
    "jurisdiction_city": "Bengaluru",
    "policy_effective_date": "2026-10-01",
    "hosting_company": "Hostwell",
    "hosting_country": "Singapore",
    "database_company": "Tablekeeper",
    "database_country": "Germany",
    "ai_company": "Thinkery",
    "ai_country": "the United States",
    "fair_play_checked_on": "2026-12-01",
}


def _settings(**overrides: object) -> Settings:
    return Settings(**{**_FILLED, **overrides})  # type: ignore[arg-type]


def _words(page: str) -> str:
    """The page as it is read: no tags, and a sentence whole however it was wrapped."""
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", page)).split()).replace(" ,", ",")


class TestTheRefusalToShipHalfFinished:
    def test_a_complete_site_starts(self) -> None:
        legal.check(_settings())

    @pytest.mark.parametrize("field", sorted(legal.REQUIRED))
    def test_any_blank_detail_stops_production(self, field: str) -> None:
        """Every one of these is printed verbatim on a published page."""
        with pytest.raises(legal.IncompletePolicies):
            legal.check(_settings(**{field: ""}))

    def test_it_names_everything_missing_at_once(self) -> None:
        """A deploy cycle costs minutes; finding four blanks one restart at a
        time is where those minutes go."""
        with pytest.raises(legal.IncompletePolicies) as raised:
            legal.check(_settings(legal_entity="", support_email="", grievance_officer=""))

        message = str(raised.value)
        assert "LEGAL_ENTITY" in message
        assert "SUPPORT_EMAIL" in message
        assert "GRIEVANCE_OFFICER" in message

    def test_development_warns_and_carries_on(self) -> None:
        """Working on the site must not require a registered company."""
        legal.check(_settings(app_env="dev", legal_entity="", grievance_officer=""))

    def test_a_blank_renders_as_a_bracket_not_as_nothing(self) -> None:
        """A sentence that silently loses its subject reads as a typo; a
        bracket reads as a task."""
        rendered = legal.details(_settings(app_env="dev", jurisdiction_city="", ai_company=""))
        assert rendered.jurisdiction.startswith("[")
        assert rendered.ai_company.startswith("[THE AI COMPANY")

    @pytest.mark.parametrize("field", legal.DATES)
    @pytest.mark.parametrize("value", ["soon", "01-01-2027", "2027-02-30"])
    def test_a_day_that_is_not_one_stops_production(self, field: str, value: str) -> None:
        with pytest.raises(legal.IncompletePolicies):
            legal.check(_settings(**{field: value}))

    def test_nobody_has_checked_anything_on_a_day_that_has_not_come(self) -> None:
        """/fair-play says "we checked on this day". A date in the future is a false statement."""
        next_month = (datetime.now(tz=UTC) + timedelta(days=30)).date().isoformat()
        with pytest.raises(legal.IncompletePolicies):
            legal.check(_settings(fair_play_checked_on=next_month))
        legal.check(_settings(policy_effective_date=next_month))  # a policy may start later

    def test_a_check_over_a_year_old_is_said_and_does_not_stop_the_site(
        self, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr(legal.logger.parent, "propagate", True)
        long_ago = (datetime.now(tz=UTC) - timedelta(days=400)).date().isoformat()
        legal.check(_settings(fair_play_checked_on=long_ago))
        assert "FAIR_PLAY_CHECKED_ON is over a year old" in caplog.text


@pytest.fixture
def filled(monkeypatch: pytest.MonkeyPatch) -> None:
    """The pages as a live site prints them."""
    from shelf.config import settings

    for name in legal.REQUIRED:
        monkeypatch.setattr(settings, name, _FILLED[name])


class TestThePagesThemselves:
    PAGES = ("/terms", "/privacy", "/refunds", "/cancel", "/contact", "/fair-play")

    @pytest.mark.parametrize("path", PAGES)
    def test_it_renders(self, web: TestClient, path: str) -> None:
        assert web.get(path).status_code == 200

    @pytest.mark.parametrize("path", PAGES)
    def test_it_is_reachable(self, web: TestClient, path: str) -> None:
        """A policy nobody can find is a policy that does not exist, and the
        aggregator's check looks for the link, not the URL."""
        assert f'href="{path}"' in web.get("/contact").text
        if path != "/fair-play":  # the front page's footer is where the other five are
            assert f'href="{path}"' in web.get("/").text

    @pytest.mark.parametrize("path", PAGES)
    def test_it_says_who_is_responsible(
        self, web: TestClient, path: str, filled: None
    ) -> None:
        page = web.get(path).text
        assert "Example Labs" in page
        assert "A. Example" in page  # the named human both DPDP and the e-commerce rules want

    @pytest.mark.parametrize("path", PAGES)
    def test_a_finished_one_has_no_blank_left_in_it(
        self, web: TestClient, path: str, filled: None
    ) -> None:
        page = web.get(path).text
        assert re.findall(r"\[[A-Z][A-Z' ]+\]", page) == []
        assert "Not finished" not in page
        dated = "Last checked on 1 December" if path == "/fair-play" else "In effect from 1 October"
        assert f"{dated} 2026" in page

    @pytest.mark.parametrize("path", [*PAGES, "/files", "/f/spent", "/files/account/cancel"])
    def test_nothing_a_student_reads_has_a_long_dash_in_it(
        self, web: TestClient, path: str, filled: None
    ) -> None:
        assert "—" not in web.get(path).text

    @pytest.mark.parametrize("path", ["/terms", "/privacy", "/refunds", "/cancel"])
    def test_how_long_things_are_kept_is_said_once_for_all_of_them(
        self, web: TestClient, path: str, filled: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Six pages say it. They cannot each say their own number."""
        from shelf.config import settings

        assert "90 days" in _words(web.get(path).text)
        monkeypatch.setattr(settings, "retention_days_after_lapse", 45)
        page = _words(web.get(path).text)
        assert "45 days" in page
        assert "90 days" not in page

    def test_an_unfinished_page_says_so_on_its_face(
        self, web: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Visible to whoever opens it, not only to whoever reads the logs."""
        from shelf.config import settings

        monkeypatch.setattr(settings, "grievance_officer", "")
        assert "Not finished" in web.get("/privacy").text

    def test_the_refunds_page_states_a_timeline(self, web: TestClient) -> None:
        """What a payment aggregator's activation check is actually looking for."""
        page = web.get("/refunds").text
        assert "working days" in page
        assert "original payment method" in page

    def test_a_wrong_url_is_a_branded_404_and_still_a_404(self, web: TestClient) -> None:
        """A page that looks like an error but answers 200 is worse than raw
        JSON: every crawler and monitor believes it worked."""
        response = web.get("/no-such-page")
        assert response.status_code == 404
        assert "text/html" in response.headers["content-type"]

    def test_robots_keeps_crawlers_off_the_signed_in_pages(self, web: TestClient) -> None:
        body = web.get("/robots.txt").text
        assert "Disallow: /files" in body
        assert "Disallow: /f/" in body  # sign-up links carry a one-time token


class TestThePrivacyPageIsTrue:
    """Each of these was false on the page before sign-in with Google, photos and the choice
    of companies caught up with it."""

    @pytest.fixture
    def page(self, web: TestClient, filled: None) -> str:
        return _words(web.get("/privacy").text)

    def test_it_names_every_company_and_where(self, page: str) -> None:
        """"We may share data with service providers" is not a disclosure."""
        for company in (
            "Meta", "Google", "Razorpay", "Cloudflare R2", "Sentry",
            "Hostwell", "Tablekeeper", "Thinkery",
        ):
            assert company in page
        assert (
            "run in Singapore, the database is in Germany, and the AI works in the United States"
            in page
        )

    def test_it_says_what_google_gives_us(self, page: str) -> None:
        """It said "your name, email: we never ask for any of them"."""
        assert "Your Google email address and account ID" in page
        assert "Your name and picture, from Google" in page
        assert "never put in our database" in page

    def test_it_says_photos_are_shown_to_the_ai_and_files_are_not(self, page: str) -> None:
        """It said "Not your files", and a photo is one."""
        shown, _, hidden = page.partition("It is not shown")
        assert "photos you send in the chat" in shown
        assert "what is inside your PDFs" in hidden

    def test_it_says_we_keep_when_they_agreed_and_when_they_cancelled(self, page: str) -> None:
        assert "When you accepted our terms and this policy, and which version" in page
        assert "when you cancelled" in page

    def test_it_does_not_say_the_log_has_no_number_in_it(self, page: str) -> None:
        """WhatsApp's message ids are in the assistant's log, and the number is in them."""
        assert "WhatsApp builds your number into it" in page

    def test_it_does_not_claim_to_check_an_age(self, page: str) -> None:
        assert "under 18" in page
        assert "we have no way to check it" in page


class TestTheContactPage:
    def test_a_person_comes_first_and_the_assistant_only_for_what_it_can_do(
        self, web: TestClient, filled: None, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """It sent somebody asking for a refund to a chat that cannot give one."""
        from shelf.config import settings

        monkeypatch.setattr(settings, "whatsapp_display_number", "919999999999")
        page = web.get("/contact").text
        email = page.index('href="mailto:hello@example.in"')
        phone = page.index('href="tel:+918040000000"')
        assistant = page.index("https://wa.me/919999999999")
        assert email < phone < assistant
        assert "It cannot see payments, give a refund or delete your account" in _words(page)


class TestFairPlay:
    def test_all_thirteen_are_answered(self, web: TestClient, filled: None) -> None:
        page = _words(web.get("/fair-play").text)
        assert len(TRICKS) == 13
        for trick in TRICKS:
            assert trick.name in page

    def test_it_is_dated_signed_and_claims_nobody_elses_word(
        self, web: TestClient, filled: None
    ) -> None:
        page = _words(web.get("/fair-play").text)
        assert "Example Labs checked SHELF against all thirteen on 1 December 2026" in page
        assert "No lawyer, auditor or government body has reviewed it" in page


class TestTheClaimThrottle:
    """`/verify` is unauthenticated and writes a row holding a real phone number.

    Nobody can be spammed through it — the assistant never messages a claimed
    number, which is the whole direction of the handshake — but the writing is
    unbounded without this.
    """

    def test_a_person_mistyping_their_number_is_not_blocked(
        self, web: TestClient
    ) -> None:
        """The limit has to be useless to a script and invisible to a student."""
        for attempt in range(4):
            page = web.post("/verify", data={"phone": f"987654321{attempt}"}).text
            assert "a lot of attempts" not in page

    def test_a_script_is_stopped(self, web: TestClient, google: FakeGoogle) -> None:
        """Signed in, because /verify now requires it -- which is itself part
        of the defence: a script has to hold a Google account to get this far,
        and the throttle keys on that account as well as on the address."""
        sign_in_with_google(web, google)
        blocked = False
        for attempt in range(20):
            if "a lot of attempts" in web.post(
                "/verify", data={"phone": f"90000000{attempt:02d}"}
            ).text:
                blocked = True
                break
        assert blocked

    def test_one_number_cannot_be_walked_from_many_addresses(self) -> None:
        """The per-number key, which is the one that matters: an address can be
        changed, the number being harvested cannot."""
        from shelf.throttle import Throttle

        limiter = Throttle(limit=3, window_seconds=600)
        assert all(limiter.allow("no:9876543210") for _ in range(3))
        assert not limiter.allow("no:9876543210")

    def test_the_window_really_expires(self) -> None:
        from shelf.throttle import Throttle

        limiter = Throttle(limit=2, window_seconds=60)
        assert limiter.allow("k", now=0.0)
        assert limiter.allow("k", now=1.0)
        assert not limiter.allow("k", now=2.0)
        assert limiter.allow("k", now=120.0)  # past the window

    def test_it_does_not_grow_a_key_per_address_forever(self) -> None:
        """A quiet process should not accumulate an entry for every address it
        has ever seen."""
        from shelf.throttle import Throttle

        limiter = Throttle(limit=2, window_seconds=10)
        limiter.allow("one", now=0.0)
        limiter.allow("two", now=0.0)
        limiter.allow("one", now=100.0)  # 'one' re-enters, its old hit expires
        assert len(limiter._hits["one"]) == 1
