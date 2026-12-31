"""Object storage for the files students forward.

Infrastructure, beside ``db.py``: it knows how to put bytes somewhere and get
them back, nothing about what a resource is.

R2 speaks the S3 API, so this is boto3 against Cloudflare's endpoint. R2 is the
choice because egress is free -- a student retrieving a file is the product's
most common write-once-read-many action, and every other provider bills it.

``storage_ref`` is the **key**, never a URL. Signed URLs expire and endpoints get
migrated; a key stays true, and the row outlives both.

A file is **opened, not read**. WhatsApp lets a student send 100 MB, and four of those
held in memory at once is a dead worker, so what a browser is given leaves here a chunk
at a time.
"""

import io
import logging
import os
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import lru_cache
from mimetypes import guess_extension
from pathlib import Path
from typing import Annotated, Any, BinaryIO, Protocol

import boto3
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import Depends

from shelf.config import settings

logger = logging.getLogger(__name__)

STORAGE_TIMEOUT_SECONDS = 20
#: How much of one file is in memory at a time.
CHUNK = 256 * 1024
#: Files on their way out at once before boto3 stops keeping connections to reuse.
CONNECTIONS = 50


class StorageError(RuntimeError):
    """Put or get failed. The turn decides what to tell the student."""


class OutOfRange(Exception):
    """Asked for a part that starts after the file ends. ``size`` is what there is."""

    def __init__(self, size: int) -> None:
        super().__init__(f"only {size} bytes")
        self.size = size


@dataclass(frozen=True)
class ByteRange:
    """Part of a file, the way a browser asks: from ``first`` to ``last``, either end open.

    With no ``first``, ``last`` counts back from the end: the last 500 bytes, not byte 500.
    """

    first: int | None
    last: int | None

    def within(self, size: int) -> tuple[int, int]:
        """The first and last byte to send, for a file this long."""
        end = size - 1
        if self.first is None:
            start = max(size - (self.last or 0), 0)
        else:
            start = self.first
            end = end if self.last is None else min(self.last, end)
        if start > end:
            raise OutOfRange(size)
        return start, end

    def __str__(self) -> str:
        ends = ("" if end is None else str(end) for end in (self.first, self.last))
        return f"bytes={'-'.join(ends)}"


@dataclass(frozen=True)
class Opened:
    """A file that is there and has not been read yet. Whoever opens one closes it."""

    size: int  # all of it, whatever part was asked for
    first: int
    length: int
    partial: bool
    chunks: Iterator[bytes]
    close: Callable[[], object]


def _opened(file: BinaryIO, size: int, part: ByteRange | None) -> Opened:
    """The two stand-ins, which can seek, unlike an HTTP body."""
    first, last = part.within(size) if part else (0, size - 1)
    length = last - first + 1
    file.seek(first)

    def chunks() -> Iterator[bytes]:
        left = length
        while left and (chunk := file.read(min(CHUNK, left))):
            left -= len(chunk)
            yield chunk

    return Opened(size, first, length, part is not None, chunks(), file.close)


def build_key(user_id: int, mime_type: str | None) -> str:
    """Per-student prefix, random name, best-effort extension.

    The student's filename is never the key: two people send ``notes.pdf`` on the
    same day and one would overwrite the other. The real name lives on
    ``resources.title`` where it belongs.
    """
    suffix = guess_extension(mime_type) if mime_type else None
    return f"u/{user_id}/{uuid.uuid4().hex}{suffix or ''}"


class ObjectStore(Protocol):
    def put(self, key: str, data: bytes, content_type: str | None = None) -> str:
        """Store bytes. Returns the key, which is what goes in ``storage_ref``."""
        ...

    def get(self, key: str) -> bytes:
        """Fetch bytes back for a retrieval."""
        ...

    def open(self, key: str, part: ByteRange | None = None) -> Opened:
        """The same bytes, a chunk at a time. Whatever is wrong is raised here, before the
        first one, while there is still a page to show instead.
        """
        ...

    def delete(self, key: str) -> None:
        """Remove one object. Erasure is not erasure while the file survives.

        Deliberately idempotent: an object already gone is a success, because
        the caller is working from database rows and a partly-finished earlier
        erasure must be completable rather than permanently stuck.
        """
        ...


