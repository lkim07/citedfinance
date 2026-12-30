"""Accounts and sign-in (Phase 11-3 step 1, docs/design/auth.md)."""

import sys
from pathlib import Path

import pytest

pytest.importorskip("argon2")
pytest.importorskip("fastapi")
from fastapi import Depends, FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "backend" / "auth"), str(ROOT / "backend" / "api"), str(ROOT / "backend" / "ingest")]
import accounts  # noqa: E402
import auth_api  # noqa: E402
import store  # noqa: E402

PW = "correct horse battery"


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "app.db")
    c = accounts.connect()
    yield c
    c.close()


@pytest.fixture
def client(conn):
    app = FastAPI()
    auth_api.install(app)

    @app.post("/private")  # one endpoint that needs sign-in (step 3 applies it to the real endpoints)
    def private(user: dict = Depends(auth_api.current_user)):
        return {"hello": user["email"]}

    # https: the cookie is Secure, so over http the test client would not send it back
    with TestClient(app, base_url="https://testserver") as c:
        yield c


# --- Passwords -----------------------------------------------------------------------------------

def test_password_is_stored_as_argon2_not_plain(conn):
    uid = accounts.create_user(conn, "A@Example.com ", PW)
    row = conn.execute("SELECT * FROM identities WHERE user_id = ?", (uid,)).fetchone()
    assert row["subject"] == "a@example.com"  # lowercase, no spaces
    assert row["secret_hash"].startswith("$argon2id$") and PW not in row["secret_hash"]
    # The same password gives different hashes (salt)
    other = accounts.create_user(conn, "b@example.com", PW)
    assert conn.execute("SELECT secret_hash FROM identities WHERE user_id = ?", (other,)).fetchone()[0] != row["secret_hash"]


def test_short_password_and_bad_email_are_refused(conn):
    with pytest.raises(accounts.AuthError, match="at least"):
        accounts.create_user(conn, "a@example.com", "short")
    with pytest.raises(accounts.AuthError, match="valid email"):
        accounts.create_user(conn, "not-an-email", PW)


# --- Invite codes --------------------------------------------------------------------------------------

def test_signup_needs_a_valid_unused_invite(conn):
    code = accounts.create_invite(conn, note="test")
    with pytest.raises(accounts.AuthError, match="invite"):
        accounts.signup(conn, "a@example.com", PW, "WRONG-CODE-0000")
    assert accounts.find_user(conn, "a@example.com") is None  # a failed sign-up leaves no user
    uid = accounts.signup(conn, "a@example.com", PW, code.lower().replace("-", ""))  # lowercase and without hyphens too
    with pytest.raises(accounts.AuthError, match="invite"):
        accounts.signup(conn, "b@example.com", PW, code)  # usable only once
    assert conn.execute("SELECT used_by FROM invites").fetchone()[0] == uid


def test_duplicate_email_does_not_use_up_the_invite(conn):
    accounts.create_user(conn, "a@example.com", PW)
    code = accounts.create_invite(conn)
    with pytest.raises(accounts.AuthError, match="already exists"):
        accounts.signup(conn, "a@example.com", PW, code)
    assert conn.execute("SELECT used_by FROM invites").fetchone()[0] is None  # rolled back: the code is still usable


def test_expired_invite_is_refused(conn):
    code = accounts.create_invite(conn, days=-1)
    with pytest.raises(accounts.AuthError, match="invite"):
        accounts.signup(conn, "a@example.com", PW, code)


# --- Sign-in, sessions -----------------------------------------------------------------------------------

def test_login_throttles_after_five_failures(conn):
    accounts.create_user(conn, "a@example.com", PW)
    for _ in range(accounts.MAX_FAILURES):
        with pytest.raises(accounts.AuthError, match="wrong email or password"):
            accounts.authenticate(conn, "a@example.com", "wrong password!")
    with pytest.raises(accounts.TooManyAttempts):
        accounts.authenticate(conn, "a@example.com", PW)  # even the right password is blocked for a while
    accounts.unlock(conn, "A@example.com")  # once an admin unlocks it, sign-in works at once
    assert accounts.authenticate(conn, "a@example.com", PW)["email"] == "a@example.com"


def test_unknown_email_and_wrong_password_look_the_same(conn):
    accounts.create_user(conn, "a@example.com", PW)
    with pytest.raises(accounts.AuthError) as unknown:
        accounts.authenticate(conn, "nobody@example.com", PW)
    with pytest.raises(accounts.AuthError) as wrong:
        accounts.authenticate(conn, "a@example.com", "wrong password!")
    assert str(unknown.value) == str(wrong.value)


