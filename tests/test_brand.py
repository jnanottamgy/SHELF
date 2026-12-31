"""The brand's files: that they exist, that they are ours, and that they are cached.

A missing picture is a page that looks broken to a student and healthy to every
other test here, because the HTML around it is perfect. So these follow every
``/static`` link on every page and open it.
"""

import json
import re
import subprocess
import sys
from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from shelf.assets import STATIC, asset
from shelf.config import settings
from shelf.google import FakeGoogle
from shelf.models import Resource
from shelf.router import templates
from tests.conftest import make_student, sign_in, sign_in_with_google
from tests.test_pages import stock

PUBLIC = (
    "/",
    "/done",
    "/terms",
    "/privacy",
    "/refunds",
    "/cancel",
    "/contact",
    "/fair-play",
    "/nothing-here",
    "/files",  # signed out: the gate
)
LINK = re.compile(r"/static/[^\s\"'),]+")


DRAWN = frozenset(
    re.findall(r'<symbol id="([^"]+)"', (STATIC / "brand/icons.svg").read_text(encoding="utf-8"))
)


def _open_everything(web: TestClient, page: str) -> None:
    links = set(LINK.findall(page))
    assert links
    for link in links:
        address, _, icon = link.partition("#")
        assert web.get(address).status_code == 200, address
        # A name the icon file does not hold draws nothing, and nothing says so.
        assert not icon or icon in DRAWN, icon


class TestTheFiles:
    @pytest.mark.parametrize("path", PUBLIC)
    def test_every_file_a_public_page_asks_for_is_there(self, web: TestClient, path: str) -> None:
        _open_everything(web, web.get(path).text)

    def test_every_file_a_library_page_asks_for_is_there(
        self, web: TestClient, db_session: Session
    ) -> None:
        student = make_student(db_session)
        made = stock(db_session, student)
        sign_in(web, db_session, student)
        for path in (
            "/files",
            "/files/terms",
            f"/files/t/{made.term.id}",
            f"/files/s/{made.dbms.id}",
            f"/files/s/{made.dbms.id}/material",
            "/files/misc",
            "/files/search?q=nothing-matches-this",
            "/files/deadlines",
            "/files/reminders",
            "/files/account",
            "/files/r/999999",
        ):
            _open_everything(web, web.get(path).text)

    def test_a_name_with_no_file_behind_it_fails_loudly(self) -> None:
        with pytest.raises(FileNotFoundError):
            asset("brand/no-such-picture.webp")

    def test_the_manifest_points_at_real_icons(self, web: TestClient) -> None:
        manifest = json.loads((STATIC / "brand/site.webmanifest").read_text())
        for icon in manifest["icons"]:
            assert web.get(icon["src"]).status_code == 200, icon["src"]

    def test_the_file_types_do_not_depend_on_the_machine(self) -> None:
        """A laptop has /etc/mime.types and the production image does not, so
        this asks a Python that has been told there is none."""
        code = (
            "import mimetypes; mimetypes.knownfiles.clear(); import shelf.assets;"
            "print(*(mimetypes.guess_type(f)[0] for f in ('a.webp', 'a.woff2', 'a.svg')))"
        )
        said = subprocess.run(
            [sys.executable, "-c", code], capture_output=True, text=True, check=True
        )
        assert said.stdout.split() == ["image/webp", "font/woff2", "image/svg+xml"]

    def test_the_browsers_own_favicon_request_is_answered(self, web: TestClient) -> None:
        response = web.get("/favicon.ico")
        assert response.status_code == 200
        assert response.headers["content-type"] == "image/x-icon"


