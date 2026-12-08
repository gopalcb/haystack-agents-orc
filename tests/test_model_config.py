import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import config
from haystack.dataclasses import ChatMessage
from services import agent_factory, agent_runtime, model_server_config


class AppConfigTest(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = Path(self.enterContext(TemporaryDirectory()))
        self.appconfig = self.directory / "appconfig.yaml"
        self.appconfig.write_bytes(config.APP_CONFIG_PATH.read_bytes())
        self.keys = self.directory / ".keys_for_local_use"
        self.enterContext(patch.object(config, "APP_CONFIG_PATH", self.appconfig))
        self.enterContext(patch.object(config, "KEYS_PATH", self.keys))

    def test_update_active_route_preserves_menu_and_silo(self) -> None:
        original = config.load_appconfig()
        route = {"api_base_url": "https://api.openai.com/v1", "api_key": "${PAID_LLM_API_KEY}", "model": "gpt-5.4-mini"}

        config.update_appconfig({"active_llm_api": route})

        updated = config.load_appconfig()
        self.assertEqual(updated["active_llm_api"], route)
        self.assertEqual(updated["cli_ui"], original["cli_ui"])
        self.assertEqual(updated["silo"], original["silo"])

    def test_openai_route_resolves_key_from_local_file(self) -> None:
        key = "offline-test-key"
        self.keys.write_text(f"PAID_LLM_API_KEY={key}\n")
        route = {"api_base_url": "https://api.openai.com/v1", "api_key": "${PAID_LLM_API_KEY}", "model": "gpt-5.4-mini"}
        config.update_appconfig({"active_llm_api": route})

        with patch.dict(os.environ, {"PAID_LLM_API_KEY": ""}), patch.object(agent_factory, "OpenAIChatGenerator") as generator:
            agent_factory.create_chat_generator({"id": "main-agent"})

        options = generator.call_args.kwargs
        self.assertEqual(options["api_base_url"], route["api_base_url"])
        self.assertEqual(options["model"], route["model"])
        self.assertEqual(options["api_key"].resolve_value(), key)
        self.assertNotIn(key, self.appconfig.read_text())

    def test_explicit_other_endpoint_does_not_inherit_paid_key(self) -> None:
        route = {"api_base_url": "https://api.openai.com/v1", "api_key": "${PAID_LLM_API_KEY}", "model": "gpt-5.4-mini"}
        config.update_appconfig({"active_llm_api": route})
        with patch.dict(os.environ, {"PAID_LLM_API_KEY": "offline-test-key"}), patch.object(agent_factory, "OpenAIChatGenerator") as generator:
            agent_factory.create_chat_generator({"id": "specialist", "api_base_url": "http://127.0.0.1:8080/v1", "model_key": "local"})

        self.assertEqual(generator.call_args.kwargs["api_key"].resolve_value(), "mlx")

    def test_lan_startup_uses_yaml_server(self) -> None:
        runner = config.load_appconfig()["runners"]["remote"]
        with patch.object(model_server_config.subprocess, "run") as launch:
            model_server_config.run_lan_model_server(runner)

        command = launch.call_args.args[0]
        self.assertEqual(command[0], "ssh")
        self.assertEqual(command[-2], runner["ssh_target"])
        self.assertIn(config.load_appconfig()["remote_server"]["binary"], command[-1])

    def test_runtime_saves_turn_in_session(self) -> None:
        reply = ChatMessage.from_assistant("Scripted reply")
        with patch.object(agent_runtime, "RUNTIME_DIR", self.directory), patch.object(agent_runtime, "Pipeline") as pipeline:
            pipeline.return_value.run.return_value = {"agent": {"messages": [reply], "last_message": reply}}
            runtime = agent_runtime.SessionRuntime(pipeline.return_value)
            self.assertEqual(runtime.run_turn("Hello", "session"), ("session", "Scripted reply"))

        [record] = (self.directory / "session" / "turns").glob("*.json")
        self.assertIn("Scripted reply", record.read_text())

    def test_runtime_reports_context_used_by_the_final_model_request(self) -> None:
        intermediate = ChatMessage.from_assistant("Checking", meta={"usage": {"total_tokens": 1200}})
        reply = ChatMessage.from_assistant("Scripted reply", meta={"usage": {"total_tokens": 1800}})
        with (
            patch.object(agent_runtime, "RUNTIME_DIR", self.directory),
            patch.object(agent_runtime, "get_context_window", return_value=30000),
            patch.object(agent_runtime, "Pipeline") as pipeline,
        ):
            pipeline.return_value.run.return_value = {
                "agent": {"messages": [intermediate, reply], "last_message": reply}
            }
            wrapper = agent_runtime.RuntimeWrapper(runtime=agent_runtime.SessionRuntime(pipeline.return_value))

            with self.assertLogs(agent_runtime.logger) as logs:
                agent_runtime.invoke_runtime("Hello", wrapper)

        self.assertEqual(wrapper.context_usage, "1800 / 30000 (6.0% used)")
        self.assertIn("Context window: 1800 / 30000 (6.0% used)", logs.output[-1])

    def test_context_window_reads_local_model_config(self) -> None:
        local = config.load_appconfig()["runners"]["local"]
        model = self.directory / "model"
        model.mkdir()
        (model / "config.json").write_text('{"text_config": {"max_position_embeddings": 30000}}')
        config.update_appconfig({"active_llm_api": {"api_base_url": local["api_base_url"], "model": str(model)}})

        self.assertEqual(model_server_config.get_context_window(), 30000)
