import logging
import sqlite3
import uuid

import sqlite_utils

from .sqlite_paths import DATA_DIR


logger = logging.getLogger(f"haystack.{__name__}")
try:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    db = sqlite_utils.Database(DATA_DIR / "multi_agent_system.db")

except (OSError, sqlite3.Error):
    logger.exception("Could not open the shared SQLite store")
    raise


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
        db[table].upsert_all(records, pk=pkey, alter=True)

    except sqlite3.Error as error:
        logger.error("Shared SQLite write failed (%s)", getattr(error, "sqlite_errorname", type(error).__name__))
        raise

    logger.debug("Shared SQLite store upserted %d record(s)", len(records))


# TODO: Need optimization, currently it retrieves all records and then apply filtering
def get_records_by_column(table: str, col_name: str, col_values: list[str]) -> list[dict]:
    table = db[table]

    if not table.exists():
        logger.error("Shared SQLite lookup targeted a missing table")
        raise Exception(f"Table {table} does not exist")

    if not col_values:
        return []

    placeholders = ", ".join("?" for _ in col_values)
    records = []
    try:
        for row in table.rows_where(f'"{col_name}" IN ({placeholders})', col_values):
            records.append(dict(row))

    except sqlite3.Error as error:
        logger.error("Shared SQLite lookup failed (%s)", getattr(error, "sqlite_errorname", type(error).__name__))
        raise

    logger.debug("Shared SQLite lookup returned %d record(s)", len(records))

    return records
