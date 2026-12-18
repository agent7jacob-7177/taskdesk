"""Set the Task Desk password: uv run python scripts/set_password.py

Asks twice, refuses fewer than 10 characters or a mismatch, stores the scrypt hash in TASKDESK_CONFIG_DIR.
The password is never printed or logged.
"""
import getpass
import os
import sys

MIN_LENGTH = 10


def main() -> None:
    # Make the repo root importable: this script lives in scripts/, the package in taskdesk/.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    from taskdesk.auth import set_password
    from taskdesk.config import get_settings

    while True:
        first = getpass.getpass("New password: ")
        second = getpass.getpass("Repeat password: ")
        if len(first) < MIN_LENGTH:
            print(f"Password must be at least {MIN_LENGTH} characters. Try again.")
            continue
        if first != second:
            print("The two passwords do not match. Try again.")
            continue
        break

    set_password(get_settings().config_dir, first)
    print("password set")


if __name__ == "__main__":
    main()
