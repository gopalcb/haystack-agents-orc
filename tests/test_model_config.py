import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, call, patch
from urllib.error import URLError

from prompt_toolkit.key_binding import KeyBindings
from prompt_toolkit.keys import Keys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "chat-interface" / "terminal-ui"))

import model_config
import remote_model_runner


class ModelConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        root = Path(self.enterContext(TemporaryDirectory()))
        self.config_path = root / "model-config.json"
        self.data_path = root / "data"
        self.log_path = root / "run.log"
        self.enterContext(patch.object(model_config.project_config, "MODEL_CONFIG_PATH", self.config_path))
        models = model_config.load_models()
        self.config = next(model for model in models if model["model"] == "Qwen3-4B-Q4_K_M")
        self.local = next(model for model in models if model["backend"] == "mlx")

    def test_export_persists_remote_runner(self) -> None:
        model_config.save_model_config(self.config)
        record = json.loads(self.config_path.read_text())
        self.assertEqual(record, self.config)
        self.assertEqual(model_config.load_model_config(), self.config)
        self.assertEqual(record["chat_completions_url"], "http://192.168.68.50:6669/v1/chat/completions")
        self.assertEqual((record["host"], record["port"]), ("192.168.68.50", 6669))
        self.assertEqual(record["ssh_target"], "gb@192.168.68.50")
        self.assertNotIn("forward_port", record)
        self.assertEqual(record["served_model"], self.config["served_model"])
        self.assertFalse(self.data_path.exists())

    def test_picker_stores_the_selection_without_starting_a_runner(self) -> None:
        picker = model_config.ModelPicker()

        with patch.object(model_config, "run_selected_model_if_not_running") as remote_start:
            picker.apply_config(self.config)

        remote_start.assert_not_called()
        self.assertEqual(picker.config, self.config)

    def test_picker_shows_both_machines_and_selects_in_one_step(self) -> None:
        picker = model_config.ModelPicker()
        keys = KeyBindings()
        activate = Mock()
        picker.bind(keys, Mock(), activate)
        enter = keys.get_bindings_for_keys((Keys.ControlM,))[0].handler

        menu = picker.open().renderable.plain
        self.assertIn(self.local["name"], menu)
        self.assertIn(self.config["name"], menu)

        picker.apply_config(self.config)
        menu = picker.open().renderable.plain
        self.assertIn(f"{self.config['model']} (active)", menu)
        enter(None)
        activate.assert_called_once_with(picker.models[picker.index])
        self.assertEqual(activate.call_args.args[0]["api_model"], self.config["api_model"])
        self.assertFalse(picker.visible)

    def test_failed_probe_keeps_existing_route(self) -> None:
        model_config.save_model_config(self.local)
        with patch.object(remote_model_runner, "request_json", side_effect=[{}, RuntimeError("model unavailable")]):
            with self.assertRaisesRegex(RuntimeError, "model unavailable"):
                model_config.activate_config(self.config, self.log_path)

        self.assertEqual(json.loads(self.config_path.read_text()), self.local)

    def test_static_catalog_does_not_contact_runners(self) -> None:
        with patch.object(remote_model_runner, "request_json") as api:
            models = model_config.load_models()

        path = Path(model_config.__file__).with_name("model_data.json")
        machines = json.loads(path.read_text())["machines"]
        runner_names = {entry["runner"]["name"] for entry in machines.values()}
        self.assertEqual({model["name"] for model in models}, runner_names)
        remote_models = {model["api_model"] for model in models if model["backend"] == "llama.cpp"}
        self.assertEqual(remote_models, set(machines["remote"]["models"]))
        api.assert_not_called()

    def test_remote_activation_probes_the_direct_endpoint(self) -> None:
        with (
            patch.object(remote_model_runner, "request_json", side_effect=[{}, {"choices": [{}]}]) as api,
            patch.object(remote_model_runner, "run_ssh") as ssh,
            patch.object(model_config, "stop_model") as stop
        ):
            model_config.activate_config(self.config, self.log_path)

        self.assertEqual(api.call_args_list, [
            call("http://192.168.68.50:6669/v1/models", 4),
            call("http://192.168.68.50:6669/v1/chat/completions", 120,
                 {"model": self.config["api_model"], "messages": [{"role": "user", "content": "Hi"}], "max_tokens": 1}),
        ])
        ssh.assert_not_called()
        stop.assert_called_once()
        self.assertEqual(json.loads(self.config_path.read_text()), self.config)

    def test_remote_activation_starts_llama_when_direct_api_is_down(self) -> None:
        with (
            patch.object(remote_model_runner, "request_json",
                         side_effect=[URLError(ConnectionRefusedError()), {}, {"choices": [{}]}]) as api,
            patch.object(remote_model_runner, "run_ssh", return_value="Started llama.cpp router") as ssh,
            patch.object(model_config, "stop_model")
        ):
            model_config.activate_config(self.config, self.log_path)

        ssh.assert_called_once_with(
            self.config,
            "bash -s -- 192.168.68.50 6669 4096 /home/gb/llama.cpp/build/bin/llama-server /home/gb/models",
            remote_model_runner.START_ROUTER
        )
        self.assertEqual(api.call_args_list[:2], [call("http://192.168.68.50:6669/v1/models", 4)] * 2)
        self.assertEqual(json.loads(self.config_path.read_text()), self.config)
