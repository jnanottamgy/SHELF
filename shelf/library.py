"""The folder tree the website draws, read-only and scoped to one student.

The tree is Term -> Subject -> shelf, and every level of it is derived rather
than stored. There is no folders table and there should not be one: a folder
here is a GROUP BY over rows the student already created by talking, so it can
never disagree with what is actually filed. A real folder tree would need
creating, renaming, moving and repairing, and the student never asked for any
of that -- they asked for their notes back.

Counts come back with the rows because an empty folder is worth showing
differently from a full one, and finding that out by opening it is one page
load the student should not have to spend.

Cross-user scoping is the rule this file exists to keep. Every id that reaches
these methods came out of a URL, which is to say out of a stranger's hands, so
no lookup is ever by id alone -- ``user_id`` is in the WHERE clause even where
the join already implies it.
"""

import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import ColumnElement, Select, func, or_, select
from sqlalchemy.orm import Session

from shelf import categories
from shelf.models import Deadline, Reminder, Resource, Subject, Term

# India observes no DST, so a fixed offset is exact rather than approximate,
# and it avoids depending on a tzdata package being installed. Defined here
# because there is no users.timezone column yet -- when there is, this becomes
# the default rather than the rule. Must agree with the assistant's gates.IST.
IST = timezone(timedelta(hours=5, minutes=30))

#: Words this short match whole words only; longer ones match anywhere inside a name.
SHORT_WORD = 2
#: Left out of a subject's initials: Design and Analysis of Algorithms is DAA.
_JOINERS = frozenset({"and", "of", "the", "for", "in", "to"})


@dataclass(frozen=True)
class Shelf:
    """One of the three fixed shelves inside a subject, with how full it is."""

    key: str
    label: str
    blurb: str
    count: int


@dataclass(frozen=True)
class SubjectFolder:
    subject: Subject
    count: int


@dataclass(frozen=True)
class TermFolder:
    term: Term
    count: int


@dataclass(frozen=True)
class Matches:
    """The newest of what a search found, and how many there were."""

    files: list[Resource]
    total: int


def _goes_by(word: str, subject: str) -> bool:
    """Whether somebody typing this word could mean this subject, by name or by initials."""
    parts = re.findall(r"[^\W_]+", subject.lower())
    word = word.lower()
    initials = "".join(part[0] for part in parts if part not in _JOINERS)
    if word in parts or word == initials:
        return True
    return len(word) > SHORT_WORD and word in subject.lower()


def _mentions(term: str) -> list[ColumnElement[bool]]:
    """The file says this word itself."""
    columns = (Resource.title, Resource.body, Resource.filename)
    if len(term) > SHORT_WORD:
        return [column.ilike(f"%{term}%") for column in columns]
    # "os" must find "OS_Unit2.pdf", not "Prospectus": whole word only.
    # [:alnum:] rather than \m, which counts "_" as a letter.
    pattern = f"(^|[^[:alnum:]]){re.escape(term)}([^[:alnum:]]|$)"
    return [column.op("~*")(pattern) for column in columns]


def _on(shelf: str) -> ColumnElement[bool]:
    """On this shelf. The default one also holds everything filed before anyone was asked
    which shelf it belonged on, which is what NULL means here."""
    # stored_as: a row still saying "pyq" is on the Question Bank shelf, migrated or not.
    on_it: ColumnElement[bool] = Resource.category.in_(categories.stored_as(shelf))
    return on_it | Resource.category.is_(None) if shelf == categories.DEFAULT else on_it


def _sits_in(term: str, subjects: dict[int, str]) -> list[ColumnElement[bool]]:
    """The subject or the shelf it is filed under goes by this word."""
    found = [_on(shelf) for shelf in categories.called(term)]
    if ids := [key for key, name in subjects.items() if _goes_by(term, name)]:
        found.append(Resource.subject_id.in_(ids))
    return found


