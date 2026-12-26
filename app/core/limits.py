"""Daily limits, so that a public demo cannot use up the Gemini quota.

Every number can be changed in the server's .env file. Days are counted in UTC.
"""
import os
import sqlite3
from contextlib import closing
from datetime import datetime, timezone

from fastapi import HTTPException

from app.core.auth import AUTH_DB_PATH
from app.core.security import get_tenant_id


def _env(name: str, default: int) -> int:
    return int(os.getenv(name) or default)


# kind: (per user a day, whole site a day, words for the message)
LIMITS = {
    "question": (_env("DAILY_QUESTIONS", 20), _env("SITE_DAILY_QUESTIONS", 200), "questions"),
    "upload": (_env("DAILY_UPLOADS", 3), _env("SITE_DAILY_UPLOADS", 30), "uploads"),
    "quiz": (_env("DAILY_QUIZZES", 3), _env("SITE_DAILY_QUIZZES", 30), "quizzes"),
    # Counted per internet address. A campus often shares one, so not too low.
    "signup": (_env("DAILY_SIGNUPS_PER_IP", 10), _env("SITE_DAILY_SIGNUPS", 40), "new accounts"),
}
MAX_USERS = _env("MAX_USERS", 200)
MAX_CHUNKS = _env("MAX_CHUNKS", 100)
UNLIMITED_USERS = {u.strip() for u in os.getenv("UNLIMITED_USERS", "").split(",") if u.strip()}
_SITE = "*"


def _connect() -> sqlite3.Connection:
    return sqlite3.connect(AUTH_DB_PATH, timeout=10, isolation_level=None)


with closing(_connect()) as _db:
    _db.execute(
        "CREATE TABLE IF NOT EXISTS daily_usage ("
        "day TEXT, kind TEXT, who TEXT, used INTEGER NOT NULL, PRIMARY KEY (day, kind, who))"
    )


def is_unlimited() -> bool:
    """True for the owner's accounts. A tenant id is tenant_<username>_<8 characters>."""
    tenant = get_tenant_id()
    return tenant.startswith("tenant_") and tenant[len("tenant_"):-9] in UNLIMITED_USERS


def use(kind: str, who: str | None = None) -> None:
    """Count one use, or refuse with 429 when today's limit is reached."""
    if who is None:
        if is_unlimited():
            return
        who = get_tenant_id()
    per_user, per_site, words = LIMITS[kind]
    day = datetime.now(timezone.utc).date().isoformat()

    with closing(_connect()) as db:
        # Takes the write lock first, so two requests cannot both get the last one.
        db.execute("BEGIN IMMEDIATE")
        try:
            used = dict(db.execute(
                "SELECT who, used FROM daily_usage WHERE day = ? AND kind = ? AND who IN (?, ?)",
                (day, kind, who, _SITE),
            ).fetchall())
            if used.get(who, 0) >= per_user:
                raise HTTPException(429, f"You have reached today's limit of {per_user} {words}. Please come back tomorrow.")
            if used.get(_SITE, 0) >= per_site:
                raise HTTPException(429, f"This demo has reached today's limit of {words}. Please come back tomorrow.")
            for name in (who, _SITE):
                db.execute(
                    "INSERT INTO daily_usage VALUES (?, ?, ?, 1) "
                    "ON CONFLICT (day, kind, who) DO UPDATE SET used = used + 1",
                    (day, kind, name),
                )
            db.execute("DELETE FROM daily_usage WHERE day < ?", (day,))
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def give_back(kind: str) -> None:
    """Undo one use, for a request that was refused before any work was done."""
    if is_unlimited():
        return
    day = datetime.now(timezone.utc).date().isoformat()
    with closing(_connect()) as db:
        db.execute(
            "UPDATE daily_usage SET used = used - 1 WHERE day = ? AND kind = ? AND who IN (?, ?) AND used > 0",
            (day, kind, get_tenant_id(), _SITE),
        )


def check_room_for_user() -> None:
    with closing(_connect()) as db:
        if db.execute("SELECT COUNT(*) FROM users").fetchone()[0] >= MAX_USERS:
            raise HTTPException(403, "This demo is full. New registrations are closed")


def check_length(chunks: list[str]) -> None:
    if len(chunks) > MAX_CHUNKS and not is_unlimited():
        raise ValueError(f"This document is too long for the demo. The limit is about {MAX_CHUNKS} pages of text.")
