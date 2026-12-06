from contextlib import closing
import json
import logging
import sqlite3
from typing import Annotated

from services.chat_activity import set_tool_outcome
from services.sqlite_paths import DATA_DIR


DB_PATH = DATA_DIR / "data.db"
logger = logging.getLogger(f"haystack.{__name__}")


def get_latest_username() -> str | None:
    """Read the most recently inserted nonblank username from the agent database."""
    try:
        if not DB_PATH.is_file():
            return None

        uri = DB_PATH.resolve().as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0.1)) as conn:
            for (username,) in conn.execute('SELECT username FROM "user" ORDER BY rowid DESC'):
                if isinstance(username, str) and username.strip():
                    return username.strip()

    except (OSError, sqlite3.Error) as error:
        logger.debug("SQLite username lookup unavailable (%s)", getattr(error, "sqlite_errorname", type(error).__name__))

    return None


def run_query(query: Annotated[str, "Valid SQLite SQL query to execute."]) -> str:
    """Execute a statement on data/data.db and return rows, a write result, or a structured error."""
    logger.info("SQLite query started")
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DB_PATH)) as conn, conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(query)

            if cursor.description:
                rows = [dict(row) for row in cursor.fetchall()]
                logger.info("SQLite query returned %d row(s)", len(rows))
                set_tool_outcome(f"{len(rows)} {'row' if len(rows) == 1 else 'rows'}")

                return json.dumps(rows, indent=2, default=str)

            rowcount = cursor.rowcount
            logger.info("SQLite statement completed (rowcount=%d)", rowcount)

        outcome = f"{rowcount} rows affected" if rowcount >= 0 else "statement completed"
        set_tool_outcome(outcome)

        return f"Success ({rowcount} rows affected)"

    except (OSError, sqlite3.Error) as error:
        reason = getattr(error, "sqlite_errorname", type(error).__name__)
        logger.warning("SQLite query failed (%s)", reason)
        set_tool_outcome(reason, failed=True)

        message = str(error)
        category = "database operation failed"
        for prefix, label in (
            ("no such table:", "missing table"),
            ("no such column:", "missing column"),
            ("table ", "table definition or column mismatch"),
            ("near ", "possible SQL syntax error"),
        ):
            if message.startswith(prefix):
                category = label
                break

        return json.dumps({"error": message, "code": reason, "category": category})
