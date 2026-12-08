from io import BytesIO
import importlib
import json
import logging
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import call, patch

from botocore.exceptions import ClientError

from app_logging import logger as run_logger, silo_storage
from config import ROOT_DIR, save_json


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

    def test_turn_upload_leaves_local_records_and_only_uploads_the_new_turn(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        turns = directory / "session" / "turns"
        with patch.object(silo_storage, "RUNTIME_DIR", directory):
            self.client.upload_file.side_effect = OSError("S3 offline")
            with self.assertRaisesRegex(OSError, "S3 offline"):
                silo_storage.write_turn({"id": "earlier", "session_id": "session", "user_message": "Keep this"})

            earlier, = turns.glob("*.json")
            self.client.upload_file.reset_mock(side_effect=True)
            silo_storage.write_turn({"id": "latest", "session_id": "session", "user_message": "And this"})

        latest, = turns.glob("*_latest.json")
        self.assertTrue(earlier.is_file())
        self.assertEqual(json.loads(latest.read_text())["id"], "latest")
        prefix = silo_storage.SILO_CONFIG["turns_prefix"]
        self.client.upload_file.assert_called_once_with(str(latest.resolve()), silo_storage.BUCKET_NAME, f"{prefix}/{latest.name}")

    def test_explicit_upload_sends_only_the_selected_log(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        previous = directory / "previous.log"
        previous.write_text("Prior run")
        logger, active = run_logger.setup_logger("test_archive_log", log_path=directory)
        with active.open("a", encoding="utf-8") as model_output:
            model_output.write("Model server output\n")

        logger.info("Last line")
        handler = logger.handlers[-1]
        logger.removeHandler(handler)
        handler.close()

        other_logger, other_active = run_logger.setup_logger("test_other_run", log_path=directory)
        self.addCleanup(other_logger.handlers[-1].close)
        silo_storage.upload_log_file_silo_bucket(active)

        self.assertEqual(set(directory.iterdir()), {active, other_active, previous})
        contents = active.read_text()
        self.assertIn("Model server output", contents)
        self.assertIn("Last line", contents)
        prefix = silo_storage.SILO_CONFIG["logs_prefix"]
        self.client.upload_file.assert_called_once_with(str(active), silo_storage.BUCKET_NAME, f"{prefix}/{active.name}")

    def test_terminal_archives_log_and_turns_when_switching_and_exiting(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        next_session = directory / "next-session"
        next_session.mkdir()
        uploaded = {}
        self.client.upload_file.side_effect = lambda path, bucket, key: uploaded.update({key: Path(path).read_text()})
        logs_prefix = silo_storage.SILO_CONFIG["logs_prefix"]
        turns_prefix = silo_storage.SILO_CONFIG["turns_prefix"]

        def run_interactive(runtime, console, log_path, app_holder, switch_log):
            logger = logging.getLogger("[agent_runtime]")
            logger.info("First session log")
            save_json(log_path.parents[1] / "turns" / "first.json", {"session_id": runtime.session_id})
            next_log = next_session / "logs" / "run.log"
            switch_log(next_log)
            self.assertIn("First session log", uploaded[f"{logs_prefix}/{runtime.session_id}/run.log"])
            self.assertEqual(json.loads(uploaded[f"{turns_prefix}/first.json"])["session_id"], runtime.session_id)

            logger.info("Second session log")
            save_json(next_session / "turns" / "second.json", {"session_id": next_session.name})
            switch_log(next_log)
            self.assertEqual(len(uploaded), 2)
            raise KeyboardInterrupt

        with patch.object(sys, "path", [str(ROOT_DIR / "chat-interface" / "terminal-ui"), *sys.path]):
            cli = importlib.import_module("simple_chat_cli")

        with (patch.object(cli, "RUNTIME_DIR", directory), patch.object(cli, "run_interactive", run_interactive),
              patch("sys.stdin.isatty", return_value=True), patch("sys.stdout.isatty", return_value=True),
              patch.object(cli, "Console") as console):
            console.return_value.is_dumb_terminal = False
            cli.main()

        self.assertIn("Second session log", uploaded[f"{logs_prefix}/{next_session.name}/run.log"])
        self.assertEqual(json.loads(uploaded[f"{turns_prefix}/second.json"])["session_id"], next_session.name)
        self.assertEqual(self.client.upload_file.call_count, 4)