class R2Store:
    """Real Cloudflare R2 over the S3 API."""

    def __init__(self) -> None:
        self._bucket = settings.r2_bucket_name
        self._client = boto3.client(
            "s3",
            endpoint_url=f"https://{settings.r2_account_id}.r2.cloudflarestorage.com",
            aws_access_key_id=settings.r2_access_key_id,
            aws_secret_access_key=settings.r2_secret_access_key,
            # R2 ignores the region but boto3 insists on one being present.
            region_name="auto",
            config=Config(
                connect_timeout=STORAGE_TIMEOUT_SECONDS,
                read_timeout=STORAGE_TIMEOUT_SECONDS,
                retries={"max_attempts": 3, "mode": "standard"},
                max_pool_connections=CONNECTIONS,
            ),
        )

    def put(self, key: str, data: bytes, content_type: str | None = None) -> str:
        extra = {"ContentType": content_type} if content_type else {}
        try:
            self._client.put_object(Bucket=self._bucket, Key=key, Body=data, **extra)
        except (BotoCoreError, ClientError) as error:
            raise StorageError(f"put failed for {key}") from error
        logger.info("stored object", extra={"storage_ref": key, "bytes": len(data)})
        return key

    def get(self, key: str) -> bytes:
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key)
            body: bytes = response["Body"].read()
        except (BotoCoreError, ClientError) as error:
            raise StorageError(f"get failed for {key}") from error
        return body

    def open(self, key: str, part: ByteRange | None = None) -> Opened:
        asked = {"Range": str(part)} if part else {}
        try:
            response = self._client.get_object(Bucket=self._bucket, Key=key, **asked)
        except ClientError as error:
            if error.response.get("Error", {}).get("Code") == "InvalidRange":
                raise OutOfRange(self._size(key)) from error
            raise StorageError(f"open failed for {key}") from error
        except BotoCoreError as error:
            raise StorageError(f"open failed for {key}") from error

        length: int = response["ContentLength"]
        # "bytes 0-1023/146515", and absent when the whole object came back.
        span: str | None = response.get("ContentRange")
        first, size = 0, length
        if span:
            sent, _, total = span.removeprefix("bytes ").partition("/")
            first, size = int(sent.partition("-")[0]), int(total)
        body = response["Body"]
        return Opened(size, first, length, bool(span), self._chunks(key, body), body.close)

    def _chunks(self, key: str, body: Any) -> Iterator[bytes]:
        try:
            yield from body.iter_chunks(CHUNK)
        except BotoCoreError as error:
            raise StorageError(f"lost {key} part way through") from error

    def _size(self, key: str) -> int:
        try:
            size: int = self._client.head_object(Bucket=self._bucket, Key=key)["ContentLength"]
        except (BotoCoreError, ClientError) as error:
            raise StorageError(f"open failed for {key}") from error
        return size

    def delete(self, key: str) -> None:
        # S3 DELETE is already idempotent -- a missing key is a 204, not a 404.
        try:
            self._client.delete_object(Bucket=self._bucket, Key=key)
        except (BotoCoreError, ClientError) as error:
            raise StorageError(f"delete failed for {key}") from error
        logger.info("deleted object", extra={"storage_ref": key})


class MemoryStore:
    """Dev and test stand-in, so the file path runs with no R2 account.

    Process-local, like ``LogSender``: enough to prove the wiring, and obviously
    wrong to deploy.
    """

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, data: bytes, content_type: str | None = None) -> str:
        self.objects[key] = data
        logger.info("would store object", extra={"storage_ref": key, "bytes": len(data)})
        return key

    def get(self, key: str) -> bytes:
        try:
            return self.objects[key]
        except KeyError as error:
            raise StorageError(f"no object at {key}") from error

    def open(self, key: str, part: ByteRange | None = None) -> Opened:
        data = self.get(key)
        return _opened(io.BytesIO(data), len(data), part)

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)


class DiskStore:
    """Dev stand-in that survives a restart: objects are files under one folder.

    Exists so a seeded demo can be opened; MemoryStore starts empty in every process.
    """

    def __init__(self, root: str | Path) -> None:
        self._root = Path(root).resolve()

    def _path(self, key: str) -> Path:
        path = (self._root / key).resolve()
        # A key is a database value; never let one walk out of the folder.
        if not path.is_relative_to(self._root):
            raise StorageError(f"key escapes the store: {key}")
        return path

    def put(self, key: str, data: bytes, content_type: str | None = None) -> str:
        path = self._path(key)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        return key

    def get(self, key: str) -> bytes:
        try:
            return self._path(key).read_bytes()
        except OSError as error:
            raise StorageError(f"no object at {key}") from error

    def open(self, key: str, part: ByteRange | None = None) -> Opened:
        try:
            file = self._path(key).open("rb")
        except OSError as error:
            raise StorageError(f"no object at {key}") from error
        try:
            return _opened(file, os.fstat(file.fileno()).st_size, part)
        except OutOfRange:
            file.close()
            raise

    def delete(self, key: str) -> None:
        self._path(key).unlink(missing_ok=True)


@lru_cache(maxsize=1)
def _store() -> ObjectStore:
    """One client per process: boto3 clients are expensive to build and reusable."""
    if settings.r2_account_id and settings.r2_bucket_name:
        return R2Store()
    if settings.local_store_dir and not settings.is_prod:
        return DiskStore(settings.local_store_dir)
    logger.warning("r2 not configured; files are stored in memory only")
    return MemoryStore()


def get_store() -> ObjectStore:
    return _store()


StoreDep = Annotated[ObjectStore, Depends(get_store)]
