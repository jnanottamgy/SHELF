"""One file on its way out: what it is called, what the browser may do with it, and how it is sent.

A student sees none of this until it goes wrong, and then it is a file that will not open the
night before an exam. The awkward names here are real ones: a caption typed on two lines, and
"Unit 2.1", which has a dot in it and no extension.
"""

import asyncio
import io
import tracemalloc
from collections.abc import Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from botocore.response import StreamingBody
from botocore.stub import Stubber
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from shelf import download
from shelf.config import settings
from shelf.models import Resource, Subject, Term, User
from shelf.naming import disposition, filename_for
from shelf.storage import (
    CHUNK,
    ByteRange,
    DiskStore,
    MemoryStore,
    ObjectStore,
    Opened,
    OutOfRange,
    R2Store,
    StorageError,
)
from tests.conftest import make_student, sign_in

NOW = datetime.now(tz=UTC)
PDF = "application/pdf"
TEN = b"0123456789"


def filed(db: Session, user: User, **kwargs: Any) -> Resource:
    """One file on a shelf, named and typed however the test needs."""
    term = Term(user_id=user.id, sequence_no=5, is_active=True, created_at=NOW)
    db.add(term)
    db.flush()
    subject = Subject(user_id=user.id, term_id=term.id, name="DBMS", created_at=NOW)
    db.add(subject)
    db.flush()
    resource = Resource(
        user_id=user.id, subject_id=subject.id, status="ready", created_at=NOW, **kwargs
    )
    db.add(resource)
    db.commit()
    return resource


@pytest.fixture
def student(web: TestClient, db_session: Session) -> User:
    student = make_student(db_session)
    sign_in(web, db_session, student)
    return student


class TestWhatItIsCalled:
    @pytest.mark.parametrize(
        ("title", "stored", "name"),
        [
            # Everything after the last dot used to pass for the extension.
            ("Unit 2.1 diagram", "u/1/a.jpg", "Unit 2.1 diagram.jpg"),
            ("Dr. Rao's timetable", "u/1/a.png", "Dr. Rao's timetable.png"),
            ("notes.pdf", "u/1/a.pdf", "notes.pdf"),  # said already, so not said twice
            ("dbms unit 3\nimportant", "u/1/a.jpg", "dbms unit 3 important.jpg"),
            ("a\ttab and\x00 a null", "u/1/a.jpg", "a tab and a null.jpg"),
            ('the "real" CN/DCN paper', "u/1/a.pdf", "the 'real' CN-DCN paper.pdf"),
            ("..\\..\\etc", "u/1/a.pdf", "..-..-etc.pdf"),
            ("notes\u202egpj.exe", "u/1/a.exe", "notes gpj.exe"),  # would read "exe.jpg"
            ("ನೋಟ್ಸ್", "u/1/a.pdf", "ನೋಟ್ಸ್.pdf"),
            ("\n", "u/1/a.jpg", "file.jpg"),
        ],
    )
    def test_a_file_known_only_by_what_the_student_said(
        self, title: str, stored: str, name: str
    ) -> None:
        assert filename_for(Resource(title=title, storage_ref=stored)) == name

    @pytest.mark.parametrize(
        ("filename", "stored", "name"),
        [
            ("CN u5.pdf", "u/1/a.bin", "CN u5.pdf"),  # its own ending is the truth
            ("Unit 2.1 notes", "u/1/a.docx", "Unit 2.1 notes.docx"),
            ("papers.7z", "u/1/a", "papers.7z"),
            ("x" * 90 + ".pdf", "u/1/a.pdf", "x" * 60 + ".pdf"),
        ],
    )
    def test_a_file_that_arrived_with_a_name(
        self, filename: str, stored: str, name: str
    ) -> None:
        resource = Resource(filename=filename, title="something else", storage_ref=stored)
        assert filename_for(resource) == name

    def test_a_name_in_kannada_still_has_a_plain_one_for_old_browsers(self) -> None:
        header = disposition("ನೋಟ್ಸ್.pdf", inline=True)
        assert 'filename="file.pdf"' in header  # not ".pdf", which phones hide
        assert "filename*=UTF-8''%E0%B2%A8" in header

    def test_a_caption_on_two_lines_still_opens(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User
    ) -> None:
        """A photo has no filename, so its caption is its name, and a line break in a header
        is a file that never opens."""
        store.put("u/1/a.jpg", b"jpeg")
        photo = filed(
            db_session, student, title="line one\r\nline two", storage_ref="u/1/a.jpg",
            mime_type="image/jpeg",
        )

        response = web.get(f"/files/r/{photo.id}")

        assert response.content == b"jpeg"
        header = response.headers["content-disposition"]
        assert header.isprintable()
        assert 'filename="line one line two.jpg"' in header


