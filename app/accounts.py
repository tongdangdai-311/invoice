"""User accounts (leader / member), passwords and sign-in sessions."""
import hashlib
import hmac
import os
import secrets
import time

from app.store import _cursor

ROLES = ("leader", "member")
_ITERATIONS = 200_000


class AccountError(ValueError):
    """Bad input for an account; the message is safe to show."""


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _ITERATIONS)
    return f"pbkdf2_sha256${_ITERATIONS}${salt.hex()}${digest.hex()}"


def _password_matches(password: str, stored: str) -> bool:
    try:
        _, iterations, salt, digest = stored.split("$")
        candidate = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(candidate.hex(), digest)


def _public(row: dict) -> dict:
    """A user without the password hash, safe to send to the browser."""
    return {k: row[k] for k in ("id", "username", "display_name", "role")}


def create_user(username: str, display_name: str, role: str, password: str) -> dict:
    username = username.strip().lower()
    if not username.isascii() or not username.replace(".", "").replace("_", "").isalnum():
        raise AccountError("Usernames can use letters, numbers, '.' and '_' only.")
    if role not in ROLES:
        raise AccountError(f"Role must be one of {', '.join(ROLES)}.")
    if len(password) < 8:
        raise AccountError("Passwords need at least 8 characters.")
    with _cursor() as cursor:
        cursor.execute("SELECT 1 FROM users WHERE username = %s", (username,))
        if cursor.fetchone():
            raise AccountError(f"The username '{username}' is taken.")
        cursor.execute(
            "INSERT INTO users (username, display_name, role, password_hash, created_at) "
            "VALUES (%s, %s, %s, %s, UTC_TIMESTAMP())",
            (username, display_name.strip() or username, role, hash_password(password)),
        )
        return {"id": cursor.lastrowid, "username": username, "display_name": display_name, "role": role}


def set_password(username: str, password: str) -> bool:
    if len(password) < 8:
        raise AccountError("Passwords need at least 8 characters.")
    with _cursor() as cursor:
        return cursor.execute(
            "UPDATE users SET password_hash = %s WHERE username = %s",
            (hash_password(password), username.strip().lower()),
        ) > 0


def authenticate(username: str, password: str) -> dict | None:
    with _cursor() as cursor:
        cursor.execute("SELECT * FROM users WHERE username = %s", (username.strip().lower(),))
        row = cursor.fetchone()
    if row is None:
        _password_matches(password, hash_password("timing"))  # Same work either way.
        return None
    return row if _password_matches(password, row["password_hash"]) else None


def list_users() -> list[dict]:
    with _cursor() as cursor:
        cursor.execute("SELECT * FROM users ORDER BY role = 'member', display_name")
        return [_public(row) for row in cursor.fetchall()]


# ---- Sessions: a signed cookie "<user id>.<signature>". Changing a user's password
# changes the signature, which signs that user out everywhere. ----

def _secret() -> bytes:
    secret = os.environ.get("SESSION_SECRET") or os.environ.get("APP_PASSWORD")
    if not secret:
        raise RuntimeError("Set SESSION_SECRET in app/.env to allow sign-in.")
    return secret.encode()


def _signature(user_id: int, password_hash: str) -> str:
    return hmac.new(_secret(), f"{user_id}:{password_hash}".encode(), hashlib.sha256).hexdigest()


def session_token(user: dict) -> str:
    return f"{user['id']}.{_signature(user['id'], user['password_hash'])}"


_cache: dict[int, tuple[float, dict]] = {}  # user id -> (expires, row): one DB read per minute.


def user_from_token(token: str) -> dict | None:
    user_id, _, signature = (token or "").partition(".")
    if not user_id.isdigit() or not signature:
        return None
    user_id = int(user_id)
    cached = _cache.get(user_id)
    if cached and cached[0] > time.monotonic():
        row = cached[1]
    else:
        with _cursor() as cursor:
            cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
            row = cursor.fetchone()
        if row is None:
            return None
        _cache[user_id] = (time.monotonic() + 60, row)
    if not hmac.compare_digest(signature, _signature(user_id, row["password_hash"])):
        return None
    return _public(row)