class LibraryRepository:
    def __init__(self, db: Session) -> None:
        self._db = db

    # --- the tree ---------------------------------------------------------

    def terms(self, user_id: int) -> list[TermFolder]:
        """Newest term first -- the one they are in is the one they want."""
        counts = (
            select(Subject.term_id.label("term_id"), func.count(Resource.id).label("n"))
            .join(Resource, Resource.subject_id == Subject.id)
            .where(
                Subject.user_id == user_id,
                Resource.user_id == user_id,
                Resource.status == "ready",
            )
            .group_by(Subject.term_id)
            .subquery()
        )
        rows = self._db.execute(
            select(Term, func.coalesce(counts.c.n, 0))
            .outerjoin(counts, counts.c.term_id == Term.id)
            .where(Term.user_id == user_id)
            .order_by(Term.is_active.desc(), Term.sequence_no.desc())
        ).all()
        return [TermFolder(term=term, count=count) for term, count in rows]

    def term(self, user_id: int, term_id: int) -> Term | None:
        return self._db.scalar(
            select(Term).where(Term.id == term_id, Term.user_id == user_id)
        )

    def subjects(self, user_id: int, term_id: int) -> list[SubjectFolder]:
        counts = (
            select(Resource.subject_id.label("subject_id"), func.count(Resource.id).label("n"))
            .where(Resource.user_id == user_id, Resource.status == "ready")
            .group_by(Resource.subject_id)
            .subquery()
        )
        rows = self._db.execute(
            select(Subject, func.coalesce(counts.c.n, 0))
            .outerjoin(counts, counts.c.subject_id == Subject.id)
            .where(Subject.user_id == user_id, Subject.term_id == term_id)
            .order_by(Subject.name)
        ).all()
        return [SubjectFolder(subject=subject, count=count) for subject, count in rows]

    def subject_names(self, user_id: int) -> dict[int, str]:
        """Every subject they have had, in any term, for naming where a file is."""
        rows = self._db.execute(
            select(Subject.id, Subject.name).where(Subject.user_id == user_id)
        ).all()
        return {subject_id: name for subject_id, name in rows}

    def subject(self, user_id: int, subject_id: int) -> Subject | None:
        return self._db.scalar(
            select(Subject).where(Subject.id == subject_id, Subject.user_id == user_id)
        )

    def shelves(self, user_id: int, subject_id: int) -> list[Shelf]:
        """All three, always, including the empty ones.

        A shelf that disappears when it is empty makes the tree a different
        shape in every subject, and a student cannot learn where a thing lives
        if where it lives depends on what is already there. The blurb is what
        makes an empty one explain itself instead of looking broken.
        """
        rows = self._db.execute(
            select(Resource.category, func.count(Resource.id))
            .where(
                Resource.user_id == user_id,
                Resource.subject_id == subject_id,
                Resource.status == "ready",
            )
            .group_by(Resource.category)
        ).all()
        # NULL is not a fourth shelf: nobody named one, which reads as the default.
        tally: dict[str, int] = dict.fromkeys(categories.CATEGORIES, 0)
        for key, count in rows:
            tally[categories.normalise(key)] += count
        return [
            Shelf(
                key=key,
                label=categories.LABELS[key],
                blurb=categories.BLURBS[key],
                count=tally[key],
            )
            for key in categories.CATEGORIES
        ]

    # --- the leaves -------------------------------------------------------

    def _newest_first(
        self, query: Select[Resource], limit: int | None = None
    ) -> list[Resource]:
        """Newest first, because that is what a student means by "my notes"."""
        ordered = query.order_by(Resource.created_at.desc(), Resource.id.desc())
        return list(self._db.scalars(ordered.limit(limit) if limit else ordered))

    def on_shelf(self, user_id: int, subject_id: int, category: str) -> list[Resource]:
        return self._newest_first(
            select(Resource).where(
                Resource.user_id == user_id,
                Resource.subject_id == subject_id,
                Resource.status == "ready",
                _on(categories.normalise(category)),
            )
        )

    def across(self, user_id: int, term_id: int, shelf: str) -> list[Resource]:
        """One shelf gathered from every subject in a term: a cross-section, not a move.

        A resource hangs off a subject and a subject off a term, so nothing
        belongs to a term alone. Rather than add ``resources.term_id`` for a
        folder, the same rows are gathered by what they are instead of by which
        subject they came in under: a timetable filed under DBMS is still a
        timetable, and a past paper is still a past paper. Nothing moves; each
        file stays on its own subject's shelf and this is a second way to it.
        """
        return self._newest_first(
            select(Resource)
            .join(Subject, Resource.subject_id == Subject.id)
            .where(
                Resource.user_id == user_id,
                Subject.term_id == term_id,
                Resource.status == "ready",
                _on(shelf),
            )
        )

    def term_admin(self, user_id: int, term_id: int) -> list[Resource]:
        """The term's Info & Admin shelves, gathered into one drawer."""
        return self.across(user_id, term_id, categories.INFO)

    def unfiled(self, user_id: int) -> list[Resource]:
        """Everything still waiting for a subject.

        These are the files the assistant asked about once and was never told
        about. They are not lost and they are not hidden -- one ask per ticket
        is the rule in chat, and this is where the ones nobody answered live.
        """
        return self._newest_first(
            select(Resource).where(
                Resource.user_id == user_id, Resource.subject_id.is_(None)
            )
        )

    def resource(self, user_id: int, resource_id: int) -> Resource | None:
        return self._db.scalar(
            select(Resource).where(Resource.id == resource_id, Resource.user_id == user_id)
        )

    def recent(self, user_id: int, limit: int) -> list[Resource]:
        """What landed lately, for the front page. Filed or not."""
        return self._newest_first(
            select(Resource).where(Resource.user_id == user_id), limit=limit
        )

    def upcoming_deadlines(self, user_id: int, now: datetime, limit: int = 50) -> list[Deadline]:
        """Soonest first, and only what is still ahead.

        Past deadlines are dropped rather than archived: a deadline you can no
        longer meet is not information, it is clutter on the one page a student
        opens to find out what is urgent.
        """
        return list(
            self._db.scalars(
                select(Deadline)
                .where(Deadline.user_id == user_id, Deadline.due_at >= now)
                .order_by(Deadline.due_at, Deadline.id)
                .limit(limit)
            )
        )

    def reminders(self, user_id: int, limit: int = 50) -> list[Reminder]:
        """The student's own pending reminders, soonest first: the same rule chat lists by.

        ``template IS NULL`` is what "their own" means. Account notices (payment
        failed) share the table with a template set; they are ours, not theirs.
        """
        return list(
            self._db.scalars(
                select(Reminder)
                .where(
                    Reminder.user_id == user_id,
                    Reminder.status == "pending",
                    Reminder.template.is_(None),
                )
                .order_by(Reminder.fire_at, Reminder.id)
                .limit(limit)
            )
        )

    def search(self, user_id: int, terms: list[str], limit: int) -> Matches:
        """The assistant's matcher, plus what only a page can show: where a file is.

        Every term must appear somewhere -- title, body, filename, the subject's
        name or the shelf's -- rather than any. The filename counts because an
        uncaptioned forward has nothing else: its title is empty, and
        "DBMS_Unit2.pdf" is the only name the student knows. The subject and the
        shelf count because "dbms question bank" is how a student thinks of a file
        called scan_0042.pdf, and it is where they put it.

        Pending rows are excluded: a file we could not file is one we cannot
        honestly claim to have found.
        """
        subjects = self.subject_names(user_id)
        query = select(Resource).where(
            Resource.user_id == user_id, Resource.status == "ready"
        )
        for term in terms:
            term = term.strip()
            if term:
                query = query.where(or_(*_mentions(term), *_sits_in(term, subjects)))

        files = self._newest_first(query, limit=limit)
        if len(files) < limit:
            return Matches(files, len(files))
        counted = self._db.scalar(select(func.count()).select_from(query.subquery()))
        return Matches(files, counted or 0)

    def counts(self, user_id: int, now: datetime) -> tuple[int, int]:
        """Files kept and deadlines still ahead -- the two numbers on the header."""
        files = (
            self._db.scalar(
                select(func.count(Resource.id)).where(Resource.user_id == user_id)
            )
            or 0
        )
        due = (
            self._db.scalar(
                select(func.count(Deadline.id)).where(
                    Deadline.user_id == user_id, Deadline.due_at >= now
                )
            )
            or 0
        )
        return files, due
