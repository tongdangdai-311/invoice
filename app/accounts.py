"""User accounts (admin / leader / member), page access, passwords and sign-in sessions."""
import hashlib
import hmac
import os
import secrets
import time

from app.store import _cursor

ROLES = ("admin", "leader", "member")
# The app's pages, and what an account can do on each. Admins can always edit every page.
PAGES = ("invoices", "tasks", "tracking")
LEVELS = ("hidden", "read", "write")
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


def public(row: dict) -> dict:
    """A user without the password hash, safe to send to the browser."""
    admin = row["role"] == "admin"
    return {
        **{k: row[k] for k in ("id", "username", "display_name", "role")},
        "active": bool(row["active"]),
        "leads": row["role"] in ("admin", "leader"),  # Can assign and manage everyone's tasks.
        "access": {page: "write" if admin else row[f"access_{page}"] for page in PAGES},
    }


def can(user: dict, page: str, level: str) -> bool:
    """Whether the user has at least this level ("read" or "write") on a page."""
    have = user["access"].get(page)
    return have in LEVELS and LEVELS.index(have) >= LEVELS.index(level)


def can_take_tasks(user: dict) -> bool:
    return user["active"] and can(user, "tasks", "write")


def _check_access(access: dict) -> None:
    for page, level in access.items():
        if page not in PAGES or level not in LEVELS:
            raise AccountError(f"Access must be {', '.join(LEVELS)} for {', '.join(PAGES)}.")


def create_user(username: str, display_name: str, role: str, password: str, access: dict | None = None) -> dict:
    """`access` maps pages to levels; pages left out are editable."""
    access = {page: "write" for page in PAGES} | (access or {})
    _check_access(access)
    display_name = display_name.strip()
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
            "INSERT INTO users (username, display_name, role, password_hash, created_at, "
            "access_invoices, access_tasks, access_tracking) "
            "VALUES (%s, %s, %s, %s, UTC_TIMESTAMP(), %s, %s, %s)",
            (username, display_name or username, role, hash_password(password), *(access[p] for p in PAGES)),
        )
        cursor.execute("SELECT * FROM users WHERE id = %s", (cursor.lastrowid,))
        return public(cursor.fetchone())


def update_user(
    user_id: int,
    *,
    actor_id: int | None = None,
    display_name: str | None = None,
    role: str | None = None,
    active: bool | None = None,
    access: dict | None = None,
) -> dict | None:
    """Change the given parts of an account; None if it doesn't exist. `actor_id` is the
    admin making the change. Someone must always be left who can open the admin page."""
    if role is not None and role not in ROLES:
        raise AccountError(f"Role must be one of {', '.join(ROLES)}.")
    if display_name is not None and not display_name.strip():
        raise AccountError("Enter a name.")
    _check_access(access or {})
    with _cursor() as cursor:
        # Locks the admins, so two admins can't remove each other at the same moment.
        cursor.execute("SELECT id FROM users WHERE role = 'admin' AND active = 1 FOR UPDATE")
        admins = {row["id"] for row in cursor.fetchall()}
        cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
        row = cursor.fetchone()
        if row is None:
            return None
        changes: dict = {f"access_{page}": level for page, level in (access or {}).items()}
        if display_name is not None:
            changes["display_name"] = display_name.strip()
        if role is not None:
            changes["role"] = role
        if active is not None:
            changes["active"] = int(active)
        new = {**row, **changes}
        if user_id in admins and not (new["role"] == "admin" and new["active"]):
            if user_id == actor_id:
                raise AccountError("You can't remove your own admin access. Ask another admin to do it.")
            if admins == {user_id}:
                raise AccountError("This is the only admin. Make someone else an admin first.")
        if changes:
            cursor.execute(
                f"UPDATE users SET {', '.join(f'{column} = %s' for column in changes)} WHERE id = %s",
                (*changes.values(), user_id),
            )
    _cache.pop(user_id, None)
    return public(new)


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
    return row if _password_matches(password, row["password_hash"]) and row["active"] else None


def list_users() -> list[dict]:
    with _cursor() as cursor:
        cursor.execute("SELECT * FROM users ORDER BY active DESC, role = 'member', display_name")
        return [public(row) for row in cursor.fetchall()]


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


def user_from_token(token: str, fresh: bool = False) -> dict | None:
    """The signed-in user, or None. `fresh` skips the cache, so access taken away a moment
    ago (perhaps by another server) already counts."""
    user_id, _, signature = (token or "").partition(".")
    if not user_id.isdigit() or not signature:
        return None
    user_id = int(user_id)
    expires, row = _cache.get(user_id, (0, None))
    good = lambda: row is not None and row["active"] and hmac.compare_digest(
        signature, _signature(user_id, row["password_hash"]))
    # Also re-read when the cached row rejects the cookie: the password may have just changed.
    if fresh or expires <= time.monotonic() or not good():
        with _cursor() as cursor:
            cursor.execute("SELECT * FROM users WHERE id = %s", (user_id,))
            row = cursor.fetchone()
        if row is None:
            _cache.pop(user_id, None)
            return None
        _cache[user_id] = (time.monotonic() + 60, row)
    return public(row) if good() else None
