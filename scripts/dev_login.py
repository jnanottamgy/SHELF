"""Print a one-time login link for a student in a LOCAL database.

Dev only. It writes the same unopened ``web_sessions`` row the assistant's
``issue_link`` writes, so the site's real ``/f/<token>`` path spends it -- no
route is added and nothing here ships with the app. It refuses any database
that is not on this machine.

    .venv/Scripts/python.exe -m scripts.dev_login          # first entitled student
    .venv/Scripts/python.exe -m scripts.dev_login 919876543210
"""

import secrets
import sys
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.engine import make_url

from shelf.config import settings
from shelf.db import SessionLocal
from shelf.models import User, WebSession

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def main() -> int:
    host = make_url(settings.database_url).host
    if settings.app_env != "dev" or host not in LOCAL_HOSTS:
        print(f"refusing: APP_ENV={settings.app_env}, database host={host}", file=sys.stderr)
        return 1

    now = datetime.now(tz=UTC)
    with SessionLocal() as db:
        query = select(User).where(User.paid_until > now).order_by(User.id)
        if len(sys.argv) > 1:
            query = select(User).where(User.ph_no == sys.argv[1])
        user = db.scalars(query).first()
        if user is None:
            print("no matching entitled student in this database", file=sys.stderr)
            return 1

        token = secrets.token_urlsafe(32)  # same width as shelf.sessions._TOKEN_BYTES
        db.add(WebSession(id=token, user_id=user.id, created_at=now, last_seen_at=now))
        db.commit()

    print(f"student #{user.id}, paid until {user.paid_until:%d %b %Y}")
    print(f"{settings.site_url or 'http://localhost:8003'}/f/{token}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
