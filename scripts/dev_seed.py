"""Fill a LOCAL student's shelf with demo files and deadlines, so pages have something to show.

Dev only, same guard as dev_login. Each file gets a small real sample in LOCAL_STORE_DIR,
so it opens. A student who already has files is not seeded again, but any of their
dev files missing from the folder are written and its seeded deadlines moved ahead.

    .venv/Scripts/python.exe -m scripts.dev_seed       # first entitled student
"""

import sys
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from scripts import samples
from shelf import categories
from shelf.config import settings
from shelf.db import SessionLocal
from shelf.models import Deadline, Reminder, Resource, Subject, Term, User
from shelf.storage import DiskStore, StorageError

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}

# (subject, shelf, title, filename, mime); filename None = a typed note
FILES = [
    ("Mathematics", "material", "Maths Unit 3 Notes", "maths_unit3.pdf", "application/pdf"),
    ("Mathematics", "material", "Maths Unit 4 Notes", "Maths_U4.pdf", "application/pdf"),
    ("Mathematics", "qb", "Maths CIE 2 Paper", "IMG-20261104-WA0011.png", "image/png"),
    ("Computer Science", "material", "CS Unit 1 Slides", "CS_U1_slides.pdf", "application/pdf"),
    (
        "Computer Science",
        "qb",
        "Computer Science Previous Year Papers",
        "cs_pyq.pdf",
        "application/pdf",
    ),
    ("Computer Science", "info", "Lab Internals Schedule", "IMG-20261110-WA0003.png", "image/png"),
    ("DBMS", "material", "DBMS Unit 3 Notes", "DBMS_U3.pdf", "application/pdf"),
    ("DBMS", "material", "Normalisation Cheat Sheet", "norm.pdf", "application/pdf"),
    (
        "DBMS",
        "qb",
        "DBMS Question Bank",
        "dbms_qb.docx",
        samples.DOCX,
    ),
    ("Operating Systems", "material", "OS Unit 2 Notes", "OS_Unit2.pdf", "application/pdf"),
    ("Operating Systems", "info", "OS Assignment 2 Instructions", None, None),
    ("Miscellaneous", "info", "3rd Year Syllabus", "syllabus_2026.pdf", "application/pdf"),
    ("Miscellaneous", "info", "Odd Semester Timetable", "timetable.png", "image/png"),
]
NOTE = "Submit on Moodle by Friday 11:59pm. Handwritten, scanned as one PDF. Max 10 pages."
DEADLINES = [
    ("DBMS", "DBMS Mini Project Report", 3),
    ("Operating Systems", "OS Assignment 2", 5),
    ("Mathematics", "Maths CIE 3", 9),
    ("Computer Science", "CS Lab Record", 14),
]


def main() -> int:
    host = make_url(settings.database_url).host
    if settings.app_env != "dev" or host not in LOCAL_HOSTS:
        print(f"refusing: APP_ENV={settings.app_env}, database host={host}", file=sys.stderr)
        return 1
    if not settings.local_store_dir:
        print("refusing: set LOCAL_STORE_DIR so the files have somewhere to go", file=sys.stderr)
        return 1

    now = datetime.now(tz=UTC)
    with SessionLocal() as db:
        user = db.scalars(select(User).where(User.paid_until > now).order_by(User.id)).first()
        term = (
            user and db.scalars(select(Term).where(Term.user_id == user.id, Term.is_active)).first()
        )
        if user is None or term is None:
            print("no entitled student with an active term", file=sys.stderr)
            return 1
        held = db.scalar(select(func.count()).where(Resource.user_id == user.id))
        if held:
            written = write_samples(db, user.id)
            moved = redate_deadlines(db, user.id, now)
            moved += seed_reminders(db, user.id, now)
            db.commit()
            print(
                f"student #{user.id} already has {held} files; "
                f"{written} sample files written, {moved} deadlines moved ahead"
            )
            return 0

        subjects = {
            s.name: s for s in db.scalars(select(Subject).where(Subject.term_id == term.id))
        }
        for name in {f[0] for f in FILES} - subjects.keys():
            subjects[name] = Subject(user_id=user.id, term_id=term.id, name=name, created_at=now)
            db.add(subjects[name])
        db.flush()

        for age, (subject, shelf, title, filename, mime) in enumerate(FILES):
            db.add(
                Resource(
                    user_id=user.id,
                    subject_id=subjects[subject].id,
                    status="ready",
                    content_type="document" if filename else "text",
                    mime_type=mime,
                    title=title,
                    filename=filename,
                    body=None if filename else NOTE,
                    storage_ref=f"dev/{user.id}/{filename}" if filename else None,
                    category=shelf,
                    created_at=now - timedelta(days=age, hours=age * 3),
                )
            )
        for subject, title, days in DEADLINES:
            db.add(
                Deadline(
                    user_id=user.id,
                    subject_id=subjects[subject].id,
                    title=title,
                    due_at=_due(now, days),
                    created_at=now,
                )
            )
        db.commit()
        written = write_samples(db, user.id)

    print(f"student #{user.id}: {len(FILES)} files ({written} written), {len(DEADLINES)} deadlines")
    return 0


REMINDERS = [("Revise DBMS normalisation", 1, None), ("Lab record — get it signed", 3, "weekly")]


def seed_reminders(db: Session, user_id: int, now: datetime) -> int:
    """Pending demo reminders, written only when the student has none."""
    pending = db.scalar(
        select(func.count()).where(Reminder.user_id == user_id, Reminder.status == "pending")
    )
    if pending:
        return 0
    for body, days, repeats in REMINDERS:
        db.add(
            Reminder(
                user_id=user_id, body=body, status="pending", recurrence=repeats,
                fire_at=(now + timedelta(days=days)).replace(hour=3, minute=30),  # 9am IST
                created_at=now,
            )
        )
    return len(REMINDERS)


def _due(now: datetime, days: int) -> datetime:
    return (now + timedelta(days=days)).replace(hour=18, minute=29)


def redate_deadlines(db: Session, user_id: int, now: datetime) -> int:
    """Seeded deadlines are relative to the seed day; move them ahead again for a demo."""
    moved = 0
    for _, title, days in DEADLINES:
        for deadline in db.scalars(
            select(Deadline).where(Deadline.user_id == user_id, Deadline.title == title)
        ):
            deadline.due_at = _due(now, days)
            moved += 1
    return moved


def write_samples(db: Session, user_id: int) -> int:
    """A sample behind every dev file of this student that has none yet."""
    store = DiskStore(settings.local_store_dir)
    written = 0
    rows = db.execute(
        select(Resource, Subject.name)
        .outerjoin(Subject, Resource.subject_id == Subject.id)
        .where(Resource.user_id == user_id, Resource.storage_ref.like(f"dev/{user_id}/%"))
    ).all()
    for resource, subject in rows:
        key = resource.storage_ref or ""
        try:
            store.get(key)
            continue
        except StorageError:
            pass
        shelf = categories.LABELS[categories.normalise(resource.category)]
        data = samples.make(resource.mime_type or "", resource.title or key, f"{subject} / {shelf}")
        if data is None:
            print(f"  no sample for {resource.mime_type} ({resource.filename})", file=sys.stderr)
            continue
        store.put(key, data)
        written += 1
    return written


if __name__ == "__main__":
    sys.exit(main())
