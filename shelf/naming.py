"""What a stored file is called when it leaves us.

One definition, because there are now two exits -- a WhatsApp document and a
browser download -- and a student who saves the same file from both should get
the same name twice. A second copy of this logic would drift within a month,
and the way it drifts is invisible: the file still arrives, just named
something the student did not expect.
"""

import re
from pathlib import PurePosixPath
from urllib.parse import quote

from shelf.models import Resource

#: WhatsApp and most filesystems cope well past this; a name longer than this
#: stops being readable in a file list, which is the thing that matters.
MAX_NAME = 64

#: A line break or a control character ends the header the name travels in, and the file
#: never opens. A direction mark makes "gpj.exe" read as "exe.jpg". The two joiners stay:
#: Kannada and Hindi are spelled with them.
_UNSAFE = re.compile("[\x00-\x1f\x7f-\x9f\u2028\u2029\u202a-\u202e\u2066-\u2069]")
#: A path separator, or the end of the quoted name in the header.
_SWAPS = str.maketrans({"/": "-", "\\": "-", '"': "'"})
#: ".pdf" and ".7z" are endings. The ".1 diagram" of "Unit 2.1 diagram" is not.
_ENDING = re.compile(r"\.(?=[0-9]*[a-z])[a-z0-9]{1,8}", re.IGNORECASE)


def _flat(text: str | None) -> str:
    """One line, one word apart, and nothing a header or a folder would trip over."""
    return " ".join(_UNSAFE.sub(" ", text or "").translate(_SWAPS).split())


def _ending(name: str) -> str:
    suffix = PurePosixPath(name).suffix
    return suffix if _ENDING.fullmatch(suffix) else ""


def filename_for(resource: Resource) -> str:
    """What the student sees when the file lands.

    The name it arrived with when we have one -- that is what they recognise.
    Otherwise their own title, with the extension recovered from the storage
    key: WhatsApp shows the name, and "notes" without a suffix opens in nothing.

    Whose ending wins follows from that. A filename's own is the truth about the
    file. A title is words, so what follows its last dot is more words, and the
    storage key knows what the file is.

    The suffix is stripped before truncating and put back after, because
    trimming a long name that already ended in ".pdf" used to cut the ".pdf"
    off and hand over a file nothing would open.
    """
    arrived_as, said = _flat(resource.filename), _flat(resource.title)
    stored = _ending(resource.storage_ref or "")
    suffix = (_ending(arrived_as) or stored) if arrived_as else (stored or _ending(said))
    stem = arrived_as or said
    if suffix and stem.lower().endswith(suffix.lower()):
        stem = stem[: -len(suffix)]
    return f"{stem[: MAX_NAME - len(suffix)].strip() or 'file'}{suffix}"


def disposition(name: str, *, inline: bool) -> str:
    """The header that names a file and says whether to open it or save it.

    ``filename=`` is ASCII only and a student's own words are routinely not, so both
    forms go out (RFC 6266) and a browser takes the second.
    """
    plain = " ".join(name.encode("ascii", "ignore").decode().split())
    if not plain or plain.startswith("."):
        plain = f"file{plain}"  # a name wholly in Kannada leaves only its ".pdf"
    kind = "inline" if inline else "attachment"
    return f"{kind}; filename=\"{plain}\"; filename*=UTF-8''{quote(name, safe='')}"
