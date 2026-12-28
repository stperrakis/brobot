"""Save a consistent copy of the database in backups/ and keep the newest 14."""
import os
import sqlite3
from contextlib import closing
from datetime import datetime

from app.config import BASE_DIR, get_config

KEEP = 14


def main() -> None:
    os.umask(0o077)
    folder = BASE_DIR / "backups"
    folder.mkdir(mode=0o700, exist_ok=True)
    source = get_config().data_dir / "assistant.db"
    if not source.exists():
        raise SystemExit("There is no database yet.")
    target = folder / f"assistant-{datetime.now():%Y%m%d-%H%M%S}.db"
    with closing(sqlite3.connect(source)) as live, closing(sqlite3.connect(target)) as copy:
        live.backup(copy)
    for old in sorted(folder.glob("assistant-*.db"))[:-KEEP]:
        old.unlink()
    print(target)


if __name__ == "__main__":
    main()