def test_sessions_store_only_a_hash_and_end_on_reset_and_disable(conn):
    uid = accounts.create_user(conn, "a@example.com", PW)
    token = accounts.create_session(conn, uid)
    assert conn.execute("SELECT token_hash FROM sessions").fetchone()[0] != token
    assert accounts.session_user(conn, token)["id"] == uid
    accounts.set_password(conn, uid, "a brand new password")
    assert accounts.session_user(conn, token) is None  # changing the password ends the session
    token = accounts.create_session(conn, uid)
    accounts.disable(conn, uid)
    assert accounts.session_user(conn, token) is None
    with pytest.raises(accounts.AuthError):
        accounts.authenticate(conn, "a@example.com", "a brand new password")  # inactive users cannot sign in


# --- API ----------------------------------------------------------------------------------------

def test_signup_login_me_logout(client, conn):
    code = accounts.create_invite(conn)
    r = client.post("/auth/signup", json={"email": "a@example.com", "password": PW, "invite_code": code})
    assert r.status_code == 201 and r.json()["plan"] == "free" and "secret_hash" not in r.text
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "secure" in cookie and "samesite=lax" in cookie
    assert client.get("/me").json()["email"] == "a@example.com"
    assert client.post("/auth/logout").status_code == 204
    assert client.get("/me").status_code == 401
    assert client.post("/auth/login", json={"email": "a@example.com", "password": "nope nope nope"}).status_code == 401
    assert client.post("/auth/login", json={"email": "A@example.com", "password": PW}).status_code == 200
    assert client.post("/private").json() == {"hello": "a@example.com"}


def test_protected_endpoint_without_session_is_401(client):
    assert client.post("/private").status_code == 401


def test_cross_site_writes_are_refused(client, conn):
    accounts.create_user(conn, "a@example.com", PW)
    evil = {"origin": "https://evil.example"}
    assert client.post("/auth/login", json={"email": "a@example.com", "password": PW}, headers=evil).status_code == 403
    same = {"origin": "https://testserver"}
    assert client.post("/auth/login", json={"email": "a@example.com", "password": PW}, headers=same).status_code == 200


def test_dependency_override_skips_sign_in(client):
    """How other tests do it: swap current_user for a fake user instead of signing in."""
    client.app.dependency_overrides[auth_api.current_user] = lambda: {"id": 1, "email": "test@example.com",
                                                                      "name": None, "plan": "free", "is_admin": False}
    try:
        assert client.post("/private").json() == {"hello": "test@example.com"}
    finally:
        client.app.dependency_overrides.clear()

def test_adopt_answers_gives_old_history_to_one_user(conn):
    """Answer records from before sign-in existed (no user_id) go to the admin (Phase 11-3)."""
    uid = accounts.create_user(conn, "admin@example.com", PW, is_admin=True)
    store.add_company(conn, "vlo", "Valero")
    old = store.add_answer(conn, "ask", ["vlo"], "before sign-in", {"status": "answered"})
    new = store.add_answer(conn, "ask", ["vlo"], "someone else", {"status": "answered"}, user_id=uid + 1)
    assert accounts.adopt_answers(conn, uid) == 1
    assert [a["id"] for a in store.list_answers(conn, "ask", user_id=uid)] == [old]
    assert accounts.adopt_answers(conn, uid) == 0  # running twice gives the same result
    assert store.get_answer(conn, new, user_id=uid) is None  # someone else's records are untouched


def test_name_and_password_changes(client, conn):
    accounts.create_user(conn, "a@example.com", PW)
    client.post("/auth/login", json={"email": "a@example.com", "password": PW})
    assert client.patch("/me", json={"name": " Demo "}).json()["name"] == "Demo"
    assert client.patch("/me", json={"name": ""}).json()["name"] is None  # empty shows the email
    bad = client.post("/me/password", json={"current_password": "not my password", "new_password": "x" * 12})
    assert bad.status_code == 400 and "current password" in bad.json()["detail"]
    short = client.post("/me/password", json={"current_password": PW, "new_password": "short"})
    assert short.status_code == 400 and "at least" in short.json()["detail"]
    other = accounts.create_session(conn, accounts.find_user(conn, "a@example.com")["id"])  # another device
    ok = client.post("/me/password", json={"current_password": PW, "new_password": "a new long password"})
    assert ok.status_code == 200
    assert client.get("/me").status_code == 200  # this browser continues with a new session
    assert accounts.session_user(conn, other) is None  # the other device's session has ended
    assert accounts.authenticate(conn, "a@example.com", "a new long password")
