"""Set the dashboard password: stores a scrypt hash in .env."""
import getpass
import sqlite3
from contextlib import closing

from app.config import BASE_DIR, get_config
from app.security.passwords import hash_password
from app.services.google_auth import write_private

KEY = "DASHBOARD_PASSWORD_HASH="
MIN_LENGTH = 12


def main() -> None:
    password = getpass.getpass(f"New dashboard password (at least {MIN_LENGTH} characters): ")
    if len(password) < MIN_LENGTH:
        raise SystemExit("Too short; nothing was changed.")
    if password != getpass.getpass("Repeat it: "):
        raise SystemExit("The passwords differ; nothing was changed.")
    path = BASE_DIR / ".env"
    source = path if path.exists() else BASE_DIR / ".env.example"
    lines = [line for line in source.read_text().splitlines() if not line.startswith(KEY)]
    write_private(path, "\n".join([*lines, KEY + hash_password(password)]) + "\n")
    database = get_config().data_dir / "assistant.db"
    if database.exists():
        with closing(sqlite3.connect(database)) as connection, connection:
            connection.execute("DELETE FROM login_sessions")  # log out everywhere
    print("Saved. Restart the service if it is running.")


if __name__ == "__main__":
    main()
