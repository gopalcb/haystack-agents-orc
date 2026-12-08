from __future__ import annotations

from datetime import UTC, datetime
from functools import cache
import json
import logging
from pathlib import Path
from typing import Any, TypedDict
import uuid

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError

from config import RUNTIME_DIR, load_appconfig, resolve_config_key, save_json

logger = logging.getLogger(f"[silo_storage]")


SILO_CONFIG = load_appconfig()["silo"]
for field in ("aws_access_key_id", "aws_secret_access_key"):
    SILO_CONFIG[field] = resolve_config_key(SILO_CONFIG.get(field))

BUCKET_NAME = SILO_CONFIG["bucket"]


@cache
def _s3_client():
    return boto3.client(
        "s3",
        endpoint_url=SILO_CONFIG["endpoint_url"],
        aws_access_key_id=SILO_CONFIG["aws_access_key_id"],
        aws_secret_access_key=SILO_CONFIG["aws_secret_access_key"],
        config=Config(
            s3={"addressing_style": "path"}, 
            connect_timeout=2, 
            read_timeout=10, 
            retries={"mode": "standard", "total_max_attempts": 2}
        ),
    )


class DataPayload(TypedDict, total=False):
    data_type: str  # "file" or "json"
    value: str | Path | dict[str, Any] | list[dict[str, Any]]
    key: str  # optional explicit filename; auto-generated if omitted


def _normalize_prefix(partition_path: str | None) -> str:
    cleaned = (partition_path or "").strip().strip("/")
    return f"{cleaned}/" if cleaned else ""


def create_bucket(bucket_name: str) -> str:
    client = _s3_client()
    try:
        client.head_bucket(Bucket=bucket_name)
        logger.info(f"Verified S3 bucket exists: {bucket_name}")

    except ClientError as error:
        if error.response["Error"]["Code"] not in {"404", "NoSuchBucket", "NotFound"}:
            raise

        logger.info(f"Creating or verifying S3 bucket: {bucket_name}")
        try:
            client.create_bucket(Bucket=bucket_name)
        except client.exceptions.BucketAlreadyOwnedByYou:
            pass

    return bucket_name


def create_partition(bucket_name: str, partition_path: str) -> str:
    logger.info(f"Creating or verifying S3 partition: {bucket_name}/{partition_path}")
    create_bucket(bucket_name)
    prefix = _normalize_prefix(partition_path)
    logger.info(f"Creating or verifying S3 partition: {bucket_name}/{prefix}")
    if prefix:
        _s3_client().put_object(Bucket=bucket_name, Key=f"{prefix}.keep", Body=b"")

    return prefix


def save_data(bucket_name: str, partition_path: str, data: DataPayload) -> str:
    prefix = create_partition(bucket_name, partition_path)

    kind = data["data_type"].lower().strip()
    value = data["value"]

    if kind == "file":
        file_path = Path(value)
        if not file_path.is_file():
            logger.error(f"File not found for S3 upload: {file_path}")
            raise FileNotFoundError(f"File not found: {file_path}")

        logger.info(f"Uploading file to S3: {file_path} -> {bucket_name}/{prefix}")
        filename = str(data.get("key") or file_path.name)
        object_key = f"{prefix}{filename}"
        _s3_client().upload_file(str(file_path), bucket_name, object_key)
        logger.info(f"Uploaded file to S3: {bucket_name}/{object_key}")

        return object_key

    if kind == "json":
        if not isinstance(value, (dict, list)):
            logger.error(f"Invalid data type for S3 upload: {type(value)}")
            raise TypeError("Expected 'value' to be a dict or list of dicts when data_type is 'json'.")
        filename = str(data.get("key") or f"{uuid.uuid4().hex}.json")
        if not filename.endswith(".json"):
            filename = f"{filename}.json"

        object_key = f"{prefix}{filename}"
        _s3_client().put_object(
            Bucket=bucket_name,
            Key=object_key,
            Body=json.dumps(value, indent=2).encode("utf-8"),
            ContentType="application/json",
        )

        logger.info(f"Uploaded JSON data to S3: {bucket_name}/{object_key}")
        return object_key

    logger.error(f"Unsupported data_type '{data['data_type']}'. Expected 'file' or 'json'.")
    logger.info(f"Data type '{data['data_type']}' is not supported.")
    raise ValueError(f"Unsupported data_type '{data['data_type']}'. Expected 'file' or 'json'.")


def list_buckets(client=None) -> list[str]:
    resp = _s3_client().list_buckets()
    return [b["Name"] for b in resp.get("Buckets", [])]


def read_data(bucket_name: str, partition_path: str = "") -> dict[str, Any]:
    logger.info(f"Reading data from S3 bucket '{bucket_name}' with partition '{partition_path}'")
    prefix = _normalize_prefix(partition_path)
    client = _s3_client()
    paginator = client.get_paginator("list_objects_v2")
    results: dict[str, Any] = {}

    for page in paginator.paginate(Bucket=bucket_name, Prefix=prefix):
        for obj in page.get("Contents", []):
            key = obj["Key"]
            if key.endswith("/.keep") or key.endswith("/"):
                continue

            with client.get_object(Bucket=bucket_name, Key=key)["Body"] as stream:
                body = stream.read()

            if key.endswith(".json"):
                results[key] = json.loads(body.decode("utf-8"))
            else:
                results[key] = body

    return results


def upload_log_file_silo_bucket(file_path: str | Path, key: str | None = None) -> None:
    logger.info("[frontier-log] ▪︎ Saving agent run logging to silo: %s", file_path)
    save_data(BUCKET_NAME, SILO_CONFIG["logs_prefix"], {
        "data_type": "file",
        "value": file_path,
        "key": key or Path(file_path).name
    })


def upload_turn_file_silo_bucket(file_path: str | Path) -> None:
    save_data(BUCKET_NAME, SILO_CONFIG["turns_prefix"], {
        "data_type": "file",
        "value": file_path
    })


def write_turn(record: dict) -> None:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    session_dir = (RUNTIME_DIR / (record.get("session_id") or uuid.uuid4().hex)).resolve()
    turn_id = str(record["id"])
    if (session_dir == RUNTIME_DIR.resolve() or not session_dir.is_relative_to(RUNTIME_DIR.resolve())
            or Path(turn_id).name != turn_id):
        raise ValueError("Invalid session or turn ID")

    path = session_dir / "turns" / f"{timestamp}_{turn_id}.json"

    logger.info("[frontier-log] ▪︎ Saving agent turn output to silo: %s", path)
    save_json(path, record)
    upload_turn_file_silo_bucket(path)
