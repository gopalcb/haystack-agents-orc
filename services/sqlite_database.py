import sqlite_utils
import uuid


# Create sqlite db
db = sqlite_utils.Database("multi_agent_system.db")


def upsert(table: str, records: list[dict] | dict, pkey: str = None):
    """
    Caller will pass table, records and optional primary key (pkey).
    This function will always add a row_guid column to the provided records if not present.
    If primary key is None, row_guid is used as fallback pkey
    """
    if not isinstance(records, (dict, list)):
        raise 

    if isinstance(records, dict):
        records = [records]

    pkey = pkey if pkey else "row_guid"

    for record in records:
        if not isinstance(records, dict):
            raise

        if "row_guid" not in records:
            record["row_guid"] = str(uuid.uuid4())

        if pkey not in record:
            raise
    
    db[table].upsert_all(records, pk=pkey, alter=True)


# TODO: Need optimization, currently it retrieves all records and then apply filtering
def get_records_by_column(table: str, col_name: str, col_values: list[str]) -> list[dict]:
    table = db[table]

    if not table.exists():
        raise Exception(f"Table {table} does not exist")

    if not col_values:
        return []

    placeholders = ", ".join("?" for _ in col_values)
    records = table.rows_where(f'"{col_name}" IN ({placeholders})', col_values)

    return [dict(r) for r in records]
