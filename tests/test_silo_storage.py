from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

from botocore.exceptions import ClientError

from services import logger as run_logger, silo_storage


class SiloStorageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.client = self.enterContext(patch.object(silo_storage, "_s3_client", autospec=True)).return_value

    def test_create_partition_creates_missing_bucket_and_prefix_marker(self) -> None:
        self.client.head_bucket.side_effect = ClientError({"Error": {"Code": "404"}}, "HeadBucket")

        prefix = silo_storage.create_partition("silo", " /reports/daily/ ")

        self.assertEqual(prefix, "reports/daily/")
        self.assertEqual(self.client.method_calls, [
            call.head_bucket(Bucket="silo"),
            call.create_bucket(Bucket="silo"),
            call.put_object(Bucket="silo", Key="reports/daily/.keep", Body=b""),
        ])

    def test_save_json_uses_existing_bucket_and_adds_extension(self) -> None:
        value = {"rows": [1, 2]}

        key = silo_storage.save_data("silo", "/reports/", {
            "data_type": "json", "value": value, "key": "daily",
        })

        self.assertEqual(key, "reports/daily.json")
        self.client.head_bucket.assert_called_once_with(Bucket="silo")
        self.client.create_bucket.assert_not_called()
        self.assertEqual(self.client.put_object.call_count, 2)
        self.client.put_object.assert_any_call(Bucket="silo", Key="reports/.keep", Body=b"")
        uploaded = self.client.put_object.call_args.kwargs
        self.assertEqual(uploaded["Bucket"], "silo")
        self.assertEqual(uploaded["Key"], key)
        self.assertEqual(uploaded["ContentType"], "application/json")
        self.assertEqual(json.loads(uploaded["Body"]), value)

    def test_save_file_defaults_to_local_filename(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        file_path = directory / "report.bin"
        file_path.write_bytes(b"\x00\xff")

        key = silo_storage.save_data("silo", "", {"data_type": "file", "value": str(file_path)})

        self.assertEqual(key, "report.bin")
        self.client.upload_file.assert_called_once_with(str(file_path), "silo", key)

    def test_read_data_handles_multiple_pages_and_skips_markers(self) -> None:
        paginator = self.client.get_paginator.return_value
        paginator.paginate.return_value = [
            {"Contents": [{"Key": "reports/.keep"}, {"Key": "reports/daily.json"}]},
            {"Contents": [{"Key": "reports/archive/"}, {"Key": "reports/raw.bin"}]},
        ]
        self.client.get_object.side_effect = [
            {"Body": BytesIO(b'{"rows": 2}')},
            {"Body": BytesIO(b"\x00\xff")},
        ]

        result = silo_storage.read_data("silo", "/reports/")

        self.client.get_paginator.assert_called_once_with("list_objects_v2")
        paginator.paginate.assert_called_once_with(Bucket="silo", Prefix="reports/")
        self.assertEqual(self.client.get_object.call_args_list, [
            call(Bucket="silo", Key="reports/daily.json"),
            call(Bucket="silo", Key="reports/raw.bin"),
        ])
        self.assertEqual(result, {"reports/daily.json": {"rows": 2}, "reports/raw.bin": b"\x00\xff"})

    def test_failed_turn_upload_is_retried_before_older_files_are_removed(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        with patch.object(silo_storage, "TURNS_PATH", directory):
            self.client.upload_file.side_effect = OSError("S3 offline")
            with self.assertLogs(silo_storage.logger, level="WARNING"):
                silo_storage.write_turn({"id": "earlier", "user_message": "Keep this"})

            earlier, = directory.glob("*.json")
            self.client.upload_file.reset_mock(side_effect=True)
            silo_storage.write_turn({"id": "latest", "user_message": "And this"})

        latest, = directory.glob("*.json")
        self.assertEqual(json.loads(latest.read_text())["id"], "latest")
        self.assertEqual(self.client.upload_file.call_args_list, [
            call(str(latest), silo_storage.ARCHIVE_BUCKET, f"agent-turns/{latest.name}"),
            call(str(earlier), silo_storage.ARCHIVE_BUCKET, f"agent-turns/{earlier.name}"),
        ])

    def test_finish_run_uploads_closed_log_and_keeps_newest(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        previous = directory / "previous.log"
        previous.write_text("Prior run")
        logger, active = run_logger.setup_logger("test_archive_log", log_path=directory)
        with active.open("a", encoding="utf-8") as model_output:
            model_output.write("Model server output\n")

        logger.info("Last line")
        other_logger, other_active = run_logger.setup_logger("test_other_run", log_path=directory)
        self.addCleanup(other_logger.handlers[-1].close)
        with patch.object(run_logger, "logger", logger), patch.object(run_logger, "run_file", active):
            run_logger.finish_run_log()

        self.assertEqual(set(directory.iterdir()), {active, other_active})
        contents = active.read_text()
        self.assertIn("Model server output", contents)
        self.assertIn("Last line", contents)
        self.assertEqual(self.client.upload_file.call_args_list, [
            call(str(active), silo_storage.ARCHIVE_BUCKET, f"run-logs/{active.name}"),
            call(str(previous), silo_storage.ARCHIVE_BUCKET, f"run-logs/{previous.name}"),
        ])
