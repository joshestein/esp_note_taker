"""SQLite registry. Each User and their single Device are created together."""

import argparse
import hashlib
import re
import secrets
import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from uuid import uuid4

# Device IDs are directory names. Migrated devices keep their original IDs.
DEVICE_ID = re.compile(r"[a-z0-9][a-z0-9-]{0,31}")

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id TEXT PRIMARY KEY NOT NULL,
    email TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
CREATE TABLE IF NOT EXISTS devices (
    id TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id),
    token_sha256 TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
);
-- One Device per User. An index, so the rule can be dropped without a table rebuild.
CREATE UNIQUE INDEX IF NOT EXISTS one_device_per_user ON devices (user_id);
-- Transcript page sign-in (login.py). Times are Unix seconds.
CREATE TABLE IF NOT EXISTS login_codes (
    id INTEGER PRIMARY KEY,
    user_id TEXT NOT NULL REFERENCES users(id),
    code_sha256 TEXT NOT NULL,
    created_at INTEGER NOT NULL,
    guesses_left INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_sha256 TEXT PRIMARY KEY NOT NULL,
    user_id TEXT NOT NULL REFERENCES users(id),
    expires_at INTEGER NOT NULL
);
"""


@dataclass(frozen=True)
class Device:
    id: str
    user_id: str


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def normalize_email(email: str) -> str:
    email = email.strip().lower()
    if not re.fullmatch(r"[^@\s]+@[^@\s.]+(?:\.[^@\s.]+)+", email):
        raise ValueError("expected an email address")
    return email


def check_id(device_id: str) -> str:
    if not DEVICE_ID.fullmatch(device_id):
        raise ValueError("invalid device ID")
    return device_id


@contextmanager
def registry(path: Path, *, create: bool = False):
    # A mistyped path must never create an empty registry during authentication.
    if create:
        path.parent.mkdir(parents=True, exist_ok=True)
    mode = "rwc" if create else "rw"
    with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode={mode}", uri=True)) as db:
        db.execute("PRAGMA foreign_keys = ON")
        if create:
            db.executescript(SCHEMA)
        with db:
            yield db


def add_missing_tables(path: Path) -> None:
    """Bring an existing registry up to date. Fails if there is no registry."""
    with registry(path) as db:
        db.executescript(SCHEMA)


def register(path: Path, email: str, device_id: str, digest: str) -> None:
    """Insert a new pair, including when importing an existing Device."""
    email = normalize_email(email)
    check_id(device_id)
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("invalid token hash")
    user_id = uuid4().hex
    with registry(path, create=True) as db:
        db.execute("INSERT INTO users (id, email) VALUES (?, ?)", (user_id, email))
        db.execute(
            "INSERT INTO devices (id, user_id, token_sha256) VALUES (?, ?, ?)",
            (device_id, user_id, digest),
        )


def add(path: Path, email: str) -> tuple[str, str]:
    device_id = uuid4().hex
    token = secrets.token_urlsafe(32)
    register(path, email, device_id, token_hash(token))
    return device_id, token


def rotate_token(path: Path, device_id: str) -> str:
    check_id(device_id)
    token = secrets.token_urlsafe(32)
    with registry(path) as db:
        result = db.execute("UPDATE devices SET token_sha256 = ? WHERE id = ?", (token_hash(token), device_id))
        if not result.rowcount:
            raise ValueError("unknown device ID")
    return token


def set_email(path: Path, device_id: str, email: str) -> None:
    check_id(device_id)
    email = normalize_email(email)
    with registry(path) as db:
        result = db.execute(
            "UPDATE users SET email = ? WHERE id = (SELECT user_id FROM devices WHERE id = ?)",
            (email, device_id),
        )
        if not result.rowcount:
            raise ValueError("unknown device ID")
    # Whoever signed in with the old address must not stay signed in.
    sign_out(path, device_id)


def sign_out(path: Path, device_id: str) -> None:
    """End all page sessions of the Device's User, and cancel any unused code."""
    check_id(device_id)
    with registry(path) as db:
        row = db.execute("SELECT user_id FROM devices WHERE id = ?", (device_id,)).fetchone()
        if row is None:
            raise ValueError("unknown device ID")
        db.execute("DELETE FROM sessions WHERE user_id = ?", row)
        db.execute("UPDATE login_codes SET guesses_left = 0 WHERE user_id = ?", row)


def registered_ids(path: Path) -> list[str]:
    with registry(path) as db:
        ids = [check_id(row[0]) for row in db.execute("SELECT id FROM devices")]
    if not ids:
        raise ValueError("no registered devices")
    return ids


def authenticate(path: Path, token: str) -> Device | None:
    if not token:
        return None
    with registry(path) as db:
        row = db.execute("SELECT id, user_id FROM devices WHERE token_sha256 = ?", (token_hash(token),)).fetchone()
    if row is None:
        return None
    return Device(check_id(row[0]), row[1])


def main():
    from config import DATABASE

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("add").add_argument("email")
    commands.add_parser("rotate-token").add_argument("device_id")
    commands.add_parser("sign-out").add_argument("device_id")
    change = commands.add_parser("set-email")
    change.add_argument("device_id")
    change.add_argument("email")
    args = parser.parse_args()
    try:
        if args.command == "add":
            device_id, token = add(DATABASE, args.email)
            print(f"Device ID: {device_id}")
            print(f"Token: {token}")
        elif args.command == "rotate-token":
            print(f"Token: {rotate_token(DATABASE, args.device_id)}")
        elif args.command == "sign-out":
            sign_out(DATABASE, args.device_id)
        else:
            set_email(DATABASE, args.device_id, args.email)
    except (ValueError, OSError, sqlite3.Error) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
