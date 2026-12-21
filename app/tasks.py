"""Shared task board: anyone adds tasks, members take them, leaders assign them."""
from app import accounts
from app.store import _cursor

_SELECT = """
    SELECT t.id, t.title, t.notes, t.created_at, t.done_at, t.owner_id, t.created_by AS created_by_id,
           c.display_name AS created_by, o.display_name AS owner_name,
           a.display_name AS assigned_by
    FROM tasks t
    JOIN users c ON c.id = t.created_by
    LEFT JOIN users o ON o.id = t.owner_id
    LEFT JOIN users a ON a.id = t.assigned_by
"""
# Oldest first everywhere, so the longest-waiting work is on top.
_ORDER = " ORDER BY t.created_at, t.id"


class TaskError(ValueError):
    """A task action that isn't allowed; the message is safe to show."""


def list_tasks(owner_id: int | None = None) -> list[dict]:
    """The main board (all tasks), or one person's board."""
    with _cursor() as cursor:
        if owner_id is None:
            cursor.execute(_SELECT + _ORDER)
        else:
            cursor.execute(_SELECT + " WHERE t.owner_id = %s" + _ORDER, (owner_id,))
        return cursor.fetchall()


def _get(cursor, task_id: int) -> dict:
    cursor.execute("SELECT * FROM tasks WHERE id = %s", (task_id,))
    task = cursor.fetchone()
    if task is None:
        raise TaskError("That task no longer exists.")
    return task


def add_task(user: dict, title: str, notes: str = "") -> int:
    title = title.strip()
    if not title:
        raise TaskError("Give the task a title.")
    with _cursor() as cursor:
        cursor.execute(
            "INSERT INTO tasks (title, notes, created_by, created_at) VALUES (%s, %s, %s, UTC_TIMESTAMP())",
            (title[:200], notes.strip()[:2000], user["id"]),
        )
        return cursor.lastrowid


def take_task(user: dict, task_id: int) -> None:
    """Put an unowned task on your own board."""
    with _cursor() as cursor:
        task = _get(cursor, task_id)
        if task["owner_id"] not in (None, user["id"]):
            raise TaskError("Someone already has this task.")
        cursor.execute("UPDATE tasks SET owner_id = %s, assigned_by = NULL WHERE id = %s", (user["id"], task_id))


def assign_task(user: dict, task_id: int, owner_id: int | None) -> None:
    """Leaders only: give a task to anyone, or unassign it (owner_id None)."""
    if not user["leads"]:
        raise TaskError("Only a leader can assign tasks.")
    with _cursor() as cursor:
        _get(cursor, task_id)
        if owner_id is not None:
            cursor.execute("SELECT * FROM users WHERE id = %s", (owner_id,))
            owner = cursor.fetchone()
            if owner is None or not accounts.can_take_tasks(accounts.public(owner)):
                raise TaskError("That person can't take tasks: they need an active account that can edit Tasks.")
        cursor.execute(
            "UPDATE tasks SET owner_id = %s, assigned_by = %s WHERE id = %s",
            (owner_id, user["id"] if owner_id else None, task_id),
        )


def release_task(user: dict, task_id: int) -> None:
    """Give your task back to the board (leaders can do it for anyone)."""
    with _cursor() as cursor:
        task = _get(cursor, task_id)
        if task["owner_id"] != user["id"] and not user["leads"]:
            raise TaskError("This task isn't yours.")
        cursor.execute("UPDATE tasks SET owner_id = NULL, assigned_by = NULL, done_at = NULL WHERE id = %s", (task_id,))


def set_done(user: dict, task_id: int, done: bool) -> None:
    """Mark your task done (or not done). Done tasks stay on the boards, ticked."""
    with _cursor() as cursor:
        task = _get(cursor, task_id)
        if task["owner_id"] != user["id"] and not user["leads"]:
            raise TaskError("Only the person who has this task can mark it done.")
        cursor.execute(
            "UPDATE tasks SET done_at = IF(%s, UTC_TIMESTAMP(), NULL) WHERE id = %s", (done, task_id)
        )


def delete_task(user: dict, task_id: int) -> None:
    """Leaders can delete any task; members only ones they added that nobody has taken."""
    with _cursor() as cursor:
        task = _get(cursor, task_id)
        if not user["leads"] and not (task["created_by"] == user["id"] and task["owner_id"] is None):
            raise TaskError("You can only delete tasks you added that nobody has taken yet.")
        cursor.execute("DELETE FROM tasks WHERE id = %s", (task_id,))
