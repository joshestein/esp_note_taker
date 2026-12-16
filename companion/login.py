"""Sign-in for the Transcript page: a 6-digit code by email, then a long session.

The registry holds only hashes of codes and session tokens.
"""

import hmac
import secrets
import time
from pathlib import Path

from devices import Device, normalize_email, registry, token_hash

CODE_LIFETIME_S = 10 * 60
RESEND_AFTER_S = 60
# Together these allow 50 guesses a day at a million codes.
GUESSES = 5
CODES_PER_DAY = 10
DAY_S = 24 * 60 * 60
SESSION_LIFETIME_S = 365 * DAY_S


def create_code(path: Path, email: str) -> tuple[str, str] | None:
    """A new code as (address, code), or None if none may be sent. Never tell the visitor which."""
    try:
        email = normalize_email(email)
    except ValueError:
        return None
    now = int(time.time())
    with registry(path) as db:
        db.execute("BEGIN IMMEDIATE")  # two requests at once must not both pass the limits
        db.execute("DELETE FROM login_codes WHERE created_at <= ?", (now - DAY_S,))
        user = db.execute("SELECT id FROM users WHERE email = ?", (email,)).fetchone()
        if user is None:
            return None
        recent = db.execute(
            "SELECT created_at, guesses_left FROM login_codes WHERE user_id = ? ORDER BY id DESC", user
        ).fetchall()
        if len(recent) >= CODES_PER_DAY:
            return None
        # A double tap keeps the code that is already on its way.
        if recent and recent[0][1] > 0 and now - recent[0][0] < RESEND_AFTER_S:
            return None
        code = f"{secrets.randbelow(10**6):06}"
        db.execute(
            "INSERT INTO login_codes (user_id, code_sha256, created_at, guesses_left) VALUES (?, ?, ?, ?)",
            (*user, token_hash(code), now, GUESSES),
        )
    return email, code


def sign_in(path: Path, email: str, code: str) -> str | None:
    """A session token, or None. Only the newest code counts, and it works once."""
    try:
        email = normalize_email(email)
    except ValueError:
        return None
    now = int(time.time())
    with registry(path) as db:
        db.execute("BEGIN IMMEDIATE")  # each guess must be counted
        row = db.execute(
            """SELECT c.id, c.user_id, c.code_sha256, c.created_at, c.guesses_left
               FROM login_codes c JOIN users u ON u.id = c.user_id
               WHERE u.email = ? ORDER BY c.id DESC LIMIT 1""",
            (email,),
        ).fetchone()
        if row is None:
            return None
        code_id, user_id, digest, created_at, guesses_left = row
        if guesses_left < 1 or created_at <= now - CODE_LIFETIME_S:
            return None
        if not hmac.compare_digest(digest, token_hash(code)):
            db.execute("UPDATE login_codes SET guesses_left = guesses_left - 1 WHERE id = ?", (code_id,))
            return None
        db.execute("UPDATE login_codes SET guesses_left = 0 WHERE id = ?", (code_id,))
        db.execute("DELETE FROM sessions WHERE expires_at <= ?", (now,))
        token = secrets.token_urlsafe(32)
        db.execute("INSERT INTO sessions VALUES (?, ?, ?)", (token_hash(token), user_id, now + SESSION_LIFETIME_S))
    return token


def session_device(path: Path, token: str) -> Device | None:
    """The Device whose Transcripts this session may see."""
    with registry(path) as db:
        row = db.execute(
            """SELECT d.id, d.user_id FROM sessions s JOIN devices d ON d.user_id = s.user_id
               WHERE s.token_sha256 = ? AND s.expires_at > ?""",
            (token_hash(token), int(time.time())),
        ).fetchone()
    return Device(*row) if row else None


def end_session(path: Path, token: str) -> None:
    with registry(path) as db:
        db.execute("DELETE FROM sessions WHERE token_sha256 = ?", (token_hash(token),))
