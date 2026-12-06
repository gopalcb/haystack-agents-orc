from contextlib import closing
import json
import sqlite3
from typing import Annotated

from services.sqlite_paths import DATA_DIR


DB_PATH = DATA_DIR / "data.db"


def run_query(query: Annotated[str, "Valid SQLite SQL query to execute."]) -> str:
    """Execute a SQLite query on data/data.db and return rows or an error message."""
    try:
        DB_PATH.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(DB_PATH)) as conn, conn:
            conn.row_factory = sqlite3.Row
            cursor = conn.execute(query)

            if cursor.description:
                rows = [dict(row) for row in cursor.fetchall()]
                return json.dumps(rows, indent=2, default=str)

            return f"Success ({cursor.rowcount} rows affected)"
    except (OSError, sqlite3.Error) as error:
        return f"Error: {error}"
