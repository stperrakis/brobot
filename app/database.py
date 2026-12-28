"""SQLite engine and schema setup. All datetimes are stored in UTC."""
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import DateTime, Engine, create_engine, event
from sqlalchemy.orm import DeclarativeBase, sessionmaker
from sqlalchemy.types import TypeDecorator

# To change the schema: raise SCHEMA_VERSION and add the SQL that upgrades to it.
SCHEMA_VERSION = 6
MIGRATIONS: dict[int, list[str]] = {
    2: ["""CREATE TABLE spam_checks (
        id INTEGER NOT NULL,
        gmail_id VARCHAR(64) NOT NULL,
        thread_id VARCHAR(64) NOT NULL,
        sender TEXT NOT NULL,
        subject TEXT NOT NULL,
        received_at DATETIME NOT NULL,
        verdict VARCHAR(12) NOT NULL,
        reason TEXT NOT NULL,
        dismissed BOOLEAN NOT NULL,
        PRIMARY KEY (id),
        UNIQUE (gmail_id)
    )""", "ALTER TABLE email_classifications ADD COLUMN corrected_at DATETIME"],
    3: ["ALTER TABLE email_classifications ADD COLUMN academic BOOLEAN NOT NULL DEFAULT 0",
        """UPDATE email_classifications SET academic = 1 WHERE topic = 'research_academic'
           OR email_id IN (SELECT id FROM emails WHERE sender LIKE '%openreview.net%'
                           OR sender LIKE '%msr-cmt.org%')""",
        # The rules for spam changed, so look at those emails again.
        "DELETE FROM spam_checks WHERE dismissed = 0"],
    4: ["""CREATE TABLE report_items (
        id INTEGER NOT NULL,
        "key" VARCHAR(1100) NOT NULL,
        kind VARCHAR(12) NOT NULL,
        text TEXT NOT NULL,
        message_id VARCHAR(80),
        created_at DATETIME NOT NULL,
        sent_at DATETIME,
        PRIMARY KEY (id),
        UNIQUE ("key")
    )"""],
    5: ["""CREATE TABLE drafts (
        id INTEGER NOT NULL,
        email_id INTEGER NOT NULL,
        origin VARCHAR(12) NOT NULL,
        status VARCHAR(12) NOT NULL,
        recipients TEXT NOT NULL,
        text TEXT NOT NULL,
        earlier_drafts JSON NOT NULL,
        updated_at DATETIME NOT NULL,
        PRIMARY KEY (id),
        UNIQUE (email_id),
        FOREIGN KEY(email_id) REFERENCES emails (id)
    )""", "CREATE INDEX ix_drafts_status ON drafts (status)",
        "ALTER TABLE email_classifications ADD COLUMN chosen_importance VARCHAR(8)",
        "ALTER TABLE email_classifications ADD COLUMN importance_chosen_at DATETIME"],
    6: ["ALTER TABLE calendar_proposals ADD COLUMN from_deadline BOOLEAN NOT NULL DEFAULT 0",
        "ALTER TABLE drafts ADD COLUMN gmail_draft_id VARCHAR(64)",
        "ALTER TABLE drafts ADD COLUMN gmail_message_id VARCHAR(64)",
        """CREATE TABLE training_examples (
        id INTEGER NOT NULL,
        kind VARCHAR(12) NOT NULL,
        email_id INTEGER NOT NULL,
        model VARCHAR(100) NOT NULL,
        prompt JSON NOT NULL,
        answer TEXT NOT NULL,
        better TEXT,
        better_from VARCHAR(12),
        sent_id VARCHAR(64),
        created_at DATETIME NOT NULL,
        PRIMARY KEY (id),
        FOREIGN KEY(email_id) REFERENCES emails (id),
        UNIQUE (sent_id)
    )""", "CREATE INDEX ix_training_examples_kind ON training_examples (kind)",
        "CREATE INDEX ix_training_examples_email_id ON training_examples (email_id)"],
}


class Base(DeclarativeBase):
    pass


class UTCDateTime(TypeDecorator):
    """Accepts only timezone-aware datetimes and always returns aware UTC."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("naive datetime is not allowed")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        return None if value is None else value.replace(tzinfo=timezone.utc)


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def make_engine(path: Path) -> Engine:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    engine = create_engine(f"sqlite:///{path}", connect_args={"timeout": 15},
                           hide_parameters=True)  # errors must not show emails in the log

    @event.listens_for(engine, "connect")
    def _pragmas(connection, _record):
        cursor = connection.cursor()
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA synchronous=NORMAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    return engine


def init_schema(engine: Engine) -> None:
    """Create a new database, or upgrade an existing one step by step."""
    from app import models  # noqa: F401  (registers the tables)

    with engine.begin() as connection:
        # Without this, each statement is saved alone and a power cut could leave half an upgrade.
        connection.exec_driver_sql("BEGIN IMMEDIATE")
        version = connection.exec_driver_sql("PRAGMA user_version").scalar_one()
        if version > SCHEMA_VERSION:
            raise RuntimeError(f"database schema {version} is newer than this app")
        if version == 0:
            Base.metadata.create_all(connection)
        else:
            for step in range(version + 1, SCHEMA_VERSION + 1):
                for statement in MIGRATIONS[step]:
                    connection.exec_driver_sql(statement)
        connection.exec_driver_sql(f"PRAGMA user_version={SCHEMA_VERSION}")


def make_session_factory(engine: Engine) -> sessionmaker:
    return sessionmaker(engine, expire_on_commit=False)
