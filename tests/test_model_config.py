from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch
from http.client import RemoteDisconnected
from urllib.error import URLError

from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys

from services import haystack_factory, model_settings


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "chat-interface" / "terminal-ui"))

import chat_cli
import model_config
import remote_model_runner


class ModelConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config_path = root / "model-config.json"
        self.db_path = root / "data" / "models.db"
        self.enterContext(patch.object(model_settings, "CONFIG_PATH", self.config_path))
        self.enterContext(patch.object(model_settings, "DB_PATH", self.db_path))
        runner = model_settings.REMOTE_RUNNER
        model = "Qwen3-4B-Q4_K_M"
        self.config = model_settings.ModelConfig(runner, model, "Default", (model,), f"/home/gb/models/{model}.gguf")

    def test_export_persists_remote_runner_and_routes_agents(self) -> None:
        self.assertIsNone(model_settings.load_config())
        model_settings.save_config(self.config)
        self.assertEqual(model_settings.load_config(), self.config)
        self.assertEqual(json.loads(self.config_path.read_text())["chat_completions_url"],
                         "http://127.0.0.1:16669/v1/chat/completions")
        with closing(sqlite3.connect(self.db_path)) as database:
            self.assertEqual(database.execute(
                "SELECT port, ssh_target FROM model_runners WHERE name = ?", (self.config.runner.name,)
            ).fetchone(), (6669, "gb@192.168.68.50"))

        generator = haystack_factory.build_chat_generator("profile-default")
        self.assertEqual(generator.api_base_url, "http://127.0.0.1:16669/v1")
        self.assertEqual(generator.model, self.config.api_model)
        self.assertEqual(haystack_factory.get_model_context_window(self.config.model), 4096)

    def test_legacy_active_model_table_is_upgraded_for_exact_model_id(self) -> None:
        self.db_path.parent.mkdir()
        with closing(sqlite3.connect(self.db_path)) as database, database:
            database.execute("CREATE TABLE active_model (id INTEGER PRIMARY KEY, runner, model, reasoning, models)")

        model_settings.save_config(self.config)
        self.assertEqual(model_settings.load_config(), self.config)
        with closing(sqlite3.connect(self.db_path)) as database:
            self.assertEqual(database.execute("SELECT served_model FROM active_model").fetchone(),
                             (self.config.api_model,))

    def test_chat_retargets_the_existing_router_client(self) -> None:
        with (
            patch.object(model_config, "activate_remote_model", return_value=self.config.api_model),
            patch.object(model_config, "stop_model") as stop
        ):
            model_config.activate_config(self.config)

        stop.assert_called_once()
        picker = model_config.ModelPicker()
        picker.apply_config(self.config)
        router = Mock()
        router.MODEL_KEY = "profile-default"
        generator = router.pipeline.get_component.return_value.chat_generator
        generator.api_base_url = "http://127.0.0.1:8080/v1"
        with (
            patch.object(chat_cli, "model_picker", picker),
            patch.object(chat_cli, "get_router_agent", return_value=router),
            patch.object(chat_cli, "get_session", return_value=(Mock(return_value="Ready"), None, None)),
            patch.object(chat_cli, "ensure_remote_models", return_value={self.config.api_model: self.config.api_model})
        ):
            self.assertEqual(chat_cli.chat_response("Hi").renderable.markup, "Ready")

        self.assertEqual(generator.client.base_url, self.config.runner.api_base_url)
        self.assertEqual(generator.async_client.base_url, self.config.runner.api_base_url)
        self.assertEqual(generator.model, self.config.api_model)

    def test_first_run_and_models_menu_open_runner_selection(self) -> None:
        picker = model_config.ModelPicker()
        keys = KeyBindings()
        discover = Mock()
        picker.bind(keys, Mock(), Mock(), discover)
        enter = keys.get_bindings_for_keys((Keys.ControlM,))[0].handler
        picker.open_runners()
        picker.index = 1
        enter(None)
        discover.assert_called_once_with(model_settings.REMOTE_RUNNER)

        picker.apply_config(self.config)
        picker.open(self.config.model)
        picker.index = picker.options().index(model_config.CONFIGURE_RUNNER)
        enter(None)
        self.assertTrue(picker.choosing_runner)
        self.assertEqual(picker.options()[picker.index], self.config.runner.name)

    def test_failed_probe_keeps_existing_route(self) -> None:
        local = model_settings.ModelConfig(model_settings.LOCAL_RUNNER, "Phi", "Default", ("Phi",))
        model_settings.save_config(local)
        with patch.object(model_config, "activate_remote_model", side_effect=RuntimeError("model unavailable")):
            with self.assertRaisesRegex(RuntimeError, "model unavailable"):
                model_config.activate_config(self.config)

        self.assertEqual(model_settings.load_config(), local)

    def test_remote_inventory_works_without_starting_inference(self) -> None:
        files = "Qwen3-4B-Q4_K_M.gguf\0Qwen3-0.6B-Q4_K_M.gguf\0mmproj.gguf\0"
        with (
            patch.object(remote_model_runner, "run_ssh", return_value=files) as ssh,
            patch.object(remote_model_runner, "request_json") as api
        ):
            self.assertEqual(model_config.discover_models(self.config.runner),
                             ("Qwen3-0.6B-Q4_K_M", "Qwen3-4B-Q4_K_M"))

        ssh.assert_called_once_with(self.config.runner, remote_model_runner.MODEL_INVENTORY)
        api.assert_not_called()

    def test_remote_router_starts_when_forwarded_api_is_unavailable(self) -> None:
        for error in (URLError(ConnectionRefusedError()), URLError(TimeoutError()), RemoteDisconnected()):
            catalog = {self.config.model: self.config.api_model}
            with (
                self.subTest(error=error),
                patch.object(remote_model_runner, "ensure_forward") as forward,
                patch.object(remote_model_runner, "list_models", side_effect=[error, catalog]),
                patch.object(remote_model_runner, "run_ssh", return_value="Started llama.cpp router") as ssh
            ):
                self.assertEqual(remote_model_runner.ensure_remote_models(self.config.runner), catalog)
                forward.assert_called_once_with(self.config.runner)
                ssh.assert_called_once_with(self.config.runner, "bash -s -- 192.168.68.50 6669 4096",
                                            remote_model_runner.START_ROUTER)

    def test_forward_binds_loopback_and_targets_asus_port(self) -> None:
        with (
            patch.object(remote_model_runner, "CONTROL_SOCKET", self.db_path.parent / ".asus-model-ssh"),
            patch.object(remote_model_runner, "forward_is_running", side_effect=[False, True]),
            patch.object(remote_model_runner.subprocess, "run", return_value=subprocess.CompletedProcess([], 0)) as ssh
        ):
            remote_model_runner.ensure_forward(self.config.runner)
            remote_model_runner.ensure_forward(self.config.runner)

        ssh.assert_called_once()
        command = ssh.call_args.args[0]
        self.assertIn("127.0.0.1:16669:192.168.68.50:6669", command)
        self.assertEqual(command[-1], "gb@192.168.68.50")

    def test_remote_activation_reuses_server_and_probes_actual_model_id(self) -> None:
        with (
            patch.object(remote_model_runner, "ensure_forward") as forward,
            patch.object(remote_model_runner, "request_json",
                         side_effect=[{"data": [{"id": self.config.api_model}]}, {"choices": [{}]}]) as request,
            patch.object(remote_model_runner, "run_ssh") as ssh
        ):
            model_id = remote_model_runner.activate_remote_model(self.config.runner, self.config.model)

        forward.assert_called_once_with(self.config.runner)
        ssh.assert_not_called()
        self.assertEqual(model_id, self.config.api_model)
        self.assertEqual(request.call_args.args[0], "http://127.0.0.1:16669/v1/chat/completions")
        self.assertEqual(request.call_args.args[2]["model"], model_id)
        self.assertEqual(request.call_args.args[2]["max_tokens"], 1)