class TestCaching:
    def test_a_versioned_file_is_kept_for_a_year(self, web: TestClient) -> None:
        """A student on mobile data pays for a font once."""
        response = web.get(asset("brand/fonts/sora-800.woff2"))
        assert "immutable" in response.headers["cache-control"]

    def test_a_bare_url_is_not(self, web: TestClient) -> None:
        """It can change underneath them, so it must not be kept for long."""
        response = web.get("/static/brand/fonts/sora-800.woff2")
        assert "immutable" not in response.headers["cache-control"]
        assert "max-age=3600" in response.headers["cache-control"]

    def test_the_version_follows_the_contents(self) -> None:
        svg, ico = asset("brand/favicon.svg"), asset("brand/favicon.ico")
        assert re.fullmatch(r"/static/brand/favicon\.svg\?v=[0-9a-f]{10}", svg)
        assert svg.partition("?")[2] != ico.partition("?")[2]


class TestNobodyElseIsTold:
    @pytest.mark.parametrize("path", PUBLIC)
    def test_no_page_loads_anything_from_another_company(self, web: TestClient, path: str) -> None:
        """Fonts came from Google, which told Google who was reading the privacy
        policy. Links out are fine; things the browser fetches by itself are not."""
        page = web.get(path).text
        fetched = re.findall(r"(?:src|srcset|imagesrcset)=\"(https?://[^\"]+)", page)
        fetched += re.findall(r"<link[^>]+href=\"(https?://[^\"]+)", page)
        fetched += re.findall(r"url\([\"']?(https?://[^\"')]+)", page)
        assert fetched == []

    def test_the_front_page_never_puts_a_phone_number_in_a_url(self, web: TestClient) -> None:
        """Its last form used to send the number to /auth/google as ?hint=,
        where nothing read it and every access log kept it."""
        page = web.get("/").text
        assert 'type="tel"' not in page
        assert 'action="/auth/google"' not in page


class TestTheFrontPage:
    def test_the_link_preview_is_a_whole_url(
        self, web: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """A relative og:image is no image at all in a class group."""
        monkeypatch.setattr(settings, "site_url", "https://shelf.example/")
        page = web.get("/").text
        picture = "https://shelf.example/static/brand/link-preview"
        assert f'property="og:image" content="{picture}' in page

    def test_the_price_per_day_is_worked_out_not_typed(self, web: TestClient) -> None:
        page = web.get("/").text
        assert "₹3 a day" in page  # 89 / 30, rounded
        assert "₹89 a month" in page

    def test_the_button_matches_who_is_looking(self, web: TestClient, google: FakeGoogle) -> None:
        assert "Continue with Google" in web.get("/").text
        sign_in_with_google(web, google)
        page = web.get("/").text
        assert "Buy now, ₹89 a month" in page
        assert "Continue with Google" not in page


class TestWhatAFileIsCalled:
    @pytest.mark.parametrize(
        ("mime", "kind"),
        [
            ("application/pdf", "PDF"),
            ("image/jpeg", "IMG"),
            ("application/vnd.openxmlformats-officedocument.wordprocessingml.document", "DOC"),
            # Both of these say "officedocument" too, and used to be called DOC.
            ("application/vnd.openxmlformats-officedocument.spreadsheetml.sheet", "XLS"),
            ("application/vnd.openxmlformats-officedocument.presentationml.presentation", "PPT"),
            ("application/msword", "DOC"),
            ("application/vnd.ms-excel", "XLS"),
            ("application/vnd.ms-powerpoint", "PPT"),
            ("text/plain", "FILE"),
        ],
    )
    def test_the_label_is_what_the_student_would_call_it(self, mime: str, kind: str) -> None:
        now = datetime.now(tz=UTC)
        page = templates.env.from_string(
            '{% import "_icons.html" as icon %}{{ icon.file(resource, "qb") }}'
        ).render(resource=Resource(mime_type=mime, storage_ref="x", created_at=now))
        assert f'aria-label="{kind}"' in page
        assert f"#file-{kind.lower()}" in page
        assert 'class="ftype qb"' in page

    def test_a_note_has_no_file_behind_it(self) -> None:
        page = templates.env.from_string(
            '{% import "_icons.html" as icon %}{{ icon.file(resource) }}'
        ).render(resource=Resource(mime_type=None, storage_ref=None))
        assert 'aria-label="NOTE"' in page
