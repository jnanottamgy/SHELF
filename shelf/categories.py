"""The shelves a file can sit on, and the words that map onto them.

The folder tree on the website is Term -> Subject -> shelf, and a **fixed three
shelves** is what makes that tree navigable. Storing the student's phrasing
verbatim instead would grow a folder for every way of saying the same thing --
"notes", "note", "lecture notes", "unit notes" -- and a drive with forty
folders per subject is worse than no drive at all.

So the student's vocabulary is still what decides; it is just resolved to one
of three. Everything the product stores verbatim (subject names, titles) it
still stores verbatim -- this is a routing decision, not a rename.

Deliberately not a Postgres enum: the set is ours rather than Meta's and may
grow, and an enum change costs a hand-written migration every time.
"""

from typing import Final

MATERIAL: Final = "material"
QB: Final = "qb"
INFO: Final = "info"

#: Closed set. A value outside it never reaches the database -- the gate rejects it.
CATEGORIES: Final = (MATERIAL, QB, INFO)

#: Old shelf names, still in rows the assistant's migration has not reached and
#: in links already sent (pyq became qb, Kartik 2026-11-29).
RENAMED: Final = {"pyq": QB}

#: Nobody said, so it goes on the shelf most things belong on.
DEFAULT: Final = MATERIAL

#: What each shelf is called on the website, in the student's language.
LABELS: Final = {
    MATERIAL: "Material",
    QB: "Question Bank",
    INFO: "Info & Admin",
}

#: One line each, shown under the folder name so an empty shelf still explains itself.
BLURBS: Final = {
    MATERIAL: "Notes, slides, textbooks, recordings",
    QB: "Past papers, question banks, model answers",
    INFO: "Syllabus, timetables, announcements",
}


def normalise(proposed: str | None) -> str:
    """Resolve what the model proposed to a real shelf.

    Unrecognised or absent lands on the default rather than being refused: a
    file whose shelf we cannot name is still a file the student sent, and
    hiding it because a word did not match would be the worse failure.
    """
    if proposed is None:
        return DEFAULT
    candidate = proposed.strip().lower()
    candidate = RENAMED.get(candidate, candidate)
    return candidate if candidate in CATEGORIES else DEFAULT


def stored_as(shelf: str) -> tuple[str, ...]:
    """Every value a row on this shelf may carry: its name, then any name it used to have."""
    return (shelf, *(old for old, new in RENAMED.items() if new == shelf))


#: What else a shelf is called on this site: the term page's names for the same files.
_ALSO: Final = {QB: "question papers", INFO: "sem info"}


def called(word: str) -> list[str]:
    """The shelves somebody searching for this word could mean.

    By the start of any word in a name we show, by its key ("qb"), or by the name it used
    to have ("pyqs"). Two letters have to be the whole word, as they do in a file's name.
    """
    word = word.lower()
    if len(word) > 3:
        word = word.removesuffix("s")
    found = []
    for shelf in CATEGORIES:
        names = " ".join((LABELS[shelf].lower(), _ALSO.get(shelf, ""), *stored_as(shelf)))
        parts = names.split()
        if word in parts or (len(word) > 2 and any(part.startswith(word) for part in parts)):
            found.append(shelf)
    return found
