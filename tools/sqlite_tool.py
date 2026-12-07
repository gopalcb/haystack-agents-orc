from contextlib import closing
import json
import logging
from pathlib import Path
import sqlite3
from typing import Annotated

from services import PROJECT_ROOT


DB_PATH = PROJECT_ROOT / "data" / "data.db"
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


def run_query(
    query: Annotated[str, "Valid SQLite SQL query to execute."],
    parameters: list[str | int | float | None] | None = None,
    database: str | None = None,
    create: bool = False
) -> str:
    """Validate and execute one approved SQLite statement with optional bound parameters."""
    logger.info("SQLite query started")
    path = Path(database).expanduser().resolve() if database else DB_PATH
    connection = path.as_uri() + ("?mode=rwc" if create or not database else "?mode=rw")
    values = parameters or []
    try:
        if create or not database:
            path.parent.mkdir(parents=True, exist_ok=True)

        with closing(sqlite3.connect(connection, uri=True)) as conn, conn:
            conn.row_factory = sqlite3.Row
            if not query.lstrip().upper().startswith("EXPLAIN"):
                conn.execute(f"EXPLAIN {query}", values).close()

            cursor = conn.execute(query, values)

            if cursor.description:
                rows = [dict(row) for row in cursor.fetchall()]
                logger.info("SQLite query returned %d row(s)", len(rows))

                return json.dumps(rows, indent=2, default=str)

            rowcount = cursor.rowcount
            logger.info("SQLite statement completed (rowcount=%d)", rowcount)


        if rowcount < 0:
            return f"Success ({path})"

        return f"Success ({rowcount} rows affected)"

    except (OSError, sqlite3.Error) as error:
        reason = getattr(error, "sqlite_errorname", type(error).__name__)
        logger.warning("SQLite query failed (%s)", reason)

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