class TestWhatTheBrowserMayDo:
    @pytest.mark.parametrize("mime", sorted(download.INLINE))
    def test_these_open(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User, mime: str
    ) -> None:
        store.put("k", TEN)
        resource = filed(db_session, student, title="x", storage_ref="k", mime_type=mime)
        header = web.get(f"/files/r/{resource.id}").headers["content-disposition"]
        assert header.startswith("inline")

    @pytest.mark.parametrize(
        "mime",
        ["image/svg+xml", "text/html", "application/xhtml+xml", "image/heic", "text/xml", None],
    )
    def test_everything_else_is_saved(
        self,
        web: TestClient,
        db_session: Session,
        store: MemoryStore,
        student: User,
        mime: str | None,
    ) -> None:
        """An SVG is a web page that says it is a picture. Opened here, its script is ours."""
        store.put("k", b"<svg><script>steal()</script></svg>")
        resource = filed(db_session, student, title="x", storage_ref="k", mime_type=mime)
        header = web.get(f"/files/r/{resource.id}").headers["content-disposition"]
        assert header.startswith("attachment")

    def test_a_type_we_cannot_read_is_never_passed_on(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User
    ) -> None:
        store.put("k", TEN)
        resource = filed(
            db_session, student, title="x", storage_ref="k", mime_type="not a type\r\nX: y"
        )
        headers = web.get(f"/files/r/{resource.id}").headers
        assert headers["content-type"] == "application/octet-stream"

    def test_what_is_opened_can_run_nothing(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User
    ) -> None:
        store.put("k", TEN)
        picture = filed(db_session, student, title="x", storage_ref="k", mime_type="image/png")
        policy = web.get(f"/files/r/{picture.id}").headers["content-security-policy"]
        assert "default-src 'none'" in policy
        assert "sandbox" in policy

    def test_a_pdf_is_not_sandboxed_because_older_chromes_then_show_nothing(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User
    ) -> None:
        store.put("k", b"%PDF-1.7")
        paper = filed(db_session, student, title="x", storage_ref="k", mime_type=PDF)
        policy = web.get(f"/files/r/{paper.id}").headers["content-security-policy"]
        assert "default-src 'none'" in policy
        assert "sandbox" not in policy


class TestInParts:
    """What a phone's PDF viewer does, and what a dropped download needs to carry on."""

    @pytest.fixture
    def paper(self, db_session: Session, store: MemoryStore, student: User) -> str:
        store.put("k", TEN)
        found = filed(db_session, student, filename="p.pdf", storage_ref="k", mime_type=PDF)
        return f"/files/r/{found.id}"

    def test_the_whole_file_says_it_can_be_had_in_parts(
        self, web: TestClient, paper: str
    ) -> None:
        response = web.get(paper)
        assert response.status_code == 200
        assert response.headers["accept-ranges"] == "bytes"
        assert response.headers["content-length"] == "10"

    @pytest.mark.parametrize(
        ("asked", "sent", "span"),
        [
            ("bytes=0-3", b"0123", "bytes 0-3/10"),
            ("bytes=4-", b"456789", "bytes 4-9/10"),
            ("bytes=-2", b"89", "bytes 8-9/10"),  # the end first: where a PDF keeps its index
            ("bytes=0-", TEN, "bytes 0-9/10"),
            ("bytes=7-500", b"789", "bytes 7-9/10"),
            ("bytes=-500", TEN, "bytes 0-9/10"),
        ],
    )
    def test_one_part(
        self, web: TestClient, paper: str, asked: str, sent: bytes, span: str
    ) -> None:
        response = web.get(paper, headers={"Range": asked})
        assert (response.status_code, response.content) == (206, sent)
        assert response.headers["content-range"] == span
        assert response.headers["content-length"] == str(len(sent))

    @pytest.mark.parametrize("asked", ["bytes=0-1,4-5", "bytes=5-2", "bytes=-", "lines=1-2"])
    def test_what_we_do_not_follow_gets_the_whole_file(
        self, web: TestClient, paper: str, asked: str
    ) -> None:
        response = web.get(paper, headers={"Range": asked})
        assert (response.status_code, response.content) == (200, TEN)

    @pytest.mark.parametrize("asked", ["bytes=10-", "bytes=-0"])
    def test_a_part_that_is_not_there(self, web: TestClient, paper: str, asked: str) -> None:
        response = web.get(paper, headers={"Range": asked})
        assert response.status_code == 416
        assert response.headers["content-range"] == "bytes */10"

    def test_a_download_never_ends_as_half_of_two_files(
        self, web: TestClient, db_session: Session, store: MemoryStore, paper: str
    ) -> None:
        """"Replace that with this one" moves the new file onto the old row, at the same
        address, while an earlier download of it may still be waiting to carry on."""
        version = web.get(paper).headers["etag"]
        rest = {"Range": "bytes=5-", "If-Range": version}
        assert web.get(paper, headers=rest).status_code == 206

        store.put("newer", b"a different file")
        row = db_session.get(Resource, int(paper.rpartition("/")[2]))
        assert row is not None
        row.storage_ref = "newer"
        db_session.commit()

        again = web.get(paper, headers=rest)
        assert (again.status_code, again.content) == (200, b"a different file")
        assert "newer" not in again.headers["etag"]

    def test_somebody_elses_part_is_still_somebody_elses(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User
    ) -> None:
        store.put("theirs", TEN)
        other = make_student(db_session, "919000000002")
        found = filed(db_session, other, title="x", storage_ref="theirs", mime_type=PDF)
        response = web.get(f"/files/r/{found.id}", headers={"Range": "bytes=0-3"})
        assert "Not found" in response.text
        assert "0123" not in response.text


