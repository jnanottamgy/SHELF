"""The dev disk store: what goes in comes back, and no key reaches outside its folder."""

from pathlib import Path

import pytest

from scripts import samples
from shelf.storage import DiskStore, StorageError


def test_an_object_round_trips_and_deletes(tmp_path: Path) -> None:
    store = DiskStore(tmp_path)
    store.put("dev/1/notes.pdf", b"bytes")
    assert store.get("dev/1/notes.pdf") == b"bytes"
    store.delete("dev/1/notes.pdf")
    store.delete("dev/1/notes.pdf")  # idempotent, like R2
    with pytest.raises(StorageError):
        store.get("dev/1/notes.pdf")


def test_a_key_cannot_leave_the_folder(tmp_path: Path) -> None:
    (tmp_path / "secret.txt").write_bytes(b"outside")
    store = DiskStore(tmp_path / "store")
    with pytest.raises(StorageError):
        store.get("../secret.txt")


@pytest.mark.parametrize(
    ("mime", "magic"),
    [("application/pdf", b"%PDF-"), ("image/png", b"\x89PNG"), (samples.DOCX, b"PK")],
)
def test_samples_are_real_files(mime: str, magic: bytes) -> None:
    data = samples.make(mime, "DBMS Unit 3 Notes", "DBMS / Material")
    assert data is not None and data.startswith(magic)
