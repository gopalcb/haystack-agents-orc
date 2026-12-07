from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
import fcntl
from functools import cache
import json
import logging
import os
from pathlib import Path
from typing import Any, TypedDict
import uuid

import boto3
from boto3.exceptions import S3UploadFailedError
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from . import STORAGE_DIR
from .json_data_handler import read_config, save_config

logger = logging.getLogger(f"haystack.{__name__}")

_silo_settings = read_config("silo.json")
ARCHIVE_BUCKET = _silo_settings["bucket"]
LOGS_PATH = STORAGE_DIR / "logs"
TURNS_PATH = STORAGE_DIR / "turns"


@cache
def _s3_client():
    credentials = read_config("silo-credentials.json")

    return boto3.client(
        "s3",
        endpoint_url=_silo_settings["endpoint_url"],
        aws_access_key_id=credentials.get("aws_access_key_id"),
        aws_secret_access_key=credentials.get("aws_secret_access_key"),
        config=Config(
            s3={"addressing_style": "path"}, 
            connect_timeout=2, 
            read_timeout=10, 
            retries={"mode": "standard", "total_max_attempts": 2}
        ),
    )


class DataPayload(TypedDict, total=False):
    data_type: str  # "file" or "json"
    value: str | dict[str, Any] | list[dict[str, Any]]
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


@contextmanager
def lock_directory(path: Path) -> Iterator[None]:
    """Serialize archive scans and the creation of active run logs."""
    descriptor = os.open(path, os.O_RDONLY)
    try:
        fcntl.flock(descriptor, fcntl.LOCK_EX)
        yield

    finally:
        os.close(descriptor)


def _archive_files(directory: Path, suffix: str, partition: str) -> None:
    """Retry closed files and keep the newest local copy after uploading."""
    if not directory.exists():
        return

    with lock_directory(directory):
        files = sorted(
            (file for file in directory.glob(f"*{suffix}") if not file.is_symlink() and file.is_file()),
            key=lambda file: (file.stat().st_mtime_ns, file.name),
            reverse=True,
        )
        prefix = None
        for file in files:
            with file.open("rb") as source:
                try:
                    fcntl.flock(source, fcntl.LOCK_EX | fcntl.LOCK_NB)

                except BlockingIOError:
                    continue

                keep_local = prefix is None
                if keep_local:
                    prefix = create_partition(ARCHIVE_BUCKET, partition)

                _s3_client().upload_file(str(file), ARCHIVE_BUCKET, f"{prefix}{file.name}")
                if not keep_local:
                    file.unlink()


def save_logs(file_path: str | Path | None = None) -> None:
    directory = LOGS_PATH if file_path is None else Path(file_path).parent
    _archive_files(directory, ".log", _silo_settings["logs_prefix"])


def save_turn_data(file_path: str | Path) -> None:
    _archive_files(Path(file_path).parent, ".json", _silo_settings["turns_prefix"])


def write_turn(record: dict) -> None:
    timestamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    path = TURNS_PATH / f"{timestamp}_{record['id']}.json"
    save_config(path, record)

    try:
        save_turn_data(path)

    except (BotoCoreError, ClientError, OSError, S3UploadFailedError, ValueError) as error:
        logger.warning("Could not archive turn %s to S3 (%s)", record["id"], type(error).__name__)
