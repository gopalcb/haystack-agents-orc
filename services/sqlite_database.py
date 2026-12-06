from collections.abc import Iterator
from contextlib import closing, contextmanager
import logging
import sqlite3
import uuid

import sqlite_utils

from .chat_activity import ActivityEvent
from .sqlite_paths import DATA_DIR


logger = logging.getLogger(f"haystack.{__name__}")
DB_PATH = DATA_DIR / "multi_agent_system.db"

CHAT_SCHEMA = """
CREATE TABLE IF NOT EXISTS chat_turns (
    id INTEGER PRIMARY KEY,
    session_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    user_message TEXT NOT NULL,
    assistant_reply TEXT,
    exit_reason TEXT,
    error_type TEXT,
    context_tokens INTEGER
);
CREATE INDEX IF NOT EXISTS chat_turns_session_idx ON chat_turns (session_id, id);
CREATE TABLE IF NOT EXISTS chat_tool_calls (
    turn_id INTEGER NOT NULL REFERENCES chat_turns (id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL,
    parent_sequence INTEGER,
    tool_name TEXT NOT NULL,
    status TEXT NOT NULL,
    duration_seconds REAL,
    outcome TEXT,
    PRIMARY KEY (turn_id, sequence)
);
CREATE TABLE IF NOT EXISTS chat_model_calls (
    turn_id INTEGER NOT NULL REFERENCES chat_turns (id) ON DELETE CASCADE,
    sequence INTEGER NOT NULL,
    parent_tool_sequence INTEGER,
    agent_name TEXT NOT NULL,
    prompt_tokens INTEGER,
    completion_tokens INTEGER,
    total_tokens INTEGER,
    PRIMARY KEY (turn_id, sequence)
);
"""


@contextmanager
def _open_database() -> Iterator[sqlite3.Connection]:
    """Use a fresh connection for each operation, including on worker threads."""
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(DB_PATH)) as connection:
        connection.execute("PRAGMA foreign_keys = ON")
        yield connection


def save_chat_turn(record: dict[str, str | int | None], events: list[ActivityEvent]) -> None:
    """Store the displayed exchange and its nested activity in one transaction."""
    completed = {}
    tool_sequences = {}
    for sequence, event in enumerate(events, start=1):
        if event.kind == "tool_start":
            tool_sequences[event.key] = sequence
        elif event.kind == "tool_done":
            completed[event.key] = event

    with _open_database() as connection:
        connection.executescript(CHAT_SCHEMA)
        with connection:
            turn_id = connection.execute(
                """INSERT INTO chat_turns (
                    session_id, started_at, finished_at, user_message, assistant_reply,
                    exit_reason, error_type, context_tokens
                ) VALUES (
                    :session_id, :started_at, :finished_at, :user_message, :assistant_reply,
                    :exit_reason, :error_type, :context_tokens
                )""",
                record
            ).lastrowid

            for sequence, event in enumerate(events, start=1):
                parent = tool_sequences.get(event.parent_key)
                if event.kind == "tool_start":
                    finish = completed.get(event.key)
                    status = "incomplete"
                    if finish is not None:
                        status = "failed" if finish.failed else "completed"

                    connection.execute(
                        """INSERT INTO chat_tool_calls (
                            turn_id, sequence, parent_sequence, tool_name, status, duration_seconds, outcome
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (turn_id, sequence, parent, event.name, status,
                         finish.elapsed if finish else None, finish.detail if finish else None)
                    )
                elif event.kind == "model_done":
                    usage = event.usage
                    connection.execute(
                        """INSERT INTO chat_model_calls (
                            turn_id, sequence, parent_tool_sequence, agent_name,
                            prompt_tokens, completion_tokens, total_tokens
                        ) VALUES (?, ?, ?, ?, ?, ?, ?)""",
                        (turn_id, sequence, parent, event.name, usage.prompt, usage.completion, usage.total)
                    )

    logger.debug("Archived chat turn %s", turn_id)


def upsert(table: str, records: list[dict] | dict, pkey: str = None):
    """
    Caller will pass table, records and optional primary key (pkey).
    This function will always add a row_guid column to the provided records if not present.
    If primary key is None, row_guid is used as fallback pkey
    """
    if not isinstance(records, (dict, list)):
        logger.error("SQLite upsert expected a record or list of records")
        raise TypeError("records must be a dict or list of dicts")

    if isinstance(records, dict):
        records = [records]

    pkey = pkey if pkey else "row_guid"

    for record in records:
        if not isinstance(record, dict):
            logger.error("SQLite upsert encountered a record that is not a dictionary")
            raise TypeError("each record must be a dict")

        if "row_guid" not in record:
            record["row_guid"] = str(uuid.uuid4())

        if pkey not in record:
            logger.error("SQLite upsert record is missing its primary key")
            raise ValueError(f"record is missing primary key {pkey}")

    try:
        with _open_database() as connection:
            sqlite_utils.Database(connection)[table].upsert_all(records, pk=pkey, alter=True)

    except (OSError, sqlite3.Error) as error:
        logger.error("Shared SQLite write failed (%s)", getattr(error, "sqlite_errorname", type(error).__name__))
        raise

    logger.debug("Shared SQLite store upserted %d record(s)", len(records))


def get_records_by_column(table: str, col_name: str, col_values: list[str]) -> list[dict]:
    placeholders = ", ".join("?" for _ in col_values)
    records = []
    try:
        with _open_database() as connection:
            target = sqlite_utils.Database(connection)[table]
            if not target.exists():
                logger.error("Shared SQLite lookup targeted a missing table")
                raise Exception(f"Table {target} does not exist")

            if col_values:
                for row in target.rows_where(f'"{col_name}" IN ({placeholders})', col_values):
                    records.append(dict(row))

    except (OSError, sqlite3.Error) as error:
        logger.error("Shared SQLite lookup failed (%s)", getattr(error, "sqlite_errorname", type(error).__name__))
        raise

    logger.debug("Shared SQLite lookup returned %d record(s)", len(records))

    return records