class TestNeverAllOfItInMemory:
    def test_a_big_file_costs_one_chunk(self, tmp_path: Path) -> None:
        """Four 100 MB files at once used to be a dead worker, and everybody's page with it."""
        size = 24 * 1024 * 1024
        with (tmp_path / "big").open("wb") as file:
            file.truncate(size)
        opened = DiskStore(tmp_path).open("big")

        tracemalloc.start()
        try:
            sent = sum(len(chunk) for chunk in opened.chunks)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
            opened.close()

        assert sent == opened.size == size
        assert peak < 4 * CHUNK

    def test_the_page_opens_it_and_never_reads_it_whole(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        store.put("k", TEN)
        resource = filed(db_session, student, title="x", storage_ref="k", mime_type=PDF)
        opened = store.open("k")
        monkeypatch.setattr(store, "open", lambda key, part=None: opened)
        monkeypatch.setattr(store, "get", lambda key: pytest.fail("read the whole file"))
        assert web.get(f"/files/r/{resource.id}").content == TEN

    def test_it_holds_no_database_connection_while_it_sends(
        self, web: TestClient, db_session: Session, store: MemoryStore, student: User,
        monkeypatch: pytest.MonkeyPatch,
    ) -> None:
        """A slow download is minutes, and the pool is fifteen."""
        store.put("k", TEN)
        resource = filed(db_session, student, title="x", storage_ref="k", mime_type=PDF)
        held: list[bool] = []
        real = store.open

        def watched(key: str, part: ByteRange | None = None) -> Opened:
            held.append(db_session.in_transaction())
            return real(key, part)

        monkeypatch.setattr(store, "open", watched)
        web.get(f"/files/r/{resource.id}")
        assert held == [False]

    def test_a_phone_that_goes_away_does_not_leave_the_file_open(self) -> None:
        closed: list[bool] = []

        def chunks() -> Iterator[bytes]:
            yield b"one"
            yield b"two"

        opened = Opened(6, 0, 6, False, chunks(), lambda: closed.append(True))
        response = download.send(Resource(title="x", storage_ref="k", mime_type=PDF), opened)

        async def gone(message: Any) -> None:
            if message["type"] == "http.response.body":
                raise OSError("the phone went into a lift")

        async def quiet() -> dict[str, Any]:
            await asyncio.sleep(60)
            return {"type": "http.disconnect"}

        scope = {"type": "http", "method": "GET", "headers": [], "asgi": {"spec_version": "2.4"}}
        with pytest.raises(Exception):  # noqa: B017 - how it says so is Starlette's business
            asyncio.run(response(scope, quiet, gone))
        assert closed == [True]


def _r2(monkeypatch: pytest.MonkeyPatch) -> tuple[R2Store, Stubber]:
    """The real store, against answers shaped the way the S3 API gives them."""
    monkeypatch.setattr(settings, "r2_account_id", "account")
    monkeypatch.setattr(settings, "r2_bucket_name", "bucket")
    monkeypatch.setattr(settings, "r2_access_key_id", "id")
    monkeypatch.setattr(settings, "r2_secret_access_key", "secret")
    store = R2Store()
    return store, Stubber(store._client)


def _body(data: bytes, claims: int | None = None) -> StreamingBody:
    return StreamingBody(io.BytesIO(data), claims if claims is not None else len(data))


class TestFromR2:
    def test_all_of_it(self, monkeypatch: pytest.MonkeyPatch) -> None:
        store, r2 = _r2(monkeypatch)
        r2.add_response(
            "get_object", {"Body": _body(TEN), "ContentLength": 10},
            {"Bucket": "bucket", "Key": "k"},
        )
        with r2:
            opened = store.open("k")
            assert (opened.size, opened.length, opened.partial) == (10, 10, False)
            assert b"".join(opened.chunks) == TEN

    @pytest.mark.parametrize(
        ("part", "asked"),
        [
            (ByteRange(4, None), "bytes=4-"),
            (ByteRange(4, 9), "bytes=4-9"),
            (ByteRange(None, 6), "bytes=-6"),
        ],
    )
    def test_a_part_is_r2s_to_cut(
        self, monkeypatch: pytest.MonkeyPatch, part: ByteRange, asked: str
    ) -> None:
        """Asking R2 for the part is the point: fetching it all to send a little is the
        whole file again, only slower."""
        store, r2 = _r2(monkeypatch)
        r2.add_response(
            "get_object",
            {"Body": _body(TEN[4:]), "ContentLength": 6, "ContentRange": "bytes 4-9/10"},
            {"Bucket": "bucket", "Key": "k", "Range": asked},
        )
        with r2:
            opened = store.open("k", part)
            assert (opened.size, opened.first, opened.length, opened.partial) == (10, 4, 6, True)
            assert b"".join(opened.chunks) == TEN[4:]

    def test_a_part_past_the_end_says_how_long_the_file_is(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store, r2 = _r2(monkeypatch)
        r2.add_client_error("get_object", "InvalidRange", http_status_code=416)
        r2.add_response("head_object", {"ContentLength": 10}, {"Bucket": "bucket", "Key": "k"})
        with r2, pytest.raises(OutOfRange) as past:
            store.open("k", ByteRange(99, None))
        assert past.value.size == 10

    def test_a_file_that_is_not_there_is_said_before_the_first_byte(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store, r2 = _r2(monkeypatch)
        r2.add_client_error("get_object", "NoSuchKey", http_status_code=404)
        with r2, pytest.raises(StorageError):
            store.open("k")

    def test_a_connection_lost_half_way_is_an_error_not_a_short_file(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        store, r2 = _r2(monkeypatch)
        r2.add_response("get_object", {"Body": _body(b"012", claims=10), "ContentLength": 10})
        with r2, pytest.raises(StorageError):
            b"".join(store.open("k").chunks)


@pytest.mark.parametrize("kind", ["memory", "disk"])
class TestTheStandIns:
    """They have to cut a file exactly where R2 would, or a laptop proves nothing."""

    @pytest.fixture
    def stand_in(self, kind: str, tmp_path: Path) -> ObjectStore:
        made: ObjectStore = MemoryStore() if kind == "memory" else DiskStore(tmp_path)
        made.put("k", TEN)
        made.put("empty", b"")
        return made

    def test_a_part(self, stand_in: ObjectStore) -> None:
        opened = stand_in.open("k", ByteRange(None, 3))
        assert (opened.size, opened.first, b"".join(opened.chunks)) == (10, 7, b"789")
        opened.close()

    def test_a_file_with_nothing_in_it(self, stand_in: ObjectStore) -> None:
        opened = stand_in.open("empty")
        assert (opened.size, opened.length, b"".join(opened.chunks)) == (0, 0, b"")
        opened.close()
        with pytest.raises(OutOfRange):
            stand_in.open("empty", ByteRange(0, None))

    def test_one_that_is_not_there(self, stand_in: ObjectStore) -> None:
        with pytest.raises(StorageError):
            stand_in.open("nothing")

