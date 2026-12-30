"""Accounts, passwords, sessions, invites (Phase 11-3, decision 054, docs/design/auth.md).

Pure functions over the app database (data/app.db): no FastAPI here, so they are easy to test and the
admin CLI uses the same code as the API.

Passwords: argon2id (slow, memory-hard, salted): a leaked database cannot be brute-forced cheaply.
Session tokens and invite codes: random, so a fast SHA-256 is enough. Only hashes are stored: someone
who reads the database cannot sign in with what they find there.
"""

import hashlib
import re
import secrets
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "ingest"))
import store  # noqa: E402

SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL UNIQUE,            -- stored in lowercase
    name        TEXT,
    plan        TEXT NOT NULL DEFAULT 'free',    -- 'free' | 'unlimited'
    is_admin    INTEGER NOT NULL DEFAULT 0,
    invited_by  INTEGER REFERENCES users(id),
    disabled_at TEXT,
    created_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS identities (          -- one user, several sign-in methods (decision 051)
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    provider    TEXT NOT NULL,                   -- 'password' (now), 'google', 'github' (later)
    subject     TEXT NOT NULL,                   -- password: the email. OAuth: that service's user id
    secret_hash TEXT,                            -- password: argon2 hash. OAuth: NULL
    created_at  TEXT NOT NULL,
    UNIQUE (provider, subject)
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash   TEXT PRIMARY KEY,               -- the token itself is never stored
    user_id      INTEGER NOT NULL REFERENCES users(id),
    created_at   TEXT NOT NULL,
    expires_at   TEXT NOT NULL,
    last_seen_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS invites (
    code_hash  TEXT PRIMARY KEY,
    created_by INTEGER REFERENCES users(id),
    note       TEXT,
    expires_at TEXT NOT NULL,
    used_by    INTEGER REFERENCES users(id),
    used_at    TEXT,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS login_failures (
    email      TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS login_failures_email ON login_failures (email, created_at);
CREATE TABLE IF NOT EXISTS usage_events (        -- usage quotas (quotas.py): one row per question or upload
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id    INTEGER NOT NULL REFERENCES users(id),
    kind       TEXT NOT NULL,                    -- 'question' | 'upload'
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS usage_events_user ON usage_events (user_id, kind, created_at);
"""

MIN_PASSWORD = 10
SESSION_DAYS = 30
INVITE_DAYS = 14
MAX_FAILURES, FAILURE_WINDOW = 5, timedelta(minutes=15)
PLANS = ("free", "unlimited")
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
# Invite code alphabet without confusable characters (0/O, 1/I/L): people copy it by hand
CODE_ALPHABET = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"

_hasher = PasswordHasher()  # argon2id, the library's default cost (within OWASP's recommended range)
# Signing in with an unknown email takes as long as a password check, so response time does not reveal who has an account
_DUMMY_HASH = _hasher.hash("not-a-real-password")


class AuthError(Exception):
    """Carries a reason that can be shown to the user (the API turns it into a 4xx)."""


class TooManyAttempts(AuthError):
    pass


# --- Time -------------------------------------------------------------------------------------

def _now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def _iso(t: datetime) -> str:
    return t.isoformat()  # same shape as store.now(): string comparison is time comparison


# --- Connection and basics ---------------------------------------------------------------------------------

def connect(path=None) -> sqlite3.Connection:
    conn = store.connect(path)
    conn.executescript(SCHEMA)
    return conn


def normalize_email(email: str) -> str:
    email = (email or "").strip().lower()
    if not EMAIL.match(email):
        raise AuthError("enter a valid email address")
    return email


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def hash_password(password: str) -> str:
    if len(password) < MIN_PASSWORD:
        raise AuthError(f"password must be at least {MIN_PASSWORD} characters")
    return _hasher.hash(password)


def verify_password(stored_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def public(user: sqlite3.Row | dict) -> dict:
    """User info sent out by the API (never includes hashes)."""
    u = dict(user)
    return {"id": u["id"], "email": u["email"], "name": u["name"], "plan": u["plan"],
            "is_admin": bool(u["is_admin"])}


def get_user(conn: sqlite3.Connection, user_id: int) -> dict | None:
    row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    return dict(row) if row else None


def find_user(conn: sqlite3.Connection, email: str) -> dict | None:
    row = conn.execute("SELECT * FROM users WHERE email = ?", (normalize_email(email),)).fetchone()
    return dict(row) if row else None


def _insert_user(conn, email: str, password: str, name=None, invited_by=None, is_admin=False,
                 plan="free") -> int:
    """The caller opens the transaction (sign-up: one unit with using the invite code)."""
    if plan not in PLANS:
        raise AuthError(f"unknown plan '{plan}'")
    secret = hash_password(password)
    t = _iso(_now())
    try:
        cur = conn.execute("INSERT INTO users (email, name, plan, is_admin, invited_by, created_at)"
                           " VALUES (?, ?, ?, ?, ?, ?)", (email, name, plan, int(is_admin), invited_by, t))
    except sqlite3.IntegrityError as e:
        raise AuthError("an account with this email already exists") from e
    conn.execute("INSERT INTO identities (user_id, provider, subject, secret_hash, created_at)"
                 " VALUES (?, 'password', ?, ?, ?)", (cur.lastrowid, email, secret, t))
    return cur.lastrowid


def create_user(conn, email: str, password: str, **kwargs) -> int:
    """For admin commands (no invite code)."""
    email = normalize_email(email)
    with conn:
        return _insert_user(conn, email, password, **kwargs)


# --- Invite codes and sign-up ------------------------------------------------------------------------------

def normalize_code(code: str) -> str:
    """'gkuh rrr4-r4ma', 'GKUHRRR4R4MA' -> 'GKUH-RRR4-R4MA'. People write case, spaces and hyphens differently."""
    plain = re.sub(r"[^A-Z0-9]", "", (code or "").upper())
    return "-".join(plain[i:i + 4] for i in range(0, len(plain), 4))


def create_invite(conn, created_by: int | None = None, note: str | None = None, days: int = INVITE_DAYS) -> str:
    """The code is shown once. Only its hash stays in the DB."""
    code = "-".join("".join(secrets.choice(CODE_ALPHABET) for _ in range(4)) for _ in range(3))
    t = _now()
    with conn:
        conn.execute("INSERT INTO invites (code_hash, created_by, note, expires_at, created_at) VALUES (?, ?, ?, ?, ?)",
                     (_sha256(code), created_by, note, _iso(t + timedelta(days=days)), _iso(t)))
    return code


def signup(conn, email: str, password: str, invite_code: str, name: str | None = None) -> int:
    """Using the invite code and creating the user in one transaction: if either fails, neither happened.

    The code is 'used if unused and unexpired' with a single conditional UPDATE: if two people sign up
    with the same code at once, only one succeeds (a separate check and write would let both through).
    """
    email = normalize_email(email)
    code_hash = _sha256(normalize_code(invite_code))
    now = _iso(_now())
    with conn:
        row = conn.execute("SELECT created_by FROM invites WHERE code_hash = ?", (code_hash,)).fetchone()
        user_id = _insert_user(conn, email, password, name=name, invited_by=row["created_by"] if row else None)
        cur = conn.execute("UPDATE invites SET used_by = ?, used_at = ? WHERE code_hash = ?"
                           " AND used_by IS NULL AND expires_at > ?", (user_id, now, code_hash, now))
        if cur.rowcount != 1:
            raise AuthError("this invite code is not valid (unknown, already used or expired)")  # rolled back
    return user_id


# --- Sign-in ---------------------------------------------------------------------------------------

def authenticate(conn, email: str, password: str) -> dict:
    """The user if correct, AuthError if not. Five failures for the same email within 15 minutes raise TooManyAttempts."""
    email = normalize_email(email)
    since = _iso(_now() - FAILURE_WINDOW)
    failures = conn.execute("SELECT COUNT(*) FROM login_failures WHERE email = ? AND created_at > ?",
                            (email, since)).fetchone()[0]
    if failures >= MAX_FAILURES:
        raise TooManyAttempts("too many failed sign-ins; try again in 15 minutes")
    row = conn.execute("SELECT u.*, i.secret_hash FROM users u JOIN identities i ON i.user_id = u.id"
                       " WHERE i.provider = 'password' AND i.subject = ?", (email,)).fetchone()
    ok = verify_password(row["secret_hash"] if row else _DUMMY_HASH, password)
    if not (row and ok) or row["disabled_at"]:
        with conn:
            conn.execute("INSERT INTO login_failures (email, created_at) VALUES (?, ?)", (email, _iso(_now())))
        # Do not distinguish an unknown email from a wrong password: never reveal whether someone has an account
        raise AuthError("wrong email or password")
    with conn:
        conn.execute("DELETE FROM login_failures WHERE email = ?", (email,))
        if _hasher.check_needs_rehash(row["secret_hash"]):  # if the hash cost is raised, the next sign-in uses the new cost
            conn.execute("UPDATE identities SET secret_hash = ? WHERE provider = 'password' AND subject = ?",
                         (_hasher.hash(password), email))
    return get_user(conn, row["id"])


# --- Sessions -----------------------------------------------------------------------------------------

def create_session(conn, user_id: int) -> str:
    token = secrets.token_urlsafe(32)  # 256 bits
    t = _now()
    with conn:
        conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at, last_seen_at)"
                     " VALUES (?, ?, ?, ?, ?)",
                     (_sha256(token), user_id, _iso(t), _iso(t + timedelta(days=SESSION_DAYS)), _iso(t)))
    return token


def session_user(conn, token: str | None) -> dict | None:
    """Cookie token -> user. None if expired or the user is inactive. Extends expiry while in use (recorded at most once a day)."""
    if not token:
        return None
    t = _now()
    row = conn.execute("SELECT s.token_hash, s.expires_at, s.last_seen_at, u.* FROM sessions s"
                       " JOIN users u ON u.id = s.user_id WHERE s.token_hash = ?", (_sha256(token),)).fetchone()
    if row is None or row["expires_at"] <= _iso(t) or row["disabled_at"]:
        return None
    if row["last_seen_at"] < _iso(t - timedelta(days=1)):
        with conn:
            conn.execute("UPDATE sessions SET last_seen_at = ?, expires_at = ? WHERE token_hash = ?",
                         (_iso(t), _iso(t + timedelta(days=SESSION_DAYS)), row["token_hash"]))
    return get_user(conn, row["id"])


def delete_session(conn, token: str | None) -> None:
    if token:
        with conn:
            conn.execute("DELETE FROM sessions WHERE token_hash = ?", (_sha256(token),))


def end_sessions(conn, user_id: int) -> int:
    with conn:
        return conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,)).rowcount


# --- Admin ---------------------------------------------------------------------------------------

def set_password(conn, user_id: int, password: str) -> None:
    """Change the password and end every session (ending any stolen session too)."""
    secret = hash_password(password)
    with conn:
        conn.execute("UPDATE identities SET secret_hash = ? WHERE user_id = ? AND provider = 'password'",
                     (secret, user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def set_name(conn, user_id: int, name: str | None) -> None:
    """Display name (top right of the screen). Empty shows the email."""
    name = (name or "").strip() or None
    if name and len(name) > 80:
        raise AuthError("name is too long (80 characters at most)")
    with conn:
        conn.execute("UPDATE users SET name = ? WHERE id = ?", (name, user_id))


def set_plan(conn, user_id: int, plan: str) -> None:
    if plan not in PLANS:
        raise AuthError(f"unknown plan '{plan}' (allowed: {', '.join(PLANS)})")
    with conn:
        conn.execute("UPDATE users SET plan = ? WHERE id = ?", (plan, user_id))


def disable(conn, user_id: int) -> None:
    with conn:
        conn.execute("UPDATE users SET disabled_at = ? WHERE id = ?", (_iso(_now()), user_id))
        conn.execute("DELETE FROM sessions WHERE user_id = ?", (user_id,))


def unlock(conn, email: str) -> int:
    """Clear sign-in failure records (admin: so a user whose identity was confirmed need not wait 15 minutes)."""
    with conn:
        return conn.execute("DELETE FROM login_failures WHERE email = ?", (normalize_email(email),)).rowcount


def adopt_answers(conn, user_id: int) -> int:
    """Assign answer records with no owner (from before sign-in existed) to this user (Phase 11-3, decision: owned by the admin)."""
    with conn:
        return conn.execute("UPDATE answers SET user_id = ? WHERE user_id IS NULL", (user_id,)).rowcount


def temporary_password() -> str:
    return secrets.token_urlsafe(12)  # 16 characters