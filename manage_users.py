"""Create accounts and reset passwords for the app.

    python manage_users.py list
    python manage_users.py add <username> "<Display Name>" leader|member
    python manage_users.py password <username>

`add` and `password` ask for the password (it isn't shown or saved anywhere in plain text).
"""
import getpass
import sys

from app import accounts


def ask_password() -> str:
    first = getpass.getpass("Password (8+ characters): ")
    if first != getpass.getpass("Same password again: "):
        sys.exit("The passwords didn't match.")
    return first


def main(args: list[str]) -> None:
    if args[:1] == ["list"]:
        for user in accounts.list_users():
            print(f"{user['id']:>3}  {user['username']:<16} {user['role']:<7} {user['display_name']}")
    elif args[:1] == ["add"] and len(args) == 4:
        _, username, display_name, role = args
        user = accounts.create_user(username, display_name, role, ask_password())
        print(f"Created {user['role']} '{user['username']}'.")
    elif args[:1] == ["password"] and len(args) == 2:
        if not accounts.set_password(args[1], ask_password()):
            sys.exit(f"No account called '{args[1]}'.")
        print("Password changed. That person is signed out everywhere.")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        main(sys.argv[1:])
    except accounts.AccountError as error:
        sys.exit(str(error))
